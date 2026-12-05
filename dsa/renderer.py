"""DSA (Westfrankenbahn) skin for /departures.

Downloaded on demand and imported by /departures' skin loader. Draws the
departures of the operator chosen on the settings page (the app's own data,
functions.get_departure()), in its own dot-matrix fonts: time, delay, line,
destination and platform. Delay and platform show for the operators that
send them. It used to fetch from Bahn.de and VVO Dresden itself; both are
operators of the app now, see _own_provider_to_operator().

Settings this skin reads:
    dsa_layout        - 1: line badge + large destination (default)
                         2: destination in small font next to the time

Contract expected by /departures' skin loader:
    on_enter()        - called once when this skin becomes active
    render()          - periodic full redraw; returns a monotonic timestamp
    animate_tick()     - called every main-loop iteration; returns True if it
                         drew something (host should skip the normal redraw)
    message_active()   - True while a secondary animation is mid-flight
    refresh_settings() - called after a relevant web-settings change

API-blocked/connection-error notices scroll across row 2 (with the clock
still visible on row 3) via a small state machine in animate_tick(), drawn
directly onto the topbottom canvas - not a TileGrid-hijack like tfl_dlr's,
since this skin only ever uses the single topbottom canvas to begin with.
"""
import time, json
import displayio
import varinit, dicts
from functions import cls, refresh, renderstring, get_departure
from varinit import topbottom, fonts

_FONT_PATH = "skins/dsa/custom_font.json"
try:
    with open(_FONT_PATH) as f:
        _dsa_font = json.load(f)
    fonts.append(_dsa_font)
    _DSA_FONT_INDEX = len(fonts) - 1
except Exception as e:
    print("DSA: custom font load failed, falling back to small font:", e)
    _DSA_FONT_INDEX = 1

# DSA's own large/small fonts (ported from font_large.py/font_small.py in the
# original app) - these carry German umlauts, en-dash, and (font_small only)
# the degree glyph the host's shared fonts don't have.
try:
    with open("skins/dsa/font_large.json") as f:
        fonts.append(json.load(f))
    _DSA_LARGE_INDEX = len(fonts) - 1
except Exception as e:
    print("DSA: font_large load failed, falling back to host large font:", e)
    _DSA_LARGE_INDEX = 0
try:
    with open("skins/dsa/font_small.json") as f:
        fonts.append(json.load(f))
    _DSA_SMALL_INDEX = len(fonts) - 1
except Exception as e:
    print("DSA: font_small load failed, falling back to host small font:", e)
    _DSA_SMALL_INDEX = 1


def _width(text, font_index):
    f = fonts[font_index]
    total = 0
    for c in str(text):
        if c not in f: c = "_"
        total += f[c][0] if isinstance(f[c][1], int) else len(f[c][1])
    return total


def _draw(text, x, y, font_index=1):
    before = varinit.currentfont
    varinit.currentfont = font_index
    w = renderstring(str(text), target_bmp=topbottom, target_offs=y, start_x=x)
    varinit.currentfont = before
    return w


_layers = {"ticker_tg": None, "mask_tg": None, "clock_tg": None, "clock_last": None}


def _clock_y():
    return 24 if varinit.if_tall <= 32 else varinit.if_tall - 12


def _ensure_layers():
    # Three separate TileGrids, appended in this exact order so z-order comes
    # out right: scrolling ticker text (bottom), an opaque mask the same size
    # as the clock (middle - blocks the ticker's own transparent gaps from
    # showing the layer below it), then the clock itself (top, always clean).
    # Mirrors the original DSA fork's cancel_scroll_tg/cancel_mask_tg/
    # cancel_clock_tg trio, at the clock/ticker row.
    if _layers["ticker_tg"] is not None:
        return
    height = fonts[_DSA_SMALL_INDEX]["fontheight"]

    ticker_palette = displayio.Palette(2)
    ticker_palette[0] = 0x000000
    ticker_palette[1] = varinit.palette[1]
    ticker_palette.make_transparent(0)
    ticker_bmp = displayio.Bitmap(max(500, varinit.if_long * 6), height, 2)
    ticker_tg = displayio.TileGrid(ticker_bmp, pixel_shader=ticker_palette, x=varinit.if_long, y=_clock_y())
    ticker_tg.hidden = True
    varinit.group.append(ticker_tg)

    mask_w = 35
    mask_palette = displayio.Palette(2)
    mask_palette[0] = 0x000000
    mask_palette[1] = 0x000000
    mask_bmp = displayio.Bitmap(mask_w, height, 2)
    mask_tg = displayio.TileGrid(mask_bmp, pixel_shader=mask_palette, x=max(0, varinit.if_long - mask_w), y=_clock_y())
    varinit.group.append(mask_tg)

    clock_palette = displayio.Palette(2)
    clock_palette[0] = 0x000000
    clock_palette[1] = varinit.palette[1]
    clock_palette.make_transparent(0)
    clock_bmp = displayio.Bitmap(mask_w, height, 2)
    clock_tg = displayio.TileGrid(clock_bmp, pixel_shader=clock_palette, x=max(0, varinit.if_long - mask_w), y=_clock_y())
    varinit.group.append(clock_tg)

    _layers["ticker_tg"] = ticker_tg
    _layers["mask_tg"] = mask_tg
    _layers["clock_tg"] = clock_tg


def _draw_clock(y):
    _ensure_layers()
    tg, mask = _layers["clock_tg"], _layers["mask_tg"]
    tg.y = mask.y = y
    tg.hidden = mask.hidden = False  # on_exit() hides these; undo that on return to this skin
    # The app keeps _currenttime from the data server's answers; before the first
    # answer there is no time yet, so a placeholder is drawn rather than an empty
    # string, which would make the clock silently vanish.
    text = "\u00b0" + (str(getattr(varinit, "_currenttime", "")) or "--:--")
    if text == _layers["clock_last"]:
        return
    _layers["clock_last"] = text
    tg.bitmap.fill(0)
    before = varinit.currentfont
    varinit.currentfont = _DSA_SMALL_INDEX
    renderstring(text, target_bmp=tg.bitmap, target_offs=0, start_x=0)
    varinit.currentfont = before


_ticker = {"message": "", "phase": "idle", "width": 0, "last": 0.0}


def _queue_ticker(msg):
    if _ticker["phase"] != "idle" and _ticker["message"] == msg:
        return  # already showing/about to show this exact notice
    _ticker["message"] = msg
    _ticker["phase"] = "pending"


def message_active():
    return _ticker["phase"] != "idle"


def _ticker_tick():
    _ensure_layers()
    tg = _layers["ticker_tg"]
    now = time.monotonic()
    if _ticker["phase"] == "pending":
        tg.bitmap.fill(0)
        before = varinit.currentfont
        varinit.currentfont = _DSA_SMALL_INDEX
        _ticker["width"] = renderstring(_ticker["message"], target_bmp=tg.bitmap, target_offs=0, start_x=0)
        varinit.currentfont = before
        tg.x = varinit.if_long
        tg.hidden = False
        _ticker["phase"] = "scroll"
        _ticker["last"] = now
        return True
    if now - _ticker["last"] < 0.03:
        return True
    _ticker["last"] = now
    tg.x -= 1
    refresh(1)
    if tg.x < -_ticker["width"]:
        tg.hidden = True
        _ticker["phase"] = "idle"
    return True


def _own_provider_to_operator():
    """This skin used to fetch from Bahn.de and VVO Dresden itself and had its own "API
    provider" setting. Both are operators of the app (Germany: "DB-trains (Deutsche Bahn)" and
    "VVO (Dresden)"), so the skin now draws the operator chosen on the settings page, like every
    other skin. Once, a station that was set up for the old providers gets the operator that
    answers to its stop id; a station of any other operator is left as it is."""
    s = varinit.settings
    if s.get("dsa_app_operator"): return
    s["dsa_app_operator"] = 1
    try:
        stn = s["stations"]["1"]
        sid = str(stn.get("siteid") or "")
        provider = int(s.get("dsa_api_provider", 1))
        operator = None
        if provider == 3 and sid.startswith("de:"): operator = "vvo"
        elif provider in (1, 2) and len(sid) == 7 and sid.isdigit() and sid[:2] == "80": operator = "db_trains"
        if operator and (stn.get("country") != "de" or stn.get("operator") != operator):
            print("DSA: station", sid, "now uses the app's operator", operator)
            stn["country"] = "de"
            stn["operator"] = operator
    except Exception as e:
        print("DSA: operator hand-over:", repr(e))


def _clock_text(row):
    """Departure time as H:MM. The app hands it over (row[9], Departures 0.997 and later); an
    older app only gives what the list shows: a clock time or the minutes left."""
    t = str(row[9]) if len(row) > 9 else ""
    if ":" not in t:
        t = str(row[3]).strip()
        if ":" not in t:
            try:
                now = str(getattr(varinit, "_currenttime", ""))
                total = int(now[0:2]) * 60 + int(now[3:5]) + int(t.split()[0])
                t = "%02d:%02d" % ((total // 60) % 24, total % 60)
            except Exception:
                return t
    try: return str(int(t[0:2])) + ":" + t[3:5]
    except Exception: return t


def _fetch_departures(num="1"):
    """Rows for this skin from the app's own departures: ["0", line, destination, time, delay,
    platform]. Delay and platform are empty for operators that do not send them."""
    rows = get_departure(num=num)
    if not rows: return []
    if rows[0][0] == "1":
        # a text in place of departures (no connection, select station, a message from the server)
        _msg = str(rows[0][1]).strip()
        if _msg: _queue_ticker(_msg)
        return []
    out = []
    for row in rows[:10]:
        delay = row[6] if len(row) > 6 else ""
        if isinstance(delay, int): delay = ("+" if delay >= 0 else "") + str(delay)
        delay = str(delay or "")
        if delay and delay[0] not in "+-": delay = ""
        platform = str(row[8]) if len(row) > 8 else ""
        out.append(["0", str(row[1]), str(row[2]), _clock_text(row), delay, platform])
    return out


_cols = {"time_w": 30, "delay_w": 0, "line_w": 0}


def _measure_cols(rows):
    _n = varinit.settings["line_length"] or 8
    _cols["time_w"] = max([_width(r[3], _DSA_LARGE_INDEX) for r in rows] or [30]) - 1
    _cols["delay_w"] = max([_width(r[4], _DSA_SMALL_INDEX) for r in rows] or [0])
    _cols["line_w"] = max([_width(str(r[1]).upper()[:_n], _DSA_FONT_INDEX) for r in rows] or [0])


def _draw_row(row, row_index):
    layout = int(varinit.settings.get("dsa_layout", 1))
    line_text = str(row[1]).upper()[:varinit.settings["line_length"] or 8]
    dest_text, time_text, delay_text = row[2], row[3], row[4]
    platform_text = row[5] if len(row) > 5 else ""
    y = row_index * 12

    # Columns: time | delay (only as wide as the widest delay on screen) | line | destination.
    x_delay = _cols["time_w"] + 1
    x_line = x_delay + _cols["delay_w"] + (3 if _cols["delay_w"] else 2)
    x_dest = x_line + _cols["line_w"] + (2 if _cols["line_w"] else 0)
    platform_width = _width(platform_text, _DSA_LARGE_INDEX)
    x_platform = max(0, varinit.if_long - platform_width)

    # The destination ends before the platform (or the right edge), not underneath it.
    _dest_font = _DSA_LARGE_INDEX if layout == 1 else _DSA_SMALL_INDEX
    _dest_x = x_dest if layout == 1 else _width(time_text, _DSA_LARGE_INDEX) + 2
    _dest_end = (x_platform - 2) if platform_text else varinit.if_long
    dest_text = str(dest_text)
    while dest_text and _width(dest_text, _dest_font) > max(0, _dest_end - _dest_x):
        dest_text = dest_text[:-1]

    if layout == 1:
        _draw(line_text, x_line, y + 3, _DSA_FONT_INDEX)
    _draw(time_text, -1, y, _DSA_LARGE_INDEX)
    if layout == 1:
        # Drawn after time_text (not before) so a wide time string (e.g. a
        # two-digit hour like "16:21") can't paint over the "+" - renderstring
        # writes opaque glyph cells, so whatever is drawn last wins.
        _draw(delay_text, x_delay, y + 2, _DSA_SMALL_INDEX)
        _draw(dest_text, x_dest, y, _DSA_LARGE_INDEX)
    else:
        _draw(dest_text, _width(time_text, _DSA_LARGE_INDEX) + 2, y + 2, _DSA_SMALL_INDEX)
    _draw(platform_text, x_platform, y, _DSA_LARGE_INDEX)


def render():
    # tg1/tg2 are parked off-screen and tg3 (topbottom) brought fully on-screen -
    # otherwise whatever TileGrid position list/scroll mode last left behind
    # stays in effect and this skin's drawing stays invisible.
    varinit.tg1.y, varinit.tg2.y = varinit.if_tall, varinit.if_tall
    varinit.tg3.x, varinit.tg3.y = 0, 0
    cls(topbottom)
    rows = _fetch_departures("1")
    if not rows:
        if _ticker["phase"] == "idle":
            _draw_clock(_clock_y())
        refresh()
        return time.monotonic()
    _max_rows = 2 if varinit.if_tall <= 32 else varinit.if_tall // 16
    _measure_cols(rows[:_max_rows])
    for _i, _row in enumerate(rows[:_max_rows]):
        _draw_row(_row, _i)
    _draw_clock(_clock_y())
    refresh()
    return time.monotonic()


def animate_tick():
    if _ticker["phase"] == "idle":
        return False
    return _ticker_tick()


def refresh_settings():
    render()


def on_enter():
    _own_provider_to_operator()
    return render()


def on_exit():
    # ticker_tg/mask_tg/clock_tg live directly on varinit.group, outside the
    # shared top/bottom/topbottom bitmaps every mode already clears on its
    # own - without this they'd stay visible on top of whatever runs next.
    for key in ("ticker_tg", "mask_tg", "clock_tg"):
        tg = _layers.get(key)
        if tg is not None:
            tg.hidden = True
    _ticker["phase"] = "idle"
