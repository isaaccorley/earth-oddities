# Earth Oddities

<p align="center">
  <a href="https://isaac.earth/earth-oddities/"><b>Explorer &amp; Globe</b></a> ·
  <a href="https://isaac.earth/earth-oddities/melee.html"><b>Interactive Viewer</b></a> ·
  <a href="https://huggingface.co/datasets/isaaccorley/earth-oddities"><b>Hugging Face Dataset</b></a>
</p>

Earth Oddities pairs **471 sites** with natural language search queries, titles and open aerial or satellite imagery. The dataset includes **638 RGB GeoTIFFs** (471 primary images and 167 Sentinel-2 context views) and **1,640** additional NAIP distractors.

Use the descriptions in [queries.jsonl](https://huggingface.co/datasets/isaaccorley/earth-oddities/resolve/main/queries.jsonl) for retrieval. They describe visual patterns and can include a facility’s function or the cause of a landform. Titles in `metadata.jsonl` can reveal locations. Join the files by site ID.

## Dataset Overview

<p align="center">
  <img src="assets/distribution_map.png" alt="Earth Oddities Global Distribution Map" width="900" />
</p>

All released imagery is sourced exclusively from redistribution-safe open providers. No third-party social media text, usernames, or screenshots are included.

| Imagery Pool | Unique Oddities | GeoTIFFs | Resolution / Extent | License |
|---|---:|---:|---|---|
| **US imagery** (`us_naip`, 354 NAIP and 6 Sentinel-2) | 360 | 360 | 0.3–10 m, 120–11,200 m crops | Public Domain / CC-BY-4.0 |
| ↳ Sentinel-2 context views | | 167 | 10 m | CC-BY-4.0 / Copernicus Sentinel |
| **Global Sentinel-2** (`s2_global`) | 77 | 77 | 10 m, 3,200–51,200 m crops | Copernicus Sentinel |
| **National orthophotos** (`intl_ortho`) | 25 | 25 | 0.075–1 m | CC-BY-4.0 / swisstopo free-geodata |
| **OpenAerialMap** (`oam`) | 9 | 9 | 0.1–0.5 m | CC-BY-4.0 |
| **Total** | **471** | **638** | **3-band RGB `uint8`** | Open redistribution |

An additional **231** transient/airborne coordinates (mid-flight aircraft, short-lived events) are archived separately in `transient_airborne.jsonl` on Hugging Face.

### Categories (`n = 471`)

<p align="center">
  <img src="assets/category_map.png" alt="Earth Oddities Global Category Distribution Map" width="900" />
</p>

`natural_geological` (78) · `military_defense` (74) · `aviation` (69) · `industrial_mining_energy` (56) · `agriculture_land_patterns` (49) · `transport_infrastructure` (48) · `geoglyphs_land_art` (37) · `architecture_structures` (32) · `monuments_recreation` (19) · `maritime` (9)

---

## Quickstart

Download the dataset from Hugging Face:

```bash
hf download isaaccorley/earth-oddities --repo-type dataset --local-dir data/earth-oddities
```

Install the Python package and dev tools with [uv](https://docs.astral.sh/uv/):

```bash
uv sync --extra dev
uv run pytest
uv run ruff check .
```

### Imagery Fetchers

Each imagery provider module outputs strictly 3-band RGB `uint8` GeoTIFFs with full provenance metadata (`license`, `attribution`, `gsd`, `extent_m`, `acquisition_date`, `empty_fraction`):

- **`earth_oddities.naip`** — USDA NAIP via Microsoft Planetary Computer STAC with adaptive `extent_m` (600–4800 m), same-year tile mosaicking, blank-tile fallback, and optional `datetime_range` filtering.
- **`earth_oddities.sentinel2`** — Sentinel-2 L2A `visual` TCI 10 m RGB `uint8` COGs via Planetary Computer STAC with cloud-cover ranking, MGRS tile mosaicking, and `datetime_range` filtering.
- **`earth_oddities.intl_stac`** — Open-licensed international STAC+COG orthophoto providers (`linz` New Zealand, `swisstopo` Switzerland, `nls_fi` Finland, `lgln_ni` Germany Lower Saxony, `nrcan_banff` Canada). See [docs/intl_stac_apis.md](docs/intl_stac_apis.md) and [docs/open_imagery.md](docs/open_imagery.md).
- **`earth_oddities.oam`** — OpenAerialMap STAC API (`https://api.imagery.hotosm.org/stac`) with strict redistribution-safe license filtering.

### Rebuilding the Static Explorer (`site/`)

The build regenerates previews from the GeoTIFFs and updates the gallery, globe and viewer from the same metadata. Pass `--hf-revision <commit>` to pin downloads to the matching Hugging Face commit.

```bash
uv run python site/build.py --release-dir data/earth-oddities
```

---

## Repository Layout

```
├── src/earth_oddities/     # Coordinate extraction, STAC imagery fetchers, VLM pre-filter, CLI
├── tests/                  # Pytest unit test suite
├── site/                   # Static GitHub Pages site (Gallery, Globe Map, Interactive Viewer, build.py)
├── assets/                 # Global distribution map and interactive viewer demo media
├── docs/                   # Open imagery licensing survey & international STAC API notes
└── .github/workflows/      # CI (pytest + ruff) and GitHub Pages deployment
```

## License

- **Code**: MIT License (see [LICENSE](LICENSE)).
- **Dataset imagery & metadata**: Open-licensed per provider (`Public Domain`, `CC-BY-4.0`, `CC-BY-SA-4.0`, `swisstopo-free-geodata`); exact license and attribution strings are recorded per sample in `metadata.jsonl`.

## Citation

If you use this dataset in your research, please cite:

```bibtex
@misc{isaac_corley_2026,
	author       = { Isaac Corley },
	title        = { Earth Oddities },
	year         = 2026,
	url          = { https://huggingface.co/datasets/isaaccorley/earth-oddities },
	doi          = { 10.57967/hf/11835 },
	publisher    = { Hugging Face }
}
```
