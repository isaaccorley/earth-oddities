from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_bounds

from earth_oddities.oam import (
    bbox_overlap_fraction,
    chip_name,
    fetch_chip,
    is_eligible_item,
    is_open_license,
    item_asset_href,
    item_datetime,
    item_provider,
    normalize_license,
    rank_items,
    scan_coverage,
    utm_crs,
)


def _make_item(
    item_id: str = "item-1",
    license_str: str | None = "CC-BY-4.0",
    gsd: float | None = 0.25,
    dt: str | None = "2024-06-01T00:00:00Z",
    bbox: list[float] | None = None,
    href: str | None = "https://example.com/cog.tif",
    product_type: str | None = "visual",
    provider: str | None = "Test Drone Co",
) -> dict:
    assets = {"visual": {"href": href}} if href else {}
    props = {
        "license": license_str,
        "gsd": gsd,
        "datetime": dt,
        "oam:product_type": product_type,
        "oam:producer_name": provider,
    }
    return {
        "id": item_id,
        "bbox": bbox or [-100.37, 20.56, -100.36, 20.57],
        "properties": props,
        "assets": assets,
    }


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("CC-BY-4.0", True),
        ("CC BY 4.0", True),
        ("cc_by_sa_4.0", True),
        ("CC0-1.0", True),
        ("CC0", True),
        ("public-domain", True),
        ("Public Domain", True),
        ("CC-BY-NC-4.0", False),
        ("CC-BY-NC-SA-4.0", False),
        ("CC-BY-ND-4.0", False),
        ("proprietary", False),
        ("other", False),
        ("", False),
        (None, False),
    ],
)
def test_is_open_license(raw, expected):
    assert is_open_license(raw) is expected


def test_normalize_license():
    assert normalize_license("  cc by  4.0 ") == "CC-BY-4.0"
    assert normalize_license(None) == ""


def test_is_eligible_item_filters():
    assert is_eligible_item(_make_item()) is True
    assert is_eligible_item(_make_item(license_str="CC-BY-NC-4.0")) is False
    assert is_eligible_item(_make_item(gsd=1.5), max_gsd=1.0) is False
    assert is_eligible_item(_make_item(gsd=0.0)) is False
    assert is_eligible_item(_make_item(gsd=None)) is False
    assert is_eligible_item(_make_item(product_type="multispectral")) is False
    assert is_eligible_item(_make_item(product_type=None)) is True
    assert is_eligible_item(_make_item(href=None)) is False


def test_item_asset_href_priority():
    item = {
        "assets": {
            "original": {"href": "https://example.com/orig.tif"},
            "image": {"href": "https://example.com/img.tif"},
            "visual": {"href": "https://example.com/vis.tif"},
        }
    }
    assert item_asset_href(item) == "https://example.com/vis.tif"
    del item["assets"]["visual"]
    assert item_asset_href(item) == "https://example.com/img.tif"
    del item["assets"]["image"]
    assert item_asset_href(item) == "https://example.com/orig.tif"


def test_provider_and_datetime_fallbacks():
    item = {
        "properties": {
            "providers": [{"name": "Fallback Org", "roles": ["producer"]}],
            "start_datetime": "2023-05-10T12:00:00Z",
        }
    }
    assert item_provider(item) == "Fallback Org"
    assert item_datetime(item) == "2023-05-10T12:00:00Z"


def test_rank_items_prefers_coverage_recency_and_gsd():
    lat, lon = 20.565, -100.365
    full_bbox = [-100.38, 20.55, -100.35, 20.58]
    tiny_bbox = [-100.3655, 20.5645, -100.3645, 20.5655]

    older_full = _make_item("older-full", dt="2021-01-01T00:00:00Z", gsd=0.5, bbox=full_bbox)
    newer_full_coarse = _make_item("newer-coarse", dt="2024-01-01T00:00:00Z", gsd=0.5, bbox=full_bbox)
    newer_full_fine = _make_item("newer-fine", dt="2024-01-01T00:00:00Z", gsd=0.1, bbox=full_bbox)
    tiny_newest = _make_item("tiny-newest", dt="2025-01-01T00:00:00Z", gsd=0.05, bbox=tiny_bbox)
    bogus_year = _make_item("bogus-year", dt="0026-10-21T00:00:00Z", gsd=0.05, bbox=full_bbox)

    ranked = rank_items([tiny_newest, older_full, bogus_year, newer_full_coarse, newer_full_fine], lat, lon, extent_m=600)
    assert [it["id"] for it in ranked] == [
        "newer-fine",
        "newer-coarse",
        "older-full",
        "bogus-year",
        "tiny-newest",
    ]


def test_bbox_overlap_fraction():
    assert bbox_overlap_fraction([0, 0, 10, 10], [2, 2, 4, 4]) == pytest.approx(1.0)
    assert bbox_overlap_fraction([0, 0, 5, 10], [0, 0, 10, 10]) == pytest.approx(0.5)
    assert bbox_overlap_fraction([20, 20, 30, 30], [0, 0, 10, 10]) == 0.0


def test_utm_crs_and_chip_name():
    assert utm_crs(20.565, -100.365) == "EPSG:32614"
    assert utm_crs(-33.8688, 151.2093) == "EPSG:32756"
    assert chip_name({"source": "reddit/GoogleEarthFinds", "id": "abc123"}) == "reddit_GoogleEarthFinds_abc123.tif"


def test_scan_coverage_local_bbox_matching():
    index_items = [
        _make_item("oam-1", bbox=[-100.38, 20.55, -100.35, 20.58], gsd=0.2),
        _make_item("oam-2", bbox=[10.0, 45.0, 10.1, 45.1], gsd=0.3),
    ]
    candidates = [
        {"source": "reddit/test", "id": "hit", "lat": 20.565, "lon": -100.365},
        {"source": "reddit/test", "id": "miss", "lat": 51.5, "lon": -0.1},
    ]
    rows = scan_coverage(candidates, index_items, verify_stac=False)
    assert len(rows) == 2
    assert rows[0]["status"] == "matched"
    assert rows[0]["oam_id"] == "oam-1"
    assert rows[0]["license"] == "CC-BY-4.0"
    assert rows[1]["status"] == "no_coverage"


def _write_synthetic_tif(
    path: Path,
    crs: str,
    bounds: tuple[float, float, float, float],
    width: int,
    height: int,
    bands: int = 4,
    dtype: str = "uint8",
) -> None:
    data = np.full((bands, height, width), 120, dtype=dtype)
    if bands >= 3:
        data[0] = 200
        data[1] = 150
        data[2] = 100
    transform = from_bounds(*bounds, width=width, height=height)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=bands,
        dtype=dtype,
        crs=crs,
        transform=transform,
    ) as dst:
        dst.write(data)


def test_fetch_chip_extracts_rgb_uint8_from_4band_utm_source(tmp_path: Path):
    # Centered around (lat=20.565, lon=-100.365) in EPSG:32614
    lat, lon = 20.565, -100.365
    xs, ys = rasterio.warp.transform("EPSG:4326", "EPSG:32614", [lon], [lat])
    cx, cy = xs[0], ys[0]

    src_path = tmp_path / "source_rgbn.tif"
    # 1000m x 1000m at 0.5m GSD -> 2000 x 2000, 4 bands (RGBN)
    _write_synthetic_tif(
        src_path,
        crs="EPSG:32614",
        bounds=(cx - 500, cy - 500, cx + 500, cy + 500),
        width=2000,
        height=2000,
        bands=4,
        dtype="uint8",
    )

    item = _make_item("oam-rgbn", gsd=0.5, href=str(src_path), bbox=[-100.38, 20.55, -100.35, 20.58])
    record = {"source": "reddit/test", "id": "chip1", "lat": lat, "lon": lon}
    out_dir = tmp_path / "out"

    result = fetch_chip(record, out_dir, extent_m=300.0, compress="DEFLATE", items=[item])
    assert result["status"] == "ok"
    assert result["bands"] == 3
    assert result["dtype"] == "uint8"
    assert result["width"] == 600
    assert result["height"] == 600
    assert result["extent_m"] == 300.0
    assert result["oam_id"] == "oam-rgbn"
    assert result["license"] == "CC-BY-4.0"
    assert result["provider"] == "Test Drone Co"
    assert result["empty_fraction"] == 0.0

    with rasterio.open(out_dir / result["chip"]) as chip:
        assert chip.count == 3
        assert chip.dtypes == ("uint8", "uint8", "uint8")
        assert chip.width == 600
        assert chip.height == 600
        arr = chip.read()
        assert arr[0].mean() == pytest.approx(200, abs=1)
        assert arr[1].mean() == pytest.approx(150, abs=1)
        assert arr[2].mean() == pytest.approx(100, abs=1)


def test_fetch_chip_reprojects_geographic_and_caps_max_side(tmp_path: Path):
    lat, lon = 20.565, -100.365
    src_path = tmp_path / "source_4326.tif"
    _write_synthetic_tif(
        src_path,
        crs="EPSG:4326",
        bounds=(lon - 0.01, lat - 0.01, lon + 0.01, lat + 0.01),
        width=400,
        height=400,
        bands=3,
        dtype="uint8",
    )

    # Ultra-fine 0.05m GSD with 600m extent would be 12000px; max_side=512 caps it cleanly.
    item = _make_item("oam-geo", gsd=0.05, href=str(src_path), bbox=[lon - 0.01, lat - 0.01, lon + 0.01, lat + 0.01])
    record = {"source": "reddit/test", "id": "chip2", "lat": lat, "lon": lon}
    out_dir = tmp_path / "out"

    result = fetch_chip(record, out_dir, extent_m=600.0, max_side=512, compress="JPEG", items=[item])
    assert result["status"] == "ok"
    assert result["width"] == 512
    assert result["height"] == 512
    assert result["crs"] == "EPSG:32614"
    assert result["empty_fraction"] == 0.0


def test_fetch_chip_skips_non_rgb_and_falls_back(tmp_path: Path):
    lat, lon = 20.565, -100.365
    xs, ys = rasterio.warp.transform("EPSG:4326", "EPSG:32614", [lon], [lat])
    cx, cy = xs[0], ys[0]

    bad_path = tmp_path / "gray.tif"
    _write_synthetic_tif(bad_path, "EPSG:32614", (cx - 200, cy - 200, cx + 200, cy + 200), 200, 200, bands=1)

    good_path = tmp_path / "rgb.tif"
    _write_synthetic_tif(good_path, "EPSG:32614", (cx - 200, cy - 200, cx + 200, cy + 200), 400, 400, bands=3)

    bad_item = _make_item("oam-gray", dt="2025-01-01T00:00:00Z", gsd=0.5, href=str(bad_path))
    good_item = _make_item("oam-rgb", dt="2024-01-01T00:00:00Z", gsd=1.0, href=str(good_path))
    record = {"source": "reddit/test", "id": "chip3", "lat": lat, "lon": lon}

    result = fetch_chip(record, tmp_path / "out", extent_m=200.0, items=[bad_item, good_item])
    assert result["status"] == "ok"
    assert result["oam_id"] == "oam-rgb"
    assert result["bands"] == 3


def test_fetch_chip_rejects_single_empty_chip(tmp_path: Path):
    lat, lon = 20.565, -100.365
    xs, ys = rasterio.warp.transform("EPSG:4326", "EPSG:32614", [lon], [lat])
    cx, cy = xs[0], ys[0]

    # Source raster far away from (cx, cy) so the requested chip is 100% black/empty.
    empty_src = tmp_path / "far_away.tif"
    _write_synthetic_tif(empty_src, "EPSG:32614", (cx + 5000, cy + 5000, cx + 5400, cy + 5400), 200, 200, bands=3)

    item = _make_item("oam-empty", gsd=1.0, href=str(empty_src))
    record = {"source": "reddit/test", "id": "chip_empty", "lat": lat, "lon": lon}
    out_dir = tmp_path / "out"

    result = fetch_chip(record, out_dir, extent_m=200.0, items=[item])
    assert result["status"] == "error"
    assert result["error"] == "empty chip"
    assert not (out_dir / chip_name(record)).exists()
