from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from agenda import DAYS, clock_label, time_range

PAGE_SIZE = 5
GUTTER = 126
COLUMN = 282
HEIGHT = 1260
HEADER = 120
BOTTOM = HEIGHT - 24
TINTS = {"High": "#402b3b", "Medium": "#3b352b", "Low": "#1c393c"}
COLORS = {"High": "#ff7985", "Medium": "#ffcf5e", "Low": "#61dfad"}


@lru_cache(maxsize=32)
def font(size, bold=False):
    # The first face in the macOS Futura collection is Futura Medium.
    for path in ("/System/Library/Fonts/Supplemental/Futura.ttc",
                 "/System/Library/Fonts/Supplemental/Arial" + (" Bold" if bold else "") + ".ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans" + ("-Bold" if bold else "") + ".ttf",
                 "C:/Windows/Fonts/arial" + ("bd" if bold else "") + ".ttf"):
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


@lru_cache(maxsize=512)
def wrap(name, face, width):
    lines = []
    while name:
        n, upper = 1, len(name)
        while n < upper:
            mid = (n + upper + 1) // 2
            if face.getlength(name[:mid]) <= width:
                n = mid
            else:
                upper = mid - 1
        if n < len(name) and name[n] != " " and " " in name[:n]:
            n = name.rfind(" ", 0, n)
        lines.append(name[:n])
        name = name[n:].lstrip()
    return tuple(lines)


def minutes(value):
    hour, minute = map(int, value.split(":"))
    return 60 * hour + minute


def week_bounds(dates):
    # Include every page so stepping through a busy day never shifts the clock.
    items = [row for events in dates.values() for row in events]
    if not items:
        return None
    return min(minutes(r["start"]) for r in items), max(minutes(r["end"]) for r in items)


def time_y(value, bounds):
    first, last = bounds
    return HEADER + round((value - first) * (BOTTOM - HEADER) / (last - first))


def ticks(bounds):
    first, last = bounds
    step = next(n for n in (5, 15, 30, 60, 120) if (last-first) <= 16*n)
    yield first
    for value in range((first//step + 1)*step, last, step):
        if HEADER + 40 <= time_y(value, bounds) <= BOTTOM - 40:
            yield value
    yield last


def lanes(events):
    """Assign simultaneous events separate lanes only within their overlap group."""
    group, ends = [], []
    for row in sorted(events, key=lambda r: (r["start"], r["end"])):
        if group and row["start"] >= max(ends):
            for item, lane in group:
                yield item, lane, len(ends)
            group, ends = [], []
        lane = next((i for i, end in enumerate(ends) if end <= row["start"]), len(ends))
        if lane == len(ends):
            ends.append(row["end"])
        else:
            ends[lane] = row["end"]
        group.append((row, lane))
    for item, lane in group:
        yield item, lane, len(ends)


def draw_event(draw, left, right, top, bottom, row):
    color = COLORS[row["priority"]]
    size = bottom - top
    radius = min(12, size // 3)
    draw.rounded_rectangle((left, top, right, bottom-1), radius, TINTS[row["priority"]],
                           outline="#111521" if size >= 10 else None, width=1)
    draw.rounded_rectangle((left, top, left+6, bottom-1), min(3, radius), color)
    width = right - left - 18
    if size < 24 or width < 70:
        draw.rectangle((left+4, top, right, bottom-1), color)
        return False

    label = time_range(row) + ("  W" if row["weekly"] else "")
    time_face = next((font(pt, True) for pt in range(min(30, size//3), 13, -2)
                      if font(pt, True).getlength(label) <= width), None)
    show_time = time_face is not None and size >= 60
    gap = 6 if size < 90 else 12
    reserved = time_face.size + gap if show_time else 0
    for pt in (44, 40, 36, 32, 28, 25, 22, 20, 18, 16, 14):
        face = font(pt, True)
        lines = wrap(row["name"], face, width)
        spacing = round(pt * 1.15)
        limit = (size - reserved - 6) // spacing
        if len(lines) <= limit and all(face.getlength(word) <= width for word in row["name"].split()):
            break
    limit = max(1, limit)
    if len(lines) > limit:
        lines = list(lines[:limit])
        while face.getlength(lines[-1] + "…") > width:
            lines[-1] = lines[-1][:-1]
        lines[-1] += "…"
    center = (left+right)//2 + 3
    base = top + (size - reserved - spacing*len(lines))//2
    if show_time:
        draw.text((center, base + time_face.size//2), label, color, time_face, anchor="mm")
    for k, line in enumerate(lines):
        draw.text((center, base + reserved + spacing//2 + k*spacing), line, "#f7f9ff", face, anchor="mm")
    return True


def draw_grid(dates, today, page, compact=None):
    start = page * PAGE_SIZE
    bounds = week_bounds(dates)
    canvas = Image.new("RGB", (GUTTER + COLUMN*7, HEIGHT), "#111521")
    draw = ImageDraw.Draw(canvas)
    heading, body = font(38, True), font(32, True)
    tick_marks = list(ticks(bounds)) if bounds else []
    if bounds:
        for value in tick_marks:
            label = clock_label(f"{value//60:02}:{value%60:02}")
            draw.text((GUTTER-10, time_y(value, bounds)), label, "#b8c7de", font(23, True), anchor="rm")
    for i, (day, events) in enumerate(dates.items()):
        x = GUTTER + i * COLUMN
        active = day == today
        draw.rounded_rectangle((x+3, 4, x+COLUMN-4, HEIGHT-5), 18,
                               "#23304c" if active else "#1c2230",
                               outline="#78baff" if active else None, width=3)
        draw.text((x+COLUMN//2, 39), DAYS[i], "#ffffff", heading, anchor="mm")
        draw.text((x+COLUMN//2, 89), day.strftime("%m/%d") + ("  TODAY" if active else ""),
                  "#91caff" if active else "#c8d3e6", body, anchor="mm")
        if not bounds:
            continue
        for value in tick_marks:
            y = time_y(value, bounds)
            draw.line((x+6, y, x+COLUMN-7, y), "#3d506f" if active else "#30394b", 2)
        for row, lane, count in lanes(events[start:start+PAGE_SIZE]):
            left = x + 8 + (COLUMN-12)*lane//count
            right = x + 3 + (COLUMN-12)*(lane+1)//count
            top = time_y(minutes(row["start"]), bounds)
            bottom = time_y(minutes(row["end"]), bounds)
            if not draw_event(draw, left, right, top, bottom, row) and compact is not None:
                compact.append((day, row))
    output = BytesIO()
    canvas.save(output, "PNG")
    output.seek(0)
    return output
