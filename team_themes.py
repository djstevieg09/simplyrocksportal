"""Club colour palettes for every team the portal can follow.

Looks up a theme by football-data.org team ID first, then by a normalised
club name, so promotions and relegations still resolve. Unknown clubs get a
dark, high-contrast fallback palette derived from the team name.
"""
from __future__ import annotations

import hashlib
import re

# Current /sports/teams picker competitions (see routes_sports.py).
FOLLOWABLE_COMPETITIONS = {
    "PL": "Premier League",
    "ELC": "Championship",
}

# 2026/27 Premier League clubs available to follow.
PREMIER_LEAGUE_TEAMS = [
    "Arsenal",
    "Aston Villa",
    "Bournemouth",
    "Brentford",
    "Brighton",
    "Chelsea",
    "Coventry City",
    "Crystal Palace",
    "Everton",
    "Fulham",
    "Hull City",
    "Ipswich Town",
    "Leeds United",
    "Liverpool",
    "Manchester City",
    "Manchester United",
    "Newcastle United",
    "Nottingham Forest",
    "Sunderland",
    "Tottenham Hotspur",
]

# 2026/27 Championship clubs available to follow.
CHAMPIONSHIP_TEAMS = [
    "Birmingham City",
    "Blackburn Rovers",
    "Bolton Wanderers",
    "Bristol City",
    "Burnley",
    "Cardiff City",
    "Charlton Athletic",
    "Derby County",
    "Lincoln City",
    "Middlesbrough",
    "Millwall",
    "Norwich City",
    "Portsmouth",
    "Preston North End",
    "Queens Park Rangers",
    "Sheffield United",
    "Southampton",
    "Stoke City",
    "Swansea City",
    "Watford",
    "West Bromwich Albion",
    "West Ham United",
    "Wolverhampton Wanderers",
    "Wrexham",
]


def _hex_to_rgb(value):
    value = (value or "").strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def _rgb_to_hex(rgb):
    return "#{:02X}{:02X}{:02X}".format(
        *[max(0, min(255, int(round(channel)))) for channel in rgb]
    )


def _mix(color_a, color_b, amount):
    a = _hex_to_rgb(color_a)
    b = _hex_to_rgb(color_b)
    return _rgb_to_hex(tuple(a[i] * (1 - amount) + b[i] * amount for i in range(3)))


def _channel_luminance(channel):
    value = channel / 255.0
    if value <= 0.04045:
        return value / 12.92
    return ((value + 0.055) / 1.055) ** 2.4


def relative_luminance(color):
    r, g, b = _hex_to_rgb(color)
    return (
        0.2126 * _channel_luminance(r)
        + 0.7152 * _channel_luminance(g)
        + 0.0722 * _channel_luminance(b)
    )


def contrast_ratio(color_a, color_b):
    lum_a = relative_luminance(color_a)
    lum_b = relative_luminance(color_b)
    lighter = max(lum_a, lum_b)
    darker = min(lum_a, lum_b)
    return (lighter + 0.05) / (darker + 0.05)


def _best_text_on(background):
    white = contrast_ratio("#FFFFFF", background)
    black = contrast_ratio("#111111", background)
    return "#111111" if black > white else "#FFFFFF"


def _ensure_contrast(foreground, background, minimum=4.5, fallback="#FFFFFF"):
    if contrast_ratio(foreground, background) >= minimum:
        return foreground
    # Push the foreground toward white or black, whichever reads better.
    target = _best_text_on(background)
    candidate = foreground
    for step in range(1, 12):
        candidate = _mix(foreground, target, step / 12.0)
        if contrast_ratio(candidate, background) >= minimum:
            return candidate
    return fallback if contrast_ratio(fallback, background) >= minimum else target


def normalize_team_name(name):
    text = (name or "").lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    # Keep club words such as City / United so Manchester City and
    # Manchester United never collapse onto the same key.
    text = re.sub(r"\b(fc|afc|cf|the|football club)\b", " ", text)
    return re.sub(r"\s+", " ", text).strip()


DEFAULT_PALETTE = {
    "key": "default",
    "name": "Default",
    "team_id": None,
    "bg_main": "#0f172a",
    "bg_surface": "#1e293b",
    "bg_card": "#1e293b",
    "bg_muted": "#334155",
    "border_color": "#334155",
    "border_strong": "#475569",
    "accent": "#2563eb",
    "accent_2": "#3b82f6",
    "accent_bright": "#38bdf8",
    "accent_text": "#FFFFFF",
    "accent_soft": "#60a5fa",
    "badge_accent": "#2563eb",
    "highlight": "#93c5fd",
    "link": "#60a5fa",
    "text": "#FFFFFF",
    "text_muted": "#94a3b8",
    "text_dim": "#64748b",
    "text_soft": "#cbd5e1",
    "text_secondary": "#e2e8f0",
    "nav_active_bg": "rgba(37,99,235,0.15)",
    "input_bg": "#334155",
}

LIGHT_PALETTE = {
    "key": "light",
    "name": "Light",
    "team_id": None,
    "bg_main": "#eef3f9",
    "bg_surface": "#ffffff",
    "bg_card": "#ffffff",
    "bg_muted": "#e4ebf4",
    "border_color": "#c9d5e4",
    "border_strong": "#9aabc0",
    "accent": "#1d4ed8",
    "accent_2": "#2563eb",
    "accent_bright": "#1e40af",
    "accent_text": "#FFFFFF",
    "accent_soft": "#1d4ed8",
    "badge_accent": "#1d4ed8",
    "highlight": "#1e3a8a",
    "link": "#1d4ed8",
    "text": "#0f172a",
    "text_muted": "#334155",
    "text_dim": "#475569",
    "text_soft": "#1e293b",
    "text_secondary": "#1e293b",
    "nav_active_bg": "rgba(29,78,216,0.12)",
    "input_bg": "#ffffff",
}


def _rgba(color, alpha):
    r, g, b = _hex_to_rgb(color)
    return f"rgba({r},{g},{b},{alpha})"


def _readable_surface(surface):
    """Darken a bright kit colour until white body text is readable."""
    candidate = surface
    for _ in range(16):
        if contrast_ratio("#FFFFFF", candidate) >= 4.5:
            return candidate
        candidate = _mix(candidate, "#000000", 0.12)
    return candidate


def _readable_highlight(highlight, surface):
    candidate = highlight
    for _ in range(12):
        if contrast_ratio(candidate, surface) >= 3.0:
            return candidate
        candidate = _mix(candidate, "#FFFFFF", 0.18)
    return "#FFFFFF"


def build_palette(
    name,
    bg_main,
    bg_surface,
    accent,
    highlight,
    accent_text=None,
    team_id=None,
    key=None,
):
    """Build a full token set from the approved 'Full club' look."""
    bg_surface = _readable_surface(bg_surface)
    highlight = _readable_highlight(highlight, bg_surface)
    bg_card = _mix(bg_surface, highlight, 0.10)
    bg_muted = _mix(bg_surface, "#FFFFFF", 0.10)
    border_color = _mix(bg_surface, highlight, 0.28)
    border_strong = _mix(bg_surface, highlight, 0.42)
    text = "#FFFFFF"
    text_muted = _ensure_contrast(_mix("#FFFFFF", highlight, 0.18), bg_surface, 4.5)
    text_dim = _ensure_contrast(_mix("#FFFFFF", highlight, 0.08), bg_surface, 3.2, text_muted)
    text_soft = _ensure_contrast(_mix("#FFFFFF", highlight, 0.12), bg_surface, 4.5)
    text_secondary = _ensure_contrast("#F8FAFC", bg_surface, 4.5)
    accent_text = accent_text or _best_text_on(accent)
    if contrast_ratio(accent_text, accent) < 4.5:
        accent_text = _best_text_on(accent)
    link = _ensure_contrast(highlight, bg_surface, 3.2, "#FFFFFF")
    accent_soft = _ensure_contrast(highlight, bg_surface, 3.0, link)
    # Keep primary buttons readable against the page background too.
    if contrast_ratio(accent, bg_main) < 2.2:
        accent = _ensure_contrast(accent, bg_main, 2.4, highlight)
        accent_text = _best_text_on(accent)
    return {
        "key": key or normalize_team_name(name) or "club",
        "name": name,
        "team_id": team_id,
        "bg_main": bg_main,
        "bg_surface": bg_surface,
        "bg_card": bg_card,
        "bg_muted": bg_muted,
        "border_color": border_color,
        "border_strong": border_strong,
        "accent": accent,
        "accent_2": _mix(accent, highlight, 0.35),
        "accent_bright": highlight,
        "accent_text": accent_text,
        "accent_soft": accent_soft,
        "badge_accent": accent,
        "highlight": highlight,
        "link": link,
        "text": text,
        "text_muted": text_muted,
        "text_dim": text_dim,
        "text_soft": text_soft,
        "text_secondary": text_secondary,
        "nav_active_bg": _rgba(accent, 0.18),
        "input_bg": bg_muted,
    }


# Authentic club colours. IDs are football-data.org team IDs.
# White / yellow / black-and-white clubs use deep tinted backgrounds so
# text and buttons stay readable.
_CLUB_SPECS = [
    # Premier League 2026/27
    dict(name="Arsenal", ids=[57], aliases=["arsenal", "arsenal fc", "gunners"],
         bg="#3B0608", surface="#9B1118", accent="#D40000", highlight="#F4D3A1", accent_text="#FFFFFF"),
    dict(name="Aston Villa", ids=[58], aliases=["aston villa", "villa", "aston villa fc"],
         bg="#4A0825", surface="#670E36", accent="#FEE505", highlight="#95BFE5", accent_text="#4A0825"),
    dict(name="Bournemouth", ids=[1044], aliases=["bournemouth", "afc bournemouth", "bournemouth fc"],
         bg="#1A0506", surface="#8B1218", accent="#DA291C", highlight="#F6C445", accent_text="#FFFFFF"),
    dict(name="Brentford", ids=[402], aliases=["brentford", "brentford fc"],
         bg="#3A0709", surface="#B10E1A", accent="#E30613", highlight="#F6C445", accent_text="#FFFFFF"),
    dict(name="Brighton", ids=[397], aliases=["brighton", "brighton hove albion", "brighton and hove albion", "brighton & hove albion"],
         bg="#04162E", surface="#0057B8", accent="#FFCD00", highlight="#7EB6EA", accent_text="#04162E"),
    dict(name="Chelsea", ids=[61], aliases=["chelsea", "chelsea fc"],
         bg="#021433", surface="#034694", accent="#DBA111", highlight="#7BA4E0", accent_text="#021433"),
    dict(name="Coventry City", ids=[1076], aliases=["coventry", "coventry city", "coventry city fc"],
         bg="#07182C", surface="#1B4F8A", accent="#77B5E8", highlight="#FFFFFF", accent_text="#07182C"),
    dict(name="Crystal Palace", ids=[354], aliases=["crystal palace", "palace", "crystal palace fc"],
         bg="#0B1733", surface="#1B458F", accent="#C4122E", highlight="#A3C4F3", accent_text="#FFFFFF"),
    dict(name="Everton", ids=[62], aliases=["everton", "everton fc"],
         bg="#021433", surface="#003399", accent="#FFFFFF", highlight="#8FB4EA", accent_text="#021433"),
    dict(name="Fulham", ids=[63], aliases=["fulham", "fulham fc"],
         bg="#111111", surface="#1F1F1F", accent="#CC0000", highlight="#FFFFFF", accent_text="#FFFFFF"),
    dict(name="Hull City", ids=[322], aliases=["hull", "hull city", "hull city afc"],
         bg="#14110A", surface="#2A2416", accent="#F5A12D", highlight="#F6E7C1", accent_text="#14110A"),
    dict(name="Ipswich Town", ids=[349], aliases=["ipswich", "ipswich town", "ipswich town fc"],
         bg="#041433", surface="#0033A0", accent="#FFFFFF", highlight="#7BA4E0", accent_text="#041433"),
    dict(name="Leeds United", ids=[341], aliases=["leeds", "leeds united", "leeds united fc"],
         bg="#071428", surface="#1D428A", accent="#FFCD00", highlight="#FFFFFF", accent_text="#071428"),
    dict(name="Liverpool", ids=[64], aliases=["liverpool", "liverpool fc"],
         bg="#3A0710", surface="#C8102E", accent="#00B2A9", highlight="#F6EB61", accent_text="#062422"),
    dict(name="Manchester City", ids=[65], aliases=["manchester city", "man city", "mcfc"],
         bg="#071525", surface="#1C4E80", accent="#6CABDD", highlight="#FFFFFF", accent_text="#071525"),
    dict(name="Manchester United", ids=[66], aliases=["manchester united", "man united", "man utd", "mufc"],
         bg="#3A0708", surface="#DA291C", accent="#FBE122", highlight="#FFFFFF", accent_text="#3A0708"),
    dict(name="Newcastle United", ids=[67], aliases=["newcastle", "newcastle united", "newcastle united fc", "nufc"],
         bg="#0B0B0B", surface="#1A1A1A", accent="#FFFFFF", highlight="#C9A227", accent_text="#0B0B0B"),
    dict(name="Nottingham Forest", ids=[351], aliases=["nottingham forest", "nottm forest", "forest", "nottingham forest fc"],
         bg="#3A0608", surface="#DD0000", accent="#FFFFFF", highlight="#F6C445", accent_text="#3A0608"),
    dict(name="Sunderland", ids=[71], aliases=["sunderland", "sunderland afc"],
         bg="#3A070C", surface="#EB172B", accent="#FFFFFF", highlight="#8FB4EA", accent_text="#3A070C"),
    dict(name="Tottenham Hotspur", ids=[73], aliases=["tottenham", "tottenham hotspur", "spurs", "tottenham hotspur fc"],
         bg="#070D1C", surface="#132257", accent="#FFFFFF", highlight="#7BA4DB", accent_text="#070D1C"),
    # Championship 2026/27
    dict(name="Birmingham City", ids=[332], aliases=["birmingham", "birmingham city", "birmingham city fc", "bcfc"],
         bg="#00257A", surface="#0033A0", accent="#FFFFFF", highlight="#93C5FD", accent_text="#00257A"),
    dict(name="Blackburn Rovers", ids=[59], aliases=["blackburn", "blackburn rovers", "blackburn rovers fc"],
         bg="#041628", surface="#009EE0", accent="#FFFFFF", highlight="#7EC8EA", accent_text="#041628"),
    dict(name="Bolton Wanderers", ids=[60], aliases=["bolton", "bolton wanderers", "bolton wanderers fc"],
         bg="#071428", surface="#1B2A4A", accent="#FFFFFF", highlight="#8FB4EA", accent_text="#071428"),
    dict(name="Bristol City", ids=[387], aliases=["bristol city", "bristol city fc"],
         bg="#3A0709", surface="#E31C23", accent="#FFFFFF", highlight="#F6C445", accent_text="#3A0709"),
    dict(name="Burnley", ids=[328], aliases=["burnley", "burnley fc"],
         bg="#2A0C1C", surface="#6C1D45", accent="#99D6EA", highlight="#F4D3A1", accent_text="#2A0C1C"),
    dict(name="Cardiff City", ids=[715], aliases=["cardiff", "cardiff city", "cardiff city fc"],
         bg="#041628", surface="#0070B5", accent="#D4AF37", highlight="#8FC4EA", accent_text="#041628"),
    dict(name="Charlton Athletic", ids=[348], aliases=["charlton", "charlton athletic", "charlton athletic fc"],
         bg="#3A070C", surface="#D21034", accent="#FFFFFF", highlight="#F6C445", accent_text="#3A070C"),
    dict(name="Derby County", ids=[342], aliases=["derby", "derby county", "derby county fc"],
         bg="#0E0E10", surface="#1C1C20", accent="#FFFFFF", highlight="#C5A572", accent_text="#0E0E10"),
    dict(name="Lincoln City", ids=[], aliases=["lincoln", "lincoln city", "lincoln city fc", "the imps"],
         bg="#3A0709", surface="#E30613", accent="#FFFFFF", highlight="#F6C445", accent_text="#3A0709"),
    dict(name="Middlesbrough", ids=[343], aliases=["middlesbrough", "boro", "middlesbrough fc"],
         bg="#3A0709", surface="#E11B22", accent="#FFFFFF", highlight="#8FB4EA", accent_text="#3A0709"),
    dict(name="Millwall", ids=[384], aliases=["millwall", "millwall fc"],
         bg="#04102A", surface="#001D5E", accent="#FFFFFF", highlight="#8FB4EA", accent_text="#04102A"),
    dict(name="Norwich City", ids=[68], aliases=["norwich", "norwich city", "norwich city fc"],
         bg="#062016", surface="#00A650", accent="#FFF200", highlight="#D7F5C8", accent_text="#062016"),
    dict(name="Portsmouth", ids=[325], aliases=["portsmouth", "pompey", "portsmouth fc"],
         bg="#03102E", surface="#001489", accent="#FFFFFF", highlight="#C8102E", accent_text="#03102E"),
    dict(name="Preston North End", ids=[1081], aliases=["preston", "preston north end", "preston north end fc", "pne"],
         bg="#071428", surface="#1B2F5B", accent="#FFFFFF", highlight="#8FB4EA", accent_text="#071428"),
    dict(name="Queens Park Rangers", ids=[69], aliases=["qpr", "queens park rangers", "queens park rangers fc"],
         bg="#061833", surface="#1D5BA4", accent="#FFFFFF", highlight="#8FB4EA", accent_text="#061833"),
    dict(name="Sheffield United", ids=[356], aliases=["sheffield united", "sheffield utd", "the blades", "sheffield united fc"],
         bg="#3A0709", surface="#EE2737", accent="#FFFFFF", highlight="#F6C445", accent_text="#3A0709"),
    dict(name="Southampton", ids=[340], aliases=["southampton", "saints", "southampton fc"],
         bg="#3A0709", surface="#D71920", accent="#FFFFFF", highlight="#F6C445", accent_text="#3A0709"),
    dict(name="Stoke City", ids=[70], aliases=["stoke", "stoke city", "stoke city fc"],
         bg="#3A0709", surface="#E03A3E", accent="#FFFFFF", highlight="#1B458F", accent_text="#3A0709"),
    dict(name="Swansea City", ids=[72], aliases=["swansea", "swansea city", "swansea city afc"],
         bg="#0E0E10", surface="#1C1C20", accent="#FFFFFF", highlight="#D4AF37", accent_text="#0E0E10"),
    dict(name="Watford", ids=[346], aliases=["watford", "watford fc"],
         bg="#14110A", surface="#2A2410", accent="#FBEE23", highlight="#ED2127", accent_text="#14110A"),
    dict(name="West Bromwich Albion", ids=[74], aliases=["west brom", "west bromwich", "west bromwich albion", "wba", "west bromwich albion fc"],
         bg="#071428", surface="#122F67", accent="#FFFFFF", highlight="#8FB4EA", accent_text="#071428"),
    dict(name="West Ham United", ids=[563], aliases=["west ham", "west ham united", "west ham united fc"],
         bg="#2A0C16", surface="#7A263A", accent="#1BB1E7", highlight="#F3D27A", accent_text="#041820"),
    dict(name="Wolverhampton Wanderers", ids=[76], aliases=["wolves", "wolverhampton", "wolverhampton wanderers", "wolverhampton wanderers fc"],
         bg="#14110A", surface="#231F20", accent="#FDB913", highlight="#FFFFFF", accent_text="#14110A"),
    dict(name="Wrexham", ids=[], aliases=["wrexham", "wrexham afc", "wrexham fc"],
         bg="#3A0709", surface="#E30613", accent="#FFFFFF", highlight="#1B7A3A", accent_text="#3A0709"),
    # Recently followed clubs that may still be stored after relegation.
    dict(name="Leicester City", ids=[338], aliases=["leicester", "leicester city", "leicester city fc"],
         bg="#041433", surface="#003090", accent="#FDBE11", highlight="#FFFFFF", accent_text="#041433"),
    dict(name="Oxford United", ids=[1082], aliases=["oxford", "oxford united", "oxford united fc"],
         bg="#14110A", surface="#1B2F5B", accent="#F5C400", highlight="#FFFFFF", accent_text="#14110A"),
    dict(name="Sheffield Wednesday", ids=[345], aliases=["sheffield wednesday", "sheffield wed", "owls"],
         bg="#041628", surface="#1B4F9C", accent="#FFFFFF", highlight="#8FB4EA", accent_text="#041628"),
    dict(name="Luton Town", ids=[389], aliases=["luton", "luton town", "luton town fc"],
         bg="#2A1206", surface="#8A3E0A", accent="#F78F1E", highlight="#FFFFFF", accent_text="#2A1206"),
    dict(name="Plymouth Argyle", ids=[1138], aliases=["plymouth", "plymouth argyle", "argyle"],
         bg="#062016", surface="#00543C", accent="#FFFFFF", highlight="#8FCBB0", accent_text="#062016"),
    dict(name="Huddersfield Town", ids=[394], aliases=["huddersfield", "huddersfield town"],
         bg="#041628", surface="#0E63AD", accent="#FFFFFF", highlight="#8FB4EA", accent_text="#041628"),
    dict(name="Reading", ids=[355], aliases=["reading", "reading fc"],
         bg="#041628", surface="#004494", accent="#FFFFFF", highlight="#8FB4EA", accent_text="#041628"),
    dict(name="Rotherham United", ids=[385], aliases=["rotherham", "rotherham united"],
         bg="#3A0709", surface="#E30613", accent="#FFFFFF", highlight="#F6C445", accent_text="#3A0709"),
    dict(name="Wigan Athletic", ids=[75], aliases=["wigan", "wigan athletic"],
         bg="#041628", surface="#1D4E89", accent="#FFFFFF", highlight="#8FB4EA", accent_text="#041628"),
    dict(name="Blackpool", ids=[1049], aliases=["blackpool", "blackpool fc"],
         bg="#2A1206", surface="#8A3E0A", accent="#F68712", highlight="#FFFFFF", accent_text="#2A1206"),
    dict(name="Barnsley", ids=[357], aliases=["barnsley", "barnsley fc"],
         bg="#3A0709", surface="#D71920", accent="#FFFFFF", highlight="#F6C445", accent_text="#3A0709"),
    dict(name="Burton Albion", ids=[1072], aliases=["burton", "burton albion"],
         bg="#14110A", surface="#2A2410", accent="#F5C400", highlight="#FFFFFF", accent_text="#14110A"),
]


def _index_clubs():
    by_id = {}
    by_name = {}
    palettes = {}
    for spec in _CLUB_SPECS:
        palette = build_palette(
            spec["name"],
            spec["bg"],
            spec["surface"],
            spec["accent"],
            spec["highlight"],
            accent_text=spec.get("accent_text"),
            team_id=(spec["ids"][0] if spec["ids"] else None),
            key=normalize_team_name(spec["name"]),
        )
        palettes[palette["key"]] = palette
        for team_id in spec["ids"]:
            by_id[int(team_id)] = palette
        names = [spec["name"], *spec.get("aliases", [])]
        for alias in names:
            by_name[normalize_team_name(alias)] = palette
            by_name[re.sub(r"[^a-z0-9]+", "", (alias or "").lower())] = palette
            # Also index the original club name with FC stripped only.
            stripped = re.sub(r"\b(fc|afc)\b", "", (alias or "").lower())
            by_name[normalize_team_name(stripped)] = palette
    return by_id, by_name, palettes


PALETTES_BY_ID, PALETTES_BY_NAME, PALETTES_BY_KEY = _index_clubs()


def fallback_palette(team_id=None, team_name=None):
    seed = f"{team_id or ''}:{team_name or 'club'}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    hue = int(digest[:2], 16)
    # Keep fallback hues in a dark, readable band.
    bg = _rgb_to_hex((
        12 + (hue % 28),
        16 + ((hue * 3) % 24),
        28 + ((hue * 5) % 36),
    ))
    surface = _mix(bg, "#FFFFFF", 0.14)
    accent = _rgb_to_hex((
        80 + (hue % 140),
        140 + ((hue * 2) % 90),
        190 + ((hue * 4) % 50),
    ))
    highlight = _mix(accent, "#FFFFFF", 0.35)
    return build_palette(
        team_name or "Club",
        bg,
        surface,
        accent,
        highlight,
        team_id=team_id,
        key=f"fallback-{normalize_team_name(team_name) or team_id or 'club'}",
    )


def lookup_palette(team_id=None, team_name=None):
    """Return a club palette, or a smart fallback if the club is unlisted."""
    if team_id not in (None, "", 0, "0"):
        try:
            palette = PALETTES_BY_ID.get(int(team_id))
            if palette:
                result = dict(palette)
                result["team_id"] = int(team_id)
                return result
        except (TypeError, ValueError):
            pass
    if team_name:
        key = normalize_team_name(team_name)
        palette = PALETTES_BY_NAME.get(key)
        if not palette:
            compact = re.sub(r"[^a-z0-9]+", "", team_name.lower())
            palette = PALETTES_BY_NAME.get(compact)
        if not palette:
            # Partial match for names like "Brighton & Hove Albion FC".
            for alias, candidate in PALETTES_BY_NAME.items():
                if alias and (alias in key or key in alias):
                    palette = candidate
                    break
        if palette:
            result = dict(palette)
            if team_id not in (None, "", 0, "0"):
                try:
                    result["team_id"] = int(team_id)
                except (TypeError, ValueError):
                    pass
            return result
        return fallback_palette(team_id=team_id, team_name=team_name)
    return dict(DEFAULT_PALETTE)


def default_palette():
    return dict(DEFAULT_PALETTE)


def light_palette():
    return dict(LIGHT_PALETTE)


def palette_contrast_report(palette):
    """Return contrast ratios used by verification tests."""
    return {
        "text_on_bg": contrast_ratio(palette["text"], palette["bg_main"]),
        "text_on_surface": contrast_ratio(palette["text"], palette["bg_surface"]),
        "muted_on_surface": contrast_ratio(palette["text_muted"], palette["bg_surface"]),
        "accent_text_on_accent": contrast_ratio(palette["accent_text"], palette["accent"]),
        "link_on_surface": contrast_ratio(palette["link"], palette["bg_surface"]),
        "highlight_on_surface": contrast_ratio(palette["highlight"], palette["bg_surface"]),
    }


def listed_followable_palettes():
    """Palettes for every current Premier League and Championship club."""
    names = PREMIER_LEAGUE_TEAMS + CHAMPIONSHIP_TEAMS
    return [lookup_palette(team_name=name) for name in names]


def club_theme_catalog():
    """Every listed club theme, including recently relegated sides."""
    catalog = []
    seen = set()
    for spec in _CLUB_SPECS:
        palette = lookup_palette(
            team_id=(spec["ids"][0] if spec["ids"] else None),
            team_name=spec["name"],
        )
        key = palette["key"]
        if key in seen:
            continue
        seen.add(key)
        team_id = spec["ids"][0] if spec["ids"] else None
        league = "Premier League" if spec["name"] in PREMIER_LEAGUE_TEAMS else (
            "Championship" if spec["name"] in CHAMPIONSHIP_TEAMS else "Club"
        )
        catalog.append({
            "team_id": team_id,
            "team_name": spec["name"],
            "league": league,
            "crest_url": (
                f"https://crests.football-data.org/{int(team_id)}.png" if team_id else ""
            ),
            "palette": palette,
            "followable": spec["name"] in PREMIER_LEAGUE_TEAMS or spec["name"] in CHAMPIONSHIP_TEAMS,
        })
    catalog.sort(key=lambda item: (0 if item["followable"] else 1, item["league"], item["team_name"]))
    return catalog
