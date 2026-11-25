# International Open High-Resolution STAC APIs (≤1 m GSD)

Verified via live HTTP and GDAL/rasterio probes on 2026-11-23. All integrated providers meet the project requirements:

- **Redistribution-safe open license** (CC BY 4.0, OGL-Canada-2.0, or swisstopo free-geodata terms).
- **Native high resolution** (`≤ 1.0 m` GSD) true-color RGB orthophotos.
- **Direct HTTP range-read COG support** via `rasterio` (converting any 4-band RGBA/RGBN source to strictly 3-band RGB `uint8` GeoTIFF chips).

Candidate counts below come from `eo/eo/earth-oddities/candidates/countries.csv` (country polygon matches for Reddit candidates) and bounding-box counts over the non-NAIP subset of `eo/eo/earth-oddities/candidates/reddit.jsonl` (16,793 candidates outside CONUS).

---

## Verified Live STAC + COG Providers (Integrated in `intl_stac.py`)

| Provider Key | Country / Region | Live STAC Endpoint | Collection ID | GSD | Bands / CRS (Source) | COG | License | Attribution | Reddit Candidates (Country / BBox) |
|---|---|---|---|---|---|---|---|---|---|
| `swisstopo` | Switzerland | `https://data.geo.admin.ch/api/stac/v0.9/` | `ch.swisstopo.swissimage-dop10` | 0.1 m (10 cm) | 3-band RGB `uint8`, `EPSG:2056` | Yes (`_0.1_2056.tif`) | swisstopo free-geodata terms* | `© swisstopo` | 52 / 81 |
| `linz` | New Zealand | `https://nz-imagery.s3-ap-southeast-2.amazonaws.com/catalog.json` (static STAC catalog, 902 collections) | Per-survey RGB collections (`*/rgb/2193/collection.json`) | 0.05–1.0 m | 4-band RGBA `uint8`, `EPSG:2193` (read bands 1–3) | Yes (`visual`) | `CC-BY-4.0` | `<licensor from STAC providers>; Sourced from LINZ` | 74 / 89 |
| `lgln_ni` | Germany (Lower Saxony / Niedersachsen) | `https://dop.stac.lgln.niedersachsen.de/` | `DOP` | 0.2 m (20 cm) | 3-band RGB `uint8`, `EPSG:25832` | Yes (`dop20_rgb`) | `CC-BY-4.0` | `© GeoBasis-DE / LGLN, CC BY 4.0` | 260 (DE) / 70 (NI bbox) |
| `nls_fi` | Finland | `https://paituli.csc.fi/geoserver/ogc/stac/v1` | `orthophoto_at_geocubes` | 1.0 m | 4-band RGBA `uint8`, `EPSG:3067` (read bands 1–3) | Yes (`COG`) | `CC-BY-4.0` | `National Land Survey of Finland (NLS) / Paituli GeoCubes, CC BY 4.0` | 55 / 111 |
| `nrcan_banff` | Canada (Banff National Park, AB) | `https://datacube.services.geo.ca/stac/api/` | `banff-national-park` (`s3://aerial-imagery-canada`) | 0.15 m (15 cm) | 4-band RGBN `uint8`, `EPSG:26911` (read bands 1–3) | Yes (`mosaic`) | `OGL-Canada-2.0` | `Contains information licensed under the Open Government Licence – Canada (Natural Resources Canada)` | 924 (CA) / 9 (Banff bbox) |

\*Note on `swisstopo`: The STAC collection metadata sets `"license": "proprietary"` because swisstopo uses a custom Swiss federal open-data license rather than an SPDX identifier. Swisstopo's official [Terms of Use for Free Geodata and Geoservices](https://www.swisstopo.admin.ch/en/terms-of-use-free-geodata-and-geoservices) explicitly permit commercial and non-commercial redistribution with `© swisstopo` attribution.

### Implementation Notes for Verified Providers

1. **swisstopo (`ch.swisstopo.swissimage-dop10`)**:
   - Uses STAC API v0.9 (`GET /search?collections=...&bbox=...`).
   - Each 1 km × 1 km tile item contains **both** a 2.0 m asset (`*_2_2056.tif`) and a 0.1 m asset (`*_0.1_2056.tif`). Always select the asset with `eo:gsd == 0.1` (or `_0.1_` in the filename).
   - Tiles are 10,000 × 10,000 px at 0.1 m; a 600 m chip near a tile boundary spans up to 4 tiles and must be mosaicked from the same acquisition year.
2. **LINZ (`s3://nz-imagery`)**:
   - Static STAC 1.0.0 catalog (`catalog.json` → 902 child `collection.json` files → individual item JSONs with relative `./*.tiff` COG hrefs).
   - Child link paths follow `./<region>/<survey>_<years>_<gsd>m/<band_type>/<epsg>/collection.json`. Filtering to `/rgb/` (or `/rgbi/`) collections with `gsd <= 1.0` excludes DEM/DSM/hillshade collections.
   - Each collection's `extent.spatial.bbox` allows fast spatial pre-filtering without downloading all item JSONs; only collections whose bbox intersects a candidate are expanded.
   - Licensor attribution is extracted per collection from `providers` where `"licensor"` is in `roles`.
3. **Lower Saxony LGLN (`dop.stac.lgln.niedersachsen.de`)**:
   - Standard STAC API v1.0 (`POST /search` or `GET /collections/DOP/items?bbox=...`).
   - Items expose both `dop20_rgb` (3-band RGB COG, `5000 × 5000` px, 1 km × 1 km) and `dop20_rgbi` (4-band RGBI COG). Selecting `dop20_rgb` directly avoids reading NIR.
4. **Finland NLS via Paituli / CSC (`paituli.csc.fi/geoserver/ogc/stac/v1`)**:
   - `orthophoto_at_geocubes` provides nationwide 1.0 m RGBA COGs (100 km × 100 km tiles) with fast HTTP range reads (~1.5 s per 600 m chip).
   - `nls_orthoimage_newest_at_paituli` is also indexed in the same STAC API at 0.5 m RGB, but its assets are JPEG2000 (`image/jp2`), not COG, making remote windowed reads orders of magnitude slower.
5. **NRCan Canada (`datacube.services.geo.ca/stac/api/`)**:
   - `banff-national-park` is the only RGB aerial collection currently published in `s3://aerial-imagery-canada/national-parks/` (15 cm RGBN COG mosaic).
   - The `napl-*` collections (`napl-ottawa`, `napl-victoria`, `napl-halifax`, etc.) are 1-band grayscale historical air photos (1920s–2000s), excluded by our 3-band RGB requirement.

---

## Other Probed National / Regional Providers (Non-STAC, Non-COG, or Excluded)

| Country / Region | Agency / Dataset | Probed Endpoint(s) | Live Probe Status | GSD | License | COG / STAC Status | Reddit Candidates (Country) |
|---|---|---|---|---|---|---|---|
| **Canada (other)** | NRCan `napl-*` (`datacube.services.geo.ca`) | `https://datacube.services.geo.ca/stac/api/collections/napl-ottawa/items` | 200 OK (STAC + COG) | 0.5 m | `OGL-Canada-2.0` | **Excluded**: 1-band grayscale historical imagery, not RGB. | 924 (CA total) |
| **Germany (NRW)** | Geobasis NRW DOP10 | `https://www.opengeodata.nrw.de/produkte/geobasis/lusat/akt/dop/dop_jp2_f10/index.json` | 200 OK (JSON file index, 3.88 MB) | 0.1 m | `dl-de/zero-2-0` | **Non-STAC / Non-COG**: Static JSON tile directory of `.jp2` files; no public STAC API. | 260 (DE total) |
| **Germany (Berlin)** | Senatsverwaltung FIS-Broker DOP | FIS-Broker / Open Data Berlin | No STAC API | 0.2 m | `dl-de/zero-2-0` | **Non-STAC**: WMS/WFS and bulk ZIP/JP2 downloads only. | 260 (DE total) |
| **France** | IGN Géoplateforme BD ORTHO | `https://data.geopf.fr/stac/`, `https://data.geopf.fr/stac-api/`, `https://data.geopf.fr/wmts` | STAC URLs 404; WMTS 200 OK | 0.2 m | Licence Ouverte 2.0 | **Non-STAC**: Served via WMTS/WMS-R (`ORTHOIMAGERY.ORTHOPHOTOS`) and per-département JP2 archives. | 279 |
| **Netherlands** | PDOK / Beeldmateriaal Luchtfoto | `https://api.pdok.nl/hwh/luchtfotorgb/stac/v1/`, `https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0` | STAC 404; WMTS 200 OK | 0.08–0.25 m | `CC-BY-4.0` | **Non-STAC**: Served via WMTS/WMS (`Actueel_orthoHR`) and ECW bulk downloads. | 137 |
| **Spain** | IGN PNOA | `https://stac.cnig.es/` | DNS resolution error | 0.15–0.25 m | `CC-BY-4.0` | **Non-STAC**: Served via CNIG download center and WMS/WMTS. | 162 |
| **Austria** | BEV DOP RGBI | `https://data.bev.gv.at/stac/`, `https://data.bev.gv.at/` | STAC 404; portal 200 OK | 0.2 m | `CC-BY-4.0` | **Non-STAC**: ATOM feeds and GeoNetwork portal; COGs available via ATOM download links. | 62 |
| **Austria (Carinthia)** | Land Kärnten STAC | `https://gis.ktn.gv.at/api/stac/v1/` | Timed out (>15 s) | 0.2 m | `CC-BY-4.0` | **Unreachable** during live probe. | 62 (AT total) |
| **Poland** | GUGiK Ortofotomapa | `https://opendata.geoportal.gov.pl/stac/` | 404 | 0.05–0.25 m | Statutory free use | **Non-STAC**: Sheet downloads, WCS, and WMS only (OGC API Features for vectors only). | 109 |
| **Finland (0.5 m)** | NLS `nls_orthoimage_newest_at_paituli` | `https://paituli.csc.fi/geoserver/ogc/stac/v1/collections/nls_orthoimage_newest_at_paituli` | 200 OK (STAC) | 0.5 m | `CC-BY-4.0` | **Non-COG**: Assets are JPEG2000 (`.jp2`) on `nic.funet.fi`; slow over HTTP range reads. Use `orthophoto_at_geocubes` (1.0 m COG) instead. | 55 |
| **Sweden** | Lantmäteriet STAC Bild | `https://api.lantmateriet.se/stac-bild/v1` | 200 OK (STAC) | 0.5 m | Special terms / GDPR review | **Excluded (License)**: Modern Swedish orthophotos carry special terms + GDPR review (see `docs/open_imagery.md`); sample items in `orto-h-2010` are also CIR (`spektraltyp: cir`), not RGB. | 86 |
