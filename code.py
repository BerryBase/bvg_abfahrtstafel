import os
import time
import gc
import board
import busio
import wifi
import displayio
import framebufferio
import rgbmatrix
import rtc
import adafruit_requests
import adafruit_connection_manager
import adafruit_ds3231

from adafruit_bitmap_font import bitmap_font
from adafruit_display_text import bitmap_label


WIFI_SSID = os.getenv("CIRCUITPY_WIFI_SSID")
WIFI_PASSWORD = os.getenv("CIRCUITPY_WIFI_PASSWORD")

# Datenquelle: VBB HAFAS (mgate.exe). Ersetzt die frühere v6.bvg.transport.rest API.
# Das VBB-Profil benötigt keine Signatur (mic/mac), deckt aber ganz Berlin/Brandenburg
# ab und nutzt dieselben Haltestellen-IDs wie zuvor.
HAFAS_ENDPOINT = "https://fahrinfo.vbb.de/bin/mgate.exe"
HAFAS_CLIENT = {"type": "WEB", "id": "VBB", "name": "VBB WebApp", "l": "vs_webapp_vbb"}
HAFAS_AUTH = {"type": "AID", "aid": "hafas-vbb-webapp"}
HAFAS_VER = "1.45"
HAFAS_LANG = "de"
HAFAS_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "bvg-tracker (CircuitPython; contact maker@berrybase.de)",
}
# Produktfilter-Bitmaske: alle Verkehrsmittel (S=1,U=2,Tram=4,Bus=8,Faehre=16,Express=32,Regio=64).
PRODUCTS_ALL = "127"

FETCH_INTERVAL = 60
PAGE_INTERVAL = 7
STATION_SCREEN_INTERVAL = 3
MAX_ITEMS = 12
ITEMS_PER_PAGE = 3
DISPLAY_WIDTH = 192
DISPLAY_HEIGHT = 32
DIR_CHARACTERS = 24
DIR_LABEL_MAX_CHARACTERS = 64
DIR_TIME_GAP = 2
TIME_CHARACTERS = 7
TIME_VALUE_CHARACTERS = 3
TIME_SUFFIX_TEXT = "min"
TIME_SUFFIX_GAP = 1
TIME_RIGHT_MARGIN = 0
BRIGHTNESS = 1
STATION_BAR_HEIGHT = 7
STATION_NAME_Y = 15
STATION_INFO_Y = 27
RTC_SDA_PIN = board.GP6
RTC_SCL_PIN = board.GP7
ERROR_LINE_2 = "Aktuell keine Verbindung"
ERROR_LINE_3 = "Bitte Fahrplanaushang beachten"
CLOCK_ERROR_CODE = "UHRZEIT"
CLOCK_LINE_2 = "Keine gültige Uhrzeit"
CLOCK_LINE_3 = "Warte auf API-Sync"


def dim_color(color, factor):
    factor = max(0.0, min(1.0, factor))
    red = int(((color >> 16) & 0xFF) * factor)
    green = int(((color >> 8) & 0xFF) * factor)
    blue = int((color & 0xFF) * factor)
    return (red << 16) | (green << 8) | blue


WHITE = dim_color(0xFFFFFF, BRIGHTNESS)
ORANGE = dim_color(0xFF7F00, BRIGHTNESS)
GREEN = dim_color(0x00FF00, BRIGHTNESS)
BLUE = dim_color(0x4DA6FF, BRIGHTNESS)
RED = dim_color(0xFF0000, BRIGHTNESS)
VIOLET = dim_color(0xB000FF, BRIGHTNESS)
BLACK = 0x000000

# offset_minutes: ab wann gezeigt wird (entspricht "when=in N minutes" der alten API).
# window_minutes: Zeitfenster der Abfrage (entspricht "duration").
# max_jny: Anzahl angefragter Fahrten (etwas groesser als max_items als Puffer fuer
#          entfallene Fahrten; begrenzt zugleich die Antwortgroesse fuer den Pico).
STATIONS = (
    {
        "name": "S Adlershof",
        "label": "S",
        "header": "S-BAHN",
        "station_color": GREEN,
        "station_id": "900193002",
        "offset_minutes": 10,
        "window_minutes": 15,
        "max_jny": 14,
        "max_items": 12,
    },
    {
        "name": "Wilhelm-Ostwald-Straße",
        "label": "BUS",
        "header": "BUS-HALT",
        "station_color": VIOLET,
        "station_id": "900194014",
        "offset_minutes": 1,
        "window_minutes": 30,
        "max_jny": 8,
        "max_items": 3,
    },
)

# HAFAS-Produktklasse (cls / Bitmaske) -> Produktname fuer die Farblogik.
CLS_TO_PRODUCT = {
    1: "suburban",
    2: "subway",
    4: "tram",
    8: "bus",
    16: "ferry",
    32: "express",
    64: "regional",
}

displayio.release_displays()

matrix = rgbmatrix.RGBMatrix(
    width=DISPLAY_WIDTH,
    height=DISPLAY_HEIGHT,
    bit_depth=6,
    rgb_pins=[
        board.GP2,
        board.GP3,
        board.GP4,
        board.GP5,
        board.GP8,
        board.GP9,
    ],
    addr_pins=[
        board.GP10,
        board.GP16,
        board.GP18,
        board.GP20,
    ],
    clock_pin=board.GP11,
    latch_pin=board.GP12,
    output_enable_pin=board.GP13,
)

display = framebufferio.FramebufferDisplay(matrix, auto_refresh=True)

font = bitmap_font.load_font("/fonts/berry.pcf")
fontb = bitmap_font.load_font("/fonts/berrybold.pcf")

root_group = displayio.Group()
departures_group = displayio.Group()
station_group = displayio.Group()
error_group = displayio.Group()

row1_line = bitmap_label.Label(fontb, text="-- ", color=GREEN, x=1, y=5, max_characters=3)
row1_dir  = bitmap_label.Label(font,  text="lade...", color=ORANGE, x=24, y=5, max_characters=DIR_LABEL_MAX_CHARACTERS)
row1_time_value = bitmap_label.Label(font, text="--", color=WHITE, x=0, y=5, max_characters=TIME_VALUE_CHARACTERS)
row1_time_suffix = bitmap_label.Label(font, text=TIME_SUFFIX_TEXT, color=WHITE, x=0, y=5, max_characters=3)

row2_line = bitmap_label.Label(fontb, text="-- ", color=GREEN, x=1, y=15, max_characters=3)
row2_dir  = bitmap_label.Label(font,  text="", color=ORANGE, x=24, y=15, max_characters=DIR_LABEL_MAX_CHARACTERS)
row2_time_value = bitmap_label.Label(font, text="--", color=WHITE, x=0, y=15, max_characters=TIME_VALUE_CHARACTERS)
row2_time_suffix = bitmap_label.Label(font, text=TIME_SUFFIX_TEXT, color=WHITE, x=0, y=15, max_characters=3)

row3_line = bitmap_label.Label(fontb, text="-- ", color=GREEN, x=1, y=25, max_characters=3)
row3_dir  = bitmap_label.Label(font,  text="", color=ORANGE, x=24, y=25, max_characters=DIR_LABEL_MAX_CHARACTERS)
row3_time_value = bitmap_label.Label(font, text="--", color=WHITE, x=0, y=25, max_characters=TIME_VALUE_CHARACTERS)
row3_time_suffix = bitmap_label.Label(font, text=TIME_SUFFIX_TEXT, color=WHITE, x=0, y=25, max_characters=3)

departures_group.append(row1_line)
departures_group.append(row1_dir)
departures_group.append(row1_time_value)
departures_group.append(row1_time_suffix)

departures_group.append(row2_line)
departures_group.append(row2_dir)
departures_group.append(row2_time_value)
departures_group.append(row2_time_suffix)

departures_group.append(row3_line)
departures_group.append(row3_dir)
departures_group.append(row3_time_value)
departures_group.append(row3_time_suffix)

TIME_SUFFIX_X = DISPLAY_WIDTH - TIME_RIGHT_MARGIN - row1_time_suffix.bounding_box[2]
row1_time_suffix.x = TIME_SUFFIX_X
row2_time_suffix.x = TIME_SUFFIX_X
row3_time_suffix.x = TIME_SUFFIX_X

station_bar_bitmap = displayio.Bitmap(DISPLAY_WIDTH, STATION_BAR_HEIGHT, 1)
for bar_x in range(DISPLAY_WIDTH):
    for bar_y in range(STATION_BAR_HEIGHT):
        station_bar_bitmap[bar_x, bar_y] = 1

station_bar_palette = displayio.Palette(2)
station_bar_palette[0] = BLACK
station_bar_palette[1] = GREEN

station_bar = displayio.TileGrid(station_bar_bitmap, pixel_shader=station_bar_palette, x=0, y=0)
station_header = bitmap_label.Label(fontb, text="", color=WHITE, x=2, y=5, max_characters=10)
station_name = bitmap_label.Label(fontb, text="", color=GREEN, x=0, y=STATION_NAME_Y, max_characters=DIR_CHARACTERS)
station_info = bitmap_label.Label(font, text="", color=WHITE, x=0, y=STATION_INFO_Y, max_characters=DIR_CHARACTERS)

station_group.append(station_bar)
station_group.append(station_header)
station_group.append(station_name)
station_group.append(station_info)
station_group.hidden = True

error_code = bitmap_label.Label(fontb, text="", color=ORANGE, x=0, y=5, max_characters=12)
error_line2 = bitmap_label.Label(font, text=ERROR_LINE_2, color=ORANGE, x=0, y=15, max_characters=len(ERROR_LINE_2))
error_line3 = bitmap_label.Label(font, text=ERROR_LINE_3, color=ORANGE, x=0, y=25, max_characters=len(ERROR_LINE_3))

error_group.append(error_code)
error_group.append(error_line2)
error_group.append(error_line3)
error_group.hidden = True

root_group.append(departures_group)
root_group.append(station_group)
root_group.append(error_group)

display.root_group = root_group

http = None
rtc_i2c = None
external_rtc = None
rtc_ready = False
clock_base_minutes = None
clock_base_monotonic = None


def connect_wifi():
    global http

    if not WIFI_SSID or not WIFI_PASSWORD:
        raise RuntimeError("Bitte CIRCUITPY_WIFI_SSID und CIRCUITPY_WIFI_PASSWORD in settings.toml setzen")

    if wifi.radio.ipv4_address is None:
        print("Verbinde WLAN ...")
        wifi.radio.connect(WIFI_SSID, WIFI_PASSWORD)
        print("IP:", wifi.radio.ipv4_address)

    pool = adafruit_connection_manager.get_radio_socketpool(wifi.radio)
    ssl_context = adafruit_connection_manager.get_radio_ssl_context(wifi.radio)
    http = adafruit_requests.Session(pool, ssl_context)

    print("Session:", http)
    print("has get:", hasattr(http, "get"))


def connect_rtc():
    global rtc_i2c
    global external_rtc
    global rtc_ready
    global clock_base_minutes
    global clock_base_monotonic

    if external_rtc is not None:
        return

    try:
        rtc_i2c = busio.I2C(RTC_SCL_PIN, RTC_SDA_PIN)
        external_rtc = adafruit_ds3231.DS3231(rtc_i2c)
        rtc.set_time_source(external_rtc)

        print("RTC verbunden an GP7/GP6")
        if hasattr(external_rtc, "lost_power") and external_rtc.lost_power:
            rtc_ready = False
            print("RTC Hinweis: DS3231 hat Stromverlust gemeldet")
        else:
            rtc_ready = True
            current_minutes = struct_time_to_unix_minutes(external_rtc.datetime)
            if current_minutes is not None:
                clock_base_minutes = current_minutes
                clock_base_monotonic = time.monotonic()
    except Exception as error:
        external_rtc = None
        rtc_ready = False
        print("RTC Fehler:", repr(error))


def fit_text(text, width):
    text = str(text or "")
    text = " ".join(text.split())
    if len(text) > width:
        return text[:width]
    return text + (" " * (width - len(text)))


def clip_text(text, width):
    text = str(text or "")
    text = " ".join(text.split())
    if len(text) > width:
        return text[:width]
    return text


def center_label_x(label):
    label.x = max(0, (DISPLAY_WIDTH - label.bounding_box[2]) // 2)


def begin_display_update():
    display.auto_refresh = False


def end_display_update():
    display.auto_refresh = True


def normalize_direction(text):
    text = str(text or "")
    text = text.replace("Bahnhof", "Bf")
    text = text.replace("Bhf", "")
    text = text.replace("Johannisthal", "Joh.")
    #text = text.replace("Schöneweide", "Schönew.")
    text = text.replace("Altglienicke", "Altgl.")
    text = text.replace("(Berlin)", "")
    return " ".join(text.split())


def direction_max_pixels(dir_label, time_value_label):
    return max(0, time_value_label.x - dir_label.x - DIR_TIME_GAP)


def clip_text_to_pixel_width(label, text, max_pixels):
    text = str(text or "")
    if max_pixels <= 0 or not text:
        return ""

    best = ""
    for end in range(1, len(text) + 1):
        label.text = text[:end]
        if label.bounding_box[2] <= max_pixels:
            best = text[:end]
        else:
            break
    return best


def days_since_epoch(year, month, day):
    if month <= 2:
        year -= 1
        month += 12

    era = year // 400
    year_of_era = year - (era * 400)
    day_of_year = ((153 * (month - 3)) + 2) // 5 + day - 1
    day_of_era = year_of_era * 365 + year_of_era // 4 - year_of_era // 100 + day_of_year
    return era * 146097 + day_of_era - 719468


def civil_from_days(days):
    # Umkehrung von days_since_epoch: Tage seit 1970-01-01 -> (Jahr, Monat, Tag).
    z = int(days) + 719468
    era = (z if z >= 0 else z - 146096) // 146097
    day_of_era = z - era * 146097
    year_of_era = (day_of_era - day_of_era // 1460 + day_of_era // 36524 - day_of_era // 146096) // 365
    year = year_of_era + era * 400
    day_of_year = day_of_era - (365 * year_of_era + year_of_era // 4 - year_of_era // 100)
    mp = (5 * day_of_year + 2) // 153
    day = day_of_year - (153 * mp + 2) // 5 + 1
    month = mp + 3 if mp < 10 else mp - 9
    if month <= 2:
        year += 1
    return year, month, day


def hafas_time_parts(time_str):
    # HAFAS-Zeiten sind lokale Berliner Zeit als "HHMMSS"; bei Folgetagen wird die
    # Tagesanzahl vorangestellt (z. B. "01HHMMSS" -> +1 Tag).
    time_str = str(time_str or "")
    if len(time_str) < 6:
        return None

    day_offset = 0
    if len(time_str) > 6:
        try:
            day_offset = int(time_str[:-6])
        except ValueError:
            day_offset = 0
        time_str = time_str[-6:]

    try:
        hour = int(time_str[0:2])
        minute = int(time_str[2:4])
    except ValueError:
        return None

    return day_offset, hour, minute


def hafas_datetime_to_minutes(date_str, time_str):
    parts = hafas_time_parts(time_str)
    if parts is None:
        return None

    day_offset, hour, minute = parts
    date_str = str(date_str or "")
    if len(date_str) < 8:
        return None

    try:
        year = int(date_str[0:4])
        month = int(date_str[4:6])
        day = int(date_str[6:8])
    except ValueError:
        return None

    return (days_since_epoch(year, month, day) + day_offset) * 1440 + hour * 60 + minute


def format_hafas_datetime(total_minutes):
    # Lokale Minuten -> ("YYYYMMDD", "HHMM00") fuer eine zeitfenster-basierte Abfrage.
    total_minutes = int(total_minutes)
    days = total_minutes // 1440
    minute_of_day = total_minutes % 1440
    hour = minute_of_day // 60
    minute = minute_of_day % 60
    year, month, day = civil_from_days(days)
    date_str = "%04d%02d%02d" % (year, month, day)
    time_str = "%02d%02d00" % (hour, minute)
    return date_str, time_str


def sync_clock_from_server(server_date, server_time):
    # Synchronisiert die Uhr aus der HAFAS-Serverzeit (sD/sT), bereits lokale Berliner Zeit.
    global rtc_ready
    global clock_base_minutes
    global clock_base_monotonic

    server_date = str(server_date or "")
    server_time = str(server_time or "")
    if len(server_date) < 8 or len(server_time) < 6:
        return

    try:
        year = int(server_date[0:4])
        month = int(server_date[4:6])
        day = int(server_date[6:8])
        hour = int(server_time[0:2])
        minute = int(server_time[2:4])
        second = int(server_time[4:6])
    except ValueError:
        return

    clock_base_minutes = days_since_epoch(year, month, day) * 1440 + hour * 60 + minute
    clock_base_monotonic = time.monotonic()

    if external_rtc is None:
        rtc_ready = clock_base_minutes is not None
        return

    try:
        external_rtc.datetime = time.struct_time(
            (year, month, day, hour, minute, second, 0, 0, -1)
        )
        rtc_ready = True
    except Exception as error:
        rtc_ready = clock_base_minutes is not None
        print("RTC Sync Fehler:", repr(error))


def struct_time_to_unix_minutes(datetime_value):
    if datetime_value is None:
        return None

    try:
        return (
            days_since_epoch(datetime_value.tm_year, datetime_value.tm_mon, datetime_value.tm_mday) * 1440
            + datetime_value.tm_hour * 60
            + datetime_value.tm_min
        )
    except Exception:
        return None


def rtc_datetime_is_plausible(datetime_value):
    if datetime_value is None:
        return False

    try:
        return 2025 <= datetime_value.tm_year <= 2035
    except Exception:
        return False


def current_unix_minutes():
    global clock_base_minutes
    global clock_base_monotonic

    try:
        if clock_base_minutes is not None and clock_base_monotonic is not None:
            elapsed_minutes = int((time.monotonic() - clock_base_monotonic) // 60)
            return clock_base_minutes + elapsed_minutes

        if external_rtc is not None:
            if not rtc_ready or not rtc_datetime_is_plausible(external_rtc.datetime):
                return None
            current_minutes = struct_time_to_unix_minutes(external_rtc.datetime)
            if current_minutes is not None:
                clock_base_minutes = current_minutes
                clock_base_monotonic = time.monotonic()
            return current_minutes

        internal_rtc = rtc.RTC().datetime
        if not rtc_datetime_is_plausible(internal_rtc):
            return None
        current_minutes = struct_time_to_unix_minutes(internal_rtc)
        if current_minutes is not None:
            clock_base_minutes = current_minutes
            clock_base_monotonic = time.monotonic()
        return current_minutes
    except Exception as error:
        print("RTC Zeitfehler:", repr(error))
        return None


def clock_is_ready():
    return current_unix_minutes() is not None


def minutes_text(departure_unix_minutes):
    if departure_unix_minutes is None:
        return "--"

    current_minutes = current_unix_minutes()

    if current_minutes is None:
        return "--"

    remaining_minutes = departure_unix_minutes - current_minutes
    if remaining_minutes < 0:
        remaining_minutes = 0

    return str(remaining_minutes)


def empty_items(max_items):
    items = []
    for _ in range(max_items):
        items.append({
            "line": "--",
            "direction": "",
            "departure_unix_minutes": None,
            "reference_unix": None,
            "line_color": WHITE,
        })
    return items


def build_request_body(station):
    # HAFAS-StationBoard-Anfrage. Ist die Uhr bekannt, wird ein Zeitfenster ab
    # "jetzt + offset_minutes" angefragt (wie die alte "when=in N minutes" Logik).
    # Ohne Uhr (z. B. erster Start mit leerer RTC) fragen wir ohne Zeit an; der
    # HAFAS-Server nutzt dann seine aktuelle Zeit.
    req = {
        "type": "DEP",
        "stbLoc": {"type": "S", "lid": "A=1@L=" + str(station["station_id"]) + "@"},
        "jnyFltrL": [{"type": "PROD", "mode": "INC", "value": PRODUCTS_ALL}],
        "dur": station["window_minutes"],
        "maxJny": station["max_jny"],
    }

    now_minutes = current_unix_minutes()
    if now_minutes is not None:
        date_str, time_str = format_hafas_datetime(now_minutes + station["offset_minutes"])
        req["date"] = date_str
        req["time"] = time_str

    return {
        "lang": HAFAS_LANG,
        "svcReqL": [{"meth": "StationBoard", "req": req}],
        "client": HAFAS_CLIENT,
        "ver": HAFAS_VER,
        "auth": HAFAS_AUTH,
    }


def error_items(message, max_items):
    return (
        [{"line": "!!", "direction": message, "departure_unix_minutes": None, "reference_unix": None, "line_color": WHITE}] +
        [{"line": "--", "direction": "", "departure_unix_minutes": None, "reference_unix": None, "line_color": WHITE} for _ in range(max_items - 1)]
    )


def first_error_text(all_departures):
    for items in all_departures:
        if items and items[0]["line"] == "!!":
            return items[0]["direction"]
    return None


def line_color_for_product(line_name, product):
    product = str(product or "").lower()

    if product == "tram":
        return RED
    if product == "bus":
        return VIOLET
    if str(line_name).startswith("S"):
        return GREEN
    if str(line_name)[:1].isdigit():
        return BLUE
    return WHITE


def hafas_line_name(prod):
    name = str(prod.get("nameS") or prod.get("name") or "--")
    return " ".join(name.split())


def fetch_departures(station):
    global http
    response = None

    try:
        if http is None:
            connect_wifi()

        body = build_request_body(station)

        print("Lade Abfahrten:", station["name"])
        print("http =", http)

        response = http.post(HAFAS_ENDPOINT, json=body, headers=HAFAS_HEADERS)
        print("HTTP:", response.status_code)

        if response.status_code != 200:
            return error_items("HTTP " + str(response.status_code), station["max_items"])

        data = response.json()

        if not isinstance(data, dict):
            print("Unerwarteter Datentyp:", type(data))
            return empty_items(station["max_items"])

        if data.get("err") not in (None, "OK"):
            print("HAFAS Fehler:", data.get("err"))
            return error_items("HAFAS", station["max_items"])

        svc_list = data.get("svcResL") or []
        svc = svc_list[0] if (isinstance(svc_list, list) and svc_list) else None
        if not isinstance(svc, dict) or svc.get("err") not in (None, "OK"):
            print("HAFAS svc Fehler:", svc.get("err") if isinstance(svc, dict) else svc)
            return error_items("HAFAS", station["max_items"])

        res = svc.get("res") or {}
        if not isinstance(res, dict):
            return empty_items(station["max_items"])

        common = res.get("common") or {}
        prod_list = common.get("prodL") or []
        if not isinstance(prod_list, list):
            prod_list = []
        journeys = res.get("jnyL") or []
        if not isinstance(journeys, list):
            journeys = []

        # Uhr aus der Serverzeit nachziehen (lokale Berliner Zeit).
        sync_clock_from_server(res.get("sD"), res.get("sT"))

        candidates = []

        for journey in journeys:
            if not isinstance(journey, dict):
                continue

            stop = journey.get("stbStop") or {}
            if not isinstance(stop, dict):
                continue
            if stop.get("dCncl"):
                continue

            time_str = stop.get("dTimeR") or stop.get("dTimeS")
            departure_unix_minutes = hafas_datetime_to_minutes(journey.get("date"), time_str)
            if departure_unix_minutes is None:
                continue

            prod = {}
            prod_idx = journey.get("prodX")
            if isinstance(prod_idx, int) and 0 <= prod_idx < len(prod_list):
                candidate_prod = prod_list[prod_idx]
                if isinstance(candidate_prod, dict):
                    prod = candidate_prod

            line_name = hafas_line_name(prod)
            product = CLS_TO_PRODUCT.get(prod.get("cls"), "")
            direction = normalize_direction(journey.get("dirTxt") or "")

            candidates.append({
                "departure_unix_minutes": departure_unix_minutes,
                "line": line_name[:3],
                "direction": direction,
                "reference_unix": None,
                "line_color": line_color_for_product(line_name, product),
            })

        # Nach realer Abfahrtszeit sortieren (Verspaetungen koennen die Reihenfolge aendern).
        candidates.sort(key=lambda item: item["departure_unix_minutes"])

        items = candidates[:station["max_items"]]

        while len(items) < station["max_items"]:
            items.append({
                "line": "--",
                "direction": "",
                "departure_unix_minutes": None,
                "reference_unix": None,
                "line_color": WHITE,
            })

        return items

    except Exception as e:
        print("Fehler beim Laden:", repr(e))
        if response is not None and hasattr(response, "status_code"):
            return error_items("HTTP " + str(response.status_code), station["max_items"])
        return error_items("Netz/API", station["max_items"])
    finally:
        if response is not None:
            response.close()
        gc.collect()


def set_time_labels(value_label, suffix_label, item):
    time_value = minutes_text(item["departure_unix_minutes"])
    time_value = str(time_value)[-TIME_VALUE_CHARACTERS:]
    value_label.text = (" " * (TIME_VALUE_CHARACTERS - len(time_value))) + time_value
    suffix_label.text = TIME_SUFFIX_TEXT
    value_label.x = suffix_label.x - TIME_SUFFIX_GAP - value_label.bounding_box[2]
    value_label.color = WHITE
    suffix_label.color = WHITE


def set_row(line_label, dir_label, time_value_label, time_suffix_label, item):
    line_label.text = fit_text(item["line"], 3)
    line_label.color = item["line_color"]

    set_time_labels(time_value_label, time_suffix_label, item)

    max_pixels = direction_max_pixels(dir_label, time_value_label)
    dir_text = clip_text_to_pixel_width(
        dir_label,
        normalize_direction(item["direction"]),
        max_pixels,
    )
    dir_label.text = dir_text
    dir_label.color = ORANGE


def show_page(items, page_idx):
    begin_display_update()
    try:
        departures_group.hidden = False
        station_group.hidden = True
        error_group.hidden = True

        start = page_idx * ITEMS_PER_PAGE
        page = items[start:start + ITEMS_PER_PAGE]

        set_row(row1_line, row1_dir, row1_time_value, row1_time_suffix, page[0])
        set_row(row2_line, row2_dir, row2_time_value, row2_time_suffix, page[1])
        set_row(row3_line, row3_dir, row3_time_value, row3_time_suffix, page[2])
    finally:
        end_display_update()


def show_station_screen(station):
    begin_display_update()
    try:
        station_bar_palette[1] = BLACK
        station_header.text = ""
        station_name.text = clip_text(station["name"], DIR_CHARACTERS)
        station_name.color = station["station_color"]
        station_info.text = ""
        center_label_x(station_name)
        departures_group.hidden = True
        station_group.hidden = False
        error_group.hidden = True
    finally:
        end_display_update()


def show_error_screen(error_text, line2_text=ERROR_LINE_2, line3_text=ERROR_LINE_3):
    begin_display_update()
    try:
        error_text = clip_text(error_text, 12)
        if error_code.text != error_text:
            error_code.text = error_text
            center_label_x(error_code)

        error_line2.text = line2_text
        error_line3.text = line3_text
        center_label_x(error_line2)
        center_label_x(error_line3)

        departures_group.hidden = True
        station_group.hidden = True
        error_group.hidden = False
    finally:
        end_display_update()


def page_count_for_station(station):
    return station["max_items"] // ITEMS_PER_PAGE


connect_rtc()
departures_by_station = []
for station in STATIONS:
    departures_by_station.append(fetch_departures(station))

current_station = 0
current_page = 0
showing_station_screen = True
last_clock_minute = current_unix_minutes()
error_active = False

current_error_text = first_error_text(departures_by_station)
if current_error_text is not None:
    error_active = True
    show_error_screen(current_error_text)
elif not clock_is_ready():
    error_active = True
    show_error_screen(CLOCK_ERROR_CODE, CLOCK_LINE_2, CLOCK_LINE_3)
else:
    show_station_screen(STATIONS[current_station])

last_fetch = time.monotonic()
last_page = time.monotonic()

while True:
    now = time.monotonic()
    current_clock_minute = current_unix_minutes()

    if current_clock_minute is not None and current_clock_minute != last_clock_minute:
        last_clock_minute = current_clock_minute
        if not error_active and not showing_station_screen:
            show_page(departures_by_station[current_station], current_page)
            gc.collect()

    if now - last_fetch >= FETCH_INTERVAL:
        for station_idx in range(len(STATIONS)):
            departures_by_station[station_idx] = fetch_departures(STATIONS[station_idx])

        current_error_text = first_error_text(departures_by_station)
        if current_error_text is not None:
            error_active = True
            show_error_screen(current_error_text)
        elif not clock_is_ready():
            error_active = True
            show_error_screen(CLOCK_ERROR_CODE, CLOCK_LINE_2, CLOCK_LINE_3)
        else:
            if error_active:
                error_active = False
                showing_station_screen = True
                show_station_screen(STATIONS[current_station])
                last_page = now
            elif not showing_station_screen:
                show_page(departures_by_station[current_station], current_page)
        last_fetch = now
        last_clock_minute = current_unix_minutes()
        gc.collect()

    current_interval = STATION_SCREEN_INTERVAL if showing_station_screen else PAGE_INTERVAL

    if (not error_active) and now - last_page >= current_interval:
        if showing_station_screen:
            show_page(departures_by_station[current_station], current_page)
            showing_station_screen = False
        elif current_page + 1 < page_count_for_station(STATIONS[current_station]):
            current_page += 1
            show_page(departures_by_station[current_station], current_page)
        else:
            current_station = (current_station + 1) % len(STATIONS)
            current_page = 0
            show_station_screen(STATIONS[current_station])
            showing_station_screen = True
        last_page = now
        gc.collect()

    time.sleep(0.1)
