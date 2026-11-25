import pytest
from PIL import Image

from earth_oddities.vlm_filter import build_messages, data_url, describe, drop


def test_describe_joins_available_fields():
    record = {
        "title": "Weird shape ",
        "text": "",
        "top_comments": ["looks like a glitch", None, "x", "y"],
    }
    assert describe(record) == "Weird shape\nlooks like a glitch\nx"


def test_describe_truncates_long_text():
    assert len(describe({"title": "x" * 5000})) == 800


@pytest.mark.parametrize(("screenshot", "images"), [(Image.new("RGB", (64, 32)), 2), (None, 1)])
def test_build_messages_sends_screenshot_only_when_present(screenshot, images):
    content = build_messages({"title": "t"}, Image.new("RGB", (64, 64)), screenshot)[0]["content"]
    assert [part["type"] for part in content] == ["image_url"] * images + ["text"]
    assert ("Image 1 is the screenshot" in content[-1]["text"]) == (images == 2)


def test_data_url_downscales_long_side():
    url = data_url(Image.new("RGB", (4000, 1000)), side=512)
    assert url.startswith("data:image/jpeg;base64,")


@pytest.mark.parametrize(
    ("category", "confident", "aircraft", "expected"),
    [
        ("airborne", True, "in_flight", True),
        ("airborne", False, "in_flight", False),
        ("street_level", True, "none", True),
        ("ground_feature", True, "none", False),
        ("unclear", True, "none", False),
        ("imaging_artifact", True, "on_ground", False),
        ("airborne", True, "unclear", False),
    ],
)
def test_drop_requires_confident_junk_and_no_grounded_aircraft(
    category, confident, aircraft, expected
):
    answer = {
        "category": category,
        "confident": confident,
        "aircraft": aircraft,
        "visible_in_aerial": False,
    }
    assert drop(answer) is expected


def test_drop_keeps_anything_visible_in_aerial():
    answer = {
        "category": "street_level",
        "confident": True,
        "aircraft": "none",
        "visible_in_aerial": True,
    }
    assert drop(answer) is False
