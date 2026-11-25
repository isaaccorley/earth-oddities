# Earth Oddities

<p align="center">
  <a href="https://isaac.earth/earth-oddities/"><b>Gallery &amp; Globe</b></a> ·
  <a href="https://isaac.earth/earth-oddities/melee.html"><b>Interactive Viewer</b></a> ·
  <a href="https://huggingface.co/datasets/isaaccorley/earth-oddities"><b>Hugging Face Dataset</b></a>
</p>

A curated, multi-source overhead imagery dataset and STAC pipeline of **474** unusual man-made and natural features visible from aerial and satellite imagery — packaged as **641** strictly 3-band RGB `uint8` GeoTIFFs at native high resolution for geospatial image retrieval and vision-language evaluation.

<p align="center">
  <a href="https://isaac.earth/earth-oddities/melee.html">
    <img src="assets/melee_demo.gif" alt="Earth Oddities Interactive Viewer Demo" width="760" />
  </a>
  <br />
  <em>Interactive 3D orbital viewer inspired by Super Smash Bros. Melee — <a href="https://isaac.earth/earth-oddities/melee.html">click to fly through all 474 oddities</a>.</em>
</p>

---

## Dataset Overview

<p align="center">
  <img src="assets/distribution_map.png" alt="Earth Oddities Global Distribution Map" width="900" />
</p>

All released imagery is sourced exclusively from redistribution-safe open providers. No third-party social media text, usernames, or screenshots are included.

| Imagery Pool | Unique Oddities | GeoTIFFs | Resolution / Extent | License |
|---|---:|---:|---|---|
| **US NAIP** (`us_naip`, incl. 4 date-matched S2) | 359 | 359 | `0.3–1.0 m` (`600`–`4800 m` adaptive) | Public Domain (USDA NAIP) / CC-BY-4.0 |
| ↳ *Accompanying S2 Context* (`s2_context`) | *(paired w/ large NAIP)* | 167 | `10 m` (`2560 / 5120 / 7680 m`) | CC-BY-4.0 / Copernicus Sentinel |
| **Global Sentinel-2 Macro** (`s2_global`) | 78 | 78 | `10 m` (`5120 m`) | CC-BY-4.0 / Copernicus Sentinel |
| **International STAC Orthophotos** (`intl_ortho`) | 26 | 26 | `0.05–1.0 m` (LINZ, swisstopo, NLS FI, LGLN DE) | CC-BY-4.0 / swisstopo free-geodata |
| **OpenAerialMap** (`oam`) | 11 | 11 | `0.02–1.0 m` | CC-BY-4.0 / CC-BY-SA-4.0 |
| **Total** | **474** | **641** | **100% 3-band RGB `uint8` GeoTIFF** | **Open redistribution** |

An additional **231** transient/airborne coordinates (mid-flight aircraft, short-lived events) are archived separately in `transient_airborne.jsonl` on Hugging Face.

### Categories (`n = 474`)

<p align="center">
  <img src="assets/category_map.png" alt="Earth Oddities Global Category Distribution Map" width="900" />
</p>

`military_defense` (97) · `natural_geological` (71) · `aviation` (70) · `industrial_mining_energy` (58) · `geoglyphs_land_art` (45) · `agriculture_land_patterns` (35) · `transport_infrastructure` (31) · `architecture_structures` (30) · `monuments_recreation` (24) · `maritime` (13)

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
