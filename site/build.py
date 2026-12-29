"""Build the static GitHub Pages site (`site/`) from `eo/eo/earth-oddities/release/`."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import Resampling

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RELEASE_DIR = REPO_ROOT / "eo/eo/earth-oddities/release"
DEFAULT_SITE_DIR = Path(__file__).resolve().parent
PREVIEW_SIZE = 600
WEBP_QUALITY = 82


def render_webp(src: Path, dst: Path) -> None:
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
    Image.fromarray(np.moveaxis(arr, 0, -1)).save(
        dst, format="WEBP", quality=WEBP_QUALITY, method=4
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build static GitHub Pages explorer from a dataset release."
    )
    parser.add_argument("--release-dir", type=Path, default=DEFAULT_RELEASE_DIR)
    parser.add_argument("--site-dir", type=Path, default=DEFAULT_SITE_DIR)
    parser.add_argument(
        "--hf-revision", default="main", help="Hugging Face commit for GeoTIFF links"
    )
    args = parser.parse_args()
    build(args.release_dir, args.site_dir, args.hf_revision)


def build(release_dir: Path, site_dir: Path, revision: str) -> None:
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

    if not records or len({r["id"] for r in records}) != len(records):
        raise ValueError("Missing or duplicate site IDs")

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
    # A crop can change without its ID changing. Stage the full set before replacing any files.
    with TemporaryDirectory(dir=site_dir) as tmp:
        staged = [Path(tmp) / dst.relative_to(site_dir) for _, dst in jobs]
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(render_webp, [src for src, _ in jobs], staged))
        expected = {dst for _, dst in jobs}
        for path, (_, dst) in zip(staged, jobs, strict=True):
            dst.parent.mkdir(parents=True, exist_ok=True)
            path.replace(dst)
        for folder in ("primary", "s2_context"):
            for path in (preview_dir / folder).glob("eo_[0-9][0-9][0-9][0-9].webp"):
                if path not in expected:
                    path.unlink()

    total_bytes = sum(p.stat().st_size for p in preview_dir.rglob("*.webp"))
    (site_dir / "data.json").write_text(
        json.dumps(
            {
                "hf_repo": "isaaccorley/earth-oddities",
                "hf_revision": revision,
                "count": len(site_items),
                "items": site_items,
            },
            separators=(",", ":"),
        )
    )
    print(
        f"Built {site_dir}/: {len(site_items)} items, {len(jobs)} WebPs ({total_bytes / 1e6:.1f} MB)"
    )


if __name__ == "__main__":
    main()
