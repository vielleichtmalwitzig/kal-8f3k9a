"""E-Ink Google Calendar & Daily Weather renderer (800x480 monochrome PNG)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import hashlib
import json
import os
from pathlib import Path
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


def build_demo_weather(today: date) -> dict[date, DailyWeather]:
    """Create realistic 7-day sample weather data for demo mode."""
    samples = [
        (4.0, 11.0, 20, 14.0, "partly-cloudy-day"),
        (5.0, 12.0, 65, 18.0, "rain"),
        (3.0, 9.0, 10, 9.0, "clear-day"),
        (2.0, 10.0, 5, 8.0, "clear-day"),
        (4.0, 8.0, 80, 22.0, "rain"),
        (1.0, 7.0, 30, 12.0, "cloudy"),
        (0.0, 6.0, 15, 10.0, "partly-cloudy-day"),
    ]
    result: dict[date, DailyWeather] = {}
    for idx, (tmin, tmax, pop, wind, icon_key) in enumerate(samples):
        day = today + timedelta(days=idx)
        desc, icon = BRIGHTSKY_ICON_MAP.get(icon_key, ("Wechselhaft", "partly"))
        result[day] = DailyWeather(day, tmin, tmax, pop, wind, 0, desc, icon)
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


def render_calendar(
    events: list[CalendarEvent],
    weather: dict[date, DailyWeather],
    now: datetime,
    width: int = 800,
    height: int = 480,
    title: str = "Wochenkalender",
    city: str = "",
    hide_past_events: bool = True,
    output_path: Path = Path("calendar.png"),
) -> str:
    """Render an asymmetric 800x480 1-bit monochrome E-Ink calendar + weather image."""
    img = Image.new("1", (width, height), 1)
    draw = ImageDraw.Draw(img)

    font_header = load_font(18, bold=True)
    font_small = load_font(13, bold=False)
    font_small_bold = load_font(13, bold=True)
    font_day_num = load_font(52, bold=True)
    font_day_name = load_font(20, bold=True)
    font_temp_big = load_font(28, bold=True)
    font_section = load_font(14, bold=True)
    font_event = load_font(15, bold=False)
    font_event_bold = load_font(15, bold=True)

    today = now.date()
    tz = now.tzinfo or ZoneInfo("Europe/Berlin")
    kw = today.isocalendar().week

    # --- Header bar ---
    header_h = 40
    draw.rectangle([0, 0, width, header_h], fill=0)
    header_left = f"{MONTHS_DE[today.month - 1]} {today.year}  ·  KW {kw}"
    right_parts = [p for p in [city, title, f"Stand {now.strftime('%H:%M')}"] if p]
    header_right = "  ·  ".join(right_parts)
    draw.text((16, 9), header_left, font=font_header, fill=1)
    rw = draw.textlength(header_right, font=font_small)
    draw.text((width - rw - 16, 12), header_right, font=font_small, fill=1)

    # --- Asymmetric split: Left = Today (39%), Right = 6-Day Grid (61%) ---
    split_x = int(width * 0.39)
    draw.line([(split_x, header_h), (split_x, height)], fill=0, width=2)

    left_pad = 16
    left_max_w = split_x - 2 * left_pad
    y = header_h + 10

    # Big Date
    day_str = f"{today.day:02d}"
    draw.text((left_pad, y), day_str, font=font_day_num, fill=0)
    day_x = left_pad + int(draw.textlength(day_str, font=font_day_num)) + 12
    draw.text((day_x, y + 8), WEEKDAYS_DE[today.weekday()], font=font_day_name, fill=0)
    draw.text((day_x, y + 34), f"{MONTHS_DE[today.month - 1]} {today.year}", font=font_small, fill=0)
    y += 66

    # Detailed Today Weather Box
    today_w = weather.get(today)
    if today_w:
        box_h = 74
        draw.rounded_rectangle([left_pad, y, split_x - left_pad, y + box_h], radius=6, outline=0, width=2)
        draw_weather_icon(draw, today_w.icon, left_pad + 10, y + 10, size=34, fg=0)
        temp_range = f"{round(today_w.temp_max)}° / {round(today_w.temp_min)}°"
        draw.text((left_pad + 54, y + 6), temp_range, font=font_temp_big, fill=0)
        details_1 = truncate_text(draw, today_w.description, font_small_bold, left_max_w - 20)
        details_2 = f"Regen {today_w.precip_prob}%  ·  Wind {round(today_w.wind_max)} km/h"
        draw.text((left_pad + 54, y + 39), details_1, font=font_small_bold, fill=0)
        draw.text((left_pad + 12, y + 54), details_2, font=font_small, fill=0)
        y += box_h + 12
    else:
        draw.line([(left_pad, y), (split_x - left_pad, y)], fill=0, width=1)
        y += 10

    # Today's Events
    draw.text((left_pad, y), "HEUTE", font=font_section, fill=0)
    y += 22

    today_events = events_for_day(events, today, tz, now=now, hide_past=hide_past_events)
    if not today_events:
        draw.text((left_pad, y), "Keine anstehenden Termine", font=font_event, fill=0)
    else:
        for ev in today_events:
            if y > height - 26:
                draw.text((left_pad, y), "+ weitere Termine", font=font_small, fill=0)
                break
            if ev.all_day:
                badge_text = truncate_text(draw, ev.title, font_small_bold, left_max_w - 12)
                draw.rectangle([left_pad, y, split_x - left_pad, y + 22], fill=0)
                draw.text((left_pad + 6, y + 3), badge_text, font=font_small_bold, fill=1)
                y += 27
            else:
                draw.text((left_pad, y), ev.start.strftime("%H:%M"), font=font_event_bold, fill=0)
                text_x = left_pad + 46
                label = truncate_text(draw, ev.title, font_event, split_x - left_pad - text_x)
                draw.text((text_x, y), label, font=font_event, fill=0)
                y += 23

    # --- Right Column: Next 6 Days (2x3 Compact Grid) ---
    right_pad = 14
    right_x0 = split_x + right_pad
    right_w = width - split_x - 2 * right_pad
    col_gap = 14
    col_w = (right_w - col_gap) // 2
    row_h = (height - header_h - 20) // 3

    for idx in range(6):
        day = today + timedelta(days=idx + 1)
        col = idx % 2
        row = idx // 2
        bx = right_x0 + col * (col_w + col_gap)
        by = header_h + 10 + row * row_h

        # Day header bar with compact weather on the right
        day_label = f"{WEEKDAYS_SHORT_DE[day.weekday()]}, {day.day:02d}.{day.month:02d}."
        if idx == 0:
            day_label = f"Morgen · {day_label}"
        draw.rectangle([bx, by, bx + col_w, by + 22], fill=0)
        draw.text((bx + 6, by + 4), day_label, font=font_small_bold, fill=1)

        day_w = weather.get(day)
        if day_w:
            w_str = f"{round(day_w.temp_max)}°/{round(day_w.temp_min)}°"
            if day_w.precip_prob >= 40:
                w_str += f" {day_w.precip_prob}%"
            ww = draw.textlength(w_str, font=font_small)
            draw.text((bx + col_w - ww - 6, by + 4), w_str, font=font_small, fill=1)

        # Compact event list
        ey = by + 28
        day_events = events_for_day(events, day, tz)
        if not day_events:
            draw.text((bx + 2, ey), "– frei –", font=font_small, fill=0)
        else:
            max_lines = 4
            for ev in day_events[:max_lines]:
                prefix = "• " if ev.all_day else f"{ev.start.strftime('%H:%M')} "
                line = truncate_text(draw, prefix + ev.title, font_small, col_w - 4)
                draw.text((bx + 2, ey), line, font=font_small, fill=0)
                ey += 19
            if len(day_events) > max_lines:
                draw.text((bx + 2, ey), f"+ {len(day_events) - max_lines} weitere", font=font_small, fill=0)

        if row < 2:
            draw.line([(bx, by + row_h - 6), (bx + col_w, by + row_h - 6)], fill=0, width=1)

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

    img_hash = render_calendar(
        events,
        weather,
        now,
        width=width,
        height=height,
        title=title,
        city=city,
        hide_past_events=hide_past,
        output_path=output,
    )
    changed = update_status_file(Path("status.json"), img_hash, now, refresh_hour)
    if args.byos_dir:
        write_byos_bundle(args.byos_dir, args.base_url, output, int(now.timestamp()))
    state_label = "CHANGED" if changed else "UNCHANGED"
    print(f"[{mode}/{state_label}] Kalender gerendert -> {output.resolve()} ({len(events)} Termine)")


if __name__ == "__main__":
    main()
