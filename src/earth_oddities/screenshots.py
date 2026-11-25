"""Cache the screenshot attached to each candidate that has a NAIP chip."""

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image

from earth_oddities.funnel import read_jsonl
from earth_oddities.http import make_client, request

logger = logging.getLogger(__name__)


def fetch_screenshots(
    records: list[dict], chip_dir: Path, output_dir: Path, workers: int = 8
) -> dict[str, int]:
    """Save each chipped candidate's first image as `<chip stem>.jpg`, logging outcomes to a manifest.

    Deleted Reddit images return 404 and are recorded as `missing` so reruns skip them.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = output_dir / "manifest.jsonl"
    chips = {
        (r["source"], r["id"]): r["chip"]
        for r in read_jsonl(chip_dir / "manifest.jsonl")
        if r["status"] == "ok"
    }
    done = {(row["source"], row["id"]) for row in read_jsonl(manifest)}
    todo = [
        r for r in records if (r["source"], r["id"]) in chips and (r["source"], r["id"]) not in done
    ]
    logger.info(
        "%d chipped candidates, %d already fetched, %d to go", len(chips), len(done), len(todo)
    )
    client = make_client(timeout=60)
    lock = threading.Lock()

    def work(record: dict) -> None:
        key = (record["source"], record["id"])
        entry = {"source": record["source"], "id": record["id"]}
        urls = record.get("image_urls") or []
        if not urls:
            entry["status"] = "none"
        else:
            try:
                image = Image.open(
                    BytesIO(request(client, "GET", urls[0], attempts=4).content)
                ).convert("RGB")
            except httpx.HTTPStatusError:
                entry["status"] = "missing"
            except OSError:
                entry["status"] = "unreadable"
            except RuntimeError as error:
                logger.warning("%s %s: %r", *key, error)
                return
            else:
                image.thumbnail((1024, 1024))
                image.save(output_dir / chips[key].replace(".tif", ".jpg"), quality=90)
                entry["status"] = "ok"
        with lock, manifest.open("a") as file:
            file.write(json.dumps(entry) + "\n")

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(work, todo))
    counts: dict[str, int] = {}
    for row in read_jsonl(manifest):
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return counts
