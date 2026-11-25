"""Backfill subreddit posts and comments from the Arctic Shift archive."""

import json
import logging
import time
from pathlib import Path

import httpx

from earth_oddities.http import make_client, request

logger = logging.getLogger(__name__)

API = "https://arctic-shift.photon-reddit.com/api"
PAGE_SIZE = 100
REQUEST_INTERVAL_S = 1.0

FIELDS = {
    "posts": (
        "id", "created_utc", "subreddit", "author", "title", "selftext", "url", "domain",
        "permalink", "score", "num_comments", "link_flair_text", "over_18", "post_hint",
        "is_gallery", "gallery_data", "media_metadata", "crosspost_parent",
    ),
    "comments": (
        "id", "created_utc", "subreddit", "author", "body", "score", "link_id", "parent_id",
        "is_submitter",
    ),
}  # fmt: skip


def _fetch_page(client: httpx.Client, kind: str, subreddit: str, after: int) -> list[dict]:
    params = {"subreddit": subreddit, "limit": PAGE_SIZE, "sort": "asc"}
    if after > 0:
        params["after"] = after
    for attempt in range(10):
        data = request(client, "GET", f"{API}/{kind}/search", params=params).json().get("data")
        if data is not None:
            return data
        # The archive answers 200 with a null payload when a query times out.
        time.sleep(min(120, 2**attempt))
    raise RuntimeError(f"Arctic Shift kept timing out for {kind} in r/{subreddit} after={after}")


def _resume_point(path: Path) -> tuple[int, set[str]]:
    """Return the newest stored timestamp and every stored id."""
    if not path.exists():
        return 0, set()
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    newest = max((int(row["created_utc"]) for row in rows), default=0)
    return newest, {row["id"] for row in rows}


def backfill(subreddit: str, kind: str, output_dir: Path) -> int:
    """Append every archived post or comment of a subreddit to `<output_dir>/<kind>.jsonl`.

    Rerunning continues from the newest stored row.

    Args:
        subreddit: Subreddit name without the `r/` prefix.
        kind: `posts` or `comments`.
        output_dir: Directory that holds the subreddit's JSONL files.

    Returns:
        Number of rows appended by this call.
    """
    path = output_dir / f"{kind}.jsonl"
    output_dir.mkdir(parents=True, exist_ok=True)
    newest, seen = _resume_point(path)
    appended = 0
    with make_client(timeout=90) as client, path.open("a") as file:
        while True:
            # `after` is queried one second early so rows sharing the last timestamp are not lost.
            page = _fetch_page(client, kind, subreddit, max(newest - 1, 0))
            fresh = [row for row in page if row["id"] not in seen]
            if not fresh:
                if len(page) < PAGE_SIZE:
                    break
                newest += 1
                continue
            for row in fresh:
                file.write(json.dumps({key: row.get(key) for key in FIELDS[kind]}) + "\n")
            seen.update(row["id"] for row in fresh)
            appended += len(fresh)
            newest = int(fresh[-1]["created_utc"])
            if appended % 5000 < len(fresh):
                logger.info("r/%s %s: %d rows", subreddit, kind, appended)
            time.sleep(REQUEST_INTERVAL_S)
    logger.info("r/%s %s: appended %d rows", subreddit, kind, appended)
    return appended
