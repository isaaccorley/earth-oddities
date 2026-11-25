"""Turn archived Reddit posts into coordinate candidates and report the yield."""

import html
import json
from collections import Counter, defaultdict
from pathlib import Path

from earth_oddities.coords import Coordinate, extract_coordinates, find_short_links

IMAGE_DOMAINS = ("i.redd.it", "i.imgur.com", "imgur.com")
STAGES = ("post", "op_comment", "comment", "short_link", "image_only", "none")


def read_jsonl(path: Path) -> list[dict]:
    """Read a JSONL file, returning no rows when it does not exist."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def image_urls(post: dict) -> list[str]:
    """Return the full-resolution image URLs attached to a post."""
    urls = []
    for item in (post.get("media_metadata") or {}).values():
        source = (item or {}).get("s") or {}
        if source.get("u"):
            urls.append(html.unescape(source["u"]))
    if not urls and (post.get("domain") in IMAGE_DOMAINS or post.get("post_hint") == "image"):
        urls.append(post["url"])
    return urls


def _post_text(post: dict) -> str:
    return " ".join(str(post.get(key) or "") for key in ("url", "title", "selftext"))


def _locate(post: dict, comments: list[dict], resolved: dict[str, str]) -> tuple[str, Coordinate | None]:
    """Return the funnel stage a post reaches and its best coordinate."""

    def expand(text: str) -> str:
        return text + " " + " ".join(resolved.get(link, "") for link in find_short_links(text))

    texts = [("post", _post_text(post))]
    ranked = sorted(comments, key=lambda comment: -(comment.get("score") or 0))
    texts += [("op_comment", c.get("body") or "") for c in ranked if c.get("is_submitter")]
    texts += [("comment", c.get("body") or "") for c in ranked if not c.get("is_submitter")]
    for stage, text in texts:
        found = extract_coordinates(expand(text))
        if found:
            return stage, found[0]
    if any(find_short_links(text) for _, text in texts):
        return "short_link", None
    return ("image_only" if image_urls(post) else "none"), None


def build_candidates(reddit_dir: Path, output: Path, link_cache: Path) -> dict[str, Counter]:
    """Write located posts to `output` and return per-subreddit stage counts.

    Args:
        reddit_dir: Directory of `<subreddit>/{posts,comments}.jsonl`.
        output: JSONL of posts that have a coordinate.
        link_cache: JSON mapping short links to their resolved URLs.

    Returns:
        Stage counts keyed by subreddit.
    """
    resolved = json.loads(link_cache.read_text()) if link_cache.exists() else {}
    counts: dict[str, Counter] = {}
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w") as file:
        for subreddit_dir in sorted(path for path in reddit_dir.iterdir() if path.is_dir()):
            by_post = defaultdict(list)
            for comment in read_jsonl(subreddit_dir / "comments.jsonl"):
                by_post[(comment.get("link_id") or "").removeprefix("t3_")].append(comment)
            stages: Counter = Counter()
            for post in read_jsonl(subreddit_dir / "posts.jsonl"):
                stage, coordinate = _locate(post, by_post[post["id"]], resolved)
                stages[stage] += 1
                if coordinate is None:
                    continue
                record = {
                    "source": f"reddit/{subreddit_dir.name}",
                    "id": post["id"],
                    "lat": coordinate.lat,
                    "lon": coordinate.lon,
                    "coord_method": f"{stage}:{coordinate.method}",
                    "title": post.get("title"),
                    "text": post.get("selftext"),
                    "score": post.get("score"),
                    "created_utc": post.get("created_utc"),
                    "permalink": post.get("permalink"),
                    "image_urls": image_urls(post),
                    "top_comments": [
                        c.get("body")
                        for c in sorted(by_post[post["id"]], key=lambda c: -(c.get("score") or 0))[:5]
                    ],
                }
                file.write(json.dumps(record) + "\n")
            counts[subreddit_dir.name] = stages
    return counts


def collect_short_links(reddit_dir: Path) -> set[str]:
    """Return every Google Maps short link in the archived posts and comments."""
    links: set[str] = set()
    for subreddit_dir in (path for path in reddit_dir.iterdir() if path.is_dir()):
        for post in read_jsonl(subreddit_dir / "posts.jsonl"):
            links.update(find_short_links(_post_text(post)))
        for comment in read_jsonl(subreddit_dir / "comments.jsonl"):
            links.update(find_short_links(comment.get("body") or ""))
    return links


def format_report(counts: dict[str, Counter]) -> str:
    """Render stage counts as a Markdown table."""
    lines = ["| subreddit | posts | " + " | ".join(STAGES) + " | located |", "|---|" + "---|" * (len(STAGES) + 2)]
    for subreddit, stages in counts.items():
        total = sum(stages.values())
        located = stages["post"] + stages["op_comment"] + stages["comment"]
        share = f"{located} ({located / total:.1%})" if total else "0"
        cells = " | ".join(str(stages[stage]) for stage in STAGES)
        lines.append(f"| {subreddit} | {total} | {cells} | {share} |")
    return "\n".join(lines)
