"""Curated Azure Speech region choices for the settings dropdown."""

from __future__ import annotations


UNKNOWN_REGION_SUFFIX = "（未在精選清單）"
UNSET_REGION_LABEL = "（未設定，請選擇）"

AZURE_REGION_CHOICES: tuple[tuple[str, str], ...] = (
    ("eastasia", "eastasia｜東亞・香港"),
    ("southeastasia", "southeastasia｜東南亞・新加坡"),
    ("japaneast", "japaneast｜日本東部・東京"),
    ("japanwest", "japanwest｜日本西部・大阪"),
    ("koreacentral", "koreacentral｜韓國中部・首爾"),
    ("australiaeast", "australiaeast｜澳洲東部・雪梨"),
    ("centralindia", "centralindia｜印度中部・浦那"),
    ("uksouth", "uksouth｜英國南部・倫敦"),
    ("westeurope", "westeurope｜西歐・荷蘭"),
    ("northeurope", "northeurope｜歐洲北部・愛爾蘭"),
    ("swedencentral", "swedencentral｜瑞典中部・耶夫勒"),
    ("eastus", "eastus｜美國東部・維吉尼亞"),
    ("westus2", "westus2｜美國西部・華盛頓"),
    ("centralus", "centralus｜美國中部・愛荷華"),
    ("canadacentral", "canadacentral｜加拿大中部・多倫多"),
    ("brazilsouth", "brazilsouth｜巴西南部・聖保羅"),
)


def region_display(slug: str) -> str:
    """Return the dropdown label for a region slug; legacy slugs are marked."""
    normalized = slug.strip().lower()
    if not normalized:
        return UNSET_REGION_LABEL
    for value, label in AZURE_REGION_CHOICES:
        if value == normalized:
            return label
    return f"{normalized}{UNKNOWN_REGION_SUFFIX}"


def region_slug(display: str) -> str:
    """Return the region slug for a dropdown label (inverse of region_display)."""
    text = display.strip()
    if not text or text == UNSET_REGION_LABEL:
        return ""
    for value, label in AZURE_REGION_CHOICES:
        if label == text:
            return value
    if text.endswith(UNKNOWN_REGION_SUFFIX):
        return text[: -len(UNKNOWN_REGION_SUFFIX)]
    return text.lower()
