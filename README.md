# BVG / VBB Departure Tracker

A CircuitPython departure board for Berlin public transport. It pulls live
departures for two stops, works out the "minutes until departure" for each, and
shows them on an LED matrix panel — cycling through stations and pages like the
displays you see on real platforms.

**Repository:** [github.com/BerryBase/bvg_abfahrtstafel](https://github.com/BerryBase/bvg_abfahrtstafel)

---

## What the program does

On boot, `code.py`:

1. Connects to Wi-Fi using the credentials in `settings.toml`.
2. Connects to a DS3231 real-time clock (RTC) over I²C for accurate local time.
3. Fetches upcoming departures for each configured station from the VBB HAFAS API.
4. Syncs its clock from the API's server time on every fetch.
5. Renders the result on the LED matrix, then loops forever:
   - shows a **station name splash** for a few seconds,
   - then **pages through the departures** (3 rows per page),
   - moves on to the next station, and repeats.
   - refreshes the data from the API every 60 seconds.

Each departure row shows: **line number** (colour-coded), **direction**, and
**minutes until departure** (right-aligned, e.g. `7 min`).

The two stations currently configured are:

| Station | Stop ID | Shown from | Window |
| --- | --- | --- | --- |
| S Adlershof | `900193002` | now + 10 min | 15 min |
| Wilhelm-Ostwald-Straße | `900194014` | now + 1 min | 30 min |

---

## Hardware / Display

- **Board:** Raspberry Pi Pico 2 W (RP2350A), running **Adafruit CircuitPython 10.1.4**.
- **Display:** a **192 × 32** RGB LED matrix (three chained 64×32 HUB75 panels),
  driven by the native `rgbmatrix` + `framebufferio` modules.
  - RGB pins: `GP2, GP3, GP4, GP5, GP8, GP9`
  - Address pins: `GP10, GP16, GP18, GP20`
  - Clock `GP11`, Latch `GP12`, Output-Enable `GP13`
  - 6-bit colour depth.
- **Real-time clock:** DS3231 over I²C — `SDA = GP6`, `SCL = GP7`.
  Battery-backed so the time survives power cycles; it's also re-synced from the
  API server time on every fetch.

### Colour coding

| Product / line | Colour |
| --- | --- |
| Tram | Red |
| Bus | Violet |
| S-Bahn (line starts with `S`) | Green |
| Numeric lines (U-Bahn etc.) | Blue |
| Anything else | White |

Direction text is **truncated by pixel width**, not character count, so long
names (e.g. *Schönefeld (b. Bln), Flughafen BER/Willy-Brandt-Platz*) stop
cleanly before the time column instead of overlapping it.

---

## Fonts

Two bitmap fonts live in `/fonts` and are loaded with `adafruit_bitmap_font`:

- **`berry.pcf`** — regular weight, used for direction text, the `min` suffix,
  and secondary info.
- **`berrybold.pcf`** — bold weight, used for line numbers, the station bar, and
  error codes.

---

## API / Data source

Departures come from the **VBB HAFAS** endpoint (the official Verkehrsverbund
Berlin-Brandenburg backend):

```
POST https://fahrinfo.vbb.de/bin/mgate.exe
```

- Uses the `StationBoard` method with a JSON request body (VBB WebApp profile).
- **No request signing required** — the VBB profile needs no `mic`/`mac` MD5
  checksums, which is what makes it usable from CircuitPython (no `hashlib`).
- Covers all of Berlin/Brandenburg and uses the same stop IDs as before.
- The board requests a **time window** (`now + offset` for `duration` minutes),
  filtered to all products (S-Bahn, U-Bahn, Tram, Bus, Ferry, Express, Regional).

### Why HAFAS instead of the old API

This project previously used `v6.bvg.transport.rest`, which kept dropping the
connection. It was migrated to the VBB HAFAS system directly for reliability.
The original code is preserved on the device as `code.py.v6.bak`.

### Time handling

HAFAS returns **local Berlin time** (handles DST automatically) as `HHMMSS`
strings plus a server "now" (`sD`/`sT`). The code works entirely in local-time
minutes, so there's no timezone math on the device.

---

## Configuration

Wi-Fi credentials live in **`settings.toml`**. This file is **git-ignored** so
your real password is never committed. To set it up, copy the template and fill
in your details:

```bash
cp settings.toml.example settings.toml
```

```toml
CIRCUITPY_WIFI_SSID="your-network-name"
CIRCUITPY_WIFI_PASSWORD="your-network-password"
```

CircuitPython reads these automatically at boot; `code.py` accesses them via
`os.getenv()`, so the credentials are never hard-coded in the program.

To change stations, edit the `STATIONS` tuple in `code.py`. Per-station options:

- `station_id` — VBB/BVG stop ID.
- `offset_minutes` — start showing departures this many minutes from now.
- `window_minutes` — how far ahead to look.
- `max_jny` — how many departures to request (also caps the response size for
  the Pico's RAM).
- `max_items` — how many departures to keep/page through.
- `station_color` — colour of the station splash screen.

Other timing constants near the top of `code.py`:
`FETCH_INTERVAL` (API refresh), `PAGE_INTERVAL` (seconds per page),
`STATION_SCREEN_INTERVAL` (splash duration), `BRIGHTNESS`.

---

## Finding your station ID

Each station needs a numeric VBB/BVG stop ID (e.g. `900193002` for S Adlershof).
You can look one up by name with a single request to the same VBB HAFAS API the
tracker uses — just change the `name` to your station:

```bash
curl -s -X POST 'https://fahrinfo.vbb.de/bin/mgate.exe' \
  -H 'Content-Type: application/json' \
  --data '{
    "lang":"de",
    "svcReqL":[{"meth":"LocMatch","req":{"input":{"field":"S",
      "loc":{"type":"S","name":"Adlershof"},"maxLoc":5}}}],
    "client":{"type":"WEB","id":"VBB","name":"VBB WebApp","l":"vs_webapp_vbb"},
    "ver":"1.45","auth":{"type":"AID","aid":"hafas-vbb-webapp"}
  }'
```

In the response, each match's **`extId`** is the stop ID you want, alongside its
`name`. For example, a search for *Adlershof* returns `900193002 – S Adlershof`.

Other ways to find it:

- **VBB / BVG website:** search for the stop on
  [vbb.de](https://www.vbb.de) or [bvg.de](https://www.bvg.de); the 9-digit ID
  often appears in the page URL or the stop details.
- **transport.rest:** the public REST wrapper has a locations search
  (`https://v6.bvg.transport.rest/locations?query=Adlershof`) that returns the
  same IDs in plain JSON.

Once you have the ID, drop it into the `station_id` field of the `STATIONS`
tuple in `code.py`.

---

## Files

| Path | Purpose |
| --- | --- |
| `code.py` | Main program (runs automatically on boot). |
| `settings.toml` | Wi-Fi credentials (git-ignored — create from the template). |
| `settings.toml.example` | Template showing which credentials to fill in. |
| `.gitignore` | Keeps `settings.toml` and other local files out of git. |
| `fonts/berry.pcf`, `fonts/berrybold.pcf` | Display fonts. |
| `lib/` | Adafruit CircuitPython libraries (display_text, bitmap_font, bus_device, ds3231, requests, connection_manager, register). |
| `boot_out.txt` | CircuitPython build info (auto-generated). |
| `sd/` | Placeholder for optional SD card mount. |

---

## End result

A wall-mounted LED departure board that quietly cycles between **S Adlershof**
and **Wilhelm-Ostwald-Straße**, showing the next trains and buses with live,
colour-coded countdowns — refreshed every minute from the VBB HAFAS API, with
the clock kept accurate by the battery-backed RTC.

If the network or API is unavailable, it shows a friendly fallback
(*"Aktuell keine Verbindung — Bitte Fahrplanaushang beachten"*) instead of
crashing, and recovers automatically once data returns.
