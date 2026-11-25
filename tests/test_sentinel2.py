import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform

from earth_oddities import sentinel2


def _make_s2_tif(
    path: Path,
    west: float,
    north: float,
    width: int,
    height: int,
    res: float = 10.0,
    crs: str = "EPSG:32612",
    bands: int = 3,
    fill: tuple[int, ...] = (110, 145, 175),
) -> Path:
    """Write a synthetic georeferenced 10 m GeoTIFF mimicking Sentinel-2 `visual` TCI."""
    data = np.zeros((bands, height, width), dtype=np.uint8)
    for b in range(bands):
        data[b] = fill[b % len(fill)]
    profile = {
        "driver": "GTiff",
        "dtype": "uint8",
        "count": bands,
        "height": height,
        "width": width,
        "crs": crs,
        "transform": from_origin(west, north, res, res),
        "nodata": 0,
    }
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(data)
    return path


def _fake_item(
    item_id: str,
    tif_path: Path,
    *,
    dt: str = "2026-08-15T18:10:00Z",
    cloud_cover: float = 2.5,
    relative_orbit: int = 84,
    datatake_id: str = "GS2A_20260815T181000",
    proj_bbox: list[float] | None = None,
    epsg: int | None = None,
):
    extra = {"gsd": 10}
    if proj_bbox is not None:
        extra["proj:bbox"] = proj_bbox
    if epsg is not None:
        extra["proj:epsg"] = epsg
    props = {
        "datetime": dt,
        "eo:cloud_cover": cloud_cover,
        "sat:relative_orbit": relative_orbit,
        "s2:datatake_id": datatake_id,
    }
    if epsg is not None:
        props["proj:epsg"] = epsg
    return SimpleNamespace(
        id=item_id,
        properties=props,
        assets={"visual": SimpleNamespace(href=str(tif_path), extra_fields=extra)},
    )


@pytest.mark.parametrize(
    ("naip_m", "expected_s2_m"),
    [
        (600, 2560.0),
        (1200, 2560.0),
        (2400, 5120.0),
        (4800, 7680.0),
    ],
)
def test_naip_to_s2_extent_m(naip_m, expected_s2_m):
    assert sentinel2.naip_to_s2_extent_m(naip_m) == expected_s2_m


def test_chip_name():
    assert sentinel2.chip_name({"source": "reddit/GoogleEarthFinds", "id": "abc/123"}) == (
        "reddit_GoogleEarthFinds_abc_123.tif"
    )


def test_ensure_rgb_uint8():
    rgba = np.full((4, 8, 8), 180, dtype=np.uint8)
    rgb = sentinel2._ensure_rgb_uint8(rgba)
    assert rgb.shape == (3, 8, 8)
    assert rgb.dtype == np.uint8

    with pytest.raises(ValueError, match="at least 3 bands"):
        sentinel2._ensure_rgb_uint8(np.zeros((2, 4, 4), dtype=np.uint8))


def test_candidate_scenes_prefers_low_cloud_and_falls_back_to_40(monkeypatch):
    calls = []
    clear_old = _fake_item("clear_old", Path("a.tif"), dt="2023-05-01T00:00:00Z", cloud_cover=1.0)
    clear_new = _fake_item("clear_new", Path("b.tif"), dt="2026-05-01T00:00:00Z", cloud_cover=1.5)
    medium = _fake_item("medium", Path("c.tif"), dt="2026-06-01T00:00:00Z", cloud_cover=12.0)
    fallback_item = _fake_item("fallback", Path("d.tif"), dt="2026-07-01T00:00:00Z", cloud_cover=32.0)

    def fake_search(**kwargs):
        calls.append(kwargs)
        lte = kwargs["query"]["eo:cloud_cover"]["lte"]
        if lte <= 15.0:
            return [medium, clear_old, clear_new]
        return [medium, clear_old, clear_new, fallback_item]

    monkeypatch.setattr(sentinel2, "_search_with_retry", fake_search)
    scenes = sentinel2._candidate_scenes(-111.85, 33.66)
    # Within the 0-2% cloud bucket, newer date (2026) beats older (2023); both beat 12%; fallback appended.
    assert [s.id for s in scenes] == ["clear_new", "clear_old", "medium", "fallback"]
    assert len(calls) == 2


def test_covering_items_filters_same_date_and_orbit(monkeypatch):
    target = _fake_item(
        "tile_a", Path("a.tif"), dt="2026-08-15T18:10:00Z", relative_orbit=84, datatake_id="DT1"
    )
    neighbor_same = _fake_item(
        "tile_b", Path("b.tif"), dt="2026-08-15T18:10:15Z", relative_orbit=84, datatake_id="DT1"
    )
    neighbor_other_orbit = _fake_item(
        "tile_c", Path("c.tif"), dt="2026-08-15T19:00:00Z", relative_orbit=12, datatake_id="DT2"
    )
    neighbor_other_day = _fake_item(
        "tile_d", Path("d.tif"), dt="2026-08-16T18:10:00Z", relative_orbit=84, datatake_id="DT3"
    )

    monkeypatch.setattr(
        sentinel2,
        "_search_with_retry",
        lambda **_kwargs: [neighbor_same, neighbor_other_orbit, neighbor_other_day, target],
    )
    items = sentinel2._covering_items(-111.85, 33.66, half_m=2560.0, target=target)
    assert [it.id for it in items] == ["tile_a", "tile_b"]


def test_fetch_chip_writes_3band_uint8_10m_geotiff(tmp_path, monkeypatch):
    lon, lat = -111.85, 33.66
    xs, ys = transform("EPSG:4326", "EPSG:32612", [lon], [lat])
    cx, cy = xs[0], ys[0]
    tif = _make_s2_tif(
        tmp_path / "s2_visual.tif",
        west=cx - 4000.0,
        north=cy + 4000.0,
        width=800,
        height=800,
        res=10.0,
        crs="EPSG:32612",
    )
    item = _fake_item(
        "S2A_TEST_TILE",
        tif,
        cloud_cover=1.2,
        proj_bbox=[cx - 4000.0, cy - 4000.0, cx + 4000.0, cy + 4000.0],
        epsg=32612,
    )
    monkeypatch.setattr(sentinel2, "_candidate_scenes", lambda *_args, **_kwargs: [item])

    out_dir = tmp_path / "out"
    record = {"source": "reddit/GoogleEarthFinds", "id": "s2test1", "lat": lat, "lon": lon}
    entry = sentinel2.fetch_chip(record, out_dir, extent_m=5120.0)

    assert entry["status"] == "ok"
    assert entry["s2_item"] == "S2A_TEST_TILE"
    assert entry["cloud_cover"] == 1.2
    assert entry["gsd"] == 10.0
    assert entry["extent_m"] == 5120.0
    assert entry["width"] == 512
    assert entry["height"] == 512
    assert entry["bands"] == 3
    assert entry["dtype"] == "uint8"
    assert entry["empty_fraction"] == 0.0
    assert entry["license"] == "CC-BY-4.0 / Copernicus Sentinel data"

    with rasterio.open(out_dir / entry["chip"]) as ds:
        assert ds.count == 3
        assert ds.dtypes == ("uint8", "uint8", "uint8")
        assert (ds.width, ds.height) == (512, 512)
        assert ds.res == pytest.approx((10.0, 10.0))
        assert str(ds.crs) == "EPSG:32612"


def test_fetch_chip_mosaics_adjacent_mgrs_tiles(tmp_path, monkeypatch):
    lon, lat = -111.85, 33.66
    xs, ys = transform("EPSG:4326", "EPSG:32612", [lon], [lat])
    cx, cy = xs[0], ys[0]
    left_tif = _make_s2_tif(
        tmp_path / "left.tif",
        west=cx - 4000.0,
        north=cy + 4000.0,
        width=400,
        height=800,
        res=10.0,
        crs="EPSG:32612",
        fill=(90, 120, 150),
    )
    right_tif = _make_s2_tif(
        tmp_path / "right.tif",
        west=cx,
        north=cy + 4000.0,
        width=400,
        height=800,
        res=10.0,
        crs="EPSG:32612",
        fill=(100, 130, 160),
    )
    left_item = _fake_item("tile_left", left_tif)
    right_item = _fake_item("tile_right", right_tif)

    monkeypatch.setattr(sentinel2, "_candidate_scenes", lambda *_args, **_kwargs: [left_item])
    monkeypatch.setattr(
        sentinel2, "_covering_items", lambda *_args, **_kwargs: [left_item, right_item]
    )

    out_dir = tmp_path / "out"
    record = {"source": "reddit/GoogleEarthFinds", "id": "boundary", "lat": lat, "lon": lon}
    entry = sentinel2.fetch_chip(record, out_dir, extent_m=2560.0)

    assert entry["status"] == "ok"
    assert entry["tiles_merged"] == 2
    assert entry["empty_fraction"] == 0.0
    assert (entry["width"], entry["height"]) == (256, 256)


def test_fetch_chip_rejects_empty_scene_and_falls_back(tmp_path, monkeypatch):
    lon, lat = -111.85, 33.66
    xs, ys = transform("EPSG:4326", "EPSG:32612", [lon], [lat])
    cx, cy = xs[0], ys[0]
    blank_tif = _make_s2_tif(
        tmp_path / "blank.tif",
        west=cx - 2000.0,
        north=cy + 2000.0,
        width=400,
        height=400,
        res=10.0,
        crs="EPSG:32612",
        fill=(0, 0, 0),
    )
    good_tif = _make_s2_tif(
        tmp_path / "good.tif",
        west=cx - 2000.0,
        north=cy + 2000.0,
        width=400,
        height=400,
        res=10.0,
        crs="EPSG:32612",
        fill=(80, 110, 140),
    )
    blank_item = _fake_item("S2_BLANK", blank_tif, cloud_cover=0.1)
    good_item = _fake_item("S2_GOOD", good_tif, cloud_cover=3.4)

    monkeypatch.setattr(
        sentinel2, "_candidate_scenes", lambda *_args, **_kwargs: [blank_item, good_item]
    )
    monkeypatch.setattr(sentinel2, "_covering_items", lambda _lon, _lat, _h, target: [target])

    out_dir = tmp_path / "out"
    record = {"source": "reddit/GoogleEarthFinds", "id": "fallback", "lat": lat, "lon": lon}
    entry = sentinel2.fetch_chip(record, out_dir, extent_m=2560.0)

    assert entry["status"] == "ok"
    assert entry["s2_item"] == "S2_GOOD"
    assert entry["empty_fraction"] == 0.0


def test_fetch_chip_returns_empty_when_all_scenes_blank(tmp_path, monkeypatch):
    lon, lat = -111.85, 33.66
    xs, ys = transform("EPSG:4326", "EPSG:32612", [lon], [lat])
    cx, cy = xs[0], ys[0]
    blank_tif = _make_s2_tif(
        tmp_path / "blank.tif",
        west=cx - 2000.0,
        north=cy + 2000.0,
        width=400,
        height=400,
        res=10.0,
        crs="EPSG:32612",
        fill=(0, 0, 0),
    )
    blank_item = _fake_item("S2_BLANK", blank_tif, cloud_cover=0.1)
    monkeypatch.setattr(sentinel2, "_candidate_scenes", lambda *_args, **_kwargs: [blank_item])
    monkeypatch.setattr(sentinel2, "_covering_items", lambda _lon, _lat, _h, target: [target])

    out_dir = tmp_path / "out"
    record = {"source": "reddit/GoogleEarthFinds", "id": "allblank", "lat": lat, "lon": lon}
    entry = sentinel2.fetch_chip(record, out_dir, extent_m=2560.0)

    assert entry["status"] == "empty"
    assert entry["empty_fraction"] == 1.0
    assert not (out_dir / sentinel2.chip_name(record)).exists()


def test_fetch_chips_maps_naip_extents_and_skips_existing(tmp_path, monkeypatch):
    recorded = []

    def fake_fetch(record, output_dir, extent_m):
        recorded.append((record["id"], extent_m))
        return {
            "source": record["source"],
            "id": record["id"],
            "lat": record["lat"],
            "lon": record["lon"],
            "status": "ok",
            "extent_m": extent_m,
            "license": sentinel2.LICENSE,
        }

    monkeypatch.setattr(sentinel2, "fetch_chip", fake_fetch)
    candidates = [
        {"source": "r", "id": "a", "lat": 33.0, "lon": -111.0, "recommended_extent_m": 1200},
        {"source": "r", "id": "b", "lat": 34.0, "lon": -111.0, "recommended_extent_m": 2400},
        {"source": "r", "id": "c", "lat": 35.0, "lon": -111.0, "recommended_extent_m": 4800},
    ]
    out_dir = tmp_path / "chips"
    counts = sentinel2.fetch_chips(
        candidates,
        out_dir,
        workers=1,
        extent_key="recommended_extent_m",
        map_naip_extent=True,
    )
    assert counts == {"ok": 3}
    assert recorded == [("a", 2560.0), ("b", 5120.0), ("c", 7680.0)]

    # Re-running without overwrite should skip all 3
    recorded.clear()
    counts2 = sentinel2.fetch_chips(
        candidates,
        out_dir,
        workers=1,
        extent_key="recommended_extent_m",
        map_naip_extent=True,
    )
    assert counts2 == {"ok": 3}
    assert recorded == []
    rows = [json.loads(line) for line in (out_dir / "manifest.jsonl").read_text().splitlines()]
    assert len(rows) == 3


def test_candidate_scenes_forwards_datetime_range(monkeypatch):
    calls: list[dict] = []

    def fake_search(**kwargs):
        calls.append(kwargs)
        return []

    monkeypatch.setattr(sentinel2, "_search_with_retry", fake_search)
    sentinel2._candidate_scenes(-118.52, 34.04)
    assert all("datetime" not in c for c in calls)

    calls.clear()
    sentinel2._candidate_scenes(-118.52, 34.04, datetime_range="2025-01-15/2025-04-30")
    assert len(calls) == 2
    assert all(c["datetime"] == "2025-01-15/2025-04-30" for c in calls)


def test_fetch_chip_with_datetime_range(tmp_path, monkeypatch):
    lon, lat = -118.52, 34.04
    xs, ys = transform("EPSG:4326", "EPSG:32611", [lon], [lat])
    cx, cy = xs[0], ys[0]
    tif = _make_s2_tif(
        tmp_path / "s2_palisades.tif",
        west=cx - 3000.0,
        north=cy + 3000.0,
        width=600,
        height=600,
        res=10.0,
        crs="EPSG:32611",
    )
    item = _fake_item(
        "S2A_PALISADES_20250201",
        tif,
        dt="2025-02-01T18:30:00Z",
        cloud_cover=0.5,
        proj_bbox=[cx - 3000.0, cy - 3000.0, cx + 3000.0, cy + 3000.0],
        epsg=32611,
    )
    seen_dt: list[str | None] = []

    def fake_candidates(_lon, _lat, *, datetime_range=None):
        seen_dt.append(datetime_range)
        return [item]

    monkeypatch.setattr(sentinel2, "_candidate_scenes", fake_candidates)
    entry = sentinel2.fetch_chip(
        {"source": "reddit/GoogleEarthFinds", "id": "1ii8uq8", "lat": lat, "lon": lon},
        tmp_path / "out",
        extent_m=5120.0,
        datetime_range="2025-01-15/2025-04-30",
    )
    assert seen_dt == ["2025-01-15/2025-04-30"]
    assert entry["status"] == "ok"
    assert entry["s2_datetime"] == "2025-02-01T18:30:00Z"
    assert entry["target_datetime_range"] == "2025-01-15/2025-04-30"


def test_fetch_chips_passes_per_record_datetime_key(tmp_path, monkeypatch):
    calls: list[tuple[str, str | None]] = []

    def fake_fetch(record, output_dir, extent_m, *, datetime_range=None):
        calls.append((record["id"], datetime_range))
        return {
            "source": record["source"],
            "id": record["id"],
            "lat": record["lat"],
            "lon": record["lon"],
            "status": "ok",
            "extent_m": extent_m,
            "license": sentinel2.LICENSE,
        }

    monkeypatch.setattr(sentinel2, "fetch_chip", fake_fetch)
    candidates = [
        {"source": "r", "id": "fire1", "lat": 34.04, "lon": -118.52, "target_datetime_range": "2025-01-15/2025-04-30"},
        {"source": "r", "id": "plain", "lat": 34.05, "lon": -118.50},
    ]
    counts = sentinel2.fetch_chips(
        candidates,
        tmp_path / "out",
        workers=1,
        datetime_key="target_datetime_range",
    )
    assert counts == {"ok": 2}
    assert calls == [("fire1", "2025-01-15/2025-04-30"), ("plain", None)]
