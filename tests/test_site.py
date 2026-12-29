"""Check the Pages data shared by the explorer and interactive viewer."""

import json
import runpy
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image

SITE = Path(__file__).resolve().parents[1] / "site"


def test_site_catalog():
    data = json.loads((SITE / "data.json").read_text())
    rows = data["items"]
    assert data["count"] == len(rows) == len({r["id"] for r in rows}) == 471
    assert all(r["description"].strip() and r["title"].strip() for r in rows)
    previews = {SITE / r["preview"] for r in rows}
    context = {SITE / r["s2_preview"] for r in rows if r["s2_preview"]}
    assert len(previews) == 471
    assert len(context) == 167
    assert previews | context == set((SITE / "previews").rglob("*.webp"))


def test_rebuild_updates_same_id_and_drops_obsolete_previews(tmp_path):
    build = runpy.run_path(str(SITE / "build.py"))["build"]
    row = json.loads((SITE / "data.json").read_text())["items"][0]
    row.update(chip_path="crop.tif", acquisition_date=row["date"], s2_context_chip_path=None)
    site = tmp_path / "site"
    meta = tmp_path / "metadata.jsonl"
    meta.write_text(json.dumps(row) + "\n" + json.dumps(dict(row, id="eo_9999")))

    def write_crop(value):
        with rasterio.open(
            tmp_path / "crop.tif",
            "w",
            driver="GTiff",
            width=12,
            height=12,
            count=3,
            dtype="uint8",
            transform=rasterio.transform.from_origin(1, 2, 0.5, 0.5),
        ) as ds:
            ds.write(np.full((3, 12, 12), value, dtype=np.uint8))

    write_crop(0)
    build(tmp_path, site, "first")
    write_crop(255)
    row["description"] = "White ground"
    meta.write_text(json.dumps(row))
    build(tmp_path, site, "second")
    data = json.loads((site / "data.json").read_text())
    assert data["hf_revision"] == "second"
    assert data["items"][0]["description"] == row["description"]
    assert not (site / "previews/primary/eo_9999.webp").exists()
    with Image.open(site / row["preview"]) as im:
        assert min(im.getpixel((0, 0))) > 245
