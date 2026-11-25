import pytest

from earth_oddities.coords import extract_coordinates, find_short_links


@pytest.mark.parametrize(
    ("text", "lat", "lon", "method"),
    [
        (
            "https://www.google.com/maps/place/X/@36.1,-115.2,500m/data=!3m1!1e3!4m5!3d36.2408!4d-115.1364",
            36.2408,
            -115.1364,
            "url_pin",
        ),
        ("https://earth.google.com/web/@-14.7390,-75.1300,500a,35y", -14.7390, -75.1300, "url_at"),
        ("https://maps.google.com/?q=51.1789,-1.8262", 51.1789, -1.8262, "url_query"),
        ("https://www.bing.com/maps?cp=47.6205~-122.3493&lvl=18", 47.6205, -122.3493, "url_bing"),
        ("found at 36°14'25.3\"N 115°08'11.2\"W lol", 36.240361, -115.136444, "text_dms"),
        ("coords: 33.7490, -84.3880", 33.7490, -84.3880, "text_decimal"),
        ("33.7490° S, 84.3880° W", -33.7490, -84.3880, "text_decimal"),
    ],
)
def test_extracts_coordinate(text, lat, lon, method):
    first = extract_coordinates(text)[0]
    assert (first.lat, first.lon) == pytest.approx((lat, lon), abs=1e-5)
    assert first.method == method


@pytest.mark.parametrize(
    "text",
    ["it cost $12.999, 45.123 of them", "version 1.2.3 and 4.5.6", "0.0000, 0.0000", "95.1234, 10.1234"],
)
def test_rejects_non_coordinates(text):
    assert extract_coordinates(text) == []


def test_finds_short_links():
    text = "see https://maps.app.goo.gl/AbC123xyz and https://goo.gl/maps/Qq9"
    assert find_short_links(text) == ["https://maps.app.goo.gl/AbC123xyz", "https://goo.gl/maps/Qq9"]
