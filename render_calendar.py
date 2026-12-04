"""E-Ink Google Calendar & Daily Weather renderer (800x480 monochrome PNG)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import hashlib
import json
import os
from pathlib import Path
import textwrap
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

import holidays
import icalendar
from PIL import Image, ImageDraw, ImageFont
import recurring_ical_events
import requests


WEEKDAYS_DE = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
WEEKDAYS_SHORT_DE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
MONTHS_DE = [
    "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember",
]

# Bright Sky (DWD) icon/condition mapping to German descriptions & E-Ink icons
BRIGHTSKY_ICON_MAP: dict[str, tuple[str, str]] = {
    "clear-day": ("Klar & sonnig", "sun"),
    "clear-night": ("Klar", "sun"),
    "partly-cloudy-day": ("Leicht bewölkt", "partly"),
    "partly-cloudy-night": ("Leicht bewölkt", "partly"),
    "cloudy": ("Bedeckt", "cloud"),
    "fog": ("Neblig", "fog"),
    "wind": ("Windig", "cloud"),
    "rain": ("Regen", "rain"),
    "sleet": ("Schneeregen", "rain"),
    "snow": ("Schneefall", "snow"),
    "hail": ("Hagel", "storm"),
    "thunderstorm": ("Gewitter", "storm"),
}

ICON_PRIORITY = [
    "thunderstorm", "hail", "snow", "sleet", "rain", "fog", "wind",
    "cloudy", "partly-cloudy-day", "clear-day", "partly-cloudy-night", "clear-night",
]


@dataclass(frozen=True)
class CalendarEvent:
    title: str
    start: datetime
    end: datetime
    all_day: bool
    location: str = ""


@dataclass(frozen=True)
class DailyWeather:
    day: date
    temp_min: float
    temp_max: float
    precip_prob: int
    wind_max: float
    code: int
    description: str
    icon: str
    rain_window: str = "Kein Regen heute"
    hourly_temps: tuple[tuple[int, float], ...] = ()
    hourly_rain: tuple[tuple[int, float, int], ...] = ()


def load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load a crisp sans-serif font across Windows and Linux."""
    candidates = (
        [
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def normalize_dt(value: date | datetime, tz: ZoneInfo) -> tuple[datetime, bool]:
    """Convert a date or datetime from iCal into a timezone-aware datetime."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=tz), False
        return value.astimezone(tz), False
    return datetime.combine(value, time.min, tzinfo=tz), True


def fetch_events(ical_urls: list[str], start_day: date, days: int, tz: ZoneInfo) -> list[CalendarEvent]:
    """Fetch and expand events from one or more iCal (.ics) URLs."""
    range_start = datetime.combine(start_day, time.min, tzinfo=tz)
    range_end = range_start + timedelta(days=days)
    events: list[CalendarEvent] = []

    for url in ical_urls:
        response = requests.get(url.strip(), timeout=20)
        response.raise_for_status()
        cal = icalendar.Calendar.from_ical(response.content)
        expanded = recurring_ical_events.of(cal).between(range_start, range_end)

        for component in expanded:
            if component.name != "VEVENT":
                continue
            summary = str(component.get("SUMMARY", "(Ohne Titel)")).strip()
            location = str(component.get("LOCATION", "")).strip()
            dtstart_raw = component.get("DTSTART").dt
            dtend_prop = component.get("DTEND")
            dtend_raw = dtend_prop.dt if dtend_prop else dtstart_raw

            start_dt, all_day = normalize_dt(dtstart_raw, tz)
            end_dt, _ = normalize_dt(dtend_raw, tz)
            events.append(CalendarEvent(summary, start_dt, end_dt, all_day, location))

    events.sort(key=lambda e: (e.start, not e.all_day, e.title.lower()))
    return events


FALLBACK_QUOTES = [
    "Der Weg ist das Ziel. – Konfuzius",
    "Jeder Tag ist ein neuer Anfang.",
    "Wer aufhört, besser zu werden, hat aufgehört, gut zu sein. – Philip Rosenthal",
    "Glück ist das Einzige, das sich verdoppelt, wenn man es teilt. – Albert Schweitzer",
]


def fetch_daily_quote(today: date, cache_path: Path) -> str:
    """Fetch one German quote of the day from zitat-service.de and cache it per date."""
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("date") == today.isoformat() and cached.get("quote"):
                return str(cached["quote"])
        except (json.JSONDecodeError, KeyError):
            pass

    for _ in range(3):
        try:
            resp = requests.get(
                "https://api.zitat-service.de/v1/quote?language=de",
                timeout=8,
            )
            resp.raise_for_status()
            data = resp.json()
            q = str(data.get("quote", "")).strip()
            author = str(data.get("authorName", "")).strip()
            if q and len(q) <= 135:
                full = f"„{q}“ – {author}" if author else f"„{q}“"
                cache_path.write_text(
                    json.dumps({"date": today.isoformat(), "quote": full}, ensure_ascii=False),
                    encoding="utf-8",
                )
                return full
        except Exception:
            break

    return FALLBACK_QUOTES[today.toordinal() % len(FALLBACK_QUOTES)]


def fetch_special_day(today: date, cache_path: Path) -> str:
    """Fetch today's unofficial/curious day name from kuriose-feiertage.de RSS feed."""
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("date") == today.isoformat() and cached.get("title"):
                return str(cached["title"])
        except (json.JSONDecodeError, KeyError):
            pass

    date_token = f"{today.day}. {MONTHS_DE[today.month - 1]}"
    try:
        resp = requests.get(
            "https://www.kuriose-feiertage.de/feed/",
            headers={"User-Agent": "eink-kalender/1.0"},
            timeout=10,
        )
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        titles = [item.findtext("title", "").strip() for item in root.findall(".//item")]
        chosen = next((t for t in titles if date_token in t), titles[0] if titles else "")
        for sep in (" – ", " - ", " oder: ", f" am {date_token}"):
            if sep in chosen:
                chosen = chosen.split(sep, 1)[0].strip()
        if chosen:
            cache_path.write_text(
                json.dumps({"date": today.isoformat(), "title": chosen}, ensure_ascii=False),
                encoding="utf-8",
            )
        return chosen
    except Exception:
        return ""


def build_holiday_events(start_day: date, days: int, tz: ZoneInfo, subdiv: str | None) -> list[CalendarEvent]:
    """Return official German public holidays (e.g. NRW = 'NW') within the display range."""
    if not subdiv:
        return []
    years = sorted({(start_day + timedelta(days=i)).year for i in range(days + 1)})
    de_holidays = holidays.country_holidays("DE", subdiv=subdiv, years=years, language="de")
    result: list[CalendarEvent] = []
    for offset in range(days):
        day = start_day + timedelta(days=offset)
        name = de_holidays.get(day)
        if name:
            dt_start = datetime.combine(day, time.min, tzinfo=tz)
            result.append(CalendarEvent(f"★ {name}", dt_start, dt_start + timedelta(days=1), True))
    return result


def build_demo_events(today: date, tz: ZoneInfo) -> list[CalendarEvent]:
    """Create realistic sample events for previewing the E-Ink layout."""
    def dt(offset_days: int, hour: int, minute: int = 0) -> datetime:
        return datetime.combine(today + timedelta(days=offset_days), time(hour, minute), tzinfo=tz)

    return [
        CalendarEvent("Müllabfuhr (Gelber Sack)", dt(0, 0), dt(1, 0), True),
        CalendarEvent("Daily Standup", dt(0, 9, 30), dt(0, 10, 0), False),
        CalendarEvent("Zahnarzt Dr. Weber", dt(0, 14, 15), dt(0, 15, 0), False),
        CalendarEvent("Sport / Laufen im Park", dt(0, 18, 30), dt(0, 19, 30), False),
        CalendarEvent("Paket abholen (DHL)", dt(1, 10, 0), dt(1, 10, 30), False),
        CalendarEvent("Abendessen mit Freunden", dt(1, 19, 30), dt(1, 22, 0), False),
        CalendarEvent("Homeoffice", dt(2, 0), dt(3, 0), True),
        CalendarEvent("Projekt-Review", dt(2, 11, 0), dt(2, 12, 0), False),
        CalendarEvent("Wocheneinkauf", dt(2, 17, 0), dt(2, 18, 0), False),
        CalendarEvent("Ausflug / Wandern", dt(3, 10, 0), dt(3, 16, 0), False),
        CalendarEvent("Familienbrunch", dt(4, 10, 30), dt(4, 13, 0), False),
        CalendarEvent("Zahnreinigung", dt(5, 8, 45), dt(5, 9, 30), False),
        CalendarEvent("Steuerunterlagen sortieren", dt(6, 16, 0), dt(6, 17, 30), False),
    ]


def format_rain_window(hourly_rain: list[tuple[int, float, int]], max_prob: int) -> str:
    """Summarize hours with likely rain into a concise German time window."""
    wet_hours = sorted({h for h, mm, prob in hourly_rain if mm >= 0.1 or prob >= 45})
    if not wet_hours:
        return "Kein Regen heute" if max_prob < 35 else f"Regen {max_prob}% (leicht)"
    if len(wet_hours) >= 12:
        return "Öfter Regen heute"

    ranges: list[tuple[int, int]] = []
    start = prev = wet_hours[0]
    for h in wet_hours[1:]:
        if h == prev + 1:
            prev = h
        else:
            ranges.append((start, prev + 1))
            start = prev = h
    ranges.append((start, prev + 1))
    parts = [f"{s:02d}–{min(e, 24):02d}" for s, e in ranges[:2]]
    return "Regen ca. " + " & ".join(parts) + " Uhr"


def build_demo_weather(today: date) -> dict[date, DailyWeather]:
    """Create realistic 7-day sample weather data for demo mode."""
    samples = [
        (4.0, 11.0, 65, 14.0, "partly-cloudy-day"),
        (5.0, 12.0, 65, 18.0, "rain"),
        (3.0, 9.0, 10, 9.0, "clear-day"),
        (2.0, 10.0, 5, 8.0, "clear-day"),
        (4.0, 8.0, 80, 22.0, "rain"),
        (1.0, 7.0, 30, 12.0, "cloudy"),
        (0.0, 6.0, 15, 10.0, "partly-cloudy-day"),
    ]
    demo_temps = tuple((h, 4.0 + 7.0 * max(0.0, 1.0 - abs(h - 14) / 10.0)) for h in range(24))
    demo_rain = tuple((h, 0.4 if 14 <= h <= 16 else 0.0, 65 if 14 <= h <= 16 else 10) for h in range(24))
    result: dict[date, DailyWeather] = {}
    for idx, (tmin, tmax, pop, wind, icon_key) in enumerate(samples):
        day = today + timedelta(days=idx)
        desc, icon = BRIGHTSKY_ICON_MAP.get(icon_key, ("Wechselhaft", "partly"))
        h_temps = demo_temps if idx == 0 else ()
        h_rain = demo_rain if idx == 0 else ()
        rw = format_rain_window(list(h_rain), pop) if idx == 0 else ""
        result[day] = DailyWeather(day, tmin, tmax, pop, wind, 0, desc, icon, rw, h_temps, h_rain)
    return result


def weather_cache_is_valid(cache_data: dict, now: datetime, refresh_hour: int) -> bool:
    """Keep daily weather fixed from 06:00 until 06:00 the next morning."""
    fetched_raw = cache_data.get("fetched_at")
    if not fetched_raw or cache_data.get("provider") != "brightsky":
        return False
    fetched_at = datetime.fromisoformat(fetched_raw)
    tz = now.tzinfo or ZoneInfo("Europe/Berlin")
    cycle_start = datetime.combine(now.date(), time(refresh_hour, 0), tzinfo=tz)
    if now < cycle_start:
        cycle_start -= timedelta(days=1)
    return fetched_at >= cycle_start


def fetch_daily_weather(
    lat: float,
    lon: float,
    now: datetime,
    cache_path: Path,
    refresh_hour: int = 6,
    force_refresh: bool = False,
) -> dict[date, DailyWeather]:
    """Fetch 7-day DWD forecast from Bright Sky once per day (anchored at refresh_hour)."""
    tz = now.tzinfo or ZoneInfo("Europe/Berlin")
    if not force_refresh and cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if weather_cache_is_valid(cached, now, refresh_hour):
                return parse_brightsky(cached["payload"], tz)
        except (json.JSONDecodeError, KeyError, ValueError):
            pass

    url = "https://api.brightsky.dev/weather"
    params = {
        "lat": lat,
        "lon": lon,
        "date": now.date().isoformat(),
        "last_date": (now.date() + timedelta(days=7)).isoformat(),
        "tz": str(tz),
    }
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()
    payload = resp.json()

    cache_path.write_text(
        json.dumps(
            {"provider": "brightsky", "fetched_at": now.isoformat(), "payload": payload},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return parse_brightsky(payload, tz)


def parse_brightsky(payload: dict, tz: ZoneInfo) -> dict[date, DailyWeather]:
    """Aggregate hourly Bright Sky (DWD) records into daily summaries."""
    grouped: dict[date, list[dict]] = {}
    for entry in payload.get("weather", []):
        ts_raw = entry.get("timestamp")
        if not ts_raw:
            continue
        dt = datetime.fromisoformat(ts_raw).astimezone(tz)
        grouped.setdefault(dt.date(), []).append(entry)

    result: dict[date, DailyWeather] = {}
    for day, entries in sorted(grouped.items()):
        temps = [float(e["temperature"]) for e in entries if e.get("temperature") is not None]
        if not temps:
            continue
        winds = [float(e["wind_speed"]) for e in entries if e.get("wind_speed") is not None]
        probs = [
            int(e.get("precipitation_probability") or e.get("precipitation_probability_6h") or 0)
            for e in entries
        ]
        precip_mm = sum(float(e.get("precipitation") or 0.0) for e in entries)
        max_prob = max(probs) if probs else 0
        if max_prob == 0 and precip_mm >= 0.2:
            max_prob = 70

        hourly_temps: list[tuple[int, float]] = []
        hourly_rain: list[tuple[int, float, int]] = []
        for e in entries:
            h = datetime.fromisoformat(e["timestamp"]).astimezone(tz).hour
            if e.get("temperature") is not None:
                hourly_temps.append((h, float(e["temperature"])))
            mm = float(e.get("precipitation") or 0.0)
            prob = int(e.get("precipitation_probability") or e.get("precipitation_probability_6h") or 0)
            hourly_rain.append((h, mm, prob))

        daytime_icons = [
            e.get("icon")
            for e in entries
            if e.get("icon") and 8 <= datetime.fromisoformat(e["timestamp"]).astimezone(tz).hour <= 20
        ]
        icons = daytime_icons or [e.get("icon") for e in entries if e.get("icon")]
        chosen_icon = next((p for p in ICON_PRIORITY if p in icons), "partly-cloudy-day")
        desc, icon = BRIGHTSKY_ICON_MAP.get(chosen_icon, ("Wechselhaft", "partly"))

        result[day] = DailyWeather(
            day=day,
            temp_min=min(temps),
            temp_max=max(temps),
            precip_prob=max_prob,
            wind_max=max(winds) if winds else 0.0,
            code=0,
            description=desc,
            icon=icon,
            rain_window=format_rain_window(hourly_rain, max_prob),
            hourly_temps=tuple(sorted(hourly_temps)),
            hourly_rain=tuple(sorted(hourly_rain)),
        )
    return result


def draw_weather_icon(draw: ImageDraw.ImageDraw, icon: str, x: int, y: int, size: int = 34, fg: int = 0) -> None:
    """Draw a crisp 1-bit vector weather icon at (x, y) inside a size x size box."""
    cx = x + size // 2
    cy = y + size // 2
    if icon == "sun":
        r = size // 4
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fg)
        for dx, dy in [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1)]:
            r1 = r + 3
            r2 = size // 2 - 2
            draw.line([(cx + dx * r1 // (2 if dx and dy else 1), cy + dy * r1 // (2 if dx and dy else 1)),
                       (cx + dx * r2 // (2 if dx and dy else 1), cy + dy * r2 // (2 if dx and dy else 1))], fill=fg, width=2)
    elif icon == "partly":
        r = size // 5
        draw.ellipse([x + 4, y + 4, x + 4 + 2 * r, y + 4 + 2 * r], outline=fg, width=2)
        draw.rounded_rectangle([x + 6, cy, x + size - 3, y + size - 6], radius=6, fill=fg)
    elif icon in ("cloud", "fog"):
        draw.rounded_rectangle([x + 4, cy - 4, x + size - 4, y + size - 8], radius=7, fill=fg)
        draw.ellipse([x + 8, cy - 11, x + 22, cy + 3], fill=fg)
        if icon == "fog":
            draw.line([(x + 6, y + size - 3), (x + size - 6, y + size - 3)], fill=fg, width=2)
    elif icon in ("rain", "storm"):
        draw.rounded_rectangle([x + 4, y + 5, x + size - 4, cy + 2], radius=6, fill=fg)
        draw.ellipse([x + 8, y + 1, x + 21, y + 14], fill=fg)
        for rx in (x + 9, x + 17, x + 25):
            draw.line([(rx, cy + 5), (rx - 3, y + size - 3)], fill=fg, width=2)
    elif icon == "snow":
        draw.rounded_rectangle([x + 4, y + 5, x + size - 4, cy + 2], radius=6, fill=fg)
        for sx in (x + 10, x + 18, x + 26):
            draw.ellipse([sx - 2, cy + 6, sx + 2, cy + 10], fill=fg)


def truncate_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> str:
    """Truncate text with an ellipsis so it fits cleanly into max_width pixels."""
    if draw.textlength(text, font=font) <= max_width:
        return text
    trimmed = text
    while trimmed and draw.textlength(trimmed + "…", font=font) > max_width:
        trimmed = trimmed[:-1]
    return (trimmed.rstrip() + "…") if trimmed else "…"


def events_for_day(events: list[CalendarEvent], day: date, tz: ZoneInfo, now: datetime | None = None, hide_past: bool = False) -> list[CalendarEvent]:
    """Return all events overlapping the given local calendar day."""
    day_start = datetime.combine(day, time.min, tzinfo=tz)
    day_end = day_start + timedelta(days=1)
    result = [ev for ev in events if ev.start < day_end and ev.end > day_start]
    if hide_past and now is not None and day == now.date():
        result = [ev for ev in result if ev.all_day or ev.end > now]
    return result


def draw_hourly_chart(
    draw: ImageDraw.ImageDraw,
    tw: DailyWeather,
    x: int,
    y: int,
    w: int,
    h: int,
    font_tiny: ImageFont.ImageFont,
) -> None:
    """Draw a compact 24h temperature line + rain bars inside the left card."""
    draw.line([(x, y), (x + w, y)], fill=0, width=1)
    draw.text((x, y + 4), "24H TEMPERATUR & REGEN", font=font_tiny, fill=0)
    if not tw.hourly_temps:
        return

    plot_x = x + 4
    plot_y = y + 22
    plot_w = w - 8
    plot_h = h - 38

    rain_map = {hr: (mm, prob) for hr, mm, prob in tw.hourly_rain}
    bar_w = max(2, plot_w // 24 - 2)
    for hr in range(24):
        mm, prob = rain_map.get(hr, (0.0, 0))
        if mm >= 0.1 or prob >= 40:
            strength = min(1.0, max(prob / 100.0, mm / 2.0))
            bh = max(4, int(plot_h * 0.65 * strength))
            bx = plot_x + int(hr * plot_w / 23) - bar_w // 2
            draw.rectangle([bx, plot_y + plot_h - bh, bx + bar_w, plot_y + plot_h], fill=0)

    t_vals = [t for _, t in tw.hourly_temps]
    t_lo = min(t_vals)
    t_hi = max(t_vals)
    span = max(1.0, t_hi - t_lo)
    pts = []
    for hr, temp in tw.hourly_temps:
        px = plot_x + int(hr * plot_w / 23)
        py = plot_y + plot_h - int(((temp - t_lo) / span) * (plot_h - 6)) - 3
        pts.append((px, py))
    if len(pts) >= 2:
        draw.line(pts, fill=0, width=2)

    draw.line([(plot_x, plot_y + plot_h), (plot_x + plot_w, plot_y + plot_h)], fill=0, width=1)
    for label_hr in (0, 6, 12, 18, 24):
        lx = plot_x + int(min(label_hr, 23) * plot_w / 23)
        lbl = f"{label_hr:02d}"
        lw = draw.textlength(lbl, font=font_tiny)
        tx = min(max(plot_x, lx - lw // 2), plot_x + plot_w - lw)
        draw.text((tx, plot_y + plot_h + 2), lbl, font=font_tiny, fill=0)


def render_calendar(
    events: list[CalendarEvent],
    weather: dict[date, DailyWeather],
    now: datetime,
    width: int = 800,
    height: int = 480,
    title: str = "Wochenkalender",
    city: str = "",
    hide_past_events: bool = True,
    special_day: str = "",
    daily_quote: str = "",
    output_path: Path = Path("calendar.png"),
) -> str:
    """Render Dashboard-style (Vorschlag 2) 800x480 1-bit monochrome E-Ink image."""
    img = Image.new("1", (width, height), 1)
    draw = ImageDraw.Draw(img)

    font_header = load_font(17, bold=True)
    font_small = load_font(13, bold=False)
    font_small_bold = load_font(13, bold=True)
    font_temp_big = load_font(46, bold=True)
    font_med = load_font(20, bold=True)
    font_event = load_font(15, bold=False)

    today = now.date()
    tz = now.tzinfo or ZoneInfo("Europe/Berlin")
    kw = today.isocalendar().week

    # --- Top bar ---
    header_h = 38
    draw.rectangle([0, 0, width, header_h], fill=0)
    header_left = f"{WEEKDAYS_DE[today.weekday()]}, {today.day:02d}. {MONTHS_DE[today.month - 1]} {today.year}"
    right_parts = [p for p in [city, f"KW {kw}", now.strftime("%H:%M")] if p]
    header_right = "  ·  ".join(right_parts)
    draw.text((16, 9), header_left, font=font_header, fill=1)
    rw = draw.textlength(header_right, font=font_small)
    draw.text((width - rw - 16, 11), header_right, font=font_small, fill=1)

    # --- Top highlight banner: Next upcoming event ---
    banner_y = 48
    draw.rounded_rectangle([16, banner_y, width - 16, banner_y + 40], radius=6, outline=0, width=2)
    badge_text = "NÄCHSTER TERMIN"
    badge_w = int(draw.textlength(badge_text, font=font_small_bold)) + 16
    draw.rectangle([22, banner_y + 6, 22 + badge_w, banner_y + 34], fill=0)
    draw.text((30, banner_y + 12), badge_text, font=font_small_bold, fill=1)
    msg_x = 22 + badge_w + 12

    upcoming = [ev for ev in events if ev.end > now and (not ev.all_day or ev.start.date() >= today)]
    if upcoming:
        nxt = upcoming[0]
        delta_days = (nxt.start.date() - today).days
        when = "Heute" if delta_days <= 0 else ("Morgen" if delta_days == 1 else f"in {delta_days} Tagen")
        when_time = "ganztägig" if nxt.all_day else nxt.start.strftime("%H:%M")
        msg = f"{when} ({when_time}):  {nxt.title}"
        draw.text((msg_x, banner_y + 10), truncate_text(draw, msg, font_med, width - msg_x - 24), font=font_med, fill=0)
    else:
        draw.text((msg_x, banner_y + 11), "Keine anstehenden Termine in den nächsten 7 Tagen", font=font_event, fill=0)

    # --- Left card: Weather + Today + Special Day + Quote + 24h Curve ---
    lx, ly, lw, lh = 16, 100, 350, height - 116
    draw.rounded_rectangle([lx, ly, lx + lw, ly + lh], radius=8, outline=0, width=2)
    tw = weather.get(today)
    if tw:
        draw_weather_icon(draw, tw.icon, lx + 16, ly + 14, size=44, fg=0)
        draw.text((lx + 72, ly + 10), f"{round(tw.temp_max)}°", font=font_temp_big, fill=0)
        meta_x = lx + 146
        meta_w = lx + lw - meta_x - 12
        draw.text((meta_x, ly + 16), truncate_text(draw, f"Min {round(tw.temp_min)}° · Wind {round(tw.wind_max)} km/h", font_small_bold, meta_w), font=font_small_bold, fill=0)
        draw.text((meta_x, ly + 36), truncate_text(draw, tw.rain_window, font_small, meta_w), font=font_small, fill=0)
        day_weather_line = f"{tw.description} · Regen heute {tw.precip_prob}%"
        draw.text((lx + 16, ly + 68), truncate_text(draw, day_weather_line, font_small_bold, lw - 32), font=font_small_bold, fill=0)

    draw.line([(lx + 14, ly + 92), (lx + lw - 14, ly + 92)], fill=0, width=1)
    draw.text((lx + 16, ly + 100), "HEUTE", font=font_small_bold, fill=0)

    chart_h = 70
    chart_y = ly + lh - chart_h - 6
    quote_lines = textwrap.wrap(daily_quote, width=48)[:3] if daily_quote else []
    quote_h = (len(quote_lines) * 16 + 8) if quote_lines else 0
    special_h = 20 if special_day else 0
    footer_top = chart_y - quote_h - special_h - 6

    ey = ly + 122
    today_events = events_for_day(events, today, tz, now=now, hide_past=hide_past_events)
    for ev in today_events[:4]:
        if ey > footer_top - 22:
            break
        line = f"+ {ev.title}" if ev.all_day else f"{ev.start.strftime('%H:%M')}  {ev.title}"
        draw.text((lx + 16, ey), truncate_text(draw, line, font_event, lw - 32), font=font_event, fill=0)
        ey += 22

    fy = footer_top
    if special_day or quote_lines:
        draw.line([(lx + 14, fy - 4), (lx + lw - 14, fy - 4)], fill=0, width=1)
    if special_day:
        draw.text((lx + 16, fy), truncate_text(draw, f"Tag: {special_day}", font_small_bold, lw - 32), font=font_small_bold, fill=0)
        fy += special_h
    for q_line in quote_lines:
        draw.text((lx + 16, fy), truncate_text(draw, q_line, font_small, lw - 32), font=font_small, fill=0)
        fy += 16

    if tw:
        draw_hourly_chart(draw, tw, lx + 14, chart_y, lw - 28, chart_h, load_font(11, bold=True))

    # --- Right 6 cards (2x3 compressed) ---
    rx0, ry0 = 378, 100
    card_w = (width - rx0 - 16 - 10) // 2
    card_h = (lh - 20) // 3
    for idx in range(6):
        day = today + timedelta(days=idx + 1)
        col, row = idx % 2, idx // 2
        cx = rx0 + col * (card_w + 10)
        cy = ry0 + row * (card_h + 10)
        draw.rounded_rectangle([cx, cy, cx + card_w, cy + card_h], radius=6, outline=0, width=1)
        draw.rectangle([cx, cy, cx + card_w, cy + 24], fill=0)
        lbl = f"{'Morgen · ' if idx == 0 else ''}{WEEKDAYS_SHORT_DE[day.weekday()]}, {day.day:02d}.{day.month:02d}."
        draw.text((cx + 8, cy + 5), lbl, font=font_small_bold, fill=1)

        dw = weather.get(day)
        if dw:
            wt = f"{round(dw.temp_max)}°/{round(dw.temp_min)}°"
            draw.text((cx + card_w - draw.textlength(wt, font=font_small_bold) - 8, cy + 5), wt, font=font_small_bold, fill=1)

        dey = cy + 30
        devs = events_for_day(events, day, tz)
        for ev in devs[:3]:
            t = f"+ {ev.title}" if ev.all_day else f"{ev.start.strftime('%H:%M')} {ev.title}"
            draw.text((cx + 8, dey), truncate_text(draw, t, font_small, card_w - 16), font=font_small, fill=0)
            dey += 20

    img.save(output_path)
    return hashlib.sha256(img.tobytes()).hexdigest()


def update_status_file(status_path: Path, image_hash: str, now: datetime, refresh_hour: int) -> bool:
    """Track image hash changes and flag daily morning full refresh for anti-ghosting."""
    prev = {}
    if status_path.exists():
        try:
            prev = json.loads(status_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            prev = {}

    changed = prev.get("hash") != image_hash
    last_full_date = prev.get("last_full_refresh_date")
    force_full_refresh = (now.hour >= refresh_hour) and (last_full_date != now.date().isoformat())

    new_status = {
        "hash": image_hash,
        "changed": changed,
        "force_full_refresh": force_full_refresh,
        "last_full_refresh_date": now.date().isoformat() if force_full_refresh else last_full_date,
        "updated_at": now.isoformat(),
    }
    status_path.write_text(json.dumps(new_status, ensure_ascii=False, indent=2), encoding="utf-8")
    return changed


def load_config(config_path: Path) -> dict:
    if config_path.exists():
        with config_path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    return {}


def write_byos_bundle(byos_dir: Path, base_url: str, img_source: Path, timestamp: int) -> None:
    """Write static TRMNL BYOS endpoints (api/setup, api/display, calendar.png) for GitHub Pages."""
    byos_dir.mkdir(parents=True, exist_ok=True)
    clean_base = base_url.rstrip("/")
    target_png = byos_dir / "calendar.png"
    if img_source.resolve() != target_png.resolve():
        target_png.write_bytes(img_source.read_bytes())

    image_url = f"{clean_base}/calendar.png?t={timestamp}" if clean_base else f"calendar.png?t={timestamp}"
    setup_payload = json.dumps(
        {
            "status": 200,
            "api_key": "byos-cloud-key",
            "friendly_id": "KALENDER",
            "image_url": image_url,
            "message": "Verbunden mit Cloud-Kalender",
        },
        ensure_ascii=False,
    )
    display_payload = json.dumps(
        {
            "status": 0,
            "image_url": image_url,
            "filename": f"calendar-{timestamp}.png",
            "refresh_rate": 1800,
            "reset_firmware": False,
            "update_firmware": False,
        },
        ensure_ascii=False,
    )

    api_dir = byos_dir / "api"
    api_dir.mkdir(parents=True, exist_ok=True)
    (api_dir / "setup").write_text(setup_payload, encoding="utf-8")
    (api_dir / "display").write_text(display_payload, encoding="utf-8")
    (byos_dir / ".nojekyll").write_text("", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Render Google Calendar (.ics) + daily weather to an 800x480 E-Ink PNG.")
    parser.add_argument("--config", type=Path, default=Path("config.json"), help="Path to config.json")
    parser.add_argument("--demo", action="store_true", help="Render with sample events & weather")
    parser.add_argument("--refresh-weather", action="store_true", help="Force refresh of daily weather cache")
    parser.add_argument("--output", type=Path, default=None, help="Override output PNG path")
    parser.add_argument("--byos-dir", type=Path, default=None, help="Optional folder for static TRMNL BYOS files (GitHub Pages)")
    parser.add_argument("--base-url", type=str, default="", help="Public base URL for --byos-dir (e.g. https://user.github.io/repo)")
    args = parser.parse_args()

    cfg = load_config(args.config)
    tz = ZoneInfo(cfg.get("timezone", "Europe/Berlin"))
    now = datetime.now(tz)

    width = int(cfg.get("width", 800))
    height = int(cfg.get("height", 480))
    days = int(cfg.get("days", 7))
    title = cfg.get("title", "Wochenkalender")
    hide_past = bool(cfg.get("hide_past_events", True))
    holiday_state = cfg.get("holiday_state", "NW")
    output = args.output or Path(cfg.get("output", "calendar.png"))

    weather_cfg = cfg.get("weather", {})
    city = weather_cfg.get("city", "Berlin")
    refresh_hour = int(weather_cfg.get("refresh_hour", 6))

    env_urls = [u for u in os.getenv("ICAL_URLS", "").split(",") if u.strip()]
    ical_urls = env_urls or cfg.get("ical_urls", [])

    use_demo = args.demo or not ical_urls or any("DEINE_KALENDER_ID" in u for u in ical_urls)
    if use_demo:
        events = build_demo_events(now.date(), tz) + build_holiday_events(now.date(), days, tz, holiday_state)
        weather = build_demo_weather(now.date())
        mode = "DEMO"
    else:
        events = fetch_events(ical_urls, now.date(), days, tz) + build_holiday_events(now.date(), days, tz, holiday_state)
        events.sort(key=lambda e: (e.start, not e.all_day, e.title.lower()))
        weather = (
            fetch_daily_weather(
                float(weather_cfg.get("latitude", 52.52)),
                float(weather_cfg.get("longitude", 13.405)),
                now,
                Path("weather_cache.json"),
                refresh_hour=refresh_hour,
                force_refresh=args.refresh_weather,
            )
            if weather_cfg.get("enabled", True)
            else {}
        )
        mode = "LIVE"

    special_day = fetch_special_day(now.date(), Path("special_day_cache.json"))
    daily_quote = fetch_daily_quote(now.date(), Path("quote_cache.json"))
    img_hash = render_calendar(
        events,
        weather,
        now,
        width=width,
        height=height,
        title=title,
        city=city,
        hide_past_events=hide_past,
        special_day=special_day,
        daily_quote=daily_quote,
        output_path=output,
    )
    changed = update_status_file(Path("status.json"), img_hash, now, refresh_hour)
    if args.byos_dir:
        write_byos_bundle(args.byos_dir, args.base_url, output, int(now.timestamp()))
    state_label = "CHANGED" if changed else "UNCHANGED"
    print(f"[{mode}/{state_label}] Kalender gerendert -> {output.resolve()} ({len(events)} Termine)")


if __name__ == "__main__":
    main()
