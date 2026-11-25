"""Coordinate candidates from Wikipedia categories, OpenStreetMap tags, and short-link redirects."""

import json
import logging
import time
from pathlib import Path

import httpx

from earth_oddities.coords import extract_coordinates
from earth_oddities.http import make_client, request

logger = logging.getLogger(__name__)

WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
TAGINFO_API = "https://taginfo.openstreetmap.org/api/4/tag/stats"
OVERPASS_API = "https://overpass-api.de/api/interpreter"
MAX_TAG_OBJECTS = 50_000


def _wikipedia_query(client: httpx.Client, params: dict) -> list[dict]:
    """Run a MediaWiki query to completion and return the merged result batches."""
    batches, follow = [], {}
    while True:
        query = {"action": "query", "format": "json", "maxlag": 5, **params, **follow}
        payload = request(client, "GET", WIKIPEDIA_API, params=query).json()
        batches.append(payload.get("query", {}))
        time.sleep(1)
        if "continue" not in payload:
            return batches
        follow = payload["continue"]


def wikipedia_category(client: httpx.Client, category: str, depth: int) -> dict[int, dict]:
    """Return geotagged articles in a category and its subcategories down to `depth`."""
    title = f"Category:{category}"
    pages: dict[int, dict] = {}
    members = {"generator": "categorymembers", "gcmtitle": title, "gcmlimit": 500, "gcmtype": "page"}
    props = {"prop": "coordinates|description", "colimit": 500, "coprimary": "primary"}
    for batch in _wikipedia_query(client, {**members, **props}):
        for page in batch.get("pages", {}).values():
            entry = pages.setdefault(page["pageid"], {"title": page["title"]})
            entry.update({key: page[key] for key in ("coordinates", "description") if key in page})
    if depth > 0:
        subcats = {"list": "categorymembers", "cmtitle": title, "cmlimit": 500, "cmtype": "subcat"}
        for batch in _wikipedia_query(client, subcats):
            for member in batch.get("categorymembers", []):
                name = member["title"].removeprefix("Category:")
                for pageid, entry in wikipedia_category(client, name, depth - 1).items():
                    pages.setdefault(pageid, entry)
    return pages


def fetch_wikipedia(categories: list[str], depth: int, output: Path) -> dict[str, tuple[int, int]]:
    """Write geotagged category articles to `output`; return (articles, geotagged) per category."""
    counts = {}
    seen: set[int] = set()
    output.parent.mkdir(parents=True, exist_ok=True)
    with make_client() as client, output.open("w") as file:
        for category in categories:
            pages = wikipedia_category(client, category, depth)
            located = {pid: page for pid, page in pages.items() if page.get("coordinates")}
            counts[category] = (len(pages), len(located))
            for pageid, page in located.items():
                if pageid in seen:
                    continue
                seen.add(pageid)
                record = {
                    "source": "wikipedia",
                    "id": str(pageid),
                    "lat": page["coordinates"][0]["lat"],
                    "lon": page["coordinates"][0]["lon"],
                    "coord_method": "wikipedia_primary",
                    "title": page["title"],
                    "text": page.get("description"),
                    "category": category,
                }
                file.write(json.dumps(record) + "\n")
            logger.info("Category:%s: %d articles, %d geotagged", category, *counts[category])
    return counts


def fetch_osm(tags: list[str], output: Path) -> dict[str, tuple[int, int]]:
    """Write OSM objects carrying each `key=value` tag; return (taginfo count, fetched) per tag."""
    counts = {}
    output.parent.mkdir(parents=True, exist_ok=True)
    with make_client() as client, output.open("w") as file:
        for tag in tags:
            key, value = tag.split("=", 1)
            stats = request(client, "GET", TAGINFO_API, params={"key": key, "value": value}).json()
            total = next(row["count"] for row in stats["data"] if row["type"] == "all")
            if not 0 < total <= MAX_TAG_OBJECTS:
                logger.warning("%s: %d objects in taginfo, skipped", tag, total)
                counts[tag] = (total, 0)
                continue
            query = f'[out:json][timeout:240];nwr["{key}"="{value}"];out center tags;'
            elements = request(client, "POST", OVERPASS_API, data={"data": query}).json()["elements"]
            for element in elements:
                point = element.get("center") or element
                record = {
                    "source": "osm",
                    "id": f"{element['type']}/{element['id']}",
                    "lat": point["lat"],
                    "lon": point["lon"],
                    "coord_method": "osm_center",
                    "title": element["tags"].get("name"),
                    "text": element["tags"].get("description"),
                    "category": tag,
                    "tags": element["tags"],
                }
                file.write(json.dumps(record) + "\n")
            counts[tag] = (total, len(elements))
            logger.info("%s: %d in taginfo, %d fetched", tag, total, len(elements))
            time.sleep(5)
    return counts


def resolve_short_links(links: set[str], cache: Path) -> tuple[int, int]:
    """Follow short links, cache the redirect chain, and return (resolved, with coordinates)."""
    resolved: dict[str, str] = json.loads(cache.read_text()) if cache.exists() else {}
    cache.parent.mkdir(parents=True, exist_ok=True)
    with make_client() as client:
        for index, link in enumerate(sorted(links - resolved.keys())):
            try:
                response = client.get(link, timeout=30)
            except httpx.HTTPError as error:
                logger.warning("%s: %s", link, error)
                continue
            resolved[link] = " ".join(str(step.url) for step in [*response.history, response])
            if index % 100 == 0:
                cache.write_text(json.dumps(resolved))
            time.sleep(0.5)
    cache.write_text(json.dumps(resolved))
    return len(resolved), sum(bool(extract_coordinates(chain)) for chain in resolved.values())
