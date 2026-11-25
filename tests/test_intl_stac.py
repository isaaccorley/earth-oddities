"""Unit tests for international high-res STAC+COG provider registry and chip fetcher."""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import httpx
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform

from earth_oddities import intl_stac


def _write_test_geotiff(
    path: Path,
    *,
    west: float,
    north: float,
    res: float,
    width: int,
    height: int,
    bands: int,
    crs: str,
    fill: tuple[int, ...] | int = 120,
    dtype: str = "uint8",
) -> Path:
    data = np.zeros((bands, height, width), dtype=dtype)
    if isinstance(fill, int):
        data[:] = fill
    else:
        for i, val in enumerate(fill):
            data[i] = val
    profile = {
        "driver": "GTiff",
        "dtype": dtype,
        "count": bands,
        "height": height,
        "width": width,
        "crs": crs,
        "transform": from_origin(west, north, res, res),
    }
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(data)
    return path


def test_providers_registry_and_routing() -> None:
    assert {"swisstopo", "linz", "lgln_ni", "nls_fi", "nrcan_banff"} <= set(intl_stac.PROVIDERS)

    # Bern, Switzerland
    assert [p.name for p in intl_stac.providers_for_point(7.4474, 46.9480)] == ["swisstopo"]
    # Auckland, New Zealand
    assert [p.name for p in intl_stac.providers_for_point(174.7633, -36.8485)] == ["linz"]
    # Hannover, Lower Saxony, Germany
    assert [p.name for p in intl_stac.providers_for_point(9.7320, 52.3759)] == ["lgln_ni"]
    # Helsinki, Finland
    assert [p.name for p in intl_stac.providers_for_point(24.9384, 60.1699)] == ["nls_fi"]
    # Banff, Alberta, Canada
    assert [p.name for p in intl_stac.providers_for_point(-115.5708, 51.1784)] == ["nrcan_banff"]
    # Mid-ocean
    assert intl_stac.providers_for_point(0.0, 0.0) == []


def test_streetview_filter() -> None:
    assert intl_stac.is_likely_streetview({"title": "Weird glitch on Google Street View"})
    assert intl_stac.is_likely_streetview({"title": "Found this", "text": "Look at the streetview car"})
    assert not intl_stac.is_likely_streetview({"title": "Strange circular pattern in Swiss Alps", "text": ""})


def test_pick_swisstopo_asset_prefers_10cm() -> None:
    item = {
        "id": "swissimage-dop10_2022_2600-1199",
        "assets": {
            "swissimage-dop10_2022_2600-1199_2_2056.tif": {
                "eo:gsd": 2.0,
                "href": "https://example.org/2m.tif",
            },
            "swissimage-dop10_2022_2600-1199_0.1_2056.tif": {
                "eo:gsd": 0.1,
                "href": "https://example.org/10cm.tif",
            },
        },
    }
    picked = intl_stac._pick_swisstopo_asset(item)
    assert picked == ("https://example.org/10cm.tif", 0.1)


def test_parse_linz_gsd() -> None:
    assert intl_stac.parse_linz_gsd("./auckland/auckland-central_2023_0.06m/rgb/2193/collection.json") == 0.06
    assert intl_stac.parse_linz_gsd("./northland/northland_2003_1m/rgb/2193/collection.json") == 1.0
    assert intl_stac.parse_linz_gsd("./dem/auckland_2023/dem/2193/collection.json") is None


def test_nztopo50_tile_ids_exact_match() -> None:
    # Center of real LINZ tile BA31_2000_1625 ([174.7381804, -36.8265376, 174.7492339, -36.8134046])
    xs, ys = transform("EPSG:4326", "EPSG:2193", [174.7437], [-36.81997])
    cx, cy = xs[0], ys[0]
    tiles = intl_stac.nztopo50_tile_ids(cx - 100, cy - 100, cx + 100, cy + 100, scale=2000, sub_digits=2)
    assert tiles == ["BA31_2000_1625"]

    # Larger box crossing tile boundary yields multiple adjacent tiles
    tiles_wide = intl_stac.nztopo50_tile_ids(cx - 800, cy - 800, cx + 800, cy + 800, scale=2000, sub_digits=2)
    assert "BA31_2000_1625" in tiles_wide
    assert len(tiles_wide) >= 4


def test_search_swisstopo_lgln_nls_nrcan_mocked() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "data.geo.admin.ch" in url:
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "id": "swiss_2020_a",
                            "properties": {"datetime": "2020-01-01T00:00:00Z"},
                            "assets": {
                                "a_2_2056.tif": {"eo:gsd": 2.0, "href": "https://example.org/2020_2m.tif"},
                                "a_0.1_2056.tif": {"eo:gsd": 0.1, "href": "https://example.org/2020_10cm.tif"},
                            },
                        },
                        {
                            "id": "swiss_2023_a",
                            "properties": {"datetime": "2023-01-01T00:00:00Z"},
                            "assets": {
                                "a_0.1_2056.tif": {"eo:gsd": 0.1, "href": "https://example.org/2023_10cm.tif"},
                            },
                        },
                    ]
                },
            )
        if "lgln.niedersachsen.de" in url:
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "id": "dop20_ni_1",
                            "properties": {"datetime": "2025-04-01T00:00:00Z", "license": "CC-BY-4.0", "bodenpixelgroesse": "20"},
                            "assets": {"dop20_rgb": {"href": "https://example.org/ni_rgb.tif"}},
                        }
                    ]
                },
            )
        if "paituli.csc.fi" in url:
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "id": "fi_2022_1",
                            "properties": {"datetime": "2022-01-01T00:00:00Z", "gsd": 1.0},
                            "assets": {"COG": {"href": "https://example.org/fi.tif"}},
                        }
                    ]
                },
            )
        if "datacube.services.geo.ca" in url:
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "id": "banff_2025",
                            "properties": {"datetime": "2025-08-23T12:00:00Z"},
                            "assets": {"mosaic": {"href": "https://example.org/banff.tif"}},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        ch = intl_stac.search_provider(intl_stac.PROVIDERS["swisstopo"], 7.45, 46.95, client=client)
        assert len(ch) == 2
        assert ch[0][0].item_id == "swiss_2023_a"
        assert ch[0][0].gsd == 0.1

        ni = intl_stac.search_provider(intl_stac.PROVIDERS["lgln_ni"], 9.73, 52.37, client=client)
        assert ni[0][0].href == "https://example.org/ni_rgb.tif"
        assert ni[0][0].gsd == 0.2

        fi = intl_stac.search_provider(intl_stac.PROVIDERS["nls_fi"], 24.94, 60.17, client=client)
        assert fi[0][0].href == "https://example.org/fi.tif"

        ca = intl_stac.search_provider(intl_stac.PROVIDERS["nrcan_banff"], -115.57, 51.18, client=client)
        assert ca[0][0].item_id == "banff_2025"
        assert ca[0][0].license == "OGL-Canada-2.0"


def test_fetch_chip_mosaics_4band_to_strict_rgb_uint8(tmp_path: Path) -> None:
    # Build two adjacent 4-band RGBA tiles in EPSG:2056 around Bern (7.4474, 46.9480)
    lon, lat = 7.4474, 46.9480
    xs, ys = transform("EPSG:4326", "EPSG:2056", [lon], [lat])
    cx, cy = xs[0], ys[0]

    # Left tile covers [cx - 100, cx], right tile covers [cx, cx + 100], 1.0 m resolution
    left_tif = _write_test_geotiff(
        tmp_path / "left.tif",
        west=cx - 100.0,
        north=cy + 100.0,
        res=1.0,
        width=100,
        height=200,
        bands=4,
        crs="EPSG:2056",
        fill=(100, 150, 200, 255),
    )
    right_tif = _write_test_geotiff(
        tmp_path / "right.tif",
        west=cx,
        north=cy + 100.0,
        res=1.0,
        width=100,
        height=200,
        bands=4,
        crs="EPSG:2056",
        fill=(110, 160, 210, 255),
    )

    resolved = [
        intl_stac.ResolvedItem(
            provider="swisstopo",
            collection="ch.swisstopo.swissimage-dop10",
            item_id="tile_left",
            href=str(left_tif),
            gsd=0.1,
            acquisition_date="2023-06-01T00:00:00Z",
            license="swisstopo-free-geodata",
            attribution="© swisstopo",
        ),
        intl_stac.ResolvedItem(
            provider="swisstopo",
            collection="ch.swisstopo.swissimage-dop10",
            item_id="tile_right",
            href=str(right_tif),
            gsd=0.1,
            acquisition_date="2023-06-01T00:00:00Z",
            license="swisstopo-free-geodata",
            attribution="© swisstopo",
        ),
    ]

    out_dir = tmp_path / "chips"
    record = {"source": "reddit/GoogleEarthFinds", "id": "abc123", "lat": lat, "lon": lon}
    with mock.patch.object(intl_stac, "search_provider", return_value=[resolved]):
        result = intl_stac.fetch_chip(record, out_dir, extent_m=100.0)

    assert result["status"] == "ok"
    assert result["provider"] == "swisstopo"
    assert result["stac_item"] == "tile_left"
    assert result["license"] == "swisstopo-free-geodata"
    assert result["attribution"] == "© swisstopo"
    assert result["gsd"] == 0.1
    assert result["acquisition_date"] == "2023-06-01T00:00:00Z"
    assert result["bands"] == 3
    assert result["dtype"] == "uint8"
    assert result["tiles_merged"] == 2
    assert result["empty_fraction"] == 0.0

    chip_path = out_dir / result["chip"]
    assert chip_path.exists()
    with rasterio.open(chip_path) as src:
        assert src.count == 3
        assert src.dtypes == ("uint8", "uint8", "uint8")
        assert src.compression.name.upper() == "JPEG"
        assert src.profile["photometric"].upper() == "YCBCR"


def test_fetch_chip_falls_back_from_empty_year(tmp_path: Path) -> None:
    lon, lat = 7.4474, 46.9480
    xs, ys = transform("EPSG:4326", "EPSG:2056", [lon], [lat])
    cx, cy = xs[0], ys[0]

    empty_tif = _write_test_geotiff(
        tmp_path / "empty.tif",
        west=cx - 100.0,
        north=cy + 100.0,
        res=1.0,
        width=200,
        height=200,
        bands=3,
        crs="EPSG:2056",
        fill=0,
    )
    good_tif = _write_test_geotiff(
        tmp_path / "good.tif",
        west=cx - 100.0,
        north=cy + 100.0,
        res=1.0,
        width=200,
        height=200,
        bands=3,
        crs="EPSG:2056",
        fill=(90, 120, 140),
    )

    groups = [
        [
            intl_stac.ResolvedItem(
                provider="swisstopo",
                collection="ch.swisstopo.swissimage-dop10",
                item_id="tile_2024_empty",
                href=str(empty_tif),
                gsd=0.1,
                acquisition_date="2024-01-01T00:00:00Z",
                license="swisstopo-free-geodata",
                attribution="© swisstopo",
            )
        ],
        [
            intl_stac.ResolvedItem(
                provider="swisstopo",
                collection="ch.swisstopo.swissimage-dop10",
                item_id="tile_2022_good",
                href=str(good_tif),
                gsd=0.1,
                acquisition_date="2022-01-01T00:00:00Z",
                license="swisstopo-free-geodata",
                attribution="© swisstopo",
            )
        ],
    ]

    record = {"source": "reddit/GoogleEarthFinds", "id": "fallback1", "lat": lat, "lon": lon}
    with mock.patch.object(intl_stac, "search_provider", return_value=groups):
        result = intl_stac.fetch_chip(record, tmp_path / "chips", extent_m=100.0)

    assert result["status"] == "ok"
    assert result["stac_item"] == "tile_2022_good"
    assert result["empty_fraction"] == 0.0


def test_fetch_chip_rejects_invalid_extent(tmp_path: Path) -> None:
    record = {"source": "reddit/test", "id": "bad", "lat": 46.95, "lon": 7.45}
    with pytest.raises(ValueError, match="extent_m must be positive"):
        intl_stac.fetch_chip(record, tmp_path, extent_m=0.0)


def test_write_summary(tmp_path: Path) -> None:
    rows = [
        {
            "source": "reddit/test",
            "id": "1",
            "status": "ok",
            "provider": "swisstopo",
            "gsd": 0.1,
            "license": "swisstopo-free-geodata",
            "attribution": "© swisstopo",
            "empty_fraction": 0.0,
        },
        {
            "source": "reddit/test",
            "id": "2",
            "status": "no_coverage",
        },
    ]
    summary_path = tmp_path / "summary.md"
    intl_stac.write_summary(rows, summary_path)
    text = summary_path.read_text(encoding="utf-8")
    assert "**Chips written (`ok`)**: 1" in text
    assert "`swisstopo`" in text
    assert "© swisstopo" in text
    assert json.loads(json.dumps(rows))[0]["provider"] == "swisstopo"
