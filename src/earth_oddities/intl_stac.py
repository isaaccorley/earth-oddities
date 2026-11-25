"""Discover and cut high-resolution RGB uint8 chips from international open STAC+COG providers."""

from __future__ import annotations

import argparse
import json
import logging
import math
import re
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import rasterio
from rasterio.merge import merge as merge_rasters
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform

from earth_oddities.funnel import read_jsonl
from earth_oddities.http import make_client, request

logger = logging.getLogger(__name__)

DEFAULT_EXTENT_M = 600.0
DEFAULT_MAX_EMPTY_FRACTION = 0.99
RGB_BANDS = (1, 2, 3)

GDAL_OPTIONS = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "GDAL_HTTP_MAX_RETRY": "4",
    "GDAL_HTTP_RETRY_DELAY": "2",
}

# NZTopo50 grid constants (EPSG:2193, NZTM2000) used by LINZ nz-imagery STAC catalog.
_NZTOPO50_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_NZTOPO50_AS_INDEX = _NZTOPO50_LETTERS.index("A") * len(_NZTOPO50_LETTERS) + _NZTOPO50_LETTERS.index("S")
_NZTOPO50_E0 = 988_000.0
_NZTOPO50_N0 = 6_234_000.0
_NZTOPO50_SHEET_W = 24_000.0
_NZTOPO50_SHEET_H = 36_000.0

_STREETVIEW_RE = re.compile(
    r"\b(street\s*view|streetview|photosphere|photo\s*sphere|google\s*car|pegman)\b",
    re.IGNORECASE,
)

_local = threading.local()
_manifest_lock = threading.Lock()
_linz_index_lock = threading.Lock()
_linz_collection_cache: dict[str, list[dict[str, Any]]] = {}


@dataclass(frozen=True)
class ProviderSpec:
    """Configuration for a verified open-licensed international STAC+COG provider."""

    name: str
    country: str
    stac_url: str
    collection: str | None
    bbox: tuple[float, float, float, float]  # (west, south, east, north)
    license: str
    attribution: str
    default_gsd: float
    kind: str  # "swisstopo", "linz", "lgln_ni", "nls_fi", "nrcan_banff"


PROVIDERS: dict[str, ProviderSpec] = {
    "swisstopo": ProviderSpec(
        name="swisstopo",
        country="Switzerland",
        stac_url="https://data.geo.admin.ch/api/stac/v0.9/",
        collection="ch.swisstopo.swissimage-dop10",
        bbox=(5.95, 45.81, 10.50, 47.81),
        license="swisstopo-free-geodata",
        attribution="© swisstopo",
        default_gsd=0.1,
        kind="swisstopo",
    ),
    "linz": ProviderSpec(
        name="linz",
        country="New Zealand",
        stac_url="https://nz-imagery.s3-ap-southeast-2.amazonaws.com/catalog.json",
        collection=None,
        bbox=(166.0, -47.5, 179.0, -34.0),
        license="CC-BY-4.0",
        attribution="Sourced from LINZ",
        default_gsd=0.3,
        kind="linz",
    ),
    "lgln_ni": ProviderSpec(
        name="lgln_ni",
        country="Germany (Lower Saxony)",
        stac_url="https://dop.stac.lgln.niedersachsen.de/",
        collection="DOP",
        bbox=(6.58, 51.28, 11.63, 53.98),
        license="CC-BY-4.0",
        attribution="© GeoBasis-DE / LGLN, CC BY 4.0",
        default_gsd=0.2,
        kind="lgln_ni",
    ),
    "nls_fi": ProviderSpec(
        name="nls_fi",
        country="Finland",
        stac_url="https://paituli.csc.fi/geoserver/ogc/stac/v1",
        collection="orthophoto_at_geocubes",
        bbox=(19.5, 59.5, 31.6, 70.1),
        license="CC-BY-4.0",
        attribution="National Land Survey of Finland (NLS) / Paituli GeoCubes, CC BY 4.0",
        default_gsd=1.0,
        kind="nls_fi",
    ),
    "nrcan_banff": ProviderSpec(
        name="nrcan_banff",
        country="Canada (Banff National Park)",
        stac_url="https://datacube.services.geo.ca/stac/api/",
        collection="banff-national-park",
        bbox=(-117.0, 50.8, -115.0, 52.3),
        license="OGL-Canada-2.0",
        attribution="Contains information licensed under the Open Government Licence – Canada (Natural Resources Canada)",
        default_gsd=0.15,
        kind="nrcan_banff",
    ),
}


@dataclass(frozen=True)
class ResolvedItem:
    """A single resolved STAC item pointing to a readable high-res COG asset."""

    provider: str
    collection: str
    item_id: str
    href: str
    gsd: float
    acquisition_date: str | None
    license: str
    attribution: str


def _client() -> httpx.Client:
    if not hasattr(_local, "client"):
        _local.client = make_client(timeout=60)
    return _local.client


def bbox_degrees(lat: float, lon: float, half_m: float) -> list[float]:
    """Return an approximate [west, south, east, north] box `half_m` out from a point."""
    half_lat = half_m / 111_320.0
    half_lon = half_m / (111_320.0 * max(0.1, math.cos(math.radians(lat))))
    return [lon - half_lon, lat - half_lat, lon + half_lon, lat + half_lat]


def bboxes_intersect(a: list[float] | tuple[float, ...], b: list[float] | tuple[float, ...]) -> bool:
    """Return whether two [west, south, east, north] bounding boxes intersect."""
    return not (a[2] < b[0] or a[0] > b[2] or a[3] < b[1] or a[1] > b[3])


def point_in_bbox(lon: float, lat: float, bbox: tuple[float, float, float, float]) -> bool:
    """Return whether `(lon, lat)` falls inside `(west, south, east, north)`."""
    west, south, east, north = bbox
    return west <= lon <= east and south <= lat <= north


def providers_for_point(
    lon: float,
    lat: float,
    provider_names: list[str] | tuple[str, ...] | None = None,
) -> list[ProviderSpec]:
    """Return verified providers whose bounding box contains `(lon, lat)`."""
    names = list(provider_names) if provider_names is not None else list(PROVIDERS)
    matched: list[ProviderSpec] = []
    for name in names:
        spec = PROVIDERS[name]
        if point_in_bbox(lon, lat, spec.bbox):
            matched.append(spec)
    return matched


def is_likely_streetview(record: dict[str, Any]) -> bool:
    """Return True when a Reddit candidate title/text clearly refers to Street View."""
    title = str(record.get("title") or "")
    text = str(record.get("text") or "")
    return bool(_STREETVIEW_RE.search(f"{title} {text}"))


def chip_name(record: dict[str, Any], provider: str | None = None) -> str:
    """Return the chip filename for a candidate."""
    src = str(record["source"]).replace("/", "_")
    cid = str(record["id"]).replace("/", "_")
    if provider:
        return f"{provider}_{src}_{cid}.tif"
    return f"{src}_{cid}.tif"


def _parsed_year(dt_str: str | None) -> int:
    if not dt_str:
        return 0
    match = re.match(r"^(\d{4})", str(dt_str))
    if not match:
        return 0
    year = int(match.group(1))
    return year if 1980 <= year <= 2035 else 0


def _ensure_rgb_uint8(pixels: np.ndarray) -> np.ndarray:
    """Guarantee a strictly 3-band RGB uint8 array (never 4-band RGBN or RGBA)."""
    if pixels.ndim != 3 or pixels.shape[0] < 3:
        raise ValueError(f"Expected at least 3 bands (RGB), got array with shape {pixels.shape}")
    if pixels.shape[0] > 3:
        pixels = pixels[:3]
    if pixels.dtype != np.uint8:
        pixels = np.clip(pixels, 0, 255).astype(np.uint8)
    return pixels


def _pick_swisstopo_asset(item: dict[str, Any]) -> tuple[str, float] | None:
    """Pick the 0.1 m COG asset from a swisstopo SWISSIMAGE item."""
    assets = item.get("assets") or {}
    best_href: str | None = None
    best_gsd: float | None = None
    for key, asset in assets.items():
        if not isinstance(asset, dict):
            continue
        href = asset.get("href")
        if not href or not str(href).lower().endswith((".tif", ".tiff")):
            continue
        gsd_raw = asset.get("eo:gsd")
        if gsd_raw is not None:
            try:
                gsd = float(gsd_raw)
            except (TypeError, ValueError):
                gsd = 999.0
        elif "_0.1_" in key or "_0.1_" in str(href):
            gsd = 0.1
        elif "_2_" in key or "_2_" in str(href):
            gsd = 2.0
        else:
            gsd = 999.0
        if gsd <= 1.0 and (best_gsd is None or gsd < best_gsd):
            best_href = str(href)
            best_gsd = gsd
    if best_href is None or best_gsd is None:
        return None
    return best_href, best_gsd


def _search_swisstopo(
    spec: ProviderSpec,
    lon: float,
    lat: float,
    half_m: float,
    client: httpx.Client | None = None,
) -> list[list[ResolvedItem]]:
    """Search swisstopo STAC v0.9 and return tile groups sorted newest year first."""
    http_client = client or _client()
    bbox = bbox_degrees(lat, lon, half_m)
    url = f"{spec.stac_url.rstrip('/')}/search"
    params = {
        "collections": spec.collection,
        "bbox": ",".join(f"{v:.6f}" for v in bbox),
        "limit": 50,
    }
    response = request(http_client, "GET", url, params=params)
    features = response.json().get("features") or []
    by_year: dict[int, list[ResolvedItem]] = {}
    for feat in features:
        picked = _pick_swisstopo_asset(feat)
        if not picked:
            continue
        href, gsd = picked
        dt = (feat.get("properties") or {}).get("datetime")
        year = _parsed_year(dt)
        by_year.setdefault(year, []).append(
            ResolvedItem(
                provider=spec.name,
                collection=spec.collection or "",
                item_id=str(feat["id"]),
                href=href,
                gsd=gsd,
                acquisition_date=str(dt) if dt else None,
                license=spec.license,
                attribution=spec.attribution,
            )
        )
    return [by_year[y] for y in sorted(by_year, reverse=True)]


def _search_lgln_ni(
    spec: ProviderSpec,
    lon: float,
    lat: float,
    half_m: float,
    client: httpx.Client | None = None,
) -> list[list[ResolvedItem]]:
    """Search Lower Saxony (NI) LGLN DOP STAC API and return RGB COG tile groups newest first."""
    http_client = client or _client()
    bbox = bbox_degrees(lat, lon, half_m)
    url = f"{spec.stac_url.rstrip('/')}/collections/{spec.collection}/items"
    params = {"bbox": ",".join(f"{v:.6f}" for v in bbox), "limit": 50}
    response = request(http_client, "GET", url, params=params)
    features = response.json().get("features") or []
    by_year: dict[int, list[ResolvedItem]] = {}
    for feat in features:
        assets = feat.get("assets") or {}
        asset = assets.get("dop20_rgb") or assets.get("dop20_rgbi")
        if not isinstance(asset, dict) or not asset.get("href"):
            continue
        props = feat.get("properties") or {}
        dt = props.get("datetime")
        year = _parsed_year(dt)
        gsd = spec.default_gsd
        if props.get("bodenpixelgroesse"):
            try:
                gsd = float(props["bodenpixelgroesse"]) / 100.0
            except (TypeError, ValueError):
                gsd = spec.default_gsd
        by_year.setdefault(year, []).append(
            ResolvedItem(
                provider=spec.name,
                collection=spec.collection or "",
                item_id=str(feat["id"]),
                href=str(asset["href"]),
                gsd=gsd,
                acquisition_date=str(dt) if dt else None,
                license=str(props.get("license") or spec.license),
                attribution=spec.attribution,
            )
        )
    return [by_year[y] for y in sorted(by_year, reverse=True)]


def _search_nls_fi(
    spec: ProviderSpec,
    lon: float,
    lat: float,
    half_m: float,
    client: httpx.Client | None = None,
) -> list[list[ResolvedItem]]:
    """Search Finland NLS Paituli GeoCubes STAC API and return 1.0 m COG tile groups newest first."""
    http_client = client or _client()
    bbox = bbox_degrees(lat, lon, half_m)
    url = f"{spec.stac_url.rstrip('/')}/search"
    payload = {"collections": [spec.collection], "bbox": bbox, "limit": 50}
    response = request(http_client, "POST", url, json=payload)
    features = response.json().get("features") or []
    by_year: dict[int, list[ResolvedItem]] = {}
    for feat in features:
        assets = feat.get("assets") or {}
        asset = assets.get("COG") or assets.get("1m")
        if not isinstance(asset, dict) or not asset.get("href"):
            continue
        props = feat.get("properties") or {}
        dt = props.get("datetime")
        year = _parsed_year(dt)
        gsd = float(props.get("gsd") or spec.default_gsd)
        by_year.setdefault(year, []).append(
            ResolvedItem(
                provider=spec.name,
                collection=spec.collection or "",
                item_id=str(feat["id"]),
                href=str(asset["href"]),
                gsd=gsd,
                acquisition_date=str(dt) if dt else None,
                license=spec.license,
                attribution=spec.attribution,
            )
        )
    return [by_year[y] for y in sorted(by_year, reverse=True)]


def _search_nrcan_banff(
    spec: ProviderSpec,
    lon: float,
    lat: float,
    half_m: float,
    client: httpx.Client | None = None,
) -> list[list[ResolvedItem]]:
    """Search NRCan Datacube STAC API for Banff National Park 15 cm COG imagery."""
    http_client = client or _client()
    bbox = bbox_degrees(lat, lon, half_m)
    url = f"{spec.stac_url.rstrip('/')}/search"
    payload = {"collections": [spec.collection], "bbox": bbox, "limit": 20}
    response = request(http_client, "POST", url, json=payload)
    features = response.json().get("features") or []
    groups: list[tuple[int, ResolvedItem]] = []
    for feat in features:
        assets = feat.get("assets") or {}
        asset = assets.get("mosaic")
        if not isinstance(asset, dict) or not asset.get("href"):
            continue
        props = feat.get("properties") or {}
        dt = props.get("datetime")
        year = _parsed_year(dt)
        gsd = float(props.get("gsd") or spec.default_gsd)
        groups.append(
            (
                year,
                ResolvedItem(
                    provider=spec.name,
                    collection=spec.collection or "",
                    item_id=str(feat["id"]),
                    href=str(asset["href"]),
                    gsd=gsd,
                    acquisition_date=str(dt) if dt else None,
                    license=spec.license,
                    attribution=spec.attribution,
                ),
            )
        )
    groups.sort(key=lambda pair: pair[0], reverse=True)
    return [[item] for _, item in groups]


def parse_linz_gsd(href: str) -> float | None:
    """Parse GSD in meters from a LINZ collection path (e.g. '_0.06m/' -> 0.06)."""
    match = re.search(r"_(\d+(?:\.\d+)?)m/", href)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _linz_attribution(collection_doc: dict[str, Any]) -> str:
    """Extract per-survey licensor attribution from a LINZ STAC collection."""
    licensors = [
        str(p["name"]).strip()
        for p in (collection_doc.get("providers") or [])
        if isinstance(p, dict) and p.get("name") and "licensor" in (p.get("roles") or [])
    ]
    if licensors:
        return f"{', '.join(licensors)}; Sourced from LINZ"
    return "Sourced from LINZ"


def nztopo50_tile_ids(
    east_min: float,
    north_min: float,
    east_max: float,
    north_max: float,
    scale: int,
    sub_digits: int = 2,
) -> list[str]:
    """Compute NZTopo50 tile IDs (e.g. 'BA31_2000_1625') covering an EPSG:2193 bounding box."""
    if scale <= 0 or 50_000 % scale != 0:
        return []
    n_sub = 50_000 // scale
    tile_w = _NZTOPO50_SHEET_W / n_sub
    tile_h = _NZTOPO50_SHEET_H / n_sub

    gx_min = int(math.floor((east_min - _NZTOPO50_E0) / tile_w))
    gx_max = int(math.floor((east_max - _NZTOPO50_E0) / tile_w))
    gy_min = int(math.floor((_NZTOPO50_N0 - north_max) / tile_h))
    gy_max = int(math.floor((_NZTOPO50_N0 - north_min) / tile_h))

    tiles: list[str] = []
    n_letters = len(_NZTOPO50_LETTERS)
    for gy in range(gy_min, gy_max + 1):
        sheet_row = gy // n_sub
        sub_row = (gy % n_sub) + 1
        letter_idx = _NZTOPO50_AS_INDEX + sheet_row
        if letter_idx < 0 or letter_idx >= n_letters * n_letters:
            continue
        row_code = _NZTOPO50_LETTERS[letter_idx // n_letters] + _NZTOPO50_LETTERS[letter_idx % n_letters]
        for gx in range(gx_min, gx_max + 1):
            sheet_col = gx // n_sub
            sub_col = (gx % n_sub) + 1
            if sheet_col < 0 or sheet_col > 99:
                continue
            sheet = f"{row_code}{sheet_col:02d}"
            if scale == 50_000:
                tiles.append(sheet)
            else:
                tiles.append(f"{sheet}_{scale}_{sub_row:0{sub_digits}d}{sub_col:0{sub_digits}d}")
    return tiles


def load_linz_index(
    catalog_url: str = PROVIDERS["linz"].stac_url,
    cache_path: Path | None = None,
    max_gsd: float = 1.0,
    workers: int = 16,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Load or build the spatial index of open RGB LINZ aerial imagery collections."""
    with _linz_index_lock:
        if catalog_url in _linz_collection_cache:
            return _linz_collection_cache[catalog_url]
        if cache_path is not None and cache_path.exists():
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            _linz_collection_cache[catalog_url] = data
            return data

    base_url = catalog_url.rsplit("/", 1)[0] + "/"
    http_client = client or _client()
    cat = request(http_client, "GET", catalog_url).json()
    rgb_links: list[tuple[str, float]] = []
    for link in cat.get("links") or []:
        if link.get("rel") != "child":
            continue
        href = str(link.get("href") or "")
        if "/rgb/" not in href and "/rgbi/" not in href:
            continue
        if "/2193/" not in href:
            continue
        gsd = parse_linz_gsd(href)
        if gsd is None or gsd <= 0 or gsd > max_gsd:
            continue
        rgb_links.append((href, gsd))

    def _fetch_collection(args: tuple[str, float]) -> dict[str, Any] | None:
        rel_href, gsd = args
        col_url = base_url + rel_href.lstrip("./")
        try:
            col = request(_client(), "GET", col_url).json()
        except Exception as error:
            logger.debug("Skipping LINZ collection %s: %s", col_url, error)
            return None
        lic = str(col.get("license") or "")
        if lic.upper() not in ("CC-BY-4.0", "CC0-1.0"):
            return None
        bboxes = ((col.get("extent") or {}).get("spatial") or {}).get("bbox") or []
        if not bboxes or len(bboxes[0]) < 4:
            return None
        intervals = ((col.get("extent") or {}).get("temporal") or {}).get("interval") or [[None, None]]
        start_dt, end_dt = intervals[0][0], intervals[0][1]
        dt = end_dt or start_dt
        return {
            "id": col.get("id") or rel_href,
            "title": col.get("title") or "",
            "url": col_url,
            "base_url": col_url.rsplit("/", 1)[0] + "/",
            "bbox": bboxes[0],
            "gsd": gsd,
            "datetime": dt,
            "year": _parsed_year(dt),
            "license": lic,
            "attribution": _linz_attribution(col),
        }

    records: list[dict[str, Any]] = []
    if client is not None:
        # Use caller-provided client sequentially (deterministic for tests).
        for item in rgb_links:
            col_url = base_url + item[0].lstrip("./")
            try:
                col = request(client, "GET", col_url).json()
            except Exception:
                continue
            lic = str(col.get("license") or "")
            if lic.upper() not in ("CC-BY-4.0", "CC0-1.0"):
                continue
            bboxes = ((col.get("extent") or {}).get("spatial") or {}).get("bbox") or []
            if not bboxes or len(bboxes[0]) < 4:
                continue
            intervals = ((col.get("extent") or {}).get("temporal") or {}).get("interval") or [[None, None]]
            dt = intervals[0][1] or intervals[0][0]
            records.append(
                {
                    "id": col.get("id") or item[0],
                    "title": col.get("title") or "",
                    "url": col_url,
                    "base_url": col_url.rsplit("/", 1)[0] + "/",
                    "bbox": bboxes[0],
                    "gsd": item[1],
                    "datetime": dt,
                    "year": _parsed_year(dt),
                    "license": lic,
                    "attribution": _linz_attribution(col),
                }
            )
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for rec in pool.map(_fetch_collection, rgb_links):
                if rec is not None:
                    records.append(rec)

    with _linz_index_lock:
        _linz_collection_cache[catalog_url] = records
        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(records), encoding="utf-8")
    return records


def _linz_collection_items_for_box(
    col_meta: dict[str, Any],
    lon: float,
    lat: float,
    half_m: float,
    client: httpx.Client | None = None,
) -> list[ResolvedItem]:
    """Resolve the exact 1–4 LINZ COG items covering `(lon, lat, half_m)` inside a collection."""
    http_client = client or _client()
    col_doc = request(http_client, "GET", col_meta["url"]).json()
    item_hrefs = {
        str(link["href"]).lstrip("./")
        for link in (col_doc.get("links") or [])
        if link.get("rel") == "item" and link.get("href")
    }
    if not item_hrefs:
        return []

    sample = next(iter(item_hrefs))
    match = re.match(r"^[A-Z]{2}\d{2}_(\d+)_(\d+)\.json$", sample)
    if not match:
        return []
    scale = int(match.group(1))
    sub_digits = len(match.group(2)) // 2

    xs, ys = transform("EPSG:4326", "EPSG:2193", [lon], [lat])
    cx, cy = xs[0], ys[0]
    tile_ids = nztopo50_tile_ids(cx - half_m, cy - half_m, cx + half_m, cy + half_m, scale, sub_digits)
    matched_files = [f"{tid}.json" for tid in tile_ids if f"{tid}.json" in item_hrefs]
    if not matched_files:
        return []

    resolved: list[ResolvedItem] = []
    base = col_meta["base_url"]
    for fname in matched_files:
        item_doc = request(http_client, "GET", base + fname).json()
        assets = item_doc.get("assets") or {}
        visual = assets.get("visual") or next(iter(assets.values()), None)
        if not isinstance(visual, dict) or not visual.get("href"):
            continue
        raw_href = str(visual["href"])
        href = raw_href if raw_href.startswith("http") else base + raw_href.lstrip("./")
        props = item_doc.get("properties") or {}
        dt = props.get("datetime") or props.get("start_datetime") or col_meta.get("datetime")
        resolved.append(
            ResolvedItem(
                provider="linz",
                collection=str(col_meta.get("title") or col_meta["id"]),
                item_id=str(item_doc.get("id") or fname.removesuffix(".json")),
                href=href,
                gsd=float(col_meta["gsd"]),
                acquisition_date=str(dt) if dt else None,
                license=str(col_meta["license"]),
                attribution=str(col_meta["attribution"]),
            )
        )
    return resolved


def _search_linz(
    spec: ProviderSpec,
    lon: float,
    lat: float,
    half_m: float,
    client: httpx.Client | None = None,
    linz_cache_path: Path | None = None,
) -> list[list[ResolvedItem]]:
    """Search LINZ static STAC catalog for matching NZ aerial imagery tile groups."""
    index = load_linz_index(catalog_url=spec.stac_url, cache_path=linz_cache_path, client=client)
    target_bbox = bbox_degrees(lat, lon, half_m)
    overlapping = [col for col in index if bboxes_intersect(col["bbox"], target_bbox)]
    if not overlapping:
        return []
    # Prefer newest surveys first, then finest GSD.
    overlapping.sort(key=lambda c: (c.get("year") or 0, -float(c.get("gsd") or 999.0)), reverse=True)
    groups: list[list[ResolvedItem]] = []
    for col in overlapping[:8]:
        items = _linz_collection_items_for_box(col, lon, lat, half_m, client=client)
        if items:
            groups.append(items)
            if len(groups) >= 3:
                break
    return groups


def search_provider(
    spec: ProviderSpec,
    lon: float,
    lat: float,
    extent_m: float = DEFAULT_EXTENT_M,
    client: httpx.Client | None = None,
    linz_cache_path: Path | None = None,
) -> list[list[ResolvedItem]]:
    """Return candidate tile groups (ordered newest/best first) for a point from `spec`."""
    half_m = extent_m / 2.0
    if spec.kind == "swisstopo":
        return _search_swisstopo(spec, lon, lat, half_m, client=client)
    if spec.kind == "lgln_ni":
        return _search_lgln_ni(spec, lon, lat, half_m, client=client)
    if spec.kind == "nls_fi":
        return _search_nls_fi(spec, lon, lat, half_m, client=client)
    if spec.kind == "nrcan_banff":
        return _search_nrcan_banff(spec, lon, lat, half_m, client=client)
    if spec.kind == "linz":
        return _search_linz(spec, lon, lat, half_m, client=client, linz_cache_path=linz_cache_path)
    raise ValueError(f"Unsupported provider kind: {spec.kind}")


def _read_chip_pixels(
    lon: float,
    lat: float,
    half_m: float,
    items: list[ResolvedItem],
) -> tuple[np.ndarray, object, object]:
    """Mosaic `items` into a strictly 3-band RGB uint8 array at native resolution."""
    with rasterio.Env(**GDAL_OPTIONS):
        sources = [rasterio.open(item.href) for item in items]
        vrts: list[WarpedVRT] = []
        try:
            for source in sources:
                if source.count < 3:
                    raise ValueError(
                        f"Source {source.name} has {source.count} bands; expected >= 3 for RGB"
                    )
                if source.dtypes[0] != "uint8":
                    raise ValueError(
                        f"Source {source.name} has dtype {source.dtypes[0]}; expected uint8"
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
            bounds = (xs[0] - half_m, ys[0] - half_m, xs[0] + half_m, ys[0] + half_m)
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
    record: dict[str, Any],
    output_dir: Path,
    extent_m: float = DEFAULT_EXTENT_M,
    provider_names: list[str] | tuple[str, ...] | None = None,
    max_empty_fraction: float = DEFAULT_MAX_EMPTY_FRACTION,
    client: httpx.Client | None = None,
    linz_cache_path: Path | None = None,
) -> dict[str, Any]:
    """Fetch a native-resolution 3-band RGB uint8 GeoTIFF chip from verified international STAC APIs."""
    extent_m = float(extent_m)
    if extent_m <= 0:
        raise ValueError(f"extent_m must be positive, got {extent_m}")
    lon, lat = float(record["lon"]), float(record["lat"])
    entry: dict[str, Any] = {
        "source": record["source"],
        "id": record["id"],
        "lat": lat,
        "lon": lon,
    }
    matched_providers = providers_for_point(lon, lat, provider_names=provider_names)
    if not matched_providers:
        return {**entry, "status": "no_coverage", "extent_m": extent_m}

    half_m = extent_m / 2.0
    best: tuple[list[ResolvedItem], np.ndarray, object, object, float] | None = None
    last_error: str | None = None

    for spec in matched_providers:
        try:
            groups = search_provider(
                spec,
                lon,
                lat,
                extent_m=extent_m,
                client=client,
                linz_cache_path=linz_cache_path,
            )
        except Exception as error:
            last_error = repr(error)
            logger.warning("STAC search failed for %s (%s/%s): %s", spec.name, record["source"], record["id"], error)
            continue

        for group in groups:
            try:
                pixels, target_crs, out_transform = _read_chip_pixels(lon, lat, half_m, group)
            except Exception as error:
                last_error = repr(error)
                logger.warning("Raster read failed for %s (%s/%s): %s", spec.name, record["source"], record["id"], error)
                continue
            empty_fraction = float((pixels.max(axis=0) == 0).mean())
            if best is None or empty_fraction < best[4]:
                best = (group, pixels, target_crs, out_transform, empty_fraction)
            if empty_fraction < max_empty_fraction:
                break
        if best is not None and best[4] < max_empty_fraction:
            break

    if best is None:
        if last_error:
            return {**entry, "status": "error", "error": last_error, "extent_m": extent_m}
        return {**entry, "status": "no_coverage", "extent_m": extent_m}

    group, pixels, target_crs, out_transform, empty_fraction = best
    if empty_fraction >= max_empty_fraction:
        return {
            **entry,
            "status": "empty",
            "provider": group[0].provider,
            "stac_item": group[0].item_id,
            "extent_m": extent_m,
            "empty_fraction": empty_fraction,
        }

    primary = group[0]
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
    name = chip_name(record, provider=primary.provider)
    with rasterio.open(output_dir / name, "w", **profile) as chip:
        chip.write(pixels)

    return {
        **entry,
        "status": "ok",
        "chip": name,
        "provider": primary.provider,
        "collection": primary.collection,
        "stac_item": primary.item_id,
        "license": primary.license,
        "attribution": primary.attribution,
        "gsd": primary.gsd,
        "acquisition_date": primary.acquisition_date,
        "extent_m": extent_m,
        "width": int(pixels.shape[2]),
        "height": int(pixels.shape[1]),
        "bands": int(pixels.shape[0]),
        "dtype": str(pixels.dtype),
        "tiles_merged": len(group),
        "empty_fraction": empty_fraction,
    }


def _compact_manifest(manifest: Path) -> list[dict[str, Any]]:
    """Deduplicate manifest lines by (source, id), keeping the latest status per candidate."""
    if not manifest.exists():
        return []
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for row in read_jsonl(manifest):
        by_key[(row["source"], row["id"])] = row
    rows = list(by_key.values())
    manifest.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return rows


def write_summary(manifest_rows: list[dict[str, Any]], output_path: Path) -> None:
    """Write a concise markdown summary of international STAC chip fetching results."""
    status_counts = Counter(r.get("status", "unknown") for r in manifest_rows)
    ok_rows = [r for r in manifest_rows if r.get("status") == "ok"]
    by_provider: dict[str, list[dict[str, Any]]] = {}
    for row in ok_rows:
        by_provider.setdefault(str(row.get("provider") or "unknown"), []).append(row)

    lines = [
        "# International STAC Orthophoto Chips Summary",
        "",
        f"- **Total candidates processed**: {len(manifest_rows)}",
        f"- **Chips written (`ok`)**: {status_counts.get('ok', 0)}",
        f"- **No coverage (`no_coverage`)**: {status_counts.get('no_coverage', 0)}",
        f"- **Empty / nodata (`empty`)**: {status_counts.get('empty', 0)}",
        f"- **Errors (`error`)**: {status_counts.get('error', 0)}",
        "",
        "## Breakdown by Provider",
        "",
        "| Provider | Country | Chips (`ok`) | GSD Range (m) | License | Mean Empty Fraction |",
        "|---|---|---:|---|---|---:|",
    ]
    for pname in sorted(by_provider):
        prows = by_provider[pname]
        spec = PROVIDERS.get(pname)
        country = spec.country if spec else pname
        gsds = [float(r["gsd"]) for r in prows if r.get("gsd") is not None]
        gsd_str = (
            f"{min(gsds):.2f}" if gsds and min(gsds) == max(gsds) else f"{min(gsds):.2f}–{max(gsds):.2f}"
        ) if gsds else "n/a"
        lic = prows[0].get("license", "")
        mean_empty = sum(float(r.get("empty_fraction") or 0.0) for r in prows) / len(prows)
        lines.append(f"| `{pname}` | {country} | {len(prows)} | {gsd_str} | `{lic}` | {mean_empty:.4f} |")

    lines.extend(["", "## Attribution Notes", ""])
    attributions = sorted({str(r.get("attribution") or "") for r in ok_rows if r.get("attribution")})
    for attr in attributions:
        lines.append(f"- {attr}")
    lines.append("")
    output_path.write_text("\n".join(lines), encoding="utf-8")


def fetch_all(
    candidates_path: Path,
    output_dir: Path,
    provider_names: list[str] | tuple[str, ...] | None = None,
    extent_m: float = DEFAULT_EXTENT_M,
    workers: int = 8,
    limit: int | None = None,
    max_empty_fraction: float = DEFAULT_MAX_EMPTY_FRACTION,
    skip_streetview: bool = True,
) -> list[dict[str, Any]]:
    """Fetch international high-res RGB uint8 chips for all candidates matching verified providers."""
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = output_dir / "manifest.jsonl"
    existing_rows = _compact_manifest(manifest)
    done_keys = {
        (r["source"], r["id"])
        for r in existing_rows
        if r.get("status") in ("ok", "no_coverage", "empty")
    }

    records = read_jsonl(candidates_path)
    targets: list[dict[str, Any]] = []
    for rec in records:
        if skip_streetview and is_likely_streetview(rec):
            continue
        if not providers_for_point(float(rec["lon"]), float(rec["lat"]), provider_names=provider_names):
            continue
        if (rec["source"], rec["id"]) in done_keys:
            continue
        targets.append(rec)

    if limit is not None:
        targets = targets[:limit]

    linz_cache_path = output_dir / ".linz_collections_cache.json"
    active_names = list(provider_names) if provider_names is not None else list(PROVIDERS)
    if "linz" in active_names and any(point_in_bbox(float(r["lon"]), float(r["lat"]), PROVIDERS["linz"].bbox) for r in targets):
        logger.info("Preloading LINZ collection index...")
        load_linz_index(cache_path=linz_cache_path)

    def _run_one(rec: dict[str, Any]) -> dict[str, Any]:
        try:
            row = fetch_chip(
                rec,
                output_dir=output_dir,
                extent_m=extent_m,
                provider_names=active_names,
                max_empty_fraction=max_empty_fraction,
                linz_cache_path=linz_cache_path,
            )
        except Exception as error:
            row = {
                "source": rec["source"],
                "id": rec["id"],
                "lat": rec["lat"],
                "lon": rec["lon"],
                "extent_m": extent_m,
                "status": "error",
                "error": repr(error),
            }
        with _manifest_lock, manifest.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
        return row

    if targets:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(_run_one, targets))

    final_rows = _compact_manifest(manifest)
    write_summary(final_rows, output_dir / "summary.md")
    return final_rows


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Fetch international high-res RGB orthophoto chips via STAC+COG.")
    parser.add_argument("--candidates", type=Path, required=True, help="Input candidates JSONL file")
    parser.add_argument("--output-dir", type=Path, required=True, help="Output directory for GeoTIFF chips")
    parser.add_argument(
        "--providers",
        nargs="+",
        choices=sorted(PROVIDERS),
        default=None,
        help="Subset of providers to query (default: all verified providers)",
    )
    parser.add_argument("--extent-m", type=float, default=DEFAULT_EXTENT_M, help="Chip extent in meters")
    parser.add_argument("--workers", type=int, default=8, help="Number of concurrent workers")
    parser.add_argument("--limit", type=int, default=None, help="Maximum candidates to process")
    parser.add_argument(
        "--max-empty-fraction",
        type=float,
        default=DEFAULT_MAX_EMPTY_FRACTION,
        help="Maximum allowed zero-pixel fraction before rejecting/falling back",
    )
    parser.add_argument(
        "--include-streetview",
        action="store_true",
        help="Do not filter out obvious Street View Reddit candidates",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    rows = fetch_all(
        candidates_path=args.candidates,
        output_dir=args.output_dir,
        provider_names=args.providers,
        extent_m=args.extent_m,
        workers=args.workers,
        limit=args.limit,
        max_empty_fraction=args.max_empty_fraction,
        skip_streetview=not args.include_streetview,
    )
    ok = sum(1 for r in rows if r.get("status") == "ok")
    logger.info("Done: %d/%d ok chips in %s", ok, len(rows), args.output_dir)


if __name__ == "__main__":
    main()
