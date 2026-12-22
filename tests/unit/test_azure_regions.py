import re

from app.config.azure_regions import (
    AZURE_REGION_CHOICES,
    UNKNOWN_REGION_SUFFIX,
    region_display,
    region_slug,
)

_REGION_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def test_curated_choices_are_unique_valid_slugs_with_chinese_labels():
    slugs = [slug for slug, _label in AZURE_REGION_CHOICES]
    assert 12 <= len(slugs) <= 16
    assert len(set(slugs)) == len(slugs)
    for slug, label in AZURE_REGION_CHOICES:
        assert _REGION_RE.fullmatch(slug)
        assert label.startswith(f"{slug}｜")
        assert any("一" <= char <= "鿿" for char in label)


def test_region_display_marks_slugs_outside_curated_list():
    assert region_display("eastus") == "eastus｜美國東部・維吉尼亞"
    assert region_display("legacyregion") == f"legacyregion{UNKNOWN_REGION_SUFFIX}"
    assert region_display("  EASTUS ") == "eastus｜美國東部・維吉尼亞"
    assert region_display("") == "（未設定，請選擇）"


def test_region_slug_round_trips_display_labels():
    for slug, label in AZURE_REGION_CHOICES:
        assert region_slug(label) == slug
    assert region_slug(f"legacyregion{UNKNOWN_REGION_SUFFIX}") == "legacyregion"
    assert region_slug("") == ""
    assert region_slug("（未設定，請選擇）") == ""