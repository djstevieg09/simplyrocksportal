"""UK seasonal standalone themes and overlay metadata."""
from __future__ import annotations

from datetime import date, datetime

from team_themes import build_palette, contrast_ratio, palette_contrast_report

SEASONAL_THEMES = [
    {
        "id": "christmas",
        "name": "Christmas",
        "overlay_label": "Falling snow and gold shimmer",
        "standalone_label": "Deep festive red, pine green and gold",
        "bg": "#1A0708",
        "surface": "#7A1218",
        "accent": "#E8C547",
        "highlight": "#8FCB9B",
        "accent_text": "#1A0708",
    },
    {
        "id": "new_year",
        "name": "New Year",
        "overlay_label": "Champagne sparkles and celebration glow",
        "standalone_label": "Midnight navy and champagne gold",
        "bg": "#070B16",
        "surface": "#121A2E",
        "accent": "#E6C98A",
        "highlight": "#F4E4B8",
        "accent_text": "#070B16",
    },
    {
        "id": "valentine",
        "name": "Valentine's Day",
        "overlay_label": "Soft rose shimmer",
        "standalone_label": "Deep burgundy and soft rose",
        "bg": "#2A0814",
        "surface": "#6B1530",
        "accent": "#F4B6C8",
        "highlight": "#FFD6E2",
        "accent_text": "#2A0814",
    },
    {
        "id": "st_patrick",
        "name": "St Patrick's Day",
        "overlay_label": "Subtle shamrock and gold flourish",
        "standalone_label": "Emerald green and gold",
        "bg": "#062016",
        "surface": "#0E6B3C",
        "accent": "#E8C547",
        "highlight": "#B7E4C7",
        "accent_text": "#062016",
    },
    {
        "id": "easter_spring",
        "name": "Easter / Spring",
        "overlay_label": "Soft spring glow and petals",
        "standalone_label": "Fresh spring green and pastels",
        "bg": "#0C1F18",
        "surface": "#1F6B4A",
        "accent": "#F6D6E8",
        "highlight": "#C9E8C0",
        "accent_text": "#0C1F18",
    },
    {
        "id": "summer",
        "name": "Summer / Tournament Mode",
        "overlay_label": "Warm stadium sunlight glow",
        "standalone_label": "Warm teal and gold",
        "bg": "#062026",
        "surface": "#0F5C66",
        "accent": "#F0C14A",
        "highlight": "#9EE0D8",
        "accent_text": "#062026",
    },
    {
        "id": "halloween",
        "name": "Halloween",
        "overlay_label": "Soft bats, cobweb and pumpkin edge glow",
        "standalone_label": "Dark charcoal, purple and pumpkin orange",
        "bg": "#120E16",
        "surface": "#2A1B3D",
        "accent": "#F08A24",
        "highlight": "#C9A6F0",
        "accent_text": "#120E16",
    },
    {
        "id": "bonfire",
        "name": "Bonfire Night",
        "overlay_label": "Rising embers and sparkle glow",
        "standalone_label": "Deep night blue, ember orange and gold",
        "bg": "#07101F",
        "surface": "#14243F",
        "accent": "#F08A24",
        "highlight": "#F0C14A",
        "accent_text": "#07101F",
    },
]

SEASONAL_BY_ID = {item["id"]: item for item in SEASONAL_THEMES}

# Inclusive UK date windows used by Auto overlay / seasonal suggestion.
# New Year wraps the calendar year.
_SEASON_WINDOWS = [
    ("new_year", (12, 27), (12, 31)),
    ("new_year", (1, 1), (1, 2)),
    ("christmas", (12, 1), (12, 26)),
    ("valentine", (2, 7), (2, 14)),
    ("st_patrick", (3, 10), (3, 17)),
    ("easter_spring", (3, 20), (4, 25)),
    ("summer", (6, 1), (8, 31)),
    ("halloween", (10, 15), (10, 31)),
    ("bonfire", (11, 1), (11, 5)),
]


def _as_date(value=None):
    if value is None:
        return date.today()
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()


def _md_tuple(value):
    return (value.month, value.day)


def _in_window(today, start, end):
    current = _md_tuple(today)
    return start <= current <= end


def resolve_uk_season(when=None):
    """Return the active UK seasonal theme id for a date, or None."""
    today = _as_date(when)
    for season_id, start, end in _SEASON_WINDOWS:
        if _in_window(today, start, end):
            return season_id
    return None


def seasonal_palette(season_id):
    spec = SEASONAL_BY_ID.get(season_id)
    if not spec:
        return None
    palette = build_palette(
        spec["name"],
        spec["bg"],
        spec["surface"],
        spec["accent"],
        spec["highlight"],
        accent_text=spec.get("accent_text"),
        key=f"season-{season_id}",
    )
    palette["season_id"] = season_id
    return palette


def seasonal_catalog():
    items = []
    for spec in SEASONAL_THEMES:
        palette = seasonal_palette(spec["id"])
        items.append({
            "id": spec["id"],
            "name": spec["name"],
            "overlay_label": spec["overlay_label"],
            "standalone_label": spec["standalone_label"],
            "palette": palette,
            "contrast": palette_contrast_report(palette),
        })
    return items


def overlay_payload(overlay_mode, overlay_season, when=None):
    mode = (overlay_mode or "off").strip().lower()
    if mode not in ("off", "auto", "manual"):
        mode = "off"
    resolved = None
    if mode == "auto":
        resolved = resolve_uk_season(when)
    elif mode == "manual":
        season = (overlay_season or "").strip().lower()
        resolved = season if season in SEASONAL_BY_ID else None
        if not resolved:
            mode = "off"
    spec = SEASONAL_BY_ID.get(resolved) if resolved else None
    return {
        "overlay_mode": mode,
        "overlay_season": overlay_season if mode == "manual" else resolved,
        "overlay_active": resolved,
        "overlay_name": spec["name"] if spec else None,
        "overlay_label": spec["overlay_label"] if spec else None,
        "auto_season": resolve_uk_season(when),
    }


def seasonal_contrast_ok(palette):
    report = palette_contrast_report(palette)
    return (
        report["text_on_bg"] >= 4.5
        and report["text_on_surface"] >= 4.5
        and report["muted_on_surface"] >= 4.5
        and report["accent_text_on_accent"] >= 4.5
        and report["highlight_on_surface"] >= 3.0
        and contrast_ratio(palette["text"], palette["bg_main"]) >= 4.5
    )
