# E-Ink Google Kalender & Wetter (800×480)

Rendert deinen Google Kalender (über die private `.ics`-Adresse) plus tägliche Wetterdaten (über Bright Sky / Deutscher Wetterdienst, ohne API-Key) als hochkontrastreiches **1-Bit-Schwarz-Weiß-PNG (`800 × 480` px)** für E-Ink-Displays (z. B. TRMNL 7.5" / ESP32-S3).

## Features
* **Asymmetrisches Layout:** Links Fokus auf **Heute** inkl. ausführlichem Wetterblock (Icon, Min/Max, Beschreibung, Regenwahrscheinlichkeit, Wind) und Terminliste; rechts die nächsten **6 Tage** kompakt mit Tageswetter.
* **Fixiertes Tageswetter (ab 06:00 Uhr):** Das Wetter wird einmal täglich um `refresh_hour` (Standard: `6` Uhr) in `weather_cache.json` gecacht und bleibt bis zum nächsten Morgen stabil.
* **Anti-Ghosting & Akku-Schutz (`status.json`):** Speichert einen Bild-Hash (`changed`) und setzt einmal täglich ab 06:00 Uhr `force_full_refresh: true`, damit der ESP32 das Display sauber komplett zurücksetzt.

## Schnellstart (Demo-Vorschau testen)

```powershell
.\.venv\Scripts\python.exe render_calendar.py --demo
```

## Mit deinem Google Kalender & Standort verbinden

1. Kopiere `config.example.json` nach `config.json`.
2. Trage deinen `.ics`-Link unter `ical_urls` ein und passe unter `weather` deine Stadt sowie `latitude` / `longitude` an.
3. Ausführen:

```powershell
.\.venv\Scripts\python.exe render_calendar.py
```

Mit `--refresh-weather` lässt sich der Tages-Wettercache bei Bedarf manuell neu laden.
