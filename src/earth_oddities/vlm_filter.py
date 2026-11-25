"""Preflag candidates that are obviously junk so a human only reviews the rest.

Many Reddit candidates are Street View scenes, aircraft caught mid-flight, or Google Earth
rendering glitches: things that exist in one screenshot but that no overhead photo of the spot
would ever show. The model sees the post's screenshot (when we have it), the NAIP chip, and the
post text, and names a category; only a confident junk category drops the candidate.
"""

import base64
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

import httpx
import numpy as np
import rasterio
from PIL import Image

from earth_oddities.funnel import read_jsonl

logger = logging.getLogger(__name__)

MODEL = "Qwen/Qwen3.8-27B"
MAX_TEXT_CHARS = 800
VIEWS = ["overhead", "oblique_3d", "ground_level", "not_imagery", "none"]
JUNK = {"street_level", "not_imagery", "airborne", "imaging_artifact", "transient_event"}
CATEGORIES = ["ground_feature", *sorted(JUNK), "unclear"]
# Grounded aircraft are real dataset objects, and the model is unreliable at telling them from
# flying ones, so any aircraft that isn't clearly in flight or a ghost goes to human review.
AIRCRAFT = ["none", "in_flight", "ghost_or_rendering", "on_ground", "unclear"]
SCHEMA = {
    "type": "object",
    "properties": {
        "subject": {"type": "string"},
        "screenshot_view": {"type": "string", "enum": VIEWS},
        "aircraft": {"type": "string", "enum": AIRCRAFT},
        "reason": {"type": "string"},
        "category": {"type": "string", "enum": CATEGORIES},
        "confident": {"type": "boolean"},
        "visible_in_aerial": {"type": "boolean"},
    },
    "required": [
        "subject",
        "screenshot_view",
        "aircraft",
        "reason",
        "category",
        "confident",
        "visible_in_aerial",
    ],
    "additionalProperties": False,
}
INSTRUCTIONS = """\
We are building a dataset of unusual objects that can be seen in overhead aerial imagery. \
Candidates come from Reddit posts in Google Earth / Google Maps communities. A human reviews \
every candidate you do not reject, so your job is only to catch the obvious junk.

{images}
Post text:
\"\"\"{text}\"\"\"

Answer in JSON:
- subject: what the post is pointing at, in a few words.
- screenshot_view: "overhead" (satellite/aerial, straight down), "oblique_3d" (tilted Google \
Earth 3D view), "ground_level" (Street View, photo sphere, or a photo taken on the ground or from \
a plane window), "not_imagery" (map, settings dialog, webpage, photo of a monitor), or "none" \
(no screenshot).
- aircraft: if the post is about an aircraft, where it is: "in_flight" (in the air, with its \
shadow offset from it, or the poster says it is flying or landing), "ghost_or_rendering" (only a \
shadow, a rainbow/colour-fringed ghost, or a 3D model floating where no real plane is), \
"on_ground" (parked, taxiing, stored, in a boneyard, or on display), or "unclear". Use "none" \
when the post is not about an aircraft.
- reason: one or two sentences explaining your category.
- category, one of:
  - "ground_feature": a real physical thing on the ground, shown in an overhead or 3D view (or \
described in the text when there is no screenshot), that an overhead photo could show: \
buildings, earthworks, geoglyphs, art, tracks, quarries, ponds, wrecks, ships at a dock, and \
aircraft parked, stored, or on display on the ground.
  - "street_level": the screenshot is Street View, a photo sphere, or another photo taken on the \
ground, so the post is about how something looks from the ground: people, vehicles, animals, \
signs, statues, storefronts, buildings seen from the street, or a Street View glitch. This \
applies even when the thing shown is real.
  - "not_imagery": the post is about a map label, app UI, settings, a webpage, a video game, or \
a meme.
  - "airborne": an aircraft in flight (including ghost or rainbow-coloured planes), a contrail, \
a balloon, or birds. Use the post text too: a poster saying a plane is mid-flight or landing \
counts.
  - "imaging_artifact": a glitch in the imagery itself: colour fringing, 3D-mesh melting, \
stitching seams, blurred or censored patches, odd water textures, map overlays such as Street \
View coverage lines.
  - "transient_event": smoke, fire, an oil slick, a crash, or something else that was only \
there for hours or days.
  - "unclear": you cannot tell.
- confident: true only if you are certain of the category and any human reviewer would agree. \
When in doubt, false.
- visible_in_aerial: true only if the subject itself (not merely the same neighbourhood) shows up \
in the aerial photo. The photo is about 600 m across at 0.6 m/pixel, centred on the coordinate, and \
may be from a different year than the screenshot.
"""
WITH_SCREENSHOT = (
    "Image 1 is the screenshot posted on Reddit. Image 2 is a recent USDA NAIP aerial photo "
    "centred on the coordinate given in the post.\n"
)
WITHOUT_SCREENSHOT = (
    "The post's screenshot is unavailable. The image is a recent USDA NAIP aerial photo centred "
    "on the coordinate given in the post.\n"
)


def load_chip(path: Path) -> Image.Image:
    """Read a NAIP chip GeoTIFF as an RGB PIL image."""
    with rasterio.open(path) as dataset:
        return Image.fromarray(np.moveaxis(dataset.read(), 0, -1))


def data_url(image: Image.Image, side: int = 1024) -> str:
    """Encode an image as a JPEG data URL, downscaled so its long side is at most `side`."""
    image = image.convert("RGB")
    image.thumbnail((side, side))
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


def describe(record: dict) -> str:
    """Return a candidate's title, text, and top comments as one block of text."""
    parts = [record.get("title"), record.get("text"), *(record.get("top_comments") or [])[:3]]
    text = "\n".join(part.strip() for part in parts if part and part.strip())
    return text[:MAX_TEXT_CHARS]


def build_messages(record: dict, chip: Image.Image, screenshot: Image.Image | None) -> list[dict]:
    """Return the chat messages asking about one candidate."""
    images = [screenshot, chip] if screenshot is not None else [chip]
    prompt = INSTRUCTIONS.format(
        images=WITH_SCREENSHOT if screenshot is not None else WITHOUT_SCREENSHOT,
        text=describe(record),
    )
    content = [{"type": "image_url", "image_url": {"url": data_url(image)}} for image in images]
    return [{"role": "user", "content": [*content, {"type": "text", "text": prompt}]}]


def drop(answer: dict) -> bool:
    """Return whether an answer confidently places the candidate in a junk category."""
    grounded = answer["aircraft"] in {"on_ground", "unclear"}
    return (
        answer["confident"]
        and answer["category"] in JUNK
        and not grounded
        and not answer["visible_in_aerial"]
    )


def ask(client: httpx.Client, model: str, messages: list[dict], thinking: bool) -> dict:
    """Send one request to an OpenAI-compatible server and return the parsed JSON answer."""
    body = {
        "model": model,
        "messages": messages,
        "max_tokens": 4096 if thinking else 400,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "verdict", "schema": SCHEMA},
        },
        "chat_template_kwargs": {"enable_thinking": thinking},
        **({"temperature": 1.0, "top_p": 0.95, "top_k": 20} if thinking else {"temperature": 0.0}),
    }
    response = client.post("/chat/completions", json=body)
    response.raise_for_status()
    return json.loads(response.json()["choices"][0]["message"]["content"])


def classify(
    records: list[dict],
    chip_dir: Path,
    screenshot_dir: Path,
    output: Path,
    client: httpx.Client,
    model: str = MODEL,
    thinking: bool = False,
    workers: int = 16,
) -> dict[str, int]:
    """Append a verdict for every record with a chip to `output`, skipping ones already there.

    Returns:
        Counts of dropped vs. to-review candidates written this run.
    """
    manifest = {
        (row["source"], row["id"]): row
        for row in read_jsonl(chip_dir / "manifest.jsonl")
        if row["status"] == "ok"
    }
    done = {(row["source"], row["id"]) for row in read_jsonl(output)}
    todo = [
        r
        for r in records
        if (r["source"], r["id"]) in manifest and (r["source"], r["id"]) not in done
    ]
    logger.info(
        "%d candidates with chips, %d already labelled, %d to go",
        len(manifest),
        len(done),
        len(todo),
    )
    lock = threading.Lock()
    counts = {"drop": 0, "review": 0, "error": 0}

    def work(record: dict) -> None:
        chip_name = manifest[(record["source"], record["id"])]["chip"]
        shot_path = screenshot_dir / chip_name.replace(".tif", ".jpg")
        screenshot = Image.open(shot_path) if shot_path.exists() else None
        try:
            answer = ask(
                client,
                model,
                build_messages(record, load_chip(chip_dir / chip_name), screenshot),
                thinking,
            )
        except (httpx.HTTPError, json.JSONDecodeError, KeyError) as error:
            logger.warning("%s %s: %r", record["source"], record["id"], error)
            counts["error"] += 1
            return
        verdict = drop(answer)
        row = {
            "source": record["source"],
            "id": record["id"],
            "drop": verdict,
            "model": model,
            "had_screenshot": screenshot is not None,
            **answer,
        }
        with lock, output.open("a") as file:
            file.write(json.dumps(row) + "\n")
            counts["drop" if verdict else "review"] += 1

    output.parent.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(workers) as pool:
        for index, _ in enumerate(pool.map(work, todo), start=1):
            if index % 200 == 0:
                logger.info("%d / %d %s", index, len(todo), counts)
    return counts
