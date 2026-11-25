# Open imagery at ≤1 m that allows redistribution

Researched 2026-11-19 from each agency's own licence page or metadata record. Items marked
(unverified) were found only through catalogue records or secondary sources. Licences change, so
re-check the URL before a release.

Ruled out for redistribution: Google, Bing / Azure Maps, Esri World Imagery, Mapbox, Airbus samples,
Portugal OrtoSat (Airbus licence), UK APGB / Getmapping (public-sector only).

## Coverage vs. our candidates

Of the 58,684 geolocated candidates (`data/candidates/countries.csv`), 19,799 (34%) fall in a country
with open national coverage below, 6,131 (10%) in a country with only partial open coverage
(Canada, Australia, UK, Italy, Brazil, Iceland, Sweden), and 8,662 (15%) in the ocean or outside
any country polygon. The large uncovered countries are Peru (4,819), China (3,253) and Russia (3,040).

## National, redistribution OK

| Source | Coverage | GSD | Licence | Attribution | Bulk access | Licence URL |
|---|---|---|---|---|---|---|
| USDA NAIP | US (CONUS) | 0.3–0.6 m | Public domain | none | Planetary Computer / AWS COG | https://planetarycomputer.microsoft.com/dataset/naip |
| IGN BD ORTHO | France incl. overseas depts | 20 cm | Licence Ouverte 2.0 | IGN, dataset, date | data.geopf.fr JP2 per département | https://www.data.gouv.fr/datasets/bd-ortho-r |
| PDOK / Beeldmateriaal | Netherlands | 25 cm (8/5 cm WMS only) | CC BY 4.0 | beeldmateriaal.nl | ECW download | https://www.beeldmateriaal.nl/data-room |
| Digitaal Vlaanderen middenschalig | Flanders | 15–25 cm | Vlaamse Open Data licentie v1.2 | "Bron: Orthofotomozaïek Vlaanderen [jaar], Digitaal Vlaanderen" | download app | https://www.vlaanderen.be/digitaal-vlaanderen |
| SPW Orthophotos | Wallonia | 25 cm | CC BY 4.0 | SPW, title, date, URI | Géoportail download | https://geodata.wallonie.be/id/3a91cb16-e1b7-436a-999c-6e471f5a135d |
| UrbIS Orthophoto | Brussels | 5 cm | CC0 | none | ATOM | https://geobru-geonetwork.irisnet.be |
| ACT Orthoimagery | Luxembourg | ≤10 cm | CC0 | none | JP2 | https://data.public.lu/en/datasets/69284b688213cb55b3a6987a |
| swisstopo SWISSIMAGE 10 | Switzerland | 10 cm | swisstopo free-geodata terms (STAC says "proprietary"; terms allow redistribution) | © swisstopo | COG + STAC | https://www.swisstopo.admin.ch/en/terms-of-use-free-geodata-and-geoservices |
| BEV DOP RGBI | Austria | 20 cm | CC BY 4.0 | BEV | COG, ATOM | https://data.bev.gv.at |
| Orthophoto Liechtenstein 2025 | Liechtenstein | 10 cm | opendata.swiss open use, source required | author, title, link | GeoTIFF | https://opendata.swiss/terms-of-use |
| German state DOP (all 16) | Germany | 10–20 cm | dl-de/zero-2-0 (BE, NW, HE (unverified)), CC BY 4.0 (BY, HB, MV, NI, SH, TH), dl-de/by-2-0 (BW, BB, HH, RP, SN, ST, SL (unverified)) | per state, e.g. "© GeoBasis-DE/LGB, dl-de/by-2-0" | NW opengeodata.nrw.de, NI STAC, BY metalink, others ATOM/ZIP | per state; see notes |
| Dataforsyningen Ortofoto | Denmark | ~12.5 cm (unverified) | Vilkår for brug af frie geografiske data | SDFI, dataset, date; pass on terms | WMS/WMTS, file route unverified | https://dataforsyningen.dk |
| NLS Orthophotos | Finland | 50 cm | CC BY 4.0 | NLS, dataset, date | file service, WCS | https://www.maanmittauslaitos.fi/en/opendata-licence-cc40 |
| Maa- ja Ruumiamet | Estonia | ~16–25 cm (unverified) | Estonian LSDB open-data licence 2025 | dataset + date + licence link | map-sheet download | https://geoportaal.maaruum.ee/opendata-licence |
| LĢIA ortho cycles 1, 2, 6 | Latvia | 25 cm (2016–18) | CC BY 4.0 | attribution | open-data store | https://www.lgia.gov.lv/en/atvertie-dati |
| GUGiK Ortofotomapa | Poland | 5–25 cm | statutory free use, no named licence | GUGiK (convention) | sheet downloads, WCS | https://www.geoportal.gov.pl/pl/dane/ortofotomapa |
| ČÚZK Ortofoto | Czechia | 12.5–25 cm | CC BY 4.0 (use ATOM downloads) | attribution | ATOM | https://www.cuzk.gov.cz |
| GKÚ Orthophotomosaic cycles 2–3 | Slovakia | 15–20 cm | CC BY 4.0 | "GKÚ Bratislava" | 81–168 GB ZIPs | https://www.skgeodesy.sk/geoportal-en/zbgis/orthophotomosaic |
| GURS DOF025 | Slovenia | 25 cm | CC BY 4.0 | GURS, type, date | by email; WMTS | https://www.e-prostor.gov.si/en/access-to-geodetic-data/ |
| DGU DOF5 | Croatia | 1:5000 | Otvorena dozvola (NN 56/2023) | "Sadrži podatke DGU", product, date | WCS after registration | https://narodne-novine.nn.hr/clanci/sluzbeni/2023_05_56_970.html |
| IGN PNOA | Spain | 15–25 cm | CC BY 4.0 | "PNOA [year] CC-BY 4.0 scne.es" | CNIG download centre | https://www.ign.es/resources/licencia/Condiciones_licenciaUso_IGN.pdf |
| LINZ aerial imagery | New Zealand | 5 cm–1 m | CC BY 4.0 | per-survey licensor (in STAC) + "Sourced from LINZ" | AWS `s3://nz-imagery` COG + STAC | https://registry.opendata.aws/nz-imagery/ |
| GSI seamlessphoto | Japan | ~0.5 m at z18 | PDL 1.0 (CC BY 4.0-compatible) | 国土地理院 / 地理院タイル; GRUS patches © Axelspace | XYZ tiles | https://www.gsi.go.jp/kikakuchousei/kikakuchousei40182.html |
| LandsD TDOP / DOP5000 | Hong Kong | 20–25 cm | DATA.GOV.HK terms | Government, LandsD, DATA.GOV.HK | GeoTIFF | https://data.gov.hk/en/terms-and-conditions |

## Regional or partial, redistribution OK

| Source | Coverage | GSD | Licence | Bulk access | Licence URL |
|---|---|---|---|---|---|
| NRCan Aerial Imagery of Canada | selected areas, Parks Canada | to 15 cm | OGL-Canada | AWS `s3://aerial-imagery-canada` COG + STAC | https://registry.opendata.aws/aerial-imagery-canada/ |
| Geospatial Ontario (SWOOP etc.) | Ontario, Ontario-owned collections | 16–50 cm | OGL-Ontario | services / LIO order | https://data.ontario.ca/en/dataset/open-ontario-imagery |
| Québec MRNF + regional orthos | Quebec (not CMQ 2021) | 8–20 cm | CC BY 4.0 | tile download, WMS | https://www.donneesquebec.ca/recherche/dataset/imagerie-orthorectifiee-du-quebec |
| GeoNB | New Brunswick | varies | OGL-New Brunswick | GeoTIFF | https://www.gnb.ca/en/campaign/geonb/open-government-license.html |
| KyFromAbove | Kentucky | 3–6 in | public domain with attribution | AWS `s3://kyfromabove` COG + STAC | https://registry.opendata.aws/kyfromabove/ |
| DC Orthophoto | Washington DC | 8 cm | CC BY 4.0 | zip, ImageServer | https://catalog.data.gov/dataset/aerial-photography-orthophoto-2023 |
| CT ECO ortho 2023 | Connecticut | 7.6 cm | "No restrictions apply" (no named licence) | download tool | https://cteco.uconn.edu/download/metadata/CT_ortho_2023_metadata.htm |
| USGS HRO | US urban areas 2000–2016 | ≤1 m | public domain (USGS-flown tiles) | EarthExplorer | https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits |
| NOAA Emergency Response Imagery | US disaster areas | sub-m | NODD open data / CC0 on some events | AWS `s3://noaa-eri-pds` | https://registry.opendata.aws/noaa-eri/ |
| USGS declassified KH-7 / KH-9 | global, 1963–1984, B&W film | 0.6–1.2 m | public domain | EarthExplorer | https://www.usgs.gov/centers/eros/science/usgs-eros-archive-declassified-data-declassified-satellite-imagery-2 |
| QLD Aerial Ortho Time Series | Queensland projects 1930–2022 | 2–50 cm | CC BY | ImageServer export only (4096×2048 cap) | https://spatial-img.information.qld.gov.au |
| EA Vertical Aerial Photography | England, project patches | 10–50 cm | OGL v3 | Defra download, ECW | https://www.data.gov.uk/dataset/4921f8a1-d47e-458b-873b-2a489b1c8165 |
| NI 3D Coastal Survey 2021 | Northern Ireland coast | 10 cm | OGL v3 | ArcGIS only | https://www.data.gov.uk/dataset/654af2c1-79c5-48da-ad88-29c05bd57fc2 |
| ICGC territorial ortho | Catalonia 1983–2025 | 25 cm | CC BY 4.0 | yearly GeoPackage/ECW | https://www.icgc.cat/en/Geoinformation-and-Maps/Data-and-products/Image/Territorial-Orthophoto |
| Regione Toscana Ortofoto 2023 | Tuscany | 20 cm | CC BY 4.0 | by email; WMS | https://www502.regione.toscana.it/geonetwork |
| Prov. Bolzano Aerial | South Tyrol | 20 cm | CC BY 4.0 | WMS/WMTS only | https://geonetwork1.civis.bz.it |
| Iceland historical orthomosaics | Iceland 1945–1994 | 50 cm | CC BY 4.0 | contact gro@hi.is | https://gatt.natt.is/geonetwork |
| Sweden Ortofoto historiska | Sweden 1949–2005 | 50 cm | CC0 | WMS only, retiring 2026 | Lantmäteriet fee PDF |
| GeoSampa Ortofoto 2020 | São Paulo city | ~12 cm | CC BY-SA 4.0 | download by area | https://prefeitura.sp.gov.br |

## Global or multi-region, redistribution OK

| Source | Coverage | GSD | Licence | Notes |
|---|---|---|---|---|
| Satellogic EarthView | ~3M sampled locations, all continents, Jul–Dec 2022 | 1 m RGBN | CC BY 4.0 | 384×384 chips; AWS + gated HF `satellogic/EarthView` |
| OpenAerialMap | patchy drone/aerial | 1 cm–1 m | CC BY 4.0 by default | filter on each image's `license` field |
| Planet SkySat public ortho | scattered sites 2014–2016 | ~0.8 m | CC BY 4.0 | Earth Engine `SKYSAT/GEN-A/PUBLIC/ORTHO` |
| SpaceNet | ~10 city AOIs | 0.3–0.5 m | CC BY-SA 4.0 (per dataset) | AWS `spacenet-dataset` |
| Open Cities AI Challenge | 10 African cities | ~2–20 cm | ODbL or CC BY 4.0 (sources differ) | source.coop/open-cities |
| Umbra / Capella / ICEYE | sample sites | 0.16–1 m | CC BY 4.0 | SAR, not optical |

Non-commercial only: Vantor (formerly Maxar) Open Data (CC BY-NC 4.0), Planet Disaster Data,
fMoW, xView / xBD.

## Unclear: confirm in writing before using

South Africa NGI 25 cm (no published licence), Taiwan NLSC orthophoto, South Korea NGII (security
rule for imagery finer than 25 cm), New South Wales and ACT (conflicting CC BY / CC BY-ND
statements), Yukon, Uruguay 32 cm national ortho, New York / North Carolina / Vermont /
Massachusetts statewide (free, no licence named), Sweden current imagery (0 kr but special terms
plus GDPR review), Flanders 10 cm (services licence only).

## Nothing open at ≤1 m

Norway, Ireland, Scotland, Wales, Lithuania, Hungary, Greece, Italy (national AGEA), Portugal,
Alberta, BC, Nova Scotia, PEI, Texas, Tasmania, Victoria, WA, NT, Mexico (only 1.5–2 m open),
Colombia, Chile, Argentina, Peru, Singapore, Israel, Turkey, UAE, India, Rwanda, China, Russia.

## Practical notes

- Store `source` and `licence` per chip; attribution strings differ by provider and the dataset
  card can then list them per source.
- Only download from the open-licence file routes. Several viewing services (Schleswig-Holstein
  WMS, Wallonia WMS/REST, Flanders 10 cm) carry stricter service terms than the downloads.
- LINZ copyright sits with each survey's licensor; copy the licensor from STAC.
- Pull NAIP, LINZ, NRCan, KyFromAbove, SWISSIMAGE, NRW and Lower Saxony first: they have COG/STAC
  or simple tile indexes.
