"""VBZ (Zuerich tram/bus) skin for /departures.

Unlike dsa/tfl_dlr, this skin needs almost no custom data-fetch logic: the
host's existing data.t-skylt.se pipeline already serves real VBZ Zuerich
data via country="ch", operator="ch" - confirmed live by searching "Bellevue"
and getting back siteid 8576193, the exact example station id the official
sschueller/vbz-fahrgastinformation reference project hardcodes, and by
fetching real departures for it (genuine VBZ tram lines 2/4/9/11/15...).
So this skin just calls the host's own functions.get_departure() directly -
no API key, no direct calls to opentransportdata.swiss.

The server now also returns a real per-line color (traffic_parser() in
functions.py passes it through as row[5]), in search.ch's own
"bgHex~fgHex~flag" format, e.g. "00892f~fff~". That's genuine official-ish
line coloring (not the earlier coarse 5-name-color guess this file used to
have), so line-number badges are drawn as small dedicated TileGrids with
their own 2-color palette set from that hex pair - the shared display
palette is a small fixed set of named colors, not full RGB, so true per-line
colors need their own palette the way DLR/DSA's own tickers do.

Only the rendering is otherwise custom: a compact font ported from the
reference project's vbzfont.h (Adafruit GFXfont format - proportional,
per-glyph advance/offset - converted to this app's flat width+row-bitmask
format), and a Zuerich-style line-badge + destination + countdown layout.

Every departure from this data source is treated as live (no scheduled-vs-
live distinction is available here), so the trailing "'" tick is always
shown. search.ch's stationboard API now also returns a real-time delay
(row[6], "+N"/"-N" minutes, or "+0"/null/"X" when on-time or unavailable),
requested server-side via show_delays=1 - shown appended right after the
countdown (e.g. "5'+2"), using a synthesized "+" glyph (vbz_font.json's
source had no plus-sign character). The original project's accessibility
icon is intentionally not implemented - search.ch's API (checked against
its own docs) doesn't expose that field at all.

Contract: on_enter(), render(), animate_tick(), message_active(), refresh_settings()
"""
import time, json
import displayio
import varinit
from functions import cls, refresh, renderstring, get_departure

_FONT_PATH = "skins/vbz/vbz_font.json"
try:
    with open(_FONT_PATH) as f:
        varinit.fonts.append(json.load(f))
    _VBZ_FONT_INDEX = len(varinit.fonts) - 1
except Exception as e:
    print("VBZ: font load failed, falling back to host small font:", e)
    _VBZ_FONT_INDEX = 1

_BADGE_X = 1   # badge TileGrid's own x offset
_BADGE_W = 22  # badge pixel width: worst-case 3-digit line ID (e.g. "999") measures 21px
               # with this font (all digits except "1" are 7px wide) - 20px left zero/negative
               # room for the intended 1px right margin, making wide IDs look flush/overflowing
               # while short ones (e.g. "S2") had visibly more space; 22px fits the real worst case
_BADGE_H = 11  # line IDs are digits/letters, whose glyphs all end at row 9 (yOffset=1,
               # height=9 in the source font); the reference VBZ display's own box extends
               # 1px past that floor (row 10), so this matches rather than cropping flush to it
_BADGE_GAP = 2  # vertical px between one row's badge/destination text and the next row's
_ROW_PITCH = _BADGE_H + _BADGE_GAP  # 13: gives a 2px gap between color boxes (was 3px at 14)
_DEST_GAP = 4  # px between the badge's right edge and the destination text

_badges = []  # one dedicated TileGrid per row slot, created lazily (needs if_tall)


def _max_rows():
    # Rows only need a gap *between* them, not a trailing one after the last
    # row, so "+ _BADGE_GAP" before the floor division (rather than a plain
    # if_tall // _ROW_PITCH) correctly counts a row that fits using the space
    # that would otherwise be reserved for a gap past the final row - e.g. a
    # 64px-tall panel fits 5 rows (5*11 + 4*2 = 63px) this way, not 4.
    return max(1, (varinit.if_tall + _BADGE_GAP) // _ROW_PITCH)


def _ensure_badges():
    if _badges:
        return
    for i in range(_max_rows()):
        palette = displayio.Palette(2)
        palette[0] = (40, 40, 40)
        palette[1] = (255, 255, 255)
        bmp = displayio.Bitmap(_BADGE_W, _BADGE_H, 2)
        tg = displayio.TileGrid(bmp, pixel_shader=palette, x=_BADGE_X, y=i * _ROW_PITCH)
        tg.hidden = True
        varinit.group.append(tg)
        _badges.append(tg)


def _hex_to_rgb(h):
    h = str(h).strip().lstrip("#")
    if len(h) == 3: h = "".join(c * 2 for c in h)
    if len(h) != 6: return None
    try: return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except Exception: return None


def _luminance(rgb):
    r, g, b = rgb
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _host_white():
    # match the dimmed "white" used by the departures/minutes font (varinit.palette[2]),
    # not a maxed-out (255,255,255), so badge text brightness matches the rest of the display
    try:
        v = varinit.palette[2]
        return ((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF)
    except Exception:
        return (25, 25, 25)


def _accent_rgb():
    # the same global LED tone (amber/yellow/white, per settings["color"]) that
    # list/scroll/DSA/TfL DLR draw their text in by default - read live so a
    # brightness/color-theme change takes effect on this skin's next redraw too
    try:
        v = varinit.palette[1]
        return ((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF)
    except Exception:
        return (90, 45, 0)


_FLOOR = 15   # min output for non-zero channels
_CEIL  = 90   # max output (what a full 255 becomes)


def _finish_color(bg, fg):
    bg = bg or (25, 25, 25)
    orig = bg
    r, g, b = orig
    is_red = r > 140 and g < 100 and b < 100

    span = _CEIL - _FLOOR

    def _dim_channel(c):
        if c == 0:
            return 0
        return _FLOOR + int((c / 255.0) * span)

    bg = (_dim_channel(bg[0]), _dim_channel(bg[1]), _dim_channel(bg[2]))

    if is_red:
        fg = (0, 0, 0)
    else:
        fg = fg or (255, 255, 255)
        if fg == (255, 255, 255):
            fg = _host_white()
        else:
            fg = (_dim_channel(fg[0]), _dim_channel(fg[1]), _dim_channel(fg[2]))
    return bg, fg

def _parse_color(raw):
    # search.ch format: "bgHex~fgHex~flag" (flag seen but unused here)
    parts = str(raw).split("~")
    bg = _hex_to_rgb(parts[0]) if len(parts) > 0 else None
    fg = _hex_to_rgb(parts[1]) if len(parts) > 1 else None
    return _finish_color(bg, fg)


def _width(text, font_index):
    f = varinit.fonts[font_index]
    total = 0
    for c in str(text):
        if c not in f: c = "_"
        total += f[c][0] if isinstance(f[c][1], int) else len(f[c][1])
    return total


def _draw(text, x, y, color_index=2):
    # renderstring()'s sys_msg color override only applies to the host's own
    # int-row-bitmask fonts, not string-row fonts like this one, so sys_msg="white"
    # would silently be ignored here and fall through to the shared topbottom
    # palette's index 1 (the user's global accent color theme) instead. Draw
    # directly, writing "on" pixels to the requested topbottom palette index:
    # 2 (the app's fixed dimmed white) in color mode, to match the per-line
    # badge colors; 1 (the user's chosen accent LED tone) in regular mode, to
    # match list/scroll/DSA/TfL DLR's own default text color.
    font = varinit.fonts[_VBZ_FONT_INDEX]
    fontheight = font["fontheight"]
    pixwidth = x
    for character in str(text):
        if character not in font: character = "_"
        glyph = font[character]
        for col in range(glyph[0]):
            for row in range(fontheight):
                bit = glyph[row + 1][col]
                try: varinit.topbottom[pixwidth + col, row + y] = color_index if bit == "1" else 0
                except Exception: pass
        pixwidth += glyph[0]
    return pixwidth


# (The station is the app's business: this skin draws whatever country, operator and stop are
# chosen on the settings page. It used to switch station 1 to Zuerich HB on every redraw.)

def _draw_row(i, row, y):
    line = str(row[1])[:3]
    dest = str(row[2])
    mins = str(row[3])
    raw_color = row[5] if len(row) > 5 else ""
    raw_delay = row[6] if len(row) > 6 else ""

    color_mode = int(varinit.settings.get("vbz_color", 1))
    # Only the Swiss data carries a colour per line. Without one the line gets the classic box.
    if color_mode and _hex_to_rgb(str(raw_color).split("~")[0]) is None: color_mode = 0
    # A delay arrives as "+2" or, from some operators, as a number of minutes.
    if isinstance(raw_delay, int): raw_delay = ("+" if raw_delay >= 0 else "") + str(raw_delay)
    raw_delay = str(raw_delay or "")
    if color_mode:
        bg, fg = _parse_color(raw_color)
        text_color_index = 2  # host dimmed white - matches the per-line badge colors
    else:
        # Classic: the line number in black on a box in the accent colour (inverted).
        bg, fg = _accent_rgb(), (0, 0, 0)
        text_color_index = 1  # host accent LED tone, matching list/scroll/DSA/TfL DLR's default

    tg = _badges[i]
    tg.pixel_shader[0] = bg
    tg.pixel_shader[1] = fg
    tg.bitmap.fill(0)
    before = varinit.currentfont
    varinit.currentfont = _VBZ_FONT_INDEX
    line_w = _width(line, _VBZ_FONT_INDEX)
    # centred in the box (was pushed against its right edge)
    renderstring(line, target_bmp=tg.bitmap, target_offs=0, start_x=max(0, (_BADGE_W - line_w + 1) // 2))
    varinit.currentfont = before
    tg.hidden = False
    # the badge bitmap is filled edge-to-edge with the background color
    # regardless of how wide the line number text actually is, so destination
    # text must start past the badge's real right edge (its own x offset + width), not just past the text.
    dest_x = _BADGE_X + _BADGE_W + _DEST_GAP

    is_now = mins.strip().isdigit() and int(mins.strip()) <= 0
    tail = "now" if is_now else (mins + "'")  # "'" = live tick - every departure here is live
    # only append genuine realtime delays ("+2", "-1"); ignore "+0"/null/"X" (no data)
    if raw_delay and raw_delay[0] in ("+", "-") and raw_delay != "+0":
        tail += raw_delay
    tail_w = _width(tail, _VBZ_FONT_INDEX)
    tail_x = max(0, varinit.if_long - tail_w - 1)

    max_dest_w = max(0, tail_x - dest_x)
    while dest and _width(dest, _VBZ_FONT_INDEX) > max_dest_w:
        dest = dest[:-1]

    _draw(dest, dest_x, y, text_color_index)
    _draw(tail, tail_x, y, text_color_index)


def render():
    _ensure_badges()
    varinit.tg1.y, varinit.tg2.y = varinit.if_tall, varinit.if_tall
    varinit.tg3.x, varinit.tg3.y = 0, 0
    cls(varinit.topbottom)
    rows = get_departure(num="1")
    if not rows or rows[0][0] == "1":
        for tg in _badges: tg.hidden = True
        refresh()
        return time.monotonic()
    shown = rows[:_max_rows()]
    for i, row in enumerate(shown):
        _draw_row(i, row, i * _ROW_PITCH)
    for i in range(len(shown), len(_badges)):
        _badges[i].hidden = True
    refresh()
    return time.monotonic()


def animate_tick():
    return False


def message_active():
    return False


def refresh_settings():
    render()


def on_enter():
    return render()


def on_exit():
    for tg in _badges:
        tg.hidden = True

