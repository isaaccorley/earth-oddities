"""Command line entry point."""

import argparse
import logging
import os
from pathlib import Path

from earth_oddities import arctic_shift, funnel, sources

SUBREDDITS = ["GoogleEarthFinds", "googlemapsshenanigans", "googleearth", "GoogleMaps"]
WIKIPEDIA_CATEGORIES = [
    "Geoglyphs",
    "Hill figures",
    "Land art",
    "Aircraft graveyards",
    "Ship graveyards",
    "Ghost towns",
    "Impact craters on Earth",
    "Mazes",
    "Radio telescopes",
    "Defunct airports",
]
OSM_TAGS = [
    "man_made=geoglyph",
    "historic=aircraft",
    "historic=tank",
    "historic=ship",
    "historic=wreck",
    "attraction=maze",
    "geological=meteor_crater",
    "artwork_type=land_art",
    "man_made=telescope",
    "landuse=aircraft_boneyard",
]


def main() -> None:
    """Dispatch a subcommand."""
    parser = argparse.ArgumentParser(prog="earth-oddities")
    parser.add_argument("--data", type=Path, default=Path("data"))
    commands = parser.add_subparsers(dest="command", required=True)
    backfill = commands.add_parser("reddit-backfill")
    backfill.add_argument("--subreddits", nargs="+", default=SUBREDDITS)
    commands.add_parser("resolve-links")
    commands.add_parser("candidates")
    wikipedia = commands.add_parser("wikipedia")
    wikipedia.add_argument("--categories", nargs="+", default=WIKIPEDIA_CATEGORIES)
    wikipedia.add_argument("--depth", type=int, default=1)
    osm = commands.add_parser("osm")
    osm.add_argument("--tags", nargs="+", default=OSM_TAGS)
    naip = commands.add_parser("naip")
    naip.add_argument("--source", default="reddit", choices=["reddit", "wikipedia", "osm"])
    naip.add_argument("--min-score", type=int, default=0)
    naip.add_argument("--limit", type=int)
    naip.add_argument("--extent-m", type=float, default=600)
    naip.add_argument("--workers", type=int, default=8)
    sheet = commands.add_parser("contact-sheet")
    sheet.add_argument("--source", default="reddit", choices=["reddit", "wikipedia", "osm"])
    sheet.add_argument("--count", type=int, default=24)
    sheet.add_argument("--offset", type=int, default=0)
    shots = commands.add_parser("screenshots")
    shots.add_argument("--source", default="reddit", choices=["reddit", "wikipedia", "osm"])
    shots.add_argument("--workers", type=int, default=8)
    vlm = commands.add_parser("vlm-filter", help="classify chipped candidates via an OpenAI-compatible VLM API")
    vlm.add_argument("--source", default="reddit", choices=["reddit", "wikipedia", "osm"])
    vlm.add_argument("--server-env", type=Path, default=Path("logs/vlm_server.env"))
    vlm.add_argument("--thinking", action="store_true")
    vlm.add_argument("--workers", type=int, default=16)
    vlm.add_argument("--limit", type=int)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    reddit_dir = args.data / "reddit"
    candidates = args.data / "candidates"
    link_cache = args.data / "short_links.json"
    if args.command == "reddit-backfill":
        for subreddit in args.subreddits:
            for kind in ("posts", "comments"):
                arctic_shift.backfill(subreddit, kind, reddit_dir / subreddit)
    elif args.command == "resolve-links":
        links = funnel.collect_short_links(reddit_dir)
        resolved, located = sources.resolve_short_links(links, link_cache)
        print(f"short links: {len(links)} found, {resolved} resolved, {located} with coordinates")
    elif args.command == "candidates":
        counts = funnel.build_candidates(reddit_dir, candidates / "reddit.jsonl", link_cache)
        print(funnel.format_report(counts))
    elif args.command == "wikipedia":
        counts = sources.fetch_wikipedia(args.categories, args.depth, candidates / "wikipedia.jsonl")
        for category, (articles, located) in counts.items():
            print(f"{category}: {articles} articles, {located} geotagged")
    elif args.command == "osm":
        for tag, (total, fetched) in sources.fetch_osm(args.tags, candidates / "osm.jsonl").items():
            print(f"{tag}: {total} in taginfo, {fetched} fetched")
    elif args.command in ("naip", "contact-sheet", "screenshots", "vlm-filter"):
        from earth_oddities import naip as naip_chips

        records = [r for r in funnel.read_jsonl(candidates / f"{args.source}.jsonl") if naip_chips.in_conus(r)]
        records.sort(key=lambda record: -(record.get("score") or 0))
        chip_dir = args.data / "chips" / "naip"
        if args.command == "naip":
            records = [r for r in records if (r.get("score") or 0) >= args.min_score][: args.limit]
            print(f"{len(records)} candidates inside the contiguous US")
            print(naip_chips.fetch_chips(records, chip_dir, args.extent_m, args.workers))
        elif args.command == "screenshots":
            from earth_oddities.screenshots import fetch_screenshots

            print(fetch_screenshots(records, chip_dir, args.data / "screenshots", args.workers))
        elif args.command == "vlm-filter":
            import httpx

            from earth_oddities import vlm_filter

            env = dict(line.split("=", 1) for line in args.server_env.read_text().split())
            env |= {key: os.environ[key] for key in ("VLM_URL", "VLM_KEY", "VLM_MODEL") if key in os.environ}
            client = httpx.Client(
                base_url=env["VLM_URL"], headers={"Authorization": f"Bearer {env['VLM_KEY']}"}, timeout=900
            )
            output = candidates / f"vlm_filter_{args.source}.jsonl"
            counts = vlm_filter.classify(
                records[: args.limit], chip_dir, args.data / "screenshots", output, client,
                env["VLM_MODEL"], args.thinking, args.workers,
            )
            print(f"{counts} -> {output}")
        else:
            output = args.data / "sheets" / f"{args.source}_{args.offset}.jpg"
            selected = records[args.offset : args.offset + args.count]
            print(f"{naip_chips.contact_sheet(selected, chip_dir, output)} tiles -> {output}")


if __name__ == "__main__":
    main()
