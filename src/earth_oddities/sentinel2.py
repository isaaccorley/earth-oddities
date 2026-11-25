"""Cut Sentinel-2 L2A true-color (TCI) RGB uint8 chips from the Planetary Computer STAC."""

from __future__ import annotations

import argparse
import json
import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import planetary_computer
import pystac_client
import rasterio
from PIL import Image, ImageDraw
from rasterio.merge import merge as merge_rasters
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform

from earth_oddities.funnel import read_jsonl

logger = logging.getLogger(__name__)

STAC_API = "https://planetarycomputer.microsoft.com/api/stac/v1"
COLLECTION = "sentinel-2-l2a"
VISUAL_ASSET = "visual"
DEFAULT_EXTENT_M = 5120.0
NATIVE_GSD_M = 10.0
RGB_BANDS = (1, 2, 3)
PRIMARY_MAX_CLOUD_COVER = 15.0
FALLBACK_MAX_CLOUD_COVER = 40.0
MAX_EMPTY_FRACTION = 0.05
MAX_CANDIDATE_SCENES = 8
LICENSE = "CC-BY-4.0 / Copernicus Sentinel data"
GDAL_OPTIONS = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "GDAL_HTTP_MAX_RETRY": "4",
    "GDAL_HTTP_RETRY_DELAY": "2",
}

_local = threading.local()
_manifest_lock = threading.Lock()


def _catalog() -> pystac_client.Client:
    if not hasattr(_local, "catalog"):
        _local.catalog = pystac_client.Client.open(STAC_API, modifier=planetary_computer.sign_inplace)
    return _local.catalog


def _search_with_retry(**kwargs: object) -> list:
    """Run a STAC search to completion, waiting out Planetary Computer rate limits."""
    for attempt in range(7):
        search = _catalog().search(collections=[COLLECTION], **kwargs)
        try:
            return list(search.items())
        except pystac_client.exceptions.APIError as error:
            msg = str(error).lower()
            if "rate limit" not in msg and "429" not in msg and "503" not in msg:
                raise
            time.sleep(min(120, 5 * 2**attempt))
    raise pystac_client.exceptions.APIError(f"rate limited for {kwargs} after every retry")


def _bbox_degrees(lat: float, lon: float, half_m: float) -> list[float]:
    """Return an approximate [west, south, east, north] box `half_m` out from a point."""
    half_lat = half_m / 111_320
    half_lon = half_m / (111_320 * max(0.1, math.cos(math.radians(lat))))
    return [lon - half_lon, lat - half_lat, lon + half_lon, lat + half_lat]


def _item_cloud_cover(item: object) -> float:
    """Return an item's `eo:cloud_cover` percentage (defaulting to 100.0 if missing)."""
    val = item.properties.get("eo:cloud_cover")
    return 100.0 if val is None else float(val)


def _item_date(item: object) -> str:
    """Return YYYY-MM-DD date string for a STAC item."""
    return str(item.properties.get("datetime", ""))[:10]


def _scene_rank_key(item: object) -> tuple[int, float, str]:
    """Sort key preferring lowest cloud cover (with recent dates winning near-ties).

    Scenes are bucketed into 2% cloud-cover bands so a 0.8% cloud scene from 2026 beats
    a 0.3% cloud scene from 2018, while clearly lower cloud cover still wins overall.
    """
    cc = _item_cloud_cover(item)
    dt = str(item.properties.get("datetime", ""))
    # Negate date string lexicographically via inverted ordinal tuple or descending sort;
    # here we invert YYYYMMDD as a negative int for simple ascending sort.
    digits = "".join(ch for ch in dt[:10] if ch.isdigit())
    date_int = int(digits) if digits else 0
    return (int(cc // 2.0), -date_int, f"{cc:06.2f}")


def _candidate_scenes(
    lon: float,
    lat: float,
    max_cloud_cover: float = PRIMARY_MAX_CLOUD_COVER,
    fallback_cloud_cover: float = FALLBACK_MAX_CLOUD_COVER,
    max_items: int = 25,
    datetime_range: str | None = None,
) -> list:
    """Return ranked Sentinel-2 L2A candidate scenes covering `(lon, lat)` with a `visual` asset.

    Queries scenes with `eo:cloud_cover <= max_cloud_cover` first (newest first), then falls back
    to `fallback_cloud_cover` if needed, ordering each tier by lowest cloud cover + recent date.
    When `datetime_range` is provided (e.g. `"2025-01-15/2025-04-30"`), restricts STAC searches
    to that date interval.
    """
    primary_kwargs: dict[str, object] = {
        "intersects": {"type": "Point", "coordinates": [lon, lat]},
        "query": {"eo:cloud_cover": {"lte": max_cloud_cover}},
        "sortby": [{"field": "properties.datetime", "direction": "desc"}],
        "max_items": max_items,
    }
    if datetime_range is not None:
        primary_kwargs["datetime"] = datetime_range
    primary = _search_with_retry(**primary_kwargs)
    primary = [it for it in primary if VISUAL_ASSET in it.assets]
    primary.sort(key=_scene_rank_key)

    seen = {it.id for it in primary}
    ranked = list(primary)

    if len(ranked) < MAX_CANDIDATE_SCENES and fallback_cloud_cover > max_cloud_cover:
        fallback_kwargs: dict[str, object] = {
            "intersects": {"type": "Point", "coordinates": [lon, lat]},
            "query": {"eo:cloud_cover": {"lte": fallback_cloud_cover}},
            "sortby": [{"field": "properties.datetime", "direction": "desc"}],
            "max_items": max_items,
        }
        if datetime_range is not None:
            fallback_kwargs["datetime"] = datetime_range
        fallback = _search_with_retry(**fallback_kwargs)
        fallback = [it for it in fallback if VISUAL_ASSET in it.assets and it.id not in seen]
        fallback.sort(key=_scene_rank_key)
        ranked.extend(fallback)

    return ranked[:MAX_CANDIDATE_SCENES]


def _same_orbit_or_datatake(target: object, other: object) -> bool:
    """Return True if `other` is from the same date and orbit/datatake as `target`."""
    if _item_date(target) != _item_date(other):
        return False
    t_dt = target.properties.get("s2:datatake_id")
    o_dt = other.properties.get("s2:datatake_id")
    if t_dt is not None and o_dt is not None:
        return t_dt == o_dt
    t_orb = target.properties.get("sat:relative_orbit")
    o_orb = other.properties.get("sat:relative_orbit")
    if t_orb is not None and o_orb is not None:
        return t_orb == o_orb
    return True


def _covering_items(lon: float, lat: float, half_m: float, target: object) -> list:
    """Return `target` plus any adjacent same-date / same-orbit S2 tiles overlapping the extent."""
    date_str = _item_date(target)
    if not date_str:
        return [target]
    bbox = _bbox_degrees(lat, lon, half_m)
    items = _search_with_retry(
        bbox=bbox,
        datetime=f"{date_str}T00:00:00Z/{date_str}T23:59:59Z",
        max_items=16,
    )
    by_id = {target.id: target}
    for item in items:
        if VISUAL_ASSET in item.assets and _same_orbit_or_datatake(target, item):
            by_id.setdefault(item.id, item)
    return list(by_id.values())


def _ensure_rgb_uint8(pixels: np.ndarray) -> np.ndarray:
    """Guarantee a strictly 3-band RGB uint8 array."""
    if pixels.ndim != 3 or pixels.shape[0] < 3:
        raise ValueError(f"Expected at least 3 bands (RGB), got array with shape {pixels.shape}")
    if pixels.shape[0] > 3:
        pixels = pixels[:3]
    if pixels.dtype != np.uint8:
        pixels = np.clip(pixels, 0, 255).astype(np.uint8)
    return pixels


def chip_name(record: dict) -> str:
    """Return the chip filename for a candidate."""
    return f"{record['source'].replace('/', '_')}_{record['id'].replace('/', '_')}.tif"


def naip_to_s2_extent_m(naip_extent_m: float) -> float:
    """Map a NAIP chip extent to its accompanying Sentinel-2 context extent at 10 m GSD.

    - <= 1200 m NAIP -> 2560 m S2 (256x256 px)
    - <= 2400 m NAIP -> 5120 m S2 (512x512 px)
    - > 2400 m NAIP  -> 7680 m S2 (768x768 px)
    """
    val = float(naip_extent_m)
    if val <= 1200.0:
        return 2560.0
    if val <= 2400.0:
        return 5120.0
    return 7680.0


def _read_chip_pixels(
    lon: float, lat: float, half: float, covering: list
) -> tuple[np.ndarray, object, object, float]:
    """Mosaic `covering` S2 `visual` assets into a 3-band RGB uint8 array at native 10 m GSD."""
    with rasterio.Env(**GDAL_OPTIONS):
        sources = [rasterio.open(item.assets[VISUAL_ASSET].href) for item in covering]
        vrts: list[WarpedVRT] = []
        try:
            for source in sources:
                if source.count < 3:
                    raise ValueError(
                        f"S2 source {source.name} has {source.count} bands; expected >= 3 for RGB"
                    )
            target_crs = sources[0].crs
            res = sources[0].res
            gsd = float(res[0])
            merge_sources = []
            for source in sources:
                if source.crs == target_crs:
                    merge_sources.append(source)
                else:
                    vrt = WarpedVRT(source, crs=target_crs)
                    vrts.append(vrt)
                    merge_sources.append(vrt)
            xs, ys = transform("EPSG:4326", target_crs, [lon], [lat])
            bounds = (xs[0] - half, ys[0] - half, xs[0] + half, ys[0] + half)
            pixels, out_transform = merge_rasters(
                merge_sources,
                bounds=bounds,
                res=res,
                indexes=list(RGB_BANDS),
                nodata=0,
            )
        finally:
            for vrt in vrts:
                vrt.close()
            for source in sources:
                source.close()
    return _ensure_rgb_uint8(pixels), target_crs, out_transform, gsd


def _needs_mosaic(lon: float, lat: float, half: float, target: object) -> bool:
    """Return True if the requested chip may cross `target`'s MGRS tile boundary."""
    visual = target.assets.get(VISUAL_ASSET)
    extra = getattr(visual, "extra_fields", None) or {}
    proj_bbox = extra.get("proj:bbox")
    epsg = target.properties.get("proj:epsg") or extra.get("proj:epsg")
    if not proj_bbox or len(proj_bbox) != 4 or not epsg:
        return True
    xs, ys = transform("EPSG:4326", f"EPSG:{epsg}", [lon], [lat])
    cx, cy = xs[0], ys[0]
    west, south, east, north = proj_bbox
    margin = half + 20.0
    return not (
        west + margin <= cx <= east - margin and south + margin <= cy <= north - margin
    )


def fetch_chip(
    record: dict,
    output_dir: Path,
    extent_m: float = DEFAULT_EXTENT_M,
    *,
    max_empty_fraction: float = MAX_EMPTY_FRACTION,
    datetime_range: str | None = None,
) -> dict:
    """Write a low-cloud Sentinel-2 L2A 10 m RGB uint8 GeoTIFF chip around a candidate.

    Queries Planetary Computer STAC for low-cloud scenes (<=15%, fallback <=40%), mosaics adjacent
    same-date/same-orbit MGRS tiles when the extent crosses a tile boundary, rejects chips with
    `empty_fraction >= max_empty_fraction`, and falls back to the next candidate scene. When
    `datetime_range` is provided (STAC interval string such as `"2025-01-15/2025-04-30"`),
    restricts candidate scenes to that date window.
    """
    extent_m = float(extent_m)
    if extent_m <= 0:
        raise ValueError(f"extent_m must be positive, got {extent_m}")
    lon, lat = float(record["lon"]), float(record["lat"])
    entry: dict[str, object] = {"source": record["source"], "id": record["id"], "lat": lat, "lon": lon}
    if datetime_range is not None:
        entry["target_datetime_range"] = datetime_range

    candidates = (
        _candidate_scenes(lon, lat, datetime_range=datetime_range)
        if datetime_range is not None
        else _candidate_scenes(lon, lat)
    )
    if not candidates:
        return {**entry, "status": "no_coverage", "extent_m": extent_m, "license": LICENSE}

    half = extent_m / 2.0
    best: tuple[object, list, np.ndarray, object, object, float, float, float] | None = None
    for candidate in candidates:
        covering = (
            _covering_items(lon, lat, half, candidate)
            if _needs_mosaic(lon, lat, half, candidate)
            else [candidate]
        )
        pixels, target_crs, out_transform, gsd = _read_chip_pixels(lon, lat, half, covering)
        empty_fraction = float((pixels.max(axis=0) == 0).mean())
        # If single-tile read had nodata and we skipped mosaicking, try mosaicking once.
        if empty_fraction >= max_empty_fraction and len(covering) == 1:
            covering_all = _covering_items(lon, lat, half, candidate)
            if len(covering_all) > 1:
                covering = covering_all
                pixels, target_crs, out_transform, gsd = _read_chip_pixels(lon, lat, half, covering)
                empty_fraction = float((pixels.max(axis=0) == 0).mean())

        bright_fraction = float((pixels.min(axis=0) >= 245).mean())
        cloud_cover = _item_cloud_cover(candidate)
        likely_cloudy_chip = cloud_cover > 1.0 and bright_fraction >= 0.85

        if (
            best is None
            or empty_fraction < best[6]
            or (
                empty_fraction < max_empty_fraction
                and best[6] < max_empty_fraction
                and bright_fraction < best[7]
            )
        ):
            best = (
                candidate,
                covering,
                pixels,
                target_crs,
                out_transform,
                gsd,
                empty_fraction,
                bright_fraction,
            )

        if empty_fraction < max_empty_fraction and not likely_cloudy_chip:
            break

    assert best is not None
    target, covering, pixels, target_crs, out_transform, gsd, empty_fraction, _ = best
    if empty_fraction >= max_empty_fraction:
        return {
            **entry,
            "status": "empty",
            "s2_item": target.id,
            "s2_datetime": target.properties.get("datetime"),
            "cloud_cover": _item_cloud_cover(target),
            "gsd": gsd,
            "extent_m": extent_m,
            "empty_fraction": empty_fraction,
            "license": LICENSE,
        }

    profile = {
        "driver": "GTiff",
        "dtype": "uint8",
        "count": 3,
        "height": int(pixels.shape[1]),
        "width": int(pixels.shape[2]),
        "crs": target_crs,
        "transform": out_transform,
        "compress": "JPEG",
        "jpeg_quality": 90,
        "photometric": "YCBCR",
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    name = chip_name(record)
    with rasterio.open(output_dir / name, "w", **profile) as chip:
        chip.write(pixels)

    return {
        **entry,
        "status": "ok",
        "chip": name,
        "s2_item": target.id,
        "s2_datetime": target.properties.get("datetime"),
        "cloud_cover": _item_cloud_cover(target),
        "gsd": gsd,
        "extent_m": extent_m,
        "width": int(pixels.shape[2]),
        "height": int(pixels.shape[1]),
        "bands": int(pixels.shape[0]),
        "dtype": str(pixels.dtype),
        "tiles_merged": len(covering),
        "empty_fraction": empty_fraction,
        "license": LICENSE,
    }


def _resolve_extent_m(
    record: dict,
    default_extent_m: float,
    extent_key: str | None,
    *,
    map_naip_extent: bool = False,
) -> float:
    """Resolve the Sentinel-2 chip extent in meters for a candidate record."""
    if extent_key is not None and record.get(extent_key) is not None:
        raw = float(record[extent_key])
        return naip_to_s2_extent_m(raw) if map_naip_extent else raw
    return float(default_extent_m)


def _compact_manifest(manifest: Path) -> list[dict]:
    """Deduplicate a manifest JSONL file in-place, keeping the latest row per (source, id)."""
    rows = read_jsonl(manifest)
    latest: dict[tuple[str, str], dict] = {}
    for row in rows:
        latest[(row["source"], row["id"])] = row
    deduped = list(latest.values())
    if len(deduped) != len(rows):
        with manifest.open("w") as file:
            for row in deduped:
                file.write(json.dumps(row) + "\n")
    return deduped


def fetch_chips(
    candidates: list[dict],
    output_dir: Path,
    extent_m: float = DEFAULT_EXTENT_M,
    workers: int = 8,
    *,
    extent_key: str | None = None,
    map_naip_extent: bool = False,
    datetime_range: str | None = None,
    datetime_key: str | None = None,
    overwrite: bool = False,
) -> dict[str, int]:
    """Fetch Sentinel-2 chips for candidates missing from `manifest.jsonl` and return status counts."""
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = output_dir / "manifest.jsonl"
    existing = {(row["source"], row["id"]): row for row in read_jsonl(manifest)}
    todo: list[tuple[dict, float, str | None]] = []
    for record in candidates:
        key = (record["source"], record["id"])
        rec_extent = _resolve_extent_m(
            record, extent_m, extent_key, map_naip_extent=map_naip_extent
        )
        rec_dt = (
            record.get(datetime_key) if datetime_key is not None and record.get(datetime_key) else datetime_range
        )
        prev = existing.get(key)
        if not overwrite and prev is not None:
            prev_extent = prev.get("extent_m")
            if prev_extent is None or float(prev_extent) == rec_extent:
                continue
        todo.append((record, rec_extent, rec_dt))
    logger.info(
        "%d candidates, %d already in the manifest", len(candidates), len(candidates) - len(todo)
    )

    def work(item: tuple[dict, float, str | None]) -> None:
        record, rec_extent, rec_dt = item
        try:
            entry = (
                fetch_chip(record, output_dir, rec_extent, datetime_range=rec_dt)
                if rec_dt is not None
                else fetch_chip(record, output_dir, rec_extent)
            )
        except (rasterio.errors.RasterioError, pystac_client.exceptions.APIError, ValueError) as error:
            logger.warning("%s %s: %r", record["source"], record["id"], error)
            return
        with _manifest_lock, manifest.open("a") as file:
            file.write(json.dumps(entry) + "\n")

    with ThreadPoolExecutor(workers) as pool:
        for index, _ in enumerate(pool.map(work, todo), start=1):
            if index % 50 == 0 or index == len(todo):
                logger.info("%d / %d", index, len(todo))

    rows = _compact_manifest(manifest) if manifest.exists() else []
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return counts


def contact_sheet(
    candidates: list[dict],
    chip_dir: Path,
    output: Path,
    columns: int = 5,
    tile: int = 320,
    limit: int | None = None,
) -> int:
    """Write a labelled contact sheet of Sentinel-2 chips for visual inspection."""
    titles = {
        (record["source"], record["id"]): record.get("clean_title") or record.get("title") or ""
        for record in candidates
    }
    rows = [row for row in read_jsonl(chip_dir / "manifest.jsonl") if row["status"] == "ok"]
    rows = [row for row in rows if (row["source"], row["id"]) in titles]
    if limit is not None:
        rows = rows[:limit]
    if not rows:
        return 0
    label = 30
    sheet = Image.new("RGB", (columns * tile, -(-len(rows) // columns) * (tile + label)), "white")
    draw = ImageDraw.Draw(sheet)
    for index, row in enumerate(rows):
        x, y = (index % columns) * tile, (index // columns) * (tile + label)
        img = Image.open(chip_dir / row["chip"]).convert("RGB").resize((tile, tile))
        sheet.paste(img, (x, y + label))
        title = titles[(row["source"], row["id"])][:48]
        draw.text((x + 4, y + 2), f"{index}: {title}", fill="black")
        cc = row.get("cloud_cover")
        cc_str = f"cc={cc:.1f}%" if isinstance(cc, int | float) else ""
        draw.text(
            (x + 4, y + 15),
            f"{row['lat']:.3f},{row['lon']:.3f} {str(row.get('s2_datetime', ''))[:10]} {cc_str}",
            fill="black",
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output, quality=88)
    return len(rows)


def main(argv: list[str] | None = None) -> None:
    """CLI entry point for fetching 10 m RGB uint8 Sentinel-2 L2A chips from a JSONL manifest."""
    parser = argparse.ArgumentParser(
        prog="python -m earth_oddities.sentinel2",
        description="Fetch 10 m RGB uint8 Sentinel-2 L2A chips from Planetary Computer STAC.",
    )
    parser.add_argument("--manifest", type=Path, required=True, help="Input JSONL with source, id, lat, lon.")
    parser.add_argument("--output-dir", type=Path, required=True, help="Directory for GeoTIFFs and manifest.jsonl.")
    parser.add_argument("--default-extent-m", type=float, default=DEFAULT_EXTENT_M, help="Default chip extent in meters.")
    parser.add_argument("--extent-key", default=None, help="Optional JSONL field for per-item extent in meters.")
    parser.add_argument(
        "--map-naip-extent",
        action="store_true",
        help="Map NAIP recommended_extent_m (1200/2400/4800) to S2 extents (2560/5120/7680).",
    )
    parser.add_argument("--workers", type=int, default=8, help="Number of concurrent download workers.")
    parser.add_argument("--overwrite", action="store_true", help="Re-fetch items already present in output manifest.")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    candidates = read_jsonl(args.manifest)
    counts = fetch_chips(
        candidates,
        args.output_dir,
        extent_m=args.default_extent_m,
        workers=args.workers,
        extent_key=args.extent_key,
        map_naip_extent=args.map_naip_extent,
        overwrite=args.overwrite,
    )
    print(json.dumps(counts))


if __name__ == "__main__":
    main()
