"""Build the static GitHub Pages site (`site/`) from `eo/eo/earth-oddities/release/`."""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import Resampling

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RELEASE_DIR = REPO_ROOT / "data/earth-oddities"
DEFAULT_SITE_DIR = Path(__file__).resolve().parent
PREVIEW_SIZE = 600
WEBP_QUALITY = 82


def render_webp(src: Path, dst: Path) -> bool:
    if dst.exists():
        return True
    if not src.exists():
        return False
    with rasterio.open(src) as ds:
        scale = min(1.0, PREVIEW_SIZE / max(ds.height, ds.width))
        out_h = max(1, int(round(ds.height * scale)))
        out_w = max(1, int(round(ds.width * scale)))
        arr = ds.read(
            indexes=[1, 2, 3],
            out_shape=(3, out_h, out_w),
            resampling=Resampling.bilinear,
        )
    dst.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.moveaxis(arr, 0, -1), mode="RGB").save(
        dst, format="WEBP", quality=WEBP_QUALITY, method=4
    )
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Build static GitHub Pages explorer from a dataset release.")
    parser.add_argument("--release-dir", type=Path, default=DEFAULT_RELEASE_DIR)
    parser.add_argument("--site-dir", type=Path, default=DEFAULT_SITE_DIR)
    args = parser.parse_args()

    release_dir: Path = args.release_dir
    site_dir: Path = args.site_dir
    preview_dir = site_dir / "previews"

    if not (release_dir / "metadata.jsonl").exists():
        raise FileNotFoundError(f"Missing release metadata at {release_dir / 'metadata.jsonl'}")

    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / ".nojekyll").write_text("")

    records = [
        json.loads(line)
        for line in (release_dir / "metadata.jsonl").read_text().splitlines()
        if line.strip()
    ]

    jobs: list[tuple[Path, Path]] = []
    site_items: list[dict] = []

    for r in records:
        eid = r["id"]
        prim_src = release_dir / r["chip_path"]
        prim_rel = f"previews/primary/{eid}.webp"
        jobs.append((prim_src, site_dir / prim_rel))

        s2_rel = None
        if r.get("s2_context_chip_path"):
            s2_src = release_dir / r["s2_context_chip_path"]
            if s2_src.exists():
                s2_rel = f"previews/s2_context/{eid}.webp"
                jobs.append((s2_src, site_dir / s2_rel))

        site_items.append(
            {
                "id": eid,
                "pool": r["pool"],
                "lat": r["lat"],
                "lon": r["lon"],
                "category": r["category"],
                "subcategory": r["subcategory"],
                "title": r["title"],
                "description": r["description"],
                "sensor": r["sensor"],
                "provider": r["provider"],
                "license": r["license"],
                "attribution": r["attribution"],
                "date": r["acquisition_date"],
                "gsd_m": r["gsd_m"],
                "extent_m": r["extent_m"],
                "width": r["width"],
                "height": r["height"],
                "chip_path": r["chip_path"],
                "s2_context_chip_path": r.get("s2_context_chip_path"),
                "s2_context_extent_m": r.get("s2_context_extent_m"),
                "s2_context_date": r.get("s2_context_date"),
                "preview": prim_rel,
                "s2_preview": s2_rel,
            }
        )

    print(f"Rendering {len(jobs)} WebP previews into {preview_dir}...")
    with ThreadPoolExecutor(max_workers=8) as pool:
        ok = sum(pool.map(lambda p: render_webp(*p), jobs))

    total_bytes = sum(p.stat().st_size for p in preview_dir.rglob("*.webp"))
    (site_dir / "data.json").write_text(
        json.dumps(
            {
                "hf_repo": "isaaccorley/earth-oddities",
                "count": len(site_items),
                "items": site_items,
            },
            separators=(",", ":"),
        )
    )
    print(
        f"Built {site_dir}/: {len(site_items)} items, {ok}/{len(jobs)} WebPs ({total_bytes / 1e6:.1f} MB)"
    )


if __name__ == "__main__":
    main()
