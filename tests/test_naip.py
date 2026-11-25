import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform

from earth_oddities import naip


def _make_rgbn_tif(
    path: Path,
    west: float,
    north: float,
    width: int,
    height: int,
    res: float = 1.0,
    crs: str = "EPSG:26915",
    bands: int = 4,
    fill: tuple[int, ...] = (120, 150, 180, 250),
) -> Path:
    """Write a synthetic georeferenced GeoTIFF (default 4-band RGBN uint8) for testing."""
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
    }
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(data)
    return path


def _fake_item(item_id: str, tif_path: Path, dt: str = "2024-06-15T16:00:00Z", gsd: float = 0.6):
    return SimpleNamespace(
        id=item_id,
        properties={"datetime": dt, "gsd": gsd},
        assets={"image": SimpleNamespace(href=str(tif_path))},
    )


@pytest.mark.parametrize(
    ("lat", "lon", "expected"),
    [
        (39.0, -93.6, True),
        (24.4, -125.0, True),
        (49.5, -66.8, True),
        (21.3, -157.8, False),  # Hawaii
        (61.2, -149.9, False),  # Alaska
        (51.5, -0.1, False),  # London
    ],
)
def test_in_conus(lat, lon, expected):
    assert naip.in_conus({"lat": lat, "lon": lon}) is expected


def test_chip_name():
    assert naip.chip_name({"source": "reddit/GoogleEarthFinds", "id": "abc/123"}) == (
        "reddit_GoogleEarthFinds_abc_123.tif"
    )


def test_covering_max_items_scales_with_extent():
    assert naip._covering_max_items(300) >= 32
    assert naip._covering_max_items(2400) >= 32
    assert naip._covering_max_items(6000) > naip._covering_max_items(300)


def test_covering_items_filters_year_and_passes_datetime(monkeypatch):
    captured = {}
    target = _fake_item("tile_a_2024", Path("a.tif"), dt="2024-07-01T00:00:00Z")
    neighbor_same = _fake_item("tile_b_2024", Path("b.tif"), dt="2024-08-12T00:00:00Z")
    neighbor_old = _fake_item("tile_b_2022", Path("c.tif"), dt="2022-07-01T00:00:00Z")

    def fake_search(**kwargs):
        captured.update(kwargs)
        return [neighbor_same, neighbor_old, target]

    monkeypatch.setattr(naip, "_search_with_retry", fake_search)
    items = naip._covering_items(-93.6, 39.0, half_m=2400.0, year=2024, target=target)
    assert [it.id for it in items] == ["tile_a_2024", "tile_b_2024"]
    assert captured["datetime"] == "2024-01-01/2024-12-31"
    assert captured["max_items"] >= 32


def test_ensure_rgb_uint8():
    rgbn = np.full((4, 8, 8), 200, dtype=np.uint8)
    rgb = naip._ensure_rgb_uint8(rgbn)
    assert rgb.shape == (3, 8, 8)
    assert rgb.dtype == np.uint8

    floats = np.array([[[300.0]], [[-5.0]], [[127.4]]], dtype=np.float32)
    cast = naip._ensure_rgb_uint8(floats)
    assert cast.dtype == np.uint8
    assert list(cast[:, 0, 0]) == [255, 0, 127]

    with pytest.raises(ValueError, match="at least 3 bands"):
        naip._ensure_rgb_uint8(np.zeros((2, 4, 4), dtype=np.uint8))


def test_fetch_chip_strips_nir_and_preserves_native_res(tmp_path, monkeypatch):
    lon, lat = -93.6, 39.0
    xs, ys = transform("EPSG:4326", "EPSG:26915", [lon], [lat])
    cx, cy = xs[0], ys[0]
    # 0.6m native resolution covering 1500m x 1500m around center, 4-band RGBN
    res = 0.6
    tif = _make_rgbn_tif(
        tmp_path / "src_rgbn.tif",
        west=cx - 750.0,
        north=cy + 750.0,
        width=2500,
        height=2500,
        res=res,
        crs="EPSG:26915",
        bands=4,
        fill=(100, 140, 180, 255),
    )
    item = _fake_item("mo_2024_tile", tif, gsd=0.6)
    monkeypatch.setattr(naip, "_newest_item", lambda _lon, _lat: [item])
    monkeypatch.setattr(naip, "_covering_items", lambda *_args, **_kwargs: [item])

    out_dir = tmp_path / "out"
    record = {"source": "reddit/GoogleEarthFinds", "id": "test1", "lat": lat, "lon": lon}
    entry = naip.fetch_chip(record, out_dir, extent_m=1200)

    assert entry["status"] == "ok"
    assert entry["extent_m"] == 1200.0
    assert entry["width"] == 2000
    assert entry["height"] == 2000
    assert entry["bands"] == 3
    assert entry["dtype"] == "uint8"
    assert entry["gsd"] == 0.6
    assert entry["tiles_merged"] == 1
    assert entry["empty_fraction"] == 0.0

    with rasterio.open(out_dir / entry["chip"]) as ds:
        assert ds.count == 3
        assert ds.dtypes == ("uint8", "uint8", "uint8")
        assert (ds.width, ds.height) == (2000, 2000)
        assert ds.res == pytest.approx((0.6, 0.6))
        assert str(ds.crs) == "EPSG:26915"


def test_fetch_chip_mosaics_adjacent_tiles_across_boundary(tmp_path, monkeypatch):
    lon, lat = -93.6, 39.0
    xs, ys = transform("EPSG:4326", "EPSG:26915", [lon], [lat])
    cx, cy = xs[0], ys[0]
    # Split directly at cx: left tile covers [cx-1500, cx], right tile covers [cx, cx+1500]
    left_tif = _make_rgbn_tif(
        tmp_path / "left.tif",
        west=cx - 1500.0,
        north=cy + 1500.0,
        width=300,
        height=600,
        res=5.0,
        crs="EPSG:26915",
        bands=4,
        fill=(90, 120, 150, 240),
    )
    right_tif = _make_rgbn_tif(
        tmp_path / "right.tif",
        west=cx,
        north=cy + 1500.0,
        width=300,
        height=600,
        res=5.0,
        crs="EPSG:26915",
        bands=4,
        fill=(110, 130, 160, 245),
    )
    item_left = _fake_item("tile_left", left_tif, gsd=5.0)
    item_right = _fake_item("tile_right", right_tif, gsd=5.0)
    monkeypatch.setattr(naip, "_newest_item", lambda _lon, _lat: [item_left])
    monkeypatch.setattr(naip, "_covering_items", lambda *_args, **_kwargs: [item_left, item_right])

    out_dir = tmp_path / "out"
    record = {"source": "reddit/GoogleEarthFinds", "id": "mosaic1", "lat": lat, "lon": lon}
    entry = naip.fetch_chip(record, out_dir, extent_m=2400)

    assert entry["status"] == "ok"
    assert entry["tiles_merged"] == 2
    assert entry["empty_fraction"] == 0.0
    assert entry["bands"] == 3
    assert entry["width"] == 480
    assert entry["height"] == 480


def test_fetch_chip_no_coverage_and_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(naip, "_newest_item", lambda _lon, _lat: [])
    record = {"source": "reddit/test", "id": "none1", "lat": 39.0, "lon": -93.6}
    entry = naip.fetch_chip(record, tmp_path, extent_m=2400)
    assert entry["status"] == "no_coverage"
    assert entry["extent_m"] == 2400.0

    with pytest.raises(ValueError, match="positive"):
        naip.fetch_chip(record, tmp_path, extent_m=0)


def test_fetch_chip_rejects_fewer_than_three_bands(tmp_path, monkeypatch):
    lon, lat = -93.6, 39.0
    xs, ys = transform("EPSG:4326", "EPSG:26915", [lon], [lat])
    tif = _make_rgbn_tif(
        tmp_path / "gray.tif",
        west=xs[0] - 500.0,
        north=ys[0] + 500.0,
        width=100,
        height=100,
        res=10.0,
        bands=1,
        fill=(128,),
    )
    item = _fake_item("gray_tile", tif)
    monkeypatch.setattr(naip, "_newest_item", lambda _lon, _lat: [item])
    monkeypatch.setattr(naip, "_covering_items", lambda *_args, **_kwargs: [item])

    with pytest.raises(ValueError, match="expected >= 3"):
        naip.fetch_chip({"source": "s", "id": "1", "lat": lat, "lon": lon}, tmp_path, extent_m=600)


def test_fetch_chip_falls_back_when_newest_tile_is_blank(tmp_path, monkeypatch):
    lon, lat = -93.6, 39.0
    xs, ys = transform("EPSG:4326", "EPSG:26915", [lon], [lat])
    cx, cy = xs[0], ys[0]
    blank_tif = _make_rgbn_tif(
        tmp_path / "blank_2024.tif",
        west=cx - 500.0,
        north=cy + 500.0,
        width=200,
        height=200,
        res=5.0,
        bands=4,
        fill=(0, 0, 0, 0),
    )
    good_tif = _make_rgbn_tif(
        tmp_path / "good_2022.tif",
        west=cx - 500.0,
        north=cy + 500.0,
        width=200,
        height=200,
        res=5.0,
        bands=4,
        fill=(120, 140, 160, 200),
    )
    blank_item = _fake_item("tile_2024", blank_tif, dt="2024-06-01T00:00:00Z", gsd=5.0)
    good_item = _fake_item("tile_2022", good_tif, dt="2022-06-01T00:00:00Z", gsd=5.0)
    monkeypatch.setattr(naip, "_newest_item", lambda _lon, _lat: [blank_item, good_item])
    monkeypatch.setattr(naip, "_covering_items", lambda _lon, _lat, _h, _y, target: [target])

    entry = naip.fetch_chip({"source": "reddit/a", "id": "fb1", "lat": lat, "lon": lon}, tmp_path, extent_m=600)
    assert entry["status"] == "ok"
    assert entry["naip_item"] == "tile_2022"
    assert entry["empty_fraction"] == 0.0
    assert entry["bands"] == 3


def test_refetch_from_manifest_adaptive_extents_and_resume(tmp_path, monkeypatch):
    calls: list[tuple[str, float]] = []

    def fake_fetch_chip(record: dict, output_dir: Path, extent_m: float) -> dict:
        calls.append((record["id"], extent_m))
        return {
            "source": record["source"],
            "id": record["id"],
            "lat": record["lat"],
            "lon": record["lon"],
            "status": "ok",
            "chip": naip.chip_name(record),
            "extent_m": float(extent_m),
            "width": int(extent_m / 0.6),
            "height": int(extent_m / 0.6),
            "bands": 3,
            "dtype": "uint8",
            "empty_fraction": 0.0,
        }

    monkeypatch.setattr(naip, "fetch_chip", fake_fetch_chip)

    refetch_file = tmp_path / "naip_refetch_list.jsonl"
    records = [
        {"source": "reddit/a", "id": "1", "lat": 39.0, "lon": -93.6, "recommended_extent_m": 1200},
        {"source": "reddit/a", "id": "2", "lat": 39.1, "lon": -93.7, "recommended_extent_m": 2400},
        {"source": "reddit/a", "id": "3", "lat": 39.2, "lon": -93.8},
    ]
    refetch_file.write_text("\n".join(json.dumps(r) for r in records) + "\n")

    out_dir = tmp_path / "naip_chips_large"
    counts = naip.refetch_from_manifest(refetch_file, out_dir, default_extent_m=600, workers=2)
    assert counts == {"ok": 3}
    assert sorted(calls) == [("1", 1200.0), ("2", 2400.0), ("3", 600.0)]

    # Second run with same extents should skip all 3
    calls.clear()
    counts = naip.refetch_from_manifest(refetch_file, out_dir, default_extent_m=600, workers=2)
    assert counts == {"ok": 3}
    assert calls == []

    # Changing item 2's recommended_extent_m to 4800 should re-fetch only item 2 and deduplicate manifest
    records[1]["recommended_extent_m"] = 4800
    refetch_file.write_text("\n".join(json.dumps(r) for r in records) + "\n")
    counts = naip.refetch_from_manifest(refetch_file, out_dir, default_extent_m=600, workers=2)
    assert counts == {"ok": 3}
    assert calls == [("2", 4800.0)]

    manifest_rows = [json.loads(line) for line in (out_dir / "manifest.jsonl").read_text().splitlines()]
    assert len(manifest_rows) == 3
    by_id = {row["id"]: row for row in manifest_rows}
    assert by_id["2"]["extent_m"] == 4800.0


def test_cli_main_invokes_refetch(tmp_path, monkeypatch, capsys):
    called = {}

    def fake_refetch(manifest_path, output_dir, default_extent_m, workers, extent_key, overwrite):
        called.update(
            manifest_path=manifest_path,
            output_dir=output_dir,
            default_extent_m=default_extent_m,
            workers=workers,
            extent_key=extent_key,
            overwrite=overwrite,
        )
        return {"ok": 2}

    monkeypatch.setattr(naip, "refetch_from_manifest", fake_refetch)
    naip.main(
        [
            "--manifest",
            str(tmp_path / "list.jsonl"),
            "--output-dir",
            str(tmp_path / "out"),
            "--workers",
            "4",
            "--overwrite",
        ]
    )
    assert called["manifest_path"] == tmp_path / "list.jsonl"
    assert called["output_dir"] == tmp_path / "out"
    assert called["workers"] == 4
    assert called["overwrite"] is True
    assert json.loads(capsys.readouterr().out) == {"ok": 2}


def test_newest_item_forwards_datetime_range(monkeypatch):
    captured: list[dict] = []

    def fake_search(**kwargs):
        captured.append(kwargs)
        return []

    monkeypatch.setattr(naip, "_search_with_retry", fake_search)
    naip._newest_item(-93.6, 39.0)
    assert "datetime" not in captured[-1]

    naip._newest_item(-93.6, 39.0, datetime_range="2019-09-15/2020-12-31")
    assert captured[-1]["datetime"] == "2019-09-15/2020-12-31"


def test_fetch_chip_with_datetime_range(tmp_path, monkeypatch):
    lon, lat = -93.6, 39.0
    xs, ys = transform("EPSG:4326", "EPSG:26915", [lon], [lat])
    cx, cy = xs[0], ys[0]
    tif = _make_rgbn_tif(
        tmp_path / "hist_2019.tif",
        west=cx - 500.0,
        north=cy + 500.0,
        width=200,
        height=200,
        res=5.0,
        bands=4,
    )
    item = _fake_item("tile_2019", tif, dt="2019-11-10T16:00:00Z", gsd=5.0)
    seen_dt: list[str | None] = []

    def fake_newest(_lon, _lat, *, datetime_range=None):
        seen_dt.append(datetime_range)
        return [item]

    monkeypatch.setattr(naip, "_newest_item", fake_newest)
    monkeypatch.setattr(naip, "_covering_items", lambda *_args, **_kwargs: [item])

    entry = naip.fetch_chip(
        {"source": "reddit/a", "id": "hist1", "lat": lat, "lon": lon},
        tmp_path / "out",
        extent_m=600,
        datetime_range="2019-09-15/2020-12-31",
    )
    assert seen_dt == ["2019-09-15/2020-12-31"]
    assert entry["status"] == "ok"
    assert entry["naip_datetime"] == "2019-11-10T16:00:00Z"
    assert entry["target_datetime_range"] == "2019-09-15/2020-12-31"


def test_fetch_chips_passes_per_record_datetime_key(tmp_path, monkeypatch):
    calls: list[tuple[str, str | None]] = []

    def fake_fetch_chip(record, output_dir, extent_m, *, datetime_range=None):
        calls.append((record["id"], datetime_range))
        return {
            "source": record["source"],
            "id": record["id"],
            "lat": record["lat"],
            "lon": record["lon"],
            "status": "ok",
            "extent_m": float(extent_m),
        }

    monkeypatch.setattr(naip, "fetch_chip", fake_fetch_chip)
    candidates = [
        {"source": "r", "id": "a", "lat": 39.0, "lon": -93.6, "target_datetime_range": "2018-01-01/2018-12-31"},
        {"source": "r", "id": "b", "lat": 39.1, "lon": -93.7},
    ]
    counts = naip.fetch_chips(
        candidates,
        tmp_path / "out",
        workers=1,
        datetime_key="target_datetime_range",
    )
    assert counts == {"ok": 2}
    assert calls == [("a", "2018-01-01/2018-12-31"), ("b", None)]
