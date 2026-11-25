"""Extract latitude/longitude pairs from map URLs and free text."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Coordinate:
    """A WGS84 point and the pattern that produced it."""

    lat: float
    lon: float
    method: str


_NUM = r"-?\d{1,3}\.\d+"

# Ordered by reliability: `!3d!4d` is the dropped pin, `@` is only the viewport centre.
_URL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("url_pin", re.compile(rf"!3d({_NUM})!4d({_NUM})")),
    ("url_at", re.compile(rf"@({_NUM}),({_NUM})")),
    (
        "url_query",
        re.compile(rf"[?&](?:q|ll|sll|query|center|destination)=(?:loc:)?({_NUM})(?:,|%2C)\+?({_NUM})"),
    ),
    ("url_bing", re.compile(rf"[?&]cp=({_NUM})(?:~|%7E)({_NUM})")),
]

_DMS_PART = r"(\d{{1,3}})\s*°\s*(\d{{1,2}})\s*['′’]\s*(\d{{1,2}}(?:\.\d+)?)\s*(?:\"|″|”|'')?\s*([{hemi}])"
_DMS = re.compile(
    _DMS_PART.format(hemi="NSns") + r"[\s,;/]*" + _DMS_PART.format(hemi="EWew") + r"(?![A-Za-z])"
)

# Four or more decimals (~10 m) keeps prices, versions, and distances out.
_DECIMAL = re.compile(
    r"(?<![\d.])(-?\d{1,2}\.\d{4,})\s*°?\s*([NSns](?![A-Za-z]))?\s*[,;/\s]\s*"
    r"(-?\d{1,3}\.\d{4,})\s*°?\s*([EWew](?![A-Za-z]))?(?![\d.])"
)

SHORT_LINK = re.compile(r"https?://(?:maps\.app\.goo\.gl|goo\.gl/maps|g\.co/maps)/[\w\-?=&%.]+")


def _valid(lat: float, lon: float) -> bool:
    return abs(lat) <= 90 and abs(lon) <= 180 and not (abs(lat) < 1e-6 and abs(lon) < 1e-6)


def _dms_to_decimal(degrees: str, minutes: str, seconds: str, hemisphere: str) -> float:
    value = float(degrees) + float(minutes) / 60 + float(seconds) / 3600
    return -value if hemisphere.upper() in "SW" else value


def _signed(value: str, hemisphere: str | None) -> float:
    number = float(value)
    return -abs(number) if hemisphere and hemisphere.upper() in "SW" else number


def extract_coordinates(text: str) -> list[Coordinate]:
    """Return every distinct coordinate in the text, most reliable pattern first."""
    found: list[Coordinate] = []
    for method, pattern in _URL_PATTERNS:
        found += [Coordinate(float(m[1]), float(m[2]), method) for m in pattern.finditer(text)]
    for m in _DMS.finditer(text):
        lat = _dms_to_decimal(m[1], m[2], m[3], m[4])
        lon = _dms_to_decimal(m[5], m[6], m[7], m[8])
        found.append(Coordinate(lat, lon, "text_dms"))
    for m in _DECIMAL.finditer(text):
        found.append(Coordinate(_signed(m[1], m[2]), _signed(m[3], m[4]), "text_decimal"))

    unique: list[Coordinate] = []
    seen: set[tuple[float, float]] = set()
    for coordinate in found:
        key = (round(coordinate.lat, 4), round(coordinate.lon, 4))
        if _valid(coordinate.lat, coordinate.lon) and key not in seen:
            seen.add(key)
            unique.append(coordinate)
    return unique


def find_short_links(text: str) -> list[str]:
    """Return Google Maps short links, which hide the coordinates behind a redirect."""
    return SHORT_LINK.findall(text)
