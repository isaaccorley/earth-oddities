"""Discover and cut high-resolution RGB uint8 chips from the OpenAerialMap (OAM) STAC API."""

import json
import logging
import math
import re
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.transform import from_bounds
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform

from earth_oddities.funnel import read_jsonl
from earth_oddities.http import make_client, request

logger = logging.getLogger(__name__)

STAC_API = "https://api.imagery.hotosm.org/stac"
COLLECTION = "openaerialmap"

# Redistribution-safe open licenses (normalized uppercase).
# Non-commercial (CC-BY-NC*) and NoDerivatives (CC-BY-ND*) licenses are strictly excluded.
OPEN_LICENSES = frozenset(
    {
        "CC-BY-4.0",
        "CC-BY-3.0",
        "CC-BY-2.0",
        "CC-BY",
        "CC-BY-SA-4.0",
        "CC-BY-SA-3.0",
        "CC-BY-SA-2.0",
        "CC-BY-SA",
        "CC0-1.0",
        "CC0",
        "PUBLIC-DOMAIN",
        "PDDL-1.0",
        "ODC-BY-1.0",
    }
)

ALLOWED_PRODUCT_TYPES = frozenset({None, "", "visual"})

GDAL_OPTIONS = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "GDAL_HTTP_MAX_RETRY": "4",
    "GDAL_HTTP_RETRY_DELAY": "2",
}

_local = threading.local()
_manifest_lock = threading.Lock()


def _client() -> httpx.Client:
    if not hasattr(_local, "client"):
        _local.client = make_client(timeout=60)
    return _local.client


def normalize_license(license_str: str | None) -> str:
    """Normalize a license identifier (e.g. 'CC BY 4.0' -> 'CC-BY-4.0')."""
    if not license_str or not isinstance(license_str, str):
        return ""
    cleaned = re.sub(r"[\s_]+", "-", license_str.strip().upper())
    return re.sub(r"-+", "-", cleaned)


def is_open_license(license_str: str | None) -> bool:
    """Return whether a license string permits commercial redistribution."""
    norm = normalize_license(license_str)
    if not norm:
        return False
    if "NC" in norm.split("-") or "ND" in norm.split("-"):
        return False
    return norm in OPEN_LICENSES


def item_asset_href(item: dict[str, Any]) -> str | None:
    """Return the preferred GeoTIFF/COG asset URL for an OAM STAC item."""
    assets = item.get("assets") or {}
    for key in ("visual", "image", "original"):
        asset = assets.get(key)
        if isinstance(asset, dict) and asset.get("href"):
            return str(asset["href"])
    for asset in assets.values():
        if not isinstance(asset, dict):
            continue
        href = asset.get("href")
        media_type = str(asset.get("type") or "").lower()
        if href and ("geotiff" in media_type or "tiff" in media_type or str(href).lower().endswith((".tif", ".tiff"))):
            return str(href)
    return None


def item_provider(item: dict[str, Any]) -> str | None:
    """Return the producer/provider attribution name from an OAM STAC item."""
    props = item.get("properties") or {}
    if props.get("oam:producer_name"):
        return str(props["oam:producer_name"]).strip()
    providers = props.get("providers") or []
    for provider in providers:
        if isinstance(provider, dict) and provider.get("name"):
            return str(provider["name"]).strip()
    if props.get("oam:uploader_name"):
        return str(props["oam:uploader_name"]).strip()
    return None


def item_datetime(item: dict[str, Any]) -> str | None:
    """Return the acquisition datetime string from an OAM STAC item."""
    props = item.get("properties") or {}
    for key in ("datetime", "start_datetime", "end_datetime", "created"):
        value = props.get(key)
        if value:
            return str(value)
    return None


def _parsed_year(dt_str: str | None) -> int:
    """Return a sane acquisition year for ranking, or 0 if missing/invalid."""
    if not dt_str:
        return 0
    match = re.match(r"^(\d{4})", str(dt_str))
    if not match:
        return 0
    year = int(match.group(1))
    return year if 1990 <= year <= 2030 else 0


def is_eligible_item(item: dict[str, Any], max_gsd: float = 1.0) -> bool:
    """Return whether an OAM STAC item satisfies license, resolution, product, and asset filters."""
    props = item.get("properties") or {}
    if not is_open_license(props.get("license")):
        return False
    gsd = props.get("gsd")
    if gsd is None:
        return False
    try:
        gsd_val = float(gsd)
    except (TypeError, ValueError):
        return False
    if gsd_val <= 0 or gsd_val > max_gsd:
        return False
    product_type = props.get("oam:product_type")
    if product_type not in ALLOWED_PRODUCT_TYPES:
        return False
    return item_asset_href(item) is not None


def _bbox_degrees(lat: float, lon: float, half_m: float) -> list[float]:
    """Return an approximate [west, south, east, north] box `half_m` out from a point."""
    half_lat = half_m / 111_320
    half_lon = half_m / (111_320 * max(0.1, math.cos(math.radians(lat))))
    return [lon - half_lon, lat - half_lat, lon + half_lon, lat + half_lat]


def bbox_overlap_fraction(item_bbox: list[float] | None, target_bbox: list[float]) -> float:
    """Return the fraction of `target_bbox` area overlapped by `item_bbox`."""
    if not item_bbox or len(item_bbox) < 4:
        return 0.0
    ix0 = max(item_bbox[0], target_bbox[0])
    iy0 = max(item_bbox[1], target_bbox[1])
    ix1 = min(item_bbox[2], target_bbox[2])
    iy1 = min(item_bbox[3], target_bbox[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    target_area = (target_bbox[2] - target_bbox[0]) * (target_bbox[3] - target_bbox[1])
    if target_area <= 0:
        return 0.0
    return min(1.0, ((ix1 - ix0) * (iy1 - iy0)) / target_area)


def rank_items(items: list[dict[str, Any]], lat: float, lon: float, extent_m: float = 600.0) -> list[dict[str, Any]]:
    """Sort eligible OAM STAC items by coverage, recency, and finest GSD."""
    target_bbox = _bbox_degrees(lat, lon, extent_m / 2)

    def sort_key(item: dict[str, Any]) -> tuple[float, int, str, float]:
        props = item.get("properties") or {}
        overlap = round(bbox_overlap_fraction(item.get("bbox"), target_bbox), 1)
        dt = item_datetime(item) or ""
        year = _parsed_year(dt)
        gsd = float(props.get("gsd") or 999.0)
        return (overlap, year, dt if year else "", -gsd)

    return sorted(items, key=sort_key, reverse=True)


def utm_crs(lat: float, lon: float) -> str:
    """Return the local WGS84 UTM EPSG code for a coordinate."""
    zone = int(math.floor((lon + 180.0) / 6.0)) + 1
    zone = max(1, min(60, zone))
    epsg = (32600 if lat >= 0 else 32700) + zone
    return f"EPSG:{epsg}"


def chip_name(record: dict[str, Any]) -> str:
    """Return the chip filename for a candidate."""
    return f"{record['source'].replace('/', '_')}_{record['id'].replace('/', '_')}.tif"


def search_point(
    lon: float,
    lat: float,
    client: httpx.Client | None = None,
    max_gsd: float = 1.0,
    limit: int = 20,
    stac_api: str = STAC_API,
) -> list[dict[str, Any]]:
    """Query the OAM STAC API for eligible open-licensed items intersecting a point."""
    http_client = client or _client()
    payload = {
        "collections": [COLLECTION],
        "intersects": {"type": "Point", "coordinates": [lon, lat]},
        "limit": limit,
    }
    response = request(http_client, "POST", f"{stac_api.rstrip('/')}/search", json=payload)
    features = response.json().get("features") or []
    return [item for item in features if is_eligible_item(item, max_gsd=max_gsd)]


def download_catalog_index(
    output_path: Path | None = None,
    max_gsd: float = 1.0,
    page_size: int = 1000,
    stac_api: str = STAC_API,
) -> list[dict[str, Any]]:
    """Download the full OAM STAC footprint index, filtered to eligible open-licensed items."""
    url = f"{stac_api.rstrip('/')}/search"
    body: dict[str, Any] = {
        "collections": [COLLECTION],
        "limit": page_size,
        "fields": {
            "include": [
                "id",
                "bbox",
                "properties.license",
                "properties.gsd",
                "properties.datetime",
                "properties.start_datetime",
                "properties.oam:product_type",
                "properties.oam:producer_name",
                "properties.providers",
                "assets.visual.href",
                "assets.image.href",
                "assets.original.href",
            ],
            "exclude": ["geometry", "links"],
        },
    }
    eligible: list[dict[str, Any]] = []
    total_seen = 0
    page = 0
    with make_client(timeout=60) as client:
        while True:
            page += 1
            response = request(client, "POST", url, json=body)
            data = response.json()
            features = data.get("features") or []
            if not features:
                break
            total_seen += len(features)
            for item in features:
                if is_eligible_item(item, max_gsd=max_gsd):
                    eligible.append(item)
            if page % 5 == 0:
                logger.info("Indexed %d OAM items (%d eligible) across %d pages", total_seen, len(eligible), page)
            next_link = next((link for link in data.get("links") or [] if link.get("rel") == "next"), None)
            if not next_link or not next_link.get("body"):
                break
            body = next_link["body"]
    logger.info("Finished OAM index: %d total items, %d eligible open-licensed items", total_seen, len(eligible))
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w") as file:
            for item in eligible:
                file.write(json.dumps(item) + "\n")
    return eligible


def _build_grid_index(items: list[dict[str, Any]], cell_deg: float = 1.0) -> dict[tuple[int, int], list[dict[str, Any]]]:
    """Bucket STAC items into coarse degree grid cells for fast point-in-bbox lookup."""
    grid: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        bbox = item.get("bbox")
        if not bbox or len(bbox) < 4:
            continue
        west, south, east, north = bbox[:4]
        x0, x1 = math.floor(west / cell_deg), math.floor(east / cell_deg)
        y0, y1 = math.floor(south / cell_deg), math.floor(north / cell_deg)
        # Skip degenerate global-spanning bboxes that would pollute every cell.
        if (x1 - x0) > 60 or (y1 - y0) > 60:
            continue
        for gx in range(x0, x1 + 1):
            for gy in range(y0, y1 + 1):
                grid[(gx, gy)].append(item)
    return grid


def _bbox_matches(lon: float, lat: float, grid: dict[tuple[int, int], list[dict[str, Any]]], cell_deg: float = 1.0) -> list[dict[str, Any]]:
    """Return all indexed items whose bbox contains (lon, lat)."""
    key = (math.floor(lon / cell_deg), math.floor(lat / cell_deg))
    hits = []
    for item in grid.get(key, ()):
        west, south, east, north = item["bbox"][:4]
        if west <= lon <= east and south <= lat <= north:
            hits.append(item)
    return hits


def scan_coverage(
    candidates: list[dict[str, Any]],
    index_items: list[dict[str, Any]],
    verify_stac: bool = True,
    extent_m: float = 600.0,
    max_gsd: float = 1.0,
    workers: int = 8,
    stac_api: str = STAC_API,
) -> list[dict[str, Any]]:
    """Match candidates against an OAM catalog index and optionally verify exact STAC footprints."""
    grid = _build_grid_index(index_items)
    bbox_hits: dict[int, list[dict[str, Any]]] = {}
    for idx, record in enumerate(candidates):
        matches = _bbox_matches(record["lon"], record["lat"], grid)
        if matches:
            bbox_hits[idx] = matches
    logger.info("%d of %d candidates fall inside an OAM item bbox", len(bbox_hits), len(candidates))

    verified_items: dict[int, list[dict[str, Any]]] = {}
    if verify_stac and bbox_hits:

        def verify_one(idx: int) -> tuple[int, list[dict[str, Any]]]:
            rec = candidates[idx]
            try:
                items = search_point(rec["lon"], rec["lat"], max_gsd=max_gsd, stac_api=stac_api)
            except (httpx.HTTPError, RuntimeError) as error:
                logger.warning("STAC verify failed for %s %s: %r", rec["source"], rec["id"], error)
                items = bbox_hits[idx]
            return idx, items

        with ThreadPoolExecutor(workers) as pool:
            for idx, items in pool.map(verify_one, list(bbox_hits)):
                if items:
                    verified_items[idx] = items
    else:
        verified_items = bbox_hits

    results: list[dict[str, Any]] = []
    for idx, record in enumerate(candidates):
        base = {"source": record["source"], "id": record["id"], "lat": record["lat"], "lon": record["lon"]}
        items = verified_items.get(idx)
        if not items:
            results.append({**base, "status": "no_coverage", "oam_matches": 0})
            continue
        ranked = rank_items(items, record["lat"], record["lon"], extent_m=extent_m)
        best = ranked[0]
        props = best.get("properties") or {}
        target_bbox = _bbox_degrees(record["lat"], record["lon"], extent_m / 2)
        results.append(
            {
                **base,
                "status": "matched",
                "oam_matches": len(ranked),
                "oam_id": best.get("id"),
                "license": normalize_license(props.get("license")),
                "provider": item_provider(best),
                "gsd": float(props["gsd"]),
                "acquisition_date": item_datetime(best),
                "bbox_overlap": round(bbox_overlap_fraction(best.get("bbox"), target_bbox), 4),
                "asset_href": item_asset_href(best),
            }
        )
    return results


def _read_rgb_chip(
    href: str,
    lon: float,
    lat: float,
    extent_m: float,
    native_gsd: float | None,
    max_side: int | None,
) -> tuple[np.ndarray, Any, Any, float]:
    """Read an `extent_m` x `extent_m` RGB uint8 chip centered on (lon, lat) from a COG/GeoTIFF."""
    with rasterio.Env(**GDAL_OPTIONS), rasterio.open(href) as src:
        if src.count < 3:
            raise ValueError(f"Expected at least 3 RGB bands, got {src.count} for {href}")
        if src.dtypes[0] != "uint8":
            raise ValueError(f"Expected uint8 raster, got {src.dtypes[0]} for {href}")

        src_crs = src.crs
        if src_crs is None:
            raise ValueError(f"Missing CRS for {href}")

        use_utm = src_crs.is_geographic or src_crs.to_epsg() == 3857
        target_crs = rasterio.crs.CRS.from_string(utm_crs(lat, lon)) if use_utm else src_crs

        if use_utm:
            if native_gsd and native_gsd > 0:
                res_m = float(native_gsd)
            else:
                with WarpedVRT(src, crs=target_crs) as vrt:
                    res_m = float(max(abs(vrt.res[0]), abs(vrt.res[1])))
        else:
            res_m = float(max(abs(src.res[0]), abs(src.res[1])))

        if max_side is not None and extent_m / res_m > max_side:
            res_m = extent_m / max_side

        width = max(1, int(round(extent_m / res_m)))
        height = max(1, int(round(extent_m / res_m)))
        half = extent_m / 2.0
        xs, ys = transform("EPSG:4326", target_crs, [lon], [lat])
        bounds = (xs[0] - half, ys[0] - half, xs[0] + half, ys[0] + half)
        out_transform = from_bounds(*bounds, width=width, height=height)

        with WarpedVRT(
            src,
            crs=target_crs,
            transform=out_transform,
            width=width,
            height=height,
            resampling=Resampling.bilinear,
        ) as vrt:
            pixels = vrt.read(indexes=[1, 2, 3])
            mask = vrt.dataset_mask()
            # Zero out pixels outside the valid footprint mask.
            if mask is not None:
                pixels[:, mask == 0] = 0

        if pixels.dtype != np.uint8:
            pixels = np.clip(pixels, 0, 255).astype(np.uint8)
        return pixels, target_crs, out_transform, res_m


def fetch_chip(
    record: dict[str, Any],
    output_dir: Path,
    extent_m: float = 600.0,
    max_gsd: float = 1.0,
    max_side: int | None = 4096,
    compress: str = "JPEG",
    items: list[dict[str, Any]] | None = None,
    stac_api: str = STAC_API,
) -> dict[str, Any]:
    """Fetch the best open-licensed OAM RGB uint8 GeoTIFF chip around a candidate coordinate."""
    lon, lat = record["lon"], record["lat"]
    entry: dict[str, Any] = {
        "source": record["source"],
        "id": record["id"],
        "lat": lat,
        "lon": lon,
        "extent_m": extent_m,
    }
    candidates = items if items is not None else search_point(lon, lat, max_gsd=max_gsd, stac_api=stac_api)
    eligible = [item for item in candidates if is_eligible_item(item, max_gsd=max_gsd)]
    if not eligible:
        return {**entry, "status": "no_coverage"}

    ranked = rank_items(eligible, lat, lon, extent_m=extent_m)
    last_error: str | None = None
    for target in ranked:
        href = item_asset_href(target)
        if not href:
            continue
        props = target.get("properties") or {}
        native_gsd = float(props["gsd"])
        try:
            pixels, target_crs, out_transform, output_gsd = _read_rgb_chip(
                href=href,
                lon=lon,
                lat=lat,
                extent_m=extent_m,
                native_gsd=native_gsd,
                max_side=max_side,
            )
        except (rasterio.errors.RasterioError, ValueError) as error:
            last_error = repr(error)
            logger.warning("Skipping OAM item %s for %s %s: %s", target.get("id"), record["source"], record["id"], last_error)
            continue

        empty_fraction = float((pixels.max(axis=0) == 0).mean())
        if empty_fraction >= 0.999:
            last_error = "empty chip"
            continue

        output_dir.mkdir(parents=True, exist_ok=True)
        compress_upper = compress.upper()
        profile: dict[str, Any] = {
            "driver": "GTiff",
            "dtype": "uint8",
            "count": 3,
            "height": pixels.shape[1],
            "width": pixels.shape[2],
            "crs": target_crs,
            "transform": out_transform,
            "compress": compress_upper,
        }
        if compress_upper == "JPEG":
            profile["jpeg_quality"] = 90
            profile["photometric"] = "YCBCR"

        name = chip_name(record)
        with rasterio.open(output_dir / name, "w", **profile) as chip:
            chip.write(pixels)

        return {
            **entry,
            "status": "ok",
            "chip": name,
            "oam_id": target.get("id"),
            "license": normalize_license(props.get("license")),
            "provider": item_provider(target),
            "gsd": native_gsd,
            "output_gsd": round(output_gsd, 6),
            "acquisition_date": item_datetime(target),
            "width": int(pixels.shape[2]),
            "height": int(pixels.shape[1]),
            "bands": 3,
            "dtype": "uint8",
            "crs": target_crs.to_string(),
            "empty_fraction": round(empty_fraction, 6),
            "asset_href": href,
        }

    return {**entry, "status": "error", "error": last_error or "no readable RGB uint8 OAM item"}


def fetch_chips(
    candidates: list[dict[str, Any]],
    output_dir: Path,
    extent_m: float = 600.0,
    workers: int = 4,
    max_gsd: float = 1.0,
    max_side: int | None = 4096,
    compress: str = "JPEG",
    stac_api: str = STAC_API,
) -> dict[str, int]:
    """Fetch OAM chips for every candidate missing from the manifest and return status counts."""
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = output_dir / "manifest.jsonl"
    done = {(row["source"], row["id"]) for row in read_jsonl(manifest)}
    todo = [record for record in candidates if (record["source"], record["id"]) not in done]
    logger.info("%d candidates, %d already in the manifest", len(candidates), len(candidates) - len(todo))

    def work(record: dict[str, Any]) -> None:
        try:
            entry = fetch_chip(
                record,
                output_dir=output_dir,
                extent_m=extent_m,
                max_gsd=max_gsd,
                max_side=max_side,
                compress=compress,
                stac_api=stac_api,
            )
        except (httpx.HTTPError, RuntimeError, rasterio.errors.RasterioError) as error:
            logger.warning("%s %s: %r", record["source"], record["id"], error)
            entry = {
                "source": record["source"],
                "id": record["id"],
                "lat": record["lat"],
                "lon": record["lon"],
                "extent_m": extent_m,
                "status": "error",
                "error": repr(error),
            }
        with _manifest_lock, manifest.open("a") as file:
            file.write(json.dumps(entry) + "\n")

    with ThreadPoolExecutor(workers) as pool:
        for index, _ in enumerate(pool.map(work, todo), start=1):
            if index % 25 == 0 or index == len(todo):
                logger.info("%d / %d", index, len(todo))

    counts: dict[str, int] = {}
    for row in read_jsonl(manifest):
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return counts
