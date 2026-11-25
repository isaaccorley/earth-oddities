"""Cut NAIP chips around candidate coordinates from the Planetary Computer archive."""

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
# Contiguous United States; NAIP has no coverage elsewhere apart from sparse territory flights.
CONUS = (24.4, 49.5, -125.0, -66.8)
DEFAULT_EXTENT_M = 600.0
RGB_BANDS = (1, 2, 3)
GDAL_OPTIONS = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "GDAL_HTTP_MAX_RETRY": "4",
    "GDAL_HTTP_RETRY_DELAY": "2",
}

_local = threading.local()
_manifest_lock = threading.Lock()


def in_conus(record: dict) -> bool:
    """Return whether a candidate falls inside the contiguous United States bounding box."""
    south, north, west, east = CONUS
    return south <= record["lat"] <= north and west <= record["lon"] <= east


def _catalog() -> pystac_client.Client:
    if not hasattr(_local, "catalog"):
        _local.catalog = pystac_client.Client.open(STAC_API, modifier=planetary_computer.sign_inplace)
    return _local.catalog


def _search_with_retry(**kwargs: object) -> list:
    """Run a STAC search to completion, waiting out Planetary Computer rate limits."""
    for attempt in range(7):
        search = _catalog().search(collections=["naip"], **kwargs)
        try:
            return list(search.items())
        except pystac_client.exceptions.APIError as error:
            if "rate limited" not in str(error):
                raise
            time.sleep(min(120, 5 * 2**attempt))
    raise pystac_client.exceptions.APIError(f"rate limited for {kwargs} after every retry")


def _newest_item(
    lon: float,
    lat: float,
    max_items: int = 5,
    datetime_range: str | None = None,
) -> list:
    """Return the newest NAIP items covering a point (newest first, for empty-tile fallback).

    When `datetime_range` is given (e.g. `"2019-09-15/2020-12-31"`), restricts the STAC search
    to flights within that interval.
    """
    kwargs: dict[str, object] = {
        "intersects": {"type": "Point", "coordinates": [lon, lat]},
        "sortby": [{"field": "properties.datetime", "direction": "desc"}],
        "max_items": max_items,
    }
    if datetime_range is not None:
        kwargs["datetime"] = datetime_range
    return _search_with_retry(**kwargs)


def _item_year(item: object) -> int:
    """Return the flight year an item's STAC datetime falls in."""
    return int(str(item.properties["datetime"])[:4])


def _bbox_degrees(lat: float, lon: float, half_m: float) -> list[float]:
    """Return an approximate [west, south, east, north] box `half_m` out from a point."""
    half_lat = half_m / 111_320
    half_lon = half_m / (111_320 * max(0.1, math.cos(math.radians(lat))))
    return [lon - half_lon, lat - half_lat, lon + half_lon, lat + half_lat]


def _covering_max_items(half_m: float) -> int:
    """Estimate a safe STAC max_items limit for same-year NAIP tiles covering `2 * half_m`."""
    tiles_per_side = math.ceil((2 * half_m) / 2500.0) + 2
    return max(32, tiles_per_side * tiles_per_side * 2)


def _covering_items(
    lon: float,
    lat: float,
    half_m: float,
    year: int,
    target: object,
    max_items: int | None = None,
) -> list:
    """Return every item from `target`'s flight year whose footprint overlaps the chip extent.

    Adjacent NAIP tiles split a coordinate's extent when it falls near a tile boundary or when
    `extent_m` is large (e.g., 1200m–4800m); reading only the single nearest tile then leaves
    the rest of the chip zero-filled even though real imagery covers it. Filtering STAC to
    `target`'s year avoids wasting `max_items` on historical flights and keeps a chip from
    mixing flights from different years, which would otherwise show as a seam.
    """
    bbox = _bbox_degrees(lat, lon, half_m)
    limit = _covering_max_items(half_m) if max_items is None else max_items
    items = _search_with_retry(
        bbox=bbox,
        datetime=f"{year}-01-01/{year}-12-31",
        max_items=limit,
    )
    by_id = {target.id: target}
    for item in items:
        if _item_year(item) == year:
            by_id.setdefault(item.id, item)
    return list(by_id.values())


def _ensure_rgb_uint8(pixels: np.ndarray) -> np.ndarray:
    """Guarantee a strictly 3-band RGB uint8 array (never 4-band RGBN)."""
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


def _read_chip_pixels(
    lon: float, lat: float, half: float, covering: list
) -> tuple[np.ndarray, object, object]:
    """Mosaic `covering` NAIP items into a 3-band RGB uint8 array at native resolution."""
    with rasterio.Env(**GDAL_OPTIONS):
        sources = [rasterio.open(item.assets["image"].href) for item in covering]
        vrts: list[WarpedVRT] = []
        try:
            for source in sources:
                if source.count < 3:
                    raise ValueError(
                        f"NAIP source {source.name} has {source.count} bands; expected >= 3 for RGB"
                    )
            target_crs = sources[0].crs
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
                res=sources[0].res,
                indexes=list(RGB_BANDS),
                nodata=0,
            )
        finally:
            for vrt in vrts:
                vrt.close()
            for source in sources:
                source.close()
    return _ensure_rgb_uint8(pixels), target_crs, out_transform


def fetch_chip(
    record: dict,
    output_dir: Path,
    extent_m: float = DEFAULT_EXTENT_M,
    *,
    datetime_range: str | None = None,
) -> dict:
    """Write the newest non-empty NAIP imagery around a candidate as a 3-band RGB uint8 GeoTIFF.

    Preserves full native NAIP resolution (typically 0.3–0.6m GSD) and mosaics every same-year
    NAIP tile that overlaps the chip extent, so a point near a tile boundary or with a large
    `extent_m` doesn't leave part of the chip zero-filled. If the newest flight is completely
    blank (e.g. a redacted/nodata tile), falls back to the next-newest flight year. When
    `datetime_range` is provided (STAC interval string such as `"2019-09-15/2020-12-31"`),
    only NAIP flights inside that date window are considered.
    """
    extent_m = float(extent_m)
    if extent_m <= 0:
        raise ValueError(f"extent_m must be positive, got {extent_m}")
    lon, lat = record["lon"], record["lat"]
    entry: dict[str, object] = {"source": record["source"], "id": record["id"], "lat": lat, "lon": lon}
    if datetime_range is not None:
        entry["target_datetime_range"] = datetime_range
    items = (
        _newest_item(lon, lat, datetime_range=datetime_range)
        if datetime_range is not None
        else _newest_item(lon, lat)
    )
    if not items:
        return {**entry, "status": "no_coverage", "extent_m": extent_m}
    half = extent_m / 2
    best: tuple[object, list, np.ndarray, object, object, float] | None = None
    tried_years: set[int] = set()
    for candidate in items:
        year = _item_year(candidate)
        if year in tried_years:
            continue
        tried_years.add(year)
        covering = _covering_items(lon, lat, half, year, candidate)
        pixels, target_crs, out_transform = _read_chip_pixels(lon, lat, half, covering)
        empty_fraction = float((pixels.max(axis=0) == 0).mean())
        if best is None or empty_fraction < best[5]:
            best = (candidate, covering, pixels, target_crs, out_transform, empty_fraction)
        if empty_fraction < 0.99:
            break
    assert best is not None
    target, covering, pixels, target_crs, out_transform, empty_fraction = best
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
        "naip_item": target.id,
        "naip_datetime": target.properties.get("datetime"),
        "gsd": target.properties.get("gsd"),
        "extent_m": extent_m,
        "width": int(pixels.shape[2]),
        "height": int(pixels.shape[1]),
        "bands": int(pixels.shape[0]),
        "dtype": str(pixels.dtype),
        "tiles_merged": len(covering),
        "empty_fraction": empty_fraction,
    }


def _resolve_extent_m(record: dict, default_extent_m: float, extent_key: str | None) -> float:
    """Resolve the chip extent in meters for a candidate record."""
    if extent_key is not None and record.get(extent_key) is not None:
        return float(record[extent_key])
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
    datetime_range: str | None = None,
    datetime_key: str | None = None,
    overwrite: bool = False,
) -> dict[str, int]:
    """Fetch chips for every candidate missing from the manifest and return status counts.

    When `extent_key` (e.g. `"recommended_extent_m"`) is provided, each candidate may override
    the default `extent_m`. When `datetime_key` (e.g. `"target_datetime_range"`) or
    `datetime_range` is provided, restricts STAC queries to that date interval. Existing
    manifest rows with the same `(source, id)` and matching `extent_m` are skipped unless
    `overwrite=True`.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = output_dir / "manifest.jsonl"
    existing = {(row["source"], row["id"]): row for row in read_jsonl(manifest)}
    todo: list[tuple[dict, float, str | None]] = []
    for record in candidates:
        key = (record["source"], record["id"])
        rec_extent = _resolve_extent_m(record, extent_m, extent_key)
        rec_dt = (
            record.get(datetime_key) if datetime_key is not None and record.get(datetime_key) else datetime_range
        )
        prev = existing.get(key)
        if not overwrite and prev is not None:
            prev_extent = prev.get("extent_m")
            if prev_extent is None or float(prev_extent) == rec_extent:
                continue
        todo.append((record, rec_extent, rec_dt))
    logger.info("%d candidates, %d already in the manifest", len(candidates), len(candidates) - len(todo))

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
            if index % 250 == 0:
                logger.info("%d / %d", index, len(todo))
    rows = _compact_manifest(manifest) if manifest.exists() else []
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return counts


def refetch_from_manifest(
    refetch_manifest: Path,
    output_dir: Path,
    default_extent_m: float = DEFAULT_EXTENT_M,
    workers: int = 8,
    *,
    extent_key: str = "recommended_extent_m",
    overwrite: bool = False,
) -> dict[str, int]:
    """Re-fetch NAIP chips listed in a JSONL manifest with per-item `recommended_extent_m`."""
    candidates = read_jsonl(refetch_manifest)
    return fetch_chips(
        candidates,
        output_dir,
        extent_m=default_extent_m,
        workers=workers,
        extent_key=extent_key,
        overwrite=overwrite,
    )


def refetch_clipped(candidates: list[dict], output_dir: Path, extent_m: float, threshold: float) -> int:
    """Re-fetch manifest rows clipped by a tile edge and overwrite their chip and manifest entry.

    Returns:
        The number of rows re-fetched.
    """
    manifest = output_dir / "manifest.jsonl"
    rows = read_jsonl(manifest)
    by_key = {(record["source"], record["id"]): record for record in candidates}
    affected = [
        row
        for row in rows
        if row["status"] == "ok" and row["empty_fraction"] > threshold and (row["source"], row["id"]) in by_key
    ]
    logger.info("%d of %d chips clipped above %.0f%% empty", len(affected), len(rows), threshold * 100)
    refreshed = {
        (row["source"], row["id"]): fetch_chip(
            by_key[(row["source"], row["id"])],
            output_dir,
            float(row.get("extent_m") or extent_m),
        )
        for row in affected
    }
    with manifest.open("w") as file:
        for row in rows:
            key = (row["source"], row["id"])
            file.write(json.dumps(refreshed.get(key, row)) + "\n")
    return len(affected)


def contact_sheet(candidates: list[dict], chip_dir: Path, output: Path, columns: int = 4, tile: int = 384) -> int:
    """Write a labelled grid of chips for visual inspection and return the number of tiles."""
    titles = {(record["source"], record["id"]): record.get("title") or "" for record in candidates}
    rows = [row for row in read_jsonl(chip_dir / "manifest.jsonl") if row["status"] == "ok"]
    rows = [row for row in rows if (row["source"], row["id"]) in titles]
    label = 30
    sheet = Image.new("RGB", (columns * tile, -(-len(rows) // columns) * (tile + label)), "white")
    draw = ImageDraw.Draw(sheet)
    for index, row in enumerate(rows):
        x, y = (index % columns) * tile, (index // columns) * (tile + label)
        sheet.paste(Image.open(chip_dir / row["chip"]).convert("RGB").resize((tile, tile)), (x, y + label))
        draw.text((x + 4, y + 2), f"{index}: {titles[(row['source'], row['id'])][:58]}", fill="black")
        draw.text((x + 4, y + 15), f"{row['lat']:.4f},{row['lon']:.4f} {str(row['naip_datetime'])[:10]}", fill="black")
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output, quality=88)
    return len(rows)


def main(argv: list[str] | None = None) -> None:
    """CLI entry point for re-fetching adaptive-extent RGB uint8 NAIP chips from a JSONL manifest."""
    parser = argparse.ArgumentParser(
        prog="python -m earth_oddities.naip",
        description="Fetch or re-fetch full-resolution RGB uint8 NAIP chips with per-item extent_m.",
    )
    parser.add_argument("--manifest", type=Path, required=True, help="Input JSONL with source, id, lat, lon, and optional extent column.")
    parser.add_argument("--output-dir", type=Path, required=True, help="Directory to write GeoTIFF chips and manifest.jsonl.")
    parser.add_argument("--default-extent-m", type=float, default=DEFAULT_EXTENT_M, help="Fallback chip extent in meters.")
    parser.add_argument("--extent-key", default="recommended_extent_m", help="JSONL field specifying per-item extent in meters.")
    parser.add_argument("--workers", type=int, default=8, help="Number of concurrent download workers.")
    parser.add_argument("--overwrite", action="store_true", help="Re-fetch items already present in output manifest.")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    counts = refetch_from_manifest(
        args.manifest,
        args.output_dir,
        default_extent_m=args.default_extent_m,
        workers=args.workers,
        extent_key=args.extent_key,
        overwrite=args.overwrite,
    )
    print(json.dumps(counts))


if __name__ == "__main__":
    main()
