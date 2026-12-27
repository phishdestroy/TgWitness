"""Render the animated README story: cover, feature cards, zero-trust case, installer, counters, tamper check and closing strip.

Every scene is one timeline in seconds. An attribute given as a list of (time, value) pairs is animated;
the still version of a scene is the same drawing sampled at its poster time.
"""
import argparse
import hashlib
from html import escape
from pathlib import Path
import re

OUT = Path(__file__).resolve().parents[1] / "docs/assets/presentation"
INK, SOFT, MUTE, DIM = "#f3f8fe", "#c9d8e8", "#93a9c1", "#5f7690"
BLUE, SKY, MINT, GOLD, RED = "#3d8bff", "#8ccfff", "#7fe3bf", "#f2c57c", "#ff7c6d"
LINE, PANEL, DEEP = "#22384f", "#0e1c2e", "#081120"
OUT_EASE, IN_OUT = ".16 1 .3 1", ".45 0 .2 1"


def number(value):
    return f"{value:.2f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)


def mix(a, b, part):
    """Value between two keyframes; colours and words switch in the middle."""
    if isinstance(a, tuple):
        return tuple(mix(x, y, part) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a + (b - a) * part)
    return a if part < .5 else b


class Scene:
    def __init__(self, faces, width, height, length, title, *, still=None):
        self.faces, self.width, self.height, self.length = faces, width, height, length
        self.title, self.still = title, still
        self.poster = 0.0
        self.defs, self.glyphs, self.body, self.serial = [], {}, [], 0

    def add(self, *parts):
        self.body.extend(parts)

    def name(self, prefix="x"):
        self.serial += 1
        return f"{prefix}{self.serial}"

    # --- time
    def sample(self, points, time, step=False):
        before = points[0]
        for point in points:
            if step and point[0] > time:
                return before[1]
            if point[0] >= time:
                span = point[0] - before[0]
                return mix(before[1], point[1], (time - before[0]) / span) if span else point[1]
            before = point
        return before[1]

    def frames(self, points):
        points = sorted(points, key=lambda point: point[0])
        if points[0][0] > 0:
            points.insert(0, (0, points[0][1]))
        if points[-1][0] < self.length:
            points.append((self.length, points[-1][1]))
        return points

    def timing(self, points, ease, discrete):
        times = ";".join(number(round(min(1.0, t / self.length), 5)) if 0 < t < self.length else ("0" if t <= 0 else "1")
                         for t, _ in points)
        mode = 'calcMode="discrete"' if discrete else (
            'calcMode="spline" keySplines="'
            + ";".join(ease if a[1] != b[1] else "0 0 1 1" for a, b in zip(points, points[1:])) + '"')
        return f'keyTimes="{times}" {mode} dur="{number(float(self.length))}s" repeatCount="indefinite"'

    def shape(self, tag, content="", ease=OUT_EASE, discrete=False, **attributes):
        """An element; list values become animations, the plain attribute holds the poster value."""
        plain, moving = [], []
        for key, value in attributes.items():
            key = key.rstrip("_").replace("_", "-")
            if isinstance(value, list):
                points = self.frames(value)
                step = discrete or not isinstance(points[0][1], (int, float)) and key not in ("fill", "stroke")
                if self.still is None:
                    moving.append(f'<animate attributeName="{key}" values="{";".join(number(v) for _, v in points)}" '
                                  f'{self.timing(points, ease, step)}/>')
                value = self.sample(points, self.poster, step)
            plain.append(f'{key}="{escape(number(value), quote=True)}"')
        inner = "".join(moving) + content
        return f'<{tag} {" ".join(plain)}' + (f">{inner}</{tag}>" if inner else "/>")

    def move(self, content, at=None, scale=None, turn=None, origin=(0, 0), opacity=None, ease=OUT_EASE, fade="0 0 1 1"):
        """Group with its own path, size, rotation and visibility over time."""
        def transform(kind, points, inner, text):
            points = self.frames(points)
            moving = "" if self.still is not None else (
                f'<animateTransform attributeName="transform" type="{kind}" '
                f'values="{";".join(text(v) for _, v in points)}" {self.timing(points, ease, False)}/>')
            return f'<g transform="{kind}({text(self.sample(points, self.poster))})">{moving}{inner}</g>'

        if scale or turn:
            x, y = origin
            content = f'<g transform="translate({number(-x)} {number(-y)})">{content}</g>'
            if turn:
                content = transform("rotate", turn, content, lambda v: number(float(v)))
            if scale:
                content = transform("scale", scale, content, lambda v: number(float(v)))
            content = f'<g transform="translate({number(x)} {number(y)})">{content}</g>'
        if at:
            content = transform("translate", at, content, lambda v: f"{number(float(v[0]))} {number(float(v[1]))}")
        if opacity:
            content = self.shape("g", content, ease=fade, opacity=opacity)
        return content

    # --- drawing
    def text(self, x, y, words, size, weight=500, fill=INK, anchor="start", track=0.0, mono=False):
        face = self.faces["mono" if mono else "sans"]
        ratio, pen, uses = size / face.units, 0.0, []
        for char in words:
            path, advance = face.glyph(char, weight)
            if path:
                key = (mono, char, face.key(char, weight))
                if key not in self.glyphs:
                    self.glyphs[key] = (f"g{len(self.glyphs)}", path)
                uses.append(f'<use href="#{self.glyphs[key][0]}" x="{round(pen)}"/>')
            pen += advance + track / ratio
        width = (pen - track / ratio) * ratio
        left = x - (width if anchor == "end" else width / 2 if anchor == "middle" else 0)
        return (f'<g aria-label="{escape(words, quote=True)}" fill="{fill}" transform="translate({number(float(left))} {number(float(y))}) '
                f'scale({ratio:.6f} -{ratio:.6f})">{"".join(uses)}</g>')

    def width_of(self, words, size, weight=500, track=0.0, mono=False):
        face = self.faces["mono" if mono else "sans"]
        return sum(face.glyph(char, weight)[1] * size / face.units + track for char in words) - track

    def typed(self, x, y, words, size, start, speed=26, fill=INK, end=None, caret=SKY, weight=500):
        """Mono text appearing letter by letter behind a caret."""
        step, clip = self.width_of("0", size, weight, mono=True), self.name("c")
        points = [(0, 0)] + [(start + n / speed, round(step * n, 1)) for n in range(1, len(words) + 1)]
        finish = start + len(words) / speed
        if end:
            points.append((end, 0))
        self.defs.append(f'<clipPath id="{clip}">' + self.shape("rect", discrete=True, x=number(float(x)), y=number(float(y - size)),
                                                                height=number(size * 1.5), width=points) + "</clipPath>")
        cursor = self.shape("rect", discrete=True, y=number(y - size * .82), width=number(step * .55), height=number(size * 1.05), rx=2, fill=caret,
                            x=[(t, x + v + 2) for t, v in points],
                            opacity=[(0, 0), (start, 1)] + [(finish + .4 * n, n % 2) for n in range(4)] + [(finish + 1.6, 0)])
        return f'<g clip-path="url(#{clip})">{self.text(x, y, words, size, weight, fill, mono=True)}</g>' + cursor

    def box(self, x, y, width, height, radius=16, fill=PANEL, stroke=LINE, line=1.5, **extra):
        return self.shape("rect", x=x, y=y, width=width, height=height, rx=radius, fill=fill, stroke=stroke, stroke_width=line, **extra)

    def check(self, x, y, size, start, color=MINT, end=None):
        """A tick that draws itself inside a disc."""
        k = size / 24
        end = end or self.length
        disc = self.shape("circle", cx=x, cy=y, r=size / 2, fill=color)
        tick = self.shape("path", d=f"M{number(x - 5.6 * k)} {number(y + .4 * k)}l{number(3.8 * k)} {number(3.8 * k)} {number(7.4 * k)} {number(-7.8 * k)}",
                          fill="none", stroke=DEEP, stroke_width=number(2.7 * k), stroke_linecap="round", stroke_linejoin="round",
                          pathLength=1, stroke_dasharray="1 1", stroke_dashoffset=[(0, 1), (start + .15, 1), (start + .5, 0), (end, 0)])
        return self.move(disc + tick, scale=[(0, 0), (start, 0), (start + .45, 1), (end - .01, 1), (end, 0)], origin=(x, y))

    def cross(self, x, y, size, start, color=RED, end=None):
        end, k = end or self.length, size / 24
        mark = (self.shape("circle", cx=x, cy=y, r=size / 2, fill=color)
                + f'<path d="M{number(x - 4.5 * k)} {number(y - 4.5 * k)}l{number(9 * k)} {number(9 * k)}m0 {number(-9 * k)}l{number(-9 * k)} {number(9 * k)}" '
                  f'stroke="{DEEP}" stroke-width="{number(2.7 * k)}" stroke-linecap="round" fill="none"/>')
        return self.move(mark, scale=[(0, 0), (start, 0), (start + .4, 1), (end - .01, 1), (end, 0)], origin=(x, y))

    def comet(self, path, start, stop, color):
        """A light running along a path, with a glowing tail."""
        faint = f'<path d="{path}" fill="none" stroke="{color}" stroke-opacity=".16" stroke-width="2" stroke-dasharray="3 7"/>'
        faint = self.move(faint, opacity=[(0, 0), (start - .3, 0), (start, 1), (stop + .3, 1), (stop + .9, 0)])
        tail = [(0, .3), (start, .3), (stop, -1.02)]
        shown = [(0, 0), (start - .01, 0), (start, 1), (stop, 1), (stop + .05, 0)]
        wide = self.shape("path", d=path, fill="none", stroke=color, stroke_width=12, stroke_opacity=".22", stroke_linecap="round",
                          pathLength=1, stroke_dasharray=".3 2", stroke_dashoffset=tail, ease=IN_OUT)
        core = self.shape("path", d=path, fill="none", stroke=color, stroke_width=3.5, stroke_linecap="round",
                          pathLength=1, stroke_dasharray=".3 2", stroke_dashoffset=tail, ease=IN_OUT)
        return faint + self.move(wide + core, opacity=shown)

    def ring(self, x, y, start, color, reach=70):
        """One expanding ripple."""
        return self.shape("circle", cx=x, cy=y, fill="none", stroke=color, stroke_width=2.5, r=[(0, 4), (start, 4), (start + 1, reach)],
                          opacity=[(0, 0), (start - .01, 0), (start, .8), (start + 1, 0)])

    def chip(self, x, y, words, color, size=15):
        width = self.width_of(words, size, 700, 1.1) + size * 1.5
        return (f'<rect x="{number(float(x))}" y="{number(float(y))}" width="{number(width)}" height="{number(size * 1.9)}" rx="{number(size * .95)}" '
                f'fill="{color}" fill-opacity=".14" stroke="{color}" stroke-opacity=".5"/>'
                + self.text(x + size * .75, y + size * 1.3, words, size, 700, color, track=1.1))

    def ground(self, radius=26, warm=False):
        """Night-blue stage with two slow lights and a fine dot grid."""
        w, h = self.width, self.height
        second = RED if warm else MINT
        self.defs.append(
            f'<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#0d1d33"/><stop offset=".55" stop-color="#081222"/>'
            f'<stop offset="1" stop-color="#060c18"/></linearGradient>'
            f'<radialGradient id="la"><stop stop-color="{BLUE}" stop-opacity=".34"/><stop offset="1" stop-color="{BLUE}" stop-opacity="0"/></radialGradient>'
            f'<radialGradient id="lb"><stop stop-color="{second}" stop-opacity=".17"/><stop offset="1" stop-color="{second}" stop-opacity="0"/></radialGradient>'
            f'<pattern id="dots" width="26" height="26" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1" fill="#9fc6ee" opacity=".13"/></pattern>'
            f'<linearGradient id="edge" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#3f6a96"/><stop offset=".5" stop-color="#1d3047"/><stop offset="1" stop-color="#2f5a66"/></linearGradient>'
            f'<clipPath id="stage"><rect width="{w}" height="{h}" rx="{radius}"/></clipPath>')
        half = self.length / 2
        self.add(f'<g clip-path="url(#stage)"><rect width="{w}" height="{h}" fill="url(#bg)"/>',
                 self.shape("ellipse", cx=[(0, w * .78), (half, w * .62), (self.length, w * .78)], cy=h * .1, rx=w * .5, ry=h * .75, fill="url(#la)", ease=IN_OUT),
                 self.shape("ellipse", cx=[(0, w * .12), (half, w * .3), (self.length, w * .12)], cy=h * 1.02, rx=w * .45, ry=h * .6, fill="url(#lb)", ease=IN_OUT),
                 f'<rect width="{w}" height="{h}" fill="url(#dots)"/>')

    def finish(self, radius=26):
        w, h = self.width, self.height
        self.add(f'</g><rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="{radius - 1}" fill="none" stroke="url(#edge)" stroke-width="2"/>')
        shapes = "".join(f'<path id="{key}" d="{path}"/>' for key, path in self.glyphs.values())
        title = escape(self.title, quote=True)
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="{title}">'
                f'<title>{title}</title><defs>{shapes}{"".join(self.defs)}</defs>{"".join(self.body)}</svg>\n')


def digests(*records):
    """Real SHA-256 links between the fictional records, shortened for display."""
    previous, result = "0" * 64, []
    for record in records:
        current = hashlib.sha256((previous + record).encode()).hexdigest()
        result.append((previous[:4] + "…" + previous[-4:], current[:4] + "…" + current[-4:]))
        previous = current
    return result


def mark(x, y, size):
    k = size / 48
    return (f'<g transform="translate({x} {y}) scale({number(k)})"><rect width="48" height="48" rx="13" fill="url(#logo)"/>'
            '<path d="M15 12h18a6 6 0 0 1 6 6v10a6 6 0 0 1-6 6H22l-5.6 4.6c-.5.4-1.4.1-1.4-.6V34a6 6 0 0 1-6-6V18a6 6 0 0 1 6-6Z" fill="#fff"/>'
            '<circle cx="24" cy="23" r="5.2" fill="none" stroke="#1d4ed8" stroke-width="2.6"/><circle cx="24" cy="23" r="1.8" fill="#1d4ed8"/></g>')


LOGO = '<linearGradient id="logo" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#3b82f6"/><stop offset="1" stop-color="#1d4ed8"/></linearGradient>'


# --- the cover
def cover(s, narrow):
    """One fictional message is written, edited and deleted; the journal keeps all three."""
    s.poster = 11.6
    s.ground()
    s.defs.append(LOGO + '<linearGradient id="sent" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#4a9bff"/><stop offset="1" stop-color="#2461ee"/></linearGradient>'
                  '<linearGradient id="face" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#ff8f7a"/><stop offset="1" stop-color="#c2417c"/></linearGradient>'
                  '<linearGradient id="beam"><stop stop-color="#7fe3bf" stop-opacity="0"/><stop offset=".85" stop-color="#7fe3bf" stop-opacity=".3"/><stop offset="1" stop-color="#d9fff0" stop-opacity=".9"/></linearGradient>')
    s.defs.append('<linearGradient id="head" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="700" y2="0" spreadMethod="reflect">'
                  '<stop stop-color="#8cc4ff"/><stop offset=".5" stop-color="#7fe3bf"/><stop offset="1" stop-color="#a9b8ff"/>'
                  + ("" if s.still is not None else f'<animateTransform attributeName="gradientTransform" type="translate" values="0 0;1400 0" dur="{s.length}s" repeatCount="indefinite"/>')
                  + "</linearGradient>")
    if narrow:
        px, py, pw, big = 36, 300, 568, 60
        s.add(mark(36, 36, 44), s.text(94, 69, "TgWitness", 32, 700))
        lines, sub = ((36, 152), (36, 222)), (36, 266)
    else:
        px, py, pw, big = 712, 46, 428, 67
        s.add(mark(60, 50, 46), s.text(120, 84, "TgWitness", 33, 700))
        lines, sub = ((57, 194), (57, 270)), (60, 328)
    s.add(s.text(*lines[0], "Messages change.", big, 800, track=-1.6), s.text(*lines[1], "Keep the evidence.", big, 800, "url(#head)", track=-1.6))
    if narrow:
        s.add(s.text(*sub, "Every version stays, signed and in order.", 26, 500, SOFT))
    else:
        s.add(s.text(sub[0], sub[1], "Capture Telegram chats. Every version stays,", 26, 500, SOFT),
              s.text(sub[0], sub[1] + 36, "signed and in order, for anyone to check.", 26, 500, SOFT))

    # chat window
    ph = 352
    window = (s.box(px, py, pw, ph, 22, "#0b1828", "#2b4663") + f'<path d="M{px} {py + 70}h{pw}" stroke="#1d3148" stroke-width="1.5"/>'
              + f'<circle cx="{px + 44}" cy="{py + 35}" r="20" fill="url(#face)"/>' + s.text(px + 44, py + 41, "HC", 17, 700, "#fff", "middle")
              + s.text(px + 76, py + 32, "Harbor Community", 20, 700) + s.text(px + 76, py + 54, "fictional chat", 15.5, 500, MUTE))
    s.add(window)
    bx, by, bw, bh = px + 24, py + 92, 318, 116
    # the message that changes
    s.add(s.move(f'<rect x="{bx + .75}" y="{by + .75}" width="{bw}" height="{bh - 1.5}" rx="18" fill="none" stroke="#3a5068" stroke-width="1.5" stroke-dasharray="7 8"/>'
                 + s.text(bx + bw / 2, by + 65, "Message deleted", 20, 500, DIM, "middle"),
                 opacity=[(0, 0), (8.0, 0), (8.5, 1), (13.3, 1), (13.7, 0)]))
    first = s.text(bx + 20, by + 62, "Refund guaranteed", 23, 600) + s.text(bx + 20, by + 92, "within 24 hours.", 23, 600)
    second = s.text(bx + 20, by + 62, "No refunds.", 23, 600) + s.text(bx + 20, by + 92, "Read the rules.", 23, 600)
    wipe, seen = s.name("w"), s.name("w")
    s.defs.append(f'<clipPath id="{wipe}">' + s.shape("rect", x=[(0, bx), (4.3, bx), (4.9, bx + bw)], y=by, width=bw, height=bh) + "</clipPath>"
                  f'<clipPath id="{seen}">' + s.shape("rect", x=bx, y=by, height=bh, width=[(0, 0), (4.3, 0), (4.9, bw)]) + "</clipPath>")
    bubble = (s.shape("rect", x=bx, y=by, width=bw, height=bh, rx=18, fill="#1a2f47", stroke=[(0, "#2f4d6d"), (4.2, "#2f4d6d"), (4.5, GOLD), (6.2, "#2f4d6d"), (7.2, "#2f4d6d"), (7.4, RED)], stroke_width=1.5)
              + s.text(bx + 20, by + 31, "Casey Lin", 16, 700, "#ff9d8b")
              + f'<g clip-path="url(#{wipe})">{first}</g><g clip-path="url(#{seen})">{second}</g>'
              + s.move(s.text(bx + bw - 16, by + 31, "14:02", 14.5, 500, MUTE, "end"), opacity=[(0, 1), (4.4, 1), (4.6, 0)])
              + s.move(s.text(bx + bw - 16, by + 31, "edited 14:31", 14.5, 500, GOLD, "end"), opacity=[(0, 0), (4.6, 0), (4.9, 1)])
              + s.shape("rect", y=by + 6, height=bh - 12, width=3, rx=1.5, fill=GOLD, x=[(0, bx), (4.3, bx), (4.9, bx + bw - 3)], opacity=[(0, 0), (4.29, 0), (4.3, 1), (4.8, 1), (4.95, 0)]))
    s.add(s.move(bubble, at=[(0, (0, 40)), (.5, (0, 40)), (1.1, (0, 0)), (7.3, (0, 0)), (7.38, (-7, 0)), (7.46, (7, 0)), (7.54, (-5, 0)), (7.62, (0, 0)), (13.9, (0, 0)), (14, (0, 40))],
                 opacity=[(0, 0), (.5, 0), (.9, 1), (7.7, 1), (8.1, 0)]))
    # dust of the deleted message
    dust, seed = [], 7
    for n in range(46):
        seed = (seed * 1103515245 + 12345) % 2147483648
        a, b, c = seed % 1000 / 1000, seed // 1000 % 1000 / 1000, seed // 1000000 % 1000 / 1000
        x, y, start = bx + a * bw, by + b * bh, 7.62 + a * .45
        dust.append(s.shape("circle", cx=[(0, x), (start, x), (start + 1.3, x + 30 + 90 * c)], cy=[(0, y), (start, y), (start + 1.3, y - 20 - 70 * b)], r=number(1.6 + 2.6 * c),
                            fill=(RED, "#5b86b3", "#ffd0c6")[n % 3], opacity=[(0, 0), (start - .01, 0), (start, .95), (start + 1.3, 0)]))
    s.add(*dust)
    # the reply that makes the edit matter
    reply = s.width_of("Great, paying now.", 21, 600) + 40
    rx, ry = px + pw - 24 - reply, py + 238
    s.add(s.move(f'<rect x="{number(rx)}" y="{ry}" width="{number(reply)}" height="74" rx="18" fill="url(#sent)"/>' + s.text(rx + 20, ry + 33, "Great, paying now.", 21, 600, "#fff")
                 + s.text(rx + reply - 16, ry + 58, "14:05", 14.5, 500, "#d5e6ff", "end"),
                 at=[(0, (0, 30)), (2.7, (0, 30)), (3.3, (0, 0)), (13.9, (0, 0)), (14, (0, 30))], opacity=[(0, 0), (2.7, 0), (3.1, 1), (13.4, 1), (13.8, 0)]))

    # journal
    links = digests("Refund guaranteed within 24 hours.", "No refunds. Read the rules.", "message.deleted")
    rows = (("1", "MESSAGE", SKY, "Refund guaranteed", "within 24 hours.", 1.5, "14:02"),
            ("2", "EDIT", GOLD, "No refunds.", "Read the rules.", 5.0, "14:31"),
            ("3", "DELETION", RED, "Removed from the chat.", "Both versions kept.", 8.5, "15:10"))
    if narrow:
        cw, ch, places = 568, 138, [(36, 700 + n * 160) for n in range(3)]
        top, foot = 676, 1204
    else:
        cw, ch, places = 340, 184, [(60 + n * 370, 452) for n in range(3)]
        top, foot = 428, 678
    for n, ((seq, kind, color, one, two, at, clock), (x, y), (before, after)) in enumerate(zip(rows, places, links)):
        s.add(f'<rect x="{x}" y="{y}" width="{cw}" height="{ch}" rx="18" fill="#0a1626" fill-opacity=".55" stroke="#274159" stroke-width="1.5" stroke-dasharray="5 9"/>')
        if n:
            if narrow:
                line, knot = f"M{x + 46} {y - 22}V{y}", (x + 46, y - 11)
            else:
                line, knot = f"M{x - 30} {y + ch / 2}H{x}", (x - 15, y + ch / 2)
            s.add(s.shape("path", d=line, stroke=MINT, stroke_width=4, stroke_linecap="round", pathLength=1, stroke_dasharray="1 1", stroke_dashoffset=[(0, 1), (at + .4, 1), (at + .9, 0)],
                          opacity=[(0, 0), (at + .35, 0), (at + .4, 1), (13.3, 1), (13.7, 0)]))
            s.add(s.move(s.ring(*knot, at + .9, MINT, 34), opacity=[(0, 1), (14, 1)]))
        if narrow:
            path = f"M{px + pw} {by + 58}Q622 {by + 58} 622 {by + 78}V{y + ch / 2 - 20}Q622 {y + ch / 2} {x + cw} {y + ch / 2}"
        else:
            goal = x + cw / 2
            path = (f"M{px} {by + 58}C{px - 150} {by + 58} {number(goal)} {y - 120} {number(goal)} {y}" if n < 2
                    else f"M{number(goal)} {py + ph}V{y}")
        s.add(s.comet(path, at - .9, at + .05, color))
        card = (f'<rect x="{x}" y="{y}" width="{cw}" height="{ch}" rx="18" fill="#10233a"/>'
                + s.shape("rect", x=x, y=y, width=cw, height=ch, rx=18, fill=color, opacity=[(0, 0), (at, .45), (at + .9, 0)])
                + f'<rect x="{x}" y="{y}" width="{cw}" height="{ch}" rx="18" fill="none" stroke="{color}" stroke-opacity=".55" stroke-width="1.8"/>'
                + s.text(x + 22, y + 37, "#" + seq, 19, 600, SOFT, mono=True) + s.chip(x + 60, y + 17, kind, color, 14))
        if narrow:
            card += (s.text(x + cw - 66, y + 37, clock, 18, 500, MUTE, "end") + s.text(x + 22, y + 78, one + " " + two, 23, 600)
                     + s.text(x + 22, y + 115, "prev " + before, 18, 500, MUTE, mono=True) + s.text(x + 262, y + 115, "hash " + after, 18, 500, MINT, mono=True))
        else:
            card += (s.text(x + 22, y + 81, one, 24, 600) + s.text(x + 22, y + 110, two, 24, 600)
                     + f'<path d="M{x + 22} {y + 128}h{cw - 44}" stroke="#2a4461" stroke-width="1.5"/>'
                     + s.text(x + 22, y + 161, before, 17, 500, MUTE, mono=True)
                     + f'<path d="M{x + 137} {y + 155}h24m-7 -6l7 6l-7 6" fill="none" stroke="{DIM}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
                     + s.text(x + 177, y + 161, after, 17, 500, MINT, mono=True))
        card += s.check(x + cw - 34, y + 31, 28, at + .45)
        s.add(s.move(s.move(card, scale=[(0, .82), (at - .02, .82), (at + .55, 1)], origin=(x + cw / 2, y + ch / 2)),
                     opacity=[(0, 0), (at - .02, 0), (at + .12, 1), (13.4, 1), (13.8, 0)]))
    # the check that runs over the finished journal
    left, right = places[0][0], places[-1][0] + cw
    if narrow:
        s.add(s.shape("rect", x=left - 8, width=cw + 16, height=3, fill="#d9fff0", y=[(0, top), (10.0, top), (11.1, foot - 40)], opacity=[(0, 0), (9.99, 0), (10, .9), (11, .9), (11.1, 0)], ease=IN_OUT))
    else:
        s.add(s.shape("rect", y=top + 6, width=180, height=ch + 36, fill="url(#beam)", x=[(0, left - 190), (10.0, left - 190), (11.2, right - 170)], opacity=[(0, 0), (9.99, 0), (10, 1), (11.0, 1), (11.2, 0)], ease=IN_OUT))
    note = "3 records. Nothing lost. Integrity verified."
    width = s.width_of(note, 21, 600) + 78
    x = (s.width - width) / 2
    s.add(s.move(f'<rect x="{number(x)}" y="{foot - 13}" width="{number(width)}" height="46" rx="23" fill="{MINT}" fill-opacity=".13" stroke="{MINT}" stroke-opacity=".55" stroke-width="1.5"/>'
                 + s.check(x + 28, foot + 10, 24, 11.2) + s.text(x + 52, foot + 17, note, 21, 600, "#c9f7e6"),
                 at=[(0, (0, 16)), (11, (0, 16)), (11.5, (0, 0)), (13.9, (0, 0)), (14, (0, 16))], opacity=[(0, 0), (11, 0), (11.3, 1), (13.4, 1), (13.8, 0)]))
    return s.finish()


# --- feature cards
def caption(s, title, line):
    s.add(s.text(44, 508, title, 41, 700, track=-.6), s.text(44, 555, line, 25.5, 500, MUTE))


def edits(s, narrow):
    """Three saved versions of one line; every changed word is marked."""
    s.poster = 7.4
    s.ground()
    rows = (("14:02", SKY, ("Deliver on ", "20 Nov", " for ", "48,000"), ()),
            ("14:31", GOLD, ("Deliver on ", "27 Nov", " for ", "48,000"), (1,)),
            ("15:10", GOLD, ("Deliver on ", "27 Nov", " for ", "64,000"), (3,)))
    s.add('<path d="M76 100V368" stroke="#29445f" stroke-width="3"/>',
          s.shape("path", d="M76 100V368", stroke=MINT, stroke_width=3, pathLength=1, stroke_dasharray="1 1",
                  stroke_dashoffset=[(0, 1), (1.6, 1), (2.2, .5), (3.8, .5), (4.4, 0), (9.5, 0), (9.8, 1)]))
    for n, (clock, color, words, changed) in enumerate(rows):
        at, y = .4 + n * 2.0, 52 + n * 134
        body = s.box(120, y, 656, 100, 18, "#10233a", color, 1.8) + s.text(146, y + 35, f"VERSION {n + 1}", 17, 700, color, track=1.2) + s.text(750, y + 35, clock, 19, 500, MUTE, "end")
        x = 146
        for k, word in enumerate(words):
            wide = s.width_of(word, 31, 600)
            if k in changed:
                body += s.shape("rect", x=number(x - 4), y=y + 46, height=42, rx=7, fill=MINT, fill_opacity=".2", width=[(0, 0), (at + .5, 0), (at + 1, wide + 8)])
            body += s.text(x, y + 78, word, 31, 600, MINT if k in changed else INK)
            x += wide
        if changed:
            old = rows[n - 1][2][changed[0]]
            left = 750 - s.width_of(old, 27, 600)
            body += s.move(s.text(left, y + 78, old, 27, 600, RED) + s.shape("path", d=f"M{number(left - 4)} {y + 69}H754", stroke=RED, stroke_width=3, pathLength=1, stroke_dasharray="1 1",
                                                                             stroke_dashoffset=[(0, 1), (at + .8, 1), (at + 1.2, 0)]), opacity=[(0, 0), (at + .5, 0), (at + .8, .9)])
        s.add(s.move(body, at=[(0, (60, 0)), (at, (60, 0)), (at + .7, (0, 0))], opacity=[(0, 0), (at, 0), (at + .3, 1), (9.4, 1), (9.8, 0)]),
              s.move(f'<circle cx="76" cy="{y + 50}" r="13" fill="{DEEP}" stroke="{color}" stroke-width="4"/>', scale=[(0, 0), (at + .1, 0), (at + .6, 1), (9.4, 1), (9.7, 0)], origin=(76, y + 50)))
    caption(s, "Every edit, side by side", "Each version keeps its time and its place in the journal.")
    return s.finish()


def channels(s, narrow):
    """A public link is pasted; posts and witnesses arrive without a login."""
    s.poster = 7.6
    s.ground()
    s.add(s.box(44, 48, 732, 76, 20, "#0b1828", "#34567a", 2), s.typed(72, 96, "t.me/s/harbor_news", 29, .4, 16, INK, end=9.5))
    s.add(s.move(f'<rect x="616" y="58" width="150" height="56" rx="14" fill="{BLUE}"/>' + s.text(691, 95, "Watch", 26, 700, "#fff", "middle"),
                 scale=[(0, 1), (1.9, 1), (2.0, .9), (2.35, 1)], origin=(691, 86)), s.ring(691, 86, 2.0, SKY, 110))
    for n, (words, clock) in enumerate((("New address for payments", "10:00"), ("The address was replaced", "10:07"))):
        at, y = 2.6 + n * .9, 152 + n * 96
        s.add(s.move(s.box(44, y, 440, 80, 16, "#10233a", LINE) + f'<circle cx="82" cy="{y + 40}" r="19" fill="{(SKY, GOLD)[n]}" fill-opacity=".22"/>'
                     f'<path d="M73 {y + 35}h18m-18 10h12" stroke="{(SKY, GOLD)[n]}" stroke-width="3" stroke-linecap="round"/>'
                     + s.text(114, y + 36, words, 24, 600) + s.text(114, y + 63, clock + (" edited" if n else " posted"), 18, 500, (MUTE, GOLD)[n]),
                     at=[(0, (0, 36)), (at, (0, 36)), (at + .6, (0, 0))], opacity=[(0, 0), (at, 0), (at + .3, 1), (9.4, 1), (9.8, 0)]))
    s.add(s.box(508, 152, 268, 272, 18, "#0b1828", LINE), s.text(530, 187, "SEEN BY", 17, 700, MUTE, track=1.4))
    for n, (who, late) in enumerate((("Web page", "14 s"), ("Account A", "2 s"), ("Account B", "3 s"))):
        at, y = 4.6 + n * .6, 232 + n * 58
        s.add(s.move(s.text(566, y + 8, who, 23, 600) + s.text(754, y + 7, late, 19, 500, MUTE, "end"), opacity=[(0, .22), (at, .22), (at + .3, 1), (9.4, 1), (9.8, .22)]), s.check(541, y, 27, at, end=9.6))
    s.add(s.move('<rect x="530" y="388" width="224" height="6" rx="3" fill="#1b3149"/>' + s.shape("rect", x=530, y=388, height=6, rx=3, fill=MINT, width=[(0, 0), (4.6, 0), (6.6, 224), (9.5, 224), (9.8, 0)]), opacity=[(0, 1), (10, 1)]))
    s.add(s.move(s.text(44, 384, "No login. No API key.", 25, 600, MINT), opacity=[(0, 0), (6.4, 0), (6.9, 1), (9.4, 1), (9.8, 0)]))
    caption(s, "Public channels, no account", "Paste a link. Several witnesses confirm the same post.")
    return s.finish()


def links(s, narrow):
    """One wallet found in separate chats becomes one picture."""
    s.poster = 7.4
    s.ground()
    cx, cy = 410, 226
    nodes = ((130, 98, "Refund desk", 1.0), (676, 92, "Harbor VIP", 1.6), (108, 346, "Support bot", 2.2), (694, 352, "Crypto help", 2.8), (410, 52, "Signals", 3.4))
    for n, (x, y, words, at) in enumerate(nodes):
        line = f"M{x} {y}L{cx} {cy}"
        s.add(s.shape("path", d=line, stroke="#4b7fb3", stroke_width=2.5, pathLength=1, stroke_dasharray="1 1", stroke_dashoffset=[(0, 1), (at + .2, 1), (at + .8, 0), (9.4, 0), (9.7, 1)]))
        for lap in range(2):
            go = at + 1 + lap * 2.4
            s.add(s.shape("circle", r=5.5, fill=GOLD, cx=[(0, x), (go, x), (go + .9, cx)], cy=[(0, y), (go, y), (go + .9, cy)], opacity=[(0, 0), (go - .01, 0), (go, 1), (go + .8, 1), (go + .9, 0)], ease=IN_OUT))
    for x, y, words, at in nodes:
        wide = s.width_of(words, 23, 600) + 62
        s.add(s.move(f'<rect x="{number(x - wide / 2)}" y="{y - 26}" width="{number(wide)}" height="52" rx="26" fill="#10233a" stroke="#3d6891" stroke-width="2"/>'
                     f'<circle cx="{number(x - wide / 2 + 26)}" cy="{y}" r="9" fill="{SKY}"/>' + s.text(x - wide / 2 + 44, y + 8, words, 23, 600),
                     scale=[(0, 0), (at, 0), (at + .55, 1), (9.4, 1), (9.7, 0)], origin=(x, y)))
    for lap in range(3):
        s.add(s.ring(cx, cy, 4.2 + lap * 1.7, GOLD, 150))
    s.add(s.move(f'<rect x="{cx - 128}" y="{cy - 44}" width="256" height="88" rx="22" fill="#2a2415" stroke="{GOLD}" stroke-width="2.5"/>'
                 + s.text(cx, cy - 8, "WALLET", 17, 700, GOLD, "middle", 1.6) + s.text(cx, cy + 25, "0x7a…41e9", 27, 500, INK, "middle", mono=True),
                 scale=[(0, 0), (.3, 0), (.9, 1), (4.1, 1), (4.3, 1.08), (4.7, 1), (9.4, 1), (9.7, 0)], origin=(cx, cy)))
    s.add(s.move(f'<rect x="{cx - 106}" y="{cy + 118}" width="212" height="46" rx="23" fill="{GOLD}" fill-opacity=".15" stroke="{GOLD}" stroke-opacity=".5" stroke-width="1.5"/>'
                 + s.text(cx, cy + 149, "found in 5 chats", 23, 600, GOLD, "middle"), at=[(0, (0, 14)), (4.4, (0, 14)), (4.9, (0, 0))], opacity=[(0, 0), (4.4, 0), (4.7, 1), (9.3, 1), (9.6, 0)]))
    caption(s, "One wallet, every chat", "Search text, images and speech. See who shares what.")
    return s.finish()


def report(s, narrow):
    """Pages fan out, charts grow and the seal lands."""
    s.poster = 7.6
    s.ground()
    s.defs.append('<linearGradient id="cover" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#1c4a6b"/><stop offset="1" stop-color="#0d2438"/></linearGradient>')
    paper, ink, faint = "#f2f6fa", "#17293b", "#b9c8d6"

    def page(x, turn, start, inner, fill=paper):
        body = f'<rect x="-128" y="-176" width="256" height="352" rx="12" fill="#02060c" fill-opacity=".45" transform="translate(5 9)"/><rect x="-128" y="-176" width="256" height="352" rx="12" fill="{fill}"/>' + inner
        return s.move(s.move(body, turn=[(0, 0), (start, 0), (start + .8, turn), (9.3, turn), (9.8, 0)]),
                      at=[(0, (410, 520)), (.3, (410, 520)), (start, (410, 226)), (start + .8, (x, 226)), (9.3, (x, 226)), (9.8, (410, 520))], opacity=[(0, 0), (.3, 0), (.5, 1), (9.5, 1), (9.8, 0)])
    rows = "".join(f'<rect x="-100" y="{-92 + n * 58}" width="200" height="44" rx="8" fill="{("#e3ecf4", "#fbeed8", "#fbe1dd")[n % 3]}"/><circle cx="-80" cy="{-70 + n * 58}" r="7" fill="{("#2f7de0", "#d09235", "#d9574a")[n % 3]}"/>'
                   f'<path d="M-62 {-76 + n * 58}h{(120, 92, 136, 104)[n]}M-62 {-64 + n * 58}h{(84, 128, 70, 96)[n]}" stroke="{faint}" stroke-width="5" stroke-linecap="round"/>' for n in range(4))
    s.add(page(656, 7, 1.3, s.text(-100, -124, "Timeline", 25, 700, ink) + rows))
    bars = "".join(s.shape("rect", x=-100 + n * 42, width=28, rx=5, fill=("#2f7de0", "#38b792", "#d09235")[n % 3], y=[(0, 20), (2.2 + n * .12, 20), (3.1 + n * .12, 20 - h)], height=[(0, 0), (2.2 + n * .12, 0), (3.1 + n * .12, h)])
                   for n, h in enumerate((44, 82, 58, 104, 72)))
    ring = "".join(s.shape("circle", cx=-52, cy=94, r=36, fill="none", stroke=c, stroke_width=17, pathLength=1, stroke_dasharray=f"{size} 1", transform=f"rotate({turn} -52 94)", stroke_dashoffset=[(0, size), (2.8, size), (3.9, 0)])
                   for c, size, turn in (("#2f7de0", ".5", -90), ("#38b792", ".3", 90), ("#d09235", ".2", 198)))
    s.add(page(164, -7, 1.3, s.text(-100, -124, "Activity", 25, 700, ink) + f'<path d="M-100 21H100" stroke="{faint}" stroke-width="2"/>' + bars + ring
               + f'<path d="M16 76h84M16 96h60M16 116h74" stroke="{faint}" stroke-width="6" stroke-linecap="round"/>'))
    front = ('<rect x="-128" y="-176" width="256" height="352" rx="12" fill="none" stroke="#4f86ab" stroke-width="1.5"/>' + s.text(-100, -128, "CASE FILE", 16, 700, MINT, track=1.8)
             + s.text(-100, -78, "A change", 35, 700) + s.text(-100, -38, "in the terms", 35, 700) + '<path d="M-100 -6h200" stroke="#4f86ab" stroke-width="1.5"/>'
             + s.text(-100, 28, "123 records", 20, 500, SOFT) + s.text(-100, 56, "3 chats", 20, 500, SOFT) + s.text(-100, 84, "fictional", 20, 500, SOFT))
    s.add(page(410, 0, .9, front, "url(#cover)"))
    stamp = (f'<rect x="-92" y="-31" width="184" height="62" rx="12" fill="#0c2a2a" fill-opacity=".9" stroke="{MINT}" stroke-width="4"/>' + s.text(0, 11, "SIGNED", 31, 700, MINT, "middle", 3))
    s.add(s.move(s.move(s.move(stamp, turn=[(0, -10), (10, -10)]), scale=[(0, 2.6), (4.6, 2.6), (4.95, 1), (10, 1)], ease=".6 0 .9 .4"), at=[(0, (424, 356)), (10, (424, 356))], opacity=[(0, 0), (4.6, 0), (4.8, 1), (9.2, 1), (9.5, 0)]), s.ring(424, 356, 4.95, MINT, 170))
    caption(s, "A report people can read", "Cover, charts and timeline in PDF, HTML or JSON.")
    return s.finish()


def timed(s, narrow):
    """A timed photo burns in the chat while its copy stays."""
    s.poster = 7.6
    s.ground()
    s.defs.append('<linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#5b4bd6"/><stop offset=".6" stop-color="#e8739a"/><stop offset="1" stop-color="#ffc48a"/></linearGradient>'
                  '<clipPath id="photo"><rect width="300" height="300" rx="22"/></clipPath>')
    picture = ('<g clip-path="url(#photo)"><rect width="300" height="300" fill="url(#sky)"/><circle cx="206" cy="118" r="34" fill="#fff1cf"/>'
               '<path d="M0 214L74 138l58 62 46-44 122 104v40H0Z" fill="#3a2a72"/><path d="M0 252l92-58 74 54 58-34 76 44v42H0Z" fill="#1d1742"/></g>')
    s.add(s.text(60, 58, "IN THE CHAT", 17, 700, MUTE, track=1.4), s.text(460, 58, "IN YOUR ARCHIVE", 17, 700, MUTE, track=1.4))
    for x in (60, 460):
        s.add(f'<rect x="{x}" y="80" width="300" height="300" rx="22" fill="#0b1828" stroke="#34506d" stroke-width="2" stroke-dasharray="8 9"/>')
    s.add(s.move(s.text(210, 238, "Photo expired", 25, 600, DIM, "middle"), opacity=[(0, 0), (5.6, 0), (6.1, 1), (9.4, 1), (9.8, 0)]))
    clock = ('<circle cx="150" cy="150" r="50" fill="#07101c" fill-opacity=".62"/>'
             + s.shape("circle", cx=150, cy=150, r=50, fill="none", stroke="#fff", stroke_width=6, stroke_linecap="round", pathLength=1, stroke_dasharray="1 1", transform="rotate(-90 150 150)",
                       stroke_dashoffset=[(0, 0), (1.4, 0), (5.0, 1)], ease="0 0 1 1"))
    for n in range(5):
        go = 1.4 + n * .72
        clock += s.move(s.text(150, 166, str(5 - n), 45, 700, "#fff", "middle"), opacity=[(0, 1 if n == 0 else 0), (go - (.01 if n else 0), 1 if n == 0 else 0), (go, 1), (go + .7, 1), (go + .72, 0)])
    s.add(s.move(s.move(picture + clock, scale=[(0, .9), (.4, .9), (.9, 1), (5.0, 1), (5.6, 1.12)], origin=(150, 150)), at=[(0, (60, 80)), (10, (60, 80))], opacity=[(0, 0), (.4, 0), (.8, 1), (5.0, 1), (5.6, 0)]))
    s.add(s.comet("M360 230C400 190 420 190 460 230", 1.3, 2.2, MINT))
    s.add(s.move(s.move(picture, scale=[(0, .3), (1.9, .3), (2.7, 1)], origin=(0, 150)), at=[(0, (460, 80)), (10, (460, 80))], opacity=[(0, 0), (1.9, 0), (2.2, 1), (9.4, 1), (9.8, 0)]))
    s.add(s.move('<rect x="478" y="318" width="120" height="44" rx="22" fill="#07101c" fill-opacity=".78"/>' + s.text(526, 348, "Saved", 22, 600, "#c9f7e6"), opacity=[(0, 0), (2.8, 0), (3.1, 1), (9.4, 1), (9.7, 0)]), s.check(503, 340, 26, 2.9, end=9.6))
    caption(s, "Timed media, kept", "Self-destructing files go first. Secret Chats too.")
    return s.finish()


def private(s, narrow):
    """Sessions and records stay on one machine; nothing is reported home."""
    s.poster = 7.6
    s.ground()
    s.add('<rect x="196" y="40" width="428" height="376" rx="34" fill="#0b1c2c" fill-opacity=".75"/>',
          s.shape("rect", x=196, y=40, width=428, height=376, rx=34, fill="none", stroke=MINT, stroke_width=2.5, stroke_dasharray="10 12", stroke_dashoffset=[(0, 0), (10, -220)], ease="0 0 1 1"),
          s.text(410, 82, "YOUR MACHINE", 18, 700, MINT, "middle", 1.8))
    s.add('<rect x="262" y="112" width="296" height="190" rx="16" fill="#07101c" stroke="#3d6891" stroke-width="3"/><path d="M232 318h356l-16 22H248Z" fill="#23425f"/>',
          f'<path d="M262 146h296" stroke="#22384f" stroke-width="2"/><circle cx="282" cy="129" r="5" fill="{RED}"/><circle cx="300" cy="129" r="5" fill="{GOLD}"/><circle cx="318" cy="129" r="5" fill="{MINT}"/>',
          s.text(338, 135, "127.0.0.1:8787", 17, 500, MUTE, mono=True))
    s.add(s.move('<path d="M410 160l52 18v40c0 34-24 54-52 66-28-12-52-32-52-66v-40Z" fill="#123a3c" stroke="#7fe3bf" stroke-width="4" stroke-linejoin="round"/>'
                 + s.shape("path", d="M388 222l16 16 30-32", fill="none", stroke=MINT, stroke_width=7, stroke_linecap="round", stroke_linejoin="round", pathLength=1, stroke_dasharray="1 1", stroke_dashoffset=[(0, 1), (.8, 1), (1.4, 0), (9.5, 0), (9.8, 1)]),
                 scale=[(0, .9), (.3, .9), (.9, 1), (5, 1.05), (9.6, 1), (10, .9)], origin=(410, 222)))
    s.add(s.text(410, 382, "encrypted sessions, local panel", 21, 500, SOFT, "middle"))
    # Telegram on the left, telemetry on the right
    s.add(s.box(28, 188, 128, 76, 18, "#10233a", "#3d6891", 2), s.text(92, 234, "Telegram", 22, 600, INK, "middle"))
    s.add(s.box(664, 188, 128, 76, 18, "#1c1720", "#6b3d42", 2), s.text(728, 234, "Telemetry", 21, 600, "#c79a98", "middle"))
    for n in range(4):
        go = .6 + n * 2.2
        s.add(s.comet("M156 212H262", go, go + .9, SKY), s.comet("M262 242H156", go + 1.0, go + 1.8, MINT))
    s.add('<path d="M624 226h40" stroke="#6b3d42" stroke-width="3" stroke-dasharray="4 7"/>')
    for go in (1.6, 4.4, 7.0):
        s.add(s.shape("circle", r=7, cy=226, fill=RED, cx=[(0, 566), (go, 566), (go + .5, 616), (go + .9, 590)], opacity=[(0, 0), (go - .01, 0), (go, 1), (go + .5, 1), (go + .9, 0)]), s.ring(620, 226, go + .5, RED, 40))
    s.add(s.cross(728, 300, 34, 2.3, end=9.7), s.move(s.text(728, 350, "never sent", 20, 600, RED, "middle"), opacity=[(0, 0), (2.5, 0), (2.9, 1), (9.4, 1), (9.7, 0)]))
    caption(s, "Runs on your machine", "Self-hosted, with encrypted sessions and no telemetry.")
    return s.finish()


# --- wide scenes
def tamper(s, narrow):
    """One word is changed; the hash stops matching and the verifier names the record."""
    s.poster = 7.6
    s.ground(warm=True)
    texts = ["Order opened", "Price agreed", "Paid 48,000", "Goods sent", "Order closed"][:4 if narrow else 5]
    links = digests(*texts)
    fake = hashlib.sha256(b"Paid 4,800").hexdigest()
    hit, back = 4.6, 11.0
    title = s.text(44, 84, "Change one word.", 47, 700, track=-.8) + s.text(44, 140, "The check fails.", 47, 700, RED, track=-.8)
    if narrow:
        s.add(title)
        w, h, spots = 552, 112, [(44, 186 + n * 144) for n in range(4)]
        console = (44, 776, 552, 128)
    else:
        s.add(s.text(56, 86, "Change one word.", 45, 700, track=-.8), s.text(56 + s.width_of("Change one word. ", 45, 700, -.8), 86, "The check fails.", 45, 700, RED, track=-.8),
              s.text(56, 126, "Each record carries the hash of the one before it.", 24, 500, MUTE))
        w, h, spots = 196, 172, [(56 + n * 223, 172) for n in range(5)]
        console = (56, 392, 1088, 92)
    for n, (words, (x, y), (before, after)) in enumerate(zip(texts, spots, links)):
        bad, broken = n == 2, n > 2
        if n:
            line = f"M{x + w / 2} {y - 32}V{y}" if narrow else f"M{x - 27} {y + h / 2}H{x}"
            colors = [(0, MINT), (hit + 1.1, MINT), (hit + 1.3, RED), (back, RED), (back + .4, MINT)] if broken else MINT
            gap = [(0, 0), (hit + 1.1, 0), (hit + 1.4, .5), (back, .5), (back + .4, 0)] if broken else 0
            s.add(s.shape("path", d=line, stroke=colors, stroke_width=5, stroke_linecap="round", pathLength=1, stroke_dasharray="1 1", stroke_dashoffset=gap))
        edge = [(0, "#3a6f77"), (hit + .5, "#3a6f77"), (hit + .8, RED), (back, RED), (back + .4, "#3a6f77")] if bad or broken else "#3a6f77"
        body = s.shape("rect", x=x, y=y, width=w, height=h, rx=16, fill=[(0, "#0f2437"), (hit + .5, "#0f2437"), (hit + .8, "#2c1a24"), (back, "#2c1a24"), (back + .4, "#0f2437")] if bad else "#0f2437", stroke=edge, stroke_width=2)
        body += s.text(x + 20, y + 35, f"RECORD {n + 1}", 15.5, 700, MUTE, track=1.2)
        line_y = y + 74 if narrow else y + 78
        if bad:
            keep = [(0, 1), (hit, 1), (hit + .05, 0), (back, 0), (back + .05, 1)]
            lost = [(0, 0), (hit, 0), (hit + .05, 1), (back, 1), (back + .05, 0)]
            lead = s.width_of("Paid ", 24, 600)
            body += s.text(x + 20, line_y, "Paid ", 24, 600) + s.move(s.text(x + 20 + lead, line_y, "48,000", 24, 600), opacity=keep)
            body += s.move(f'<rect x="{number(x + 15 + lead)}" y="{line_y - 24}" width="{number(s.width_of("4,800", 24, 600) + 10)}" height="33" rx="7" fill="{RED}" fill-opacity=".25"/>'
                           + s.text(x + 20 + lead, line_y, "4,800", 24, 600, "#ffb4aa"), opacity=lost)
        else:
            body += s.text(x + 20, line_y, words, 24, 600)
        hx, hy = (x + 20, y + 100) if narrow else (x + 20, y + 142)
        size = 18
        if not narrow:
            body += f'<path d="M{x + 20} {y + 104}h{w - 40}" stroke="#29445f" stroke-width="1.5"/>'
        if bad:
            body += s.move(s.text(hx, hy, after, size, 500, MINT, mono=True), opacity=[(0, 1), (hit + .3, 1), (hit + .32, 0), (back, 0), (back + .05, 1)])
            for k in range(6):
                flick = hashlib.sha256(bytes([k])).hexdigest()
                go = hit + .32 + k * .09
                body += s.move(s.text(hx, hy, flick[:4] + "…" + flick[-4:], size, 500, GOLD, mono=True), opacity=[(0, 0), (go - .005, 0), (go, 1), (go + .085, 1), (go + .09, 0)])
            body += s.move(s.text(hx, hy, fake[:4] + "…" + fake[-4:], size, 500, RED, mono=True), opacity=[(0, 0), (hit + .86, 0), (hit + .88, 1), (back, 1), (back + .05, 0)])
        else:
            body += s.text(hx, hy, after, size, 500, MINT if not broken else MUTE, mono=True)
        cx, cy = x + w - 27, y + 29
        seen = .9 + n * .45
        body += s.check(cx, cy, 26, seen, end=hit + .5 if bad else hit + 1.3 if broken else 13.6)
        if bad:
            body += s.cross(cx, cy, 26, hit + .8, end=back)
        if n > 1:
            body += s.check(cx, cy, 26, back + .3 + n * .12, end=13.6)
        s.add(s.move(body, at=[(0, (0, 0)), (hit + .5, (0, 0)), (hit + .58, (-6, 0)), (hit + .66, (6, 0)), (hit + .74, (-4, 0)), (hit + .82, (0, 0))]) if bad else
              s.move(body, opacity=[(0, 1), (hit + 1.1, 1), (hit + 1.5, .5), (back, .5), (back + .4, 1)]) if broken else body)
    # the hand that edits the record
    x, y = spots[2]
    tx, ty = x + 20 + s.width_of("Paid 48,", 24, 600), (y + 74 if narrow else y + 78)
    s.add(s.move('<path d="M0 0l0 25 6.5-5.6 4.4 9.8 5-2.2-4.4-9.6 8.6-.6Z" fill="#fff" stroke="#07101c" stroke-width="2" stroke-linejoin="round"/>', ease=IN_OUT,
                 at=[(0, (tx + 150, ty + 190)), (3.3, (tx + 150, ty + 190)), (4.3, (tx, ty - 4)), (5.0, (tx, ty - 4)), (6.0, (tx + 130, ty + 150))], opacity=[(0, 0), (3.3, 0), (3.6, 1), (5.4, 1), (5.9, 0)]),
          s.ring(tx, ty - 6, 4.45, RED, 60))
    # the verifier
    x, y, w, h = console
    s.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="16" fill="#050b15" stroke="#22384f" stroke-width="1.5"/>', s.text(x + 24, y + 38, "$", 20, 500, DIM, mono=True))
    first, second = "python verify.py evidence.zip", "Changed content at event 3"
    cy, step = y + 72, s.width_of("0", 20, 500, mono=True)
    if narrow:
        cy = y + 88
    s.add(s.typed(x + 24 + 2 * step, y + 38, first, 20, .2, 40, SOFT, end=3.4), s.move(s.check(x + 35, cy - 7, 22, 3.0, end=hit + .3) + s.text(x + 56, cy, "Integrity verified.", 21, 600, MINT), opacity=[(0, 0), (2.9, 0), (3.1, 1), (hit + .2, 1), (hit + .4, 0)]))
    s.add(s.typed(x + 24 + 2 * step, y + 38, first, 20, 5.6, 40, SOFT, end=13.4),
          s.move(s.cross(x + 35, cy - 7, 22, 6.6) + s.text(x + 56, cy, second, 21, 600, RED), at=[(0, (-14, 0)), (6.5, (-14, 0)), (6.9, (0, 0))], opacity=[(0, 0), (6.5, 0), (6.7, 1), (back, 1), (back + .3, 0)]))
    s.add(s.move(s.check(x + 35, cy - 7, 22, back + .5) + s.text(x + 56, cy, "Original restored. Integrity verified.", 21, 600, MINT), opacity=[(0, 0), (back + .4, 0), (back + .7, 1), (13.5, 1), (13.9, 0)]))
    return s.finish()


def install(s, narrow):
    """The one-line installer and its own four steps."""
    s.poster = 9.6
    s.ground()
    if narrow:
        x, y, w, h, size = 28, 28, 584, 368, 21
        command = ("curl -fsSL \\", "  https://get.destroy.tools/install.sh | bash")
    else:
        x, y, w, h, size = 44, 40, 736, 340, 20
        command = ("curl -fsSL https://get.destroy.tools/install.sh | bash",)
    s.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="18" fill="#050b15" stroke="#2b4663" stroke-width="2"/><path d="M{x} {y + 48}h{w}" stroke="#1a2c42" stroke-width="2"/>'
          + "".join(f'<circle cx="{x + 28 + n * 22}" cy="{y + 24}" r="6.5" fill="{c}"/>' for n, c in enumerate((RED, GOLD, MINT))) + s.text(x + w / 2, y + 31, "one command", 18, 500, DIM, "middle"))
    step = s.width_of("0", size, 500, mono=True)
    s.add(s.text(x + 24, y + 88, "$", size, 500, MINT, mono=True))
    left, start = x + 24 + (1.6 if narrow else 2) * step, .4
    for n, words in enumerate(command):
        s.add(s.typed(left if n == 0 else x + 24, y + 88 + n * 34, words, size - (1 if narrow else 0), start, 34, INK, end=11.4))
        start += len(words) / 34
    top = y + 88 + len(command) * 34 + 12
    for n, (words, at) in enumerate((("1/4  Download", 2.7), ("2/4  Verify", 3.7), ("3/4  Install", 4.7), ("4/4  Program files installed", 6.2))):
        ly = top + n * 42
        s.add(s.move(s.text(x + 24, ly, words, size, 500, SOFT, mono=True), opacity=[(0, 0), (at, 0), (at + .15, 1), (11.2, 1), (11.5, 0)]), s.check(x + w - 40, ly - 7, 25, at + .7, end=11.4))
        if n == 1:
            note = "signatures verified"
            s.add(s.move(s.text(x + w - 66, ly, note, size - 3, 500, MINT, "end", mono=True), opacity=[(0, 0), (at + .7, 0), (at + 1, 1), (11.2, 1), (11.5, 0)]))
    by = top + 4 * 42 - 14
    s.add(f'<rect x="{x + 24}" y="{by}" width="{w - 48}" height="8" rx="4" fill="#14263b"/>',
          s.shape("rect", x=x + 24, y=by, height=8, rx=4, fill=MINT, width=[(0, 0), (2.7, 0), (3.5, w * .24), (4.5, w * .47), (6.0, w * .8), (6.9, w - 48), (11.3, w - 48), (11.6, 0)], ease=IN_OUT))
    if not narrow:
        px, py = 812, 40
        tile = lambda n, c, words: (f'<rect x="{px + 22}" y="{py + 104 + n * 70}" width="300" height="56" rx="14" fill="{c}" fill-opacity=".12" stroke="{c}" stroke-opacity=".45" stroke-width="1.5"/>'
                                    f'<circle cx="{px + 50}" cy="{py + 132 + n * 70}" r="8" fill="{c}"/>' + s.text(px + 72, py + 140 + n * 70, words, 22, 600))
        window = (f'<rect x="{px}" y="{py}" width="344" height="340" rx="18" fill="#0b1a2b" stroke="#3d6891" stroke-width="2"/><path d="M{px} {py + 48}h344" stroke="#22384f" stroke-width="2"/>'
                  + s.text(px + 172, py + 31, "127.0.0.1:8787", 18, 500, MUTE, "middle", mono=True) + s.text(px + 22, py + 84, "What do you need?", 23, 700))
        s.add(s.move(s.move(window, scale=[(0, .86), (7.0, .86), (7.7, 1), (11.3, 1), (11.7, .86)], origin=(px + 172, py + 170)), opacity=[(0, .12), (6.9, .12), (7.2, 1), (11.3, 1), (11.7, .12)]))
        for n, (c, words) in enumerate(((SKY, "Just download"), (MINT, "Follow chats"), (GOLD, "Evidence for a case"))):
            go = 7.4 + n * .22
            s.add(s.move(tile(n, c, words), at=[(0, (26, 0)), (go, (26, 0)), (go + .6, (0, 0))], opacity=[(0, 0), (go, 0), (go + .3, 1), (11.2, 1), (11.6, 0)]))
    return s.finish()


def numbers(s, narrow):
    """Counters roll to the published figures."""
    s.poster = 6
    s.ground(20)
    items = (("3,598,381", "records in published runs"), ("48", "archives, all verified"), ("25", "interface languages"), ("0", "accounts for public channels"))
    if narrow:
        spots, size, small = ((166, 92), (474, 92), (166, 220), (474, 220)), 44, 19.5
    else:
        spots, size, small = ((159, 88), (449, 88), (714, 88), (1024, 88)), 50, 21
    for n, ((value, words), (x, y)) in enumerate(zip(items, spots)):
        digit = max(s.width_of(str(k), size, 600) for k in range(10))
        widths = [s.width_of(c, size, 600) if c == "," else digit for c in value]
        left = x - sum(widths) / 2
        clip = s.name("d")
        s.defs.append(f'<clipPath id="{clip}"><rect x="{number(left - 6)}" y="{number(y - size * .86)}" width="{number(sum(widths) + 12)}" height="{number(size * 1.06)}"/></clipPath>')
        cells = ""
        for k, char in enumerate(value):
            if char == ",":
                cells += s.text(left, y, char, size, 600)
            else:
                stop = 1.4 + k * .18 + n * .25
                turns = (int(char) or 10) + (10 if k % 2 else 0)
                reel = "".join(s.text(left + digit / 2, y - m * size * 1.25, str(m % 10), size, 600, INK, "middle") for m in range(turns + 1))
                cells += s.move(reel, at=[(0, (0, 0)), (.3, (0, 0)), (stop + .9, (0, turns * size * 1.25)), (11.4, (0, turns * size * 1.25)), (12, (0, 0))], ease=".2 .7 .1 1")
            left += widths[k]
        s.add(f'<g clip-path="url(#{clip})">{cells}</g>', s.text(x, y + 38, words, small, 500, MUTE, "middle"))
        if not narrow and n:
            edge = (318, 581, 847)[n - 1]
            s.add(f'<path d="M{edge} 42V132" stroke="#29445f" stroke-width="1.5"/>')
    if narrow:
        s.add('<path d="M40 150H600M320 36V264" stroke="#29445f" stroke-width="1.5"/>')
    return s.finish(20)


def trust(s, narrow):
    """The zero-trust case: a signed answer by ranked lawyers, and what its own file shows."""
    s.poster = 11.8
    s.ground(warm=True)
    s.defs.append(f'<linearGradient id="hot" x1="0" y1="0" x2="1" y2="0"><stop stop-color="{RED}"/><stop offset="1" stop-color="{GOLD}"/></linearGradient>'
                  '<linearGradient id="paper" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#f4f8fc"/><stop offset="1" stop-color="#d5e1ec"/></linearGradient>')
    left, close = 36 if narrow else 60, [(13.4, 1), (13.8, 0)]
    big = 53 if narrow else 58
    lines = (142, 204, 252, 286) if narrow else (132, 198, 242, 274)
    s.add(s.chip(left, 40, "ZERO TRUST CASE STUDY", RED, 15),
          s.text(left - 2, lines[0], "Top lawyers signed.", big, 800, track=-1.4), s.text(left - 2, lines[1], "The file disagreed.", big, 800, "url(#hot)", track=-1.4),
          s.text(left, lines[2], "One GDPR request. 106 days. Two signatures.", 24, 500, SOFT), s.text(left, lines[3], "Real documents, checked byte by byte.", 24, 500, SOFT))
    # who signed, with the rankings the firm publishes itself
    wide = 568 if narrow else 590
    for n, (who, rank) in enumerate((("Dr. Tobias Schelinski", "The Best Lawyers in Germany 2026: IT law"), ("Dr. Patrick Zurheide, LL.M.", "Taylor Wessing: five JUVE stars for data law"))):
        at, y = .5 + n * .5, (316 if narrow else 302) + n * 74
        star = "".join(("M" if k == 0 else "L") + f"{number(left + 34 + r * dx)} {number(y + 32 + r * dy)}" for k, (r, dx, dy) in enumerate(
            (15 if k % 2 == 0 else 6.4, *((0, -1), (.588, -.809), (.951, -.309), (.951, .309), (.588, .809), (0, 1), (-.588, .809), (-.951, .309), (-.951, -.309), (-.588, -.809))[k]) for k in range(10))) + "Z"
        body = (s.box(left, y, wide, 64, 16, "#152136", GOLD, 1.6, stroke_opacity=".55")
                + s.move(f'<path d="{star}" fill="{GOLD}"/>', scale=[(0, 0), (at + .3, 0), (at + .8, 1.25), (at + 1.1, 1)], origin=(left + 34, y + 32))
                + s.text(left + 66, y + 28, who, 21, 700) + s.text(left + 66, y + 51, rank, 18, 500, GOLD))
        s.add(s.move(body, at=[(0, (-40, 0)), (at, (-40, 0)), (at + .7, (0, 0))], opacity=[(0, 0), (at, 0), (at + .3, 1), *close]))
    # the answer: text, boxes over it, and one keystroke
    px, py, pw = (36, 482, 568) if narrow else (690, 40, 450)
    row, rows = 40, 6
    sheet = (f'<rect x="{px + 8}" y="{py + 10}" width="{pw}" height="396" rx="14" fill="#000" fill-opacity=".35"/><rect x="{px}" y="{py}" width="{pw}" height="396" rx="14" fill="url(#paper)"/>'
             + s.text(px + 26, py + 42, "Answer under Art. 15 GDPR", 23, 700, "#13243a") + s.text(px + 26, py + 68, "Annex 1, 830 pages", 17.5, 500, "#50657c")
             + f'<path d="M{px + 26} {py + 84}h{pw - 52}" stroke="#a9bbcd" stroke-width="1.5"/>')
    split = 170 if narrow else 144
    for n in range(rows):
        y = py + 96 + n * row
        sheet += s.text(px + 34, y + 22, "login", 18, 500, "#1b3a5e", mono=True) + s.text(px + 34 + split, y + 22, "complaint text", 18, 500, "#1b3a5e", mono=True)
        go, lift = 2.4 + n * .16, 5.9 + n * .12
        for x, w in ((px + 26, split - 14), (px + 26 + split, pw - 52 - split)):
            sheet += s.shape("rect", x=x, y=y, height=30, rx=3, fill="#0a0f16", width=[(0, 0), (go, 0), (go + .3, w), (13.9, w), (14, 0)], opacity=[(0, 1), (lift, 1), (lift + .4, .1), (13.7, .1), (13.9, 1)])
        sheet += s.shape("rect", x=px + 26, y=y, height=30, rx=3, fill=BLUE, fill_opacity=".32", width=[(0, 0), (5.6 + n * .12, 0), (6.0 + n * .12, pw - 52), (13.7, pw - 52), (13.8, 0)])
    fy = py + 366
    sheet += s.check(px + 40, fy - 6, 25, 1.7) + s.text(px + 62, fy, "Qualified signature", 19, 600, "#1a5c49")
    s.add(s.move(sheet, at=[(0, (0, 36)), (1.1, (0, 36)), (1.8, (0, 0))], opacity=[(0, 0), (1.1, 0), (1.5, 1), *close]))
    key = f'<rect x="{px + pw - 150}" y="{fy - 34}" width="124" height="46" rx="11" fill="#13243a"/>' + s.text(px + pw - 88, fy - 4, "Ctrl + A", 20, 600, "#fff", "middle", mono=True)
    s.add(s.move(s.move(key, scale=[(0, .7), (4.6, .7), (5.0, 1), (5.4, 1), (5.5, .88), (5.75, 1)], origin=(px + pw - 88, fy - 11)), opacity=[(0, 0), (4.6, 0), (4.8, 1), *close]),
          s.ring(px + pw - 88, fy - 11, 5.5, BLUE, 90))
    # what had to be believed, and what the file shows
    cw, ch = (276, 178) if narrow else (258, 178)
    spots = [(36 + n % 2 * 292, 904 + n // 2 * 194) for n in range(4)] if narrow else [(60 + n * 274, 466) for n in range(4)]
    facts = (("QUALIFIED SIGNATURE", "905,672", "characters still readable", "under the black boxes"), ("CLEANED BY HAND", "36 seconds", "from creation to last", "change, for 830 pages"),
             ("THIRD-PARTY RIGHTS", "1,800+", "other people's logins", "left in the same file"), ("REGARDLESS OF DETAILS", "50 of 1,995", "complaints left readable,", "1,944 covered over"))
    for n, ((claim, value, one, two), (x, y)) in enumerate(zip(facts, spots)):
        at, base = 6.9 + n * .85, 2.0 + n * .2
        card = (f'<rect x="{x}" y="{y}" width="{cw}" height="{ch}" rx="18" fill="#101f33"/>'
                + s.shape("rect", x=x, y=y, width=cw, height=ch, rx=18, fill=RED, opacity=[(0, 0), (at, 0), (at + .12, .4), (at + 1, .06), (13.4, .06), (13.8, 0)])
                + s.shape("rect", x=x, y=y, width=cw, height=ch, rx=18, fill="none", stroke_width=1.8, stroke=[(0, "#5f5540"), (at, "#5f5540"), (at + .2, "#b4564d")])
                + s.text(x + 20, y + 35, claim, 15, 700, GOLD, track=.7)
                + f'<path d="M{x + 20} {y + 54}h{cw - 40}" stroke="#2a4461" stroke-width="1.5"/>')
        shown = s.text(x + 20, y + 102, value, 39, 700, INK, track=-.6) + s.text(x + 20, y + 132, one, 18, 500, SOFT) + s.text(x + 20, y + 156, two, 18, 500, SOFT)
        card += s.move(s.check(x + 33, y + 103, 25, base + .3) + s.text(x + 56, y + 110, "Taken on trust", 20, 600, MUTE), opacity=[(0, 1), (at - .1, 1), (at + .1, 0)])
        card += s.move(shown, at=[(0, (0, 18)), (at + .1, (0, 18)), (at + .7, (0, 0))], opacity=[(0, 0), (at + .1, 0), (at + .4, 1)])
        s.add(s.move(card, opacity=[(0, 0), (base, 0), (base + .4, 1), *close]))
    note = "Zero trust: check the file, not the title."
    width, foot = s.width_of(note, 22, 600) + 80, 1316 if narrow else 672
    x = (s.width - width) / 2
    s.add(s.move(f'<rect x="{number(x)}" y="{foot - 13}" width="{number(width)}" height="48" rx="24" fill="{MINT}" fill-opacity=".13" stroke="{MINT}" stroke-opacity=".55" stroke-width="1.5"/>'
                 + s.check(x + 29, foot + 11, 25, 10.9) + s.text(x + 54, foot + 18, note, 22, 600, "#c9f7e6"),
                 at=[(0, (0, 16)), (10.7, (0, 16)), (11.2, (0, 0))], opacity=[(0, 0), (10.7, 0), (11, 1), *close]))
    return s.finish()


def notice(s, narrow):
    """A slim closing strip that leads to the operator notice."""
    s.poster = 5
    s.ground(20, warm=True)
    size, close = 35 if narrow else 36, [(9.4, 1), (9.8, 0)]
    first, second = "GDPR, violated.", "Doctors, unpunished."
    left = 36 if narrow else 44
    spots = ((left, 58), (left, 104)) if narrow else ((left, 73), (left + s.width_of(first, size, 800, -.8) + 14, 73))
    for n, (words, fill, (x, y)) in enumerate(zip((first, second), (INK, RED), spots)):
        at = .3 + n * .5
        s.add(s.move(s.text(x, y, words, size, 800, fill, track=-.8), at=[(0, (-24, 0)), (at, (-24, 0)), (at + .7, (0, 0))], opacity=[(0, 0), (at, 0), (at + .4, 1), *close]))
    # the stamp lands, then the link lights up
    cx, cy = (528, 76) if narrow else (806, 60)
    wide = s.width_of("IMPUNITY", 22, 800, 2.4) + 32
    stamp = (f'<rect x="{number(cx - wide / 2)}" y="{cy - 22}" width="{number(wide)}" height="44" rx="8" fill="{RED}" fill-opacity=".1" stroke="{RED}" stroke-width="2.6"/>'
             + s.text(cx, cy + 8, "IMPUNITY", 22, 800, RED, "middle", track=2.4))
    s.add(s.move(s.move(f'<g transform="rotate(-6 {cx} {cy})">{stamp}</g>', scale=[(0, 2.2), (1.7, 2.2), (2.0, .94), (2.2, 1)], origin=(cx, cy)), opacity=[(0, 0), (1.7, 0), (1.9, 1), *close]),
          s.ring(cx, cy, 2.0, RED, 90))
    words = "Operator notice"
    width = s.width_of(words, 20, 600) + 74
    x, y = (left, 134) if narrow else (1200 - 44 - width, 37)
    glow = [(0, .1), (3, .1), (3.6, .28), (4.6, .1), (6.4, .1), (7.0, .28), (8.0, .1)]
    s.add(s.shape("rect", x=number(x), y=y, width=number(width), height=46, rx=23, fill=SKY, fill_opacity=glow, stroke=SKY, stroke_opacity=".6", stroke_width=1.5), s.text(x + 22, y + 30, words, 20, 600),
          s.move(f'<path d="M{number(x + width - 40)} {y + 23}h18m-7 -7l7 7l-7 7" fill="none" stroke="{SKY}" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>',
                 at=[(0, (0, 0)), (3, (0, 0)), (3.5, (5, 0)), (4.2, (0, 0)), (6.4, (0, 0)), (6.9, (5, 0)), (7.6, (0, 0))]))
    return s.finish(20)


SCENES = {
    "story-cover": (cover, (1200, 742), (640, 1262), 14, "Messages change. Keep the evidence. A fictional chat message is written, edited and deleted; the signed journal keeps all three records and passes verification."),
    "story-edits": (edits, (820, 600), None, 10, "Every edit, side by side: three saved versions of one fictional message with the changed words marked."),
    "story-channels": (channels, (820, 600), None, 10, "Public channels without an account: a link is pasted, posts arrive and three witnesses confirm them. Fictional channel."),
    "story-links": (links, (820, 600), None, 10, "One fictional wallet is found in five chats and joined into one picture."),
    "story-report": (report, (820, 600), None, 10, "A report with a cover, charts and a timeline is assembled and signed. Fictional case."),
    "story-timed": (timed, (820, 600), None, 10, "A self-destructing photo expires in the chat while its copy stays in the archive. Illustration."),
    "story-private": (private, (820, 600), None, 10, "Everything runs on your machine: encrypted sessions, a local panel and no telemetry."),
    "story-tamper": (tamper, (1200, 524), (640, 944), 14, "Change one word and the check fails: a linked chain of five records breaks at the changed one and the verifier names it. Fictional records."),
    "story-install": (install, (1200, 420), (640, 424), 12, "The one-line installer downloads, verifies and installs TgWitness, then the panel opens on this computer."),
    "story-trust": (trust, (1200, 734), (640, 1378), 14, "Zero trust case study. Dr. Tobias Schelinski and Dr. Patrick Zurheide of Taylor Wessing signed a GDPR answer. In its file 905,672 characters stay readable under black boxes; the 830-page file took 36 seconds; it holds the logins of more than 1,800 other people; 50 of 1,995 complaints were left readable."),
    "story-notice": (notice, (1200, 120), (640, 206), 10, "GDPR, violated. Doctors, unpunished. Operator notice."),
    "story-numbers": (numbers, (1200, 168), (640, 300), 12, "3,598,381 records in published runs, 48 archives, all verified, 25 interface languages, 0 accounts needed for public channels."),
}


def render(faces, only=(), out=OUT):
    for name, (draw, wide, tall, length, title) in SCENES.items():
        if only and not any(part in name for part in only):
            continue
        for narrow, size in ((False, wide), (True, tall)):
            if not size:
                continue
            for still in (None, True):
                scene = Scene(faces, *size, length, title, still=still)
                text = draw(scene, narrow)
                target = out / (name + ("-mobile" if narrow else "") + ("-static" if still else "") + ".svg")
                target.write_text(text, encoding="utf-8", newline="\n")
                print(target.name, len(text.encode()))


class Face:
    """Outlines of one variable or static font."""
    def __init__(self, path, variable=True):
        from fontTools.ttLib import TTFont
        self.path, self.variable, self.fonts = path, variable, {}
        self.units = TTFont(path)["head"].unitsPerEm

    def key(self, char, weight):
        return weight if self.variable else 0

    def glyph(self, char, weight):
        from fontTools.pens.svgPathPen import SVGPathPen
        from fontTools.ttLib import TTFont
        from fontTools.varLib.instancer import instantiateVariableFont
        weight = self.key(char, weight)
        if weight not in self.fonts:
            font = TTFont(self.path)
            font = instantiateVariableFont(font, {"wght": weight}) if self.variable else font
            self.fonts[weight] = (font.getGlyphSet(), font.getBestCmap())
        glyphs, names = self.fonts[weight]
        if ord(char) not in names:
            raise ValueError(f"The font has no letter {char!r}")
        glyph, pen = glyphs[names[ord(char)]], SVGPathPen(glyphs, ntos=lambda value: str(round(value)))
        glyph.draw(pen)
        return re.sub(r"\s+", " ", pen.getCommands()), glyph.width


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--font", type=Path, required=True, help="Manrope variable font")
    parser.add_argument("--mono", type=Path, required=True, help="JetBrains Mono Medium")
    parser.add_argument("--only", nargs="*", default=(), help="Render only scenes whose name contains one of these words")
    args = parser.parse_args()
    render({"sans": Face(args.font), "mono": Face(args.mono, variable=False)}, args.only)


if __name__ == "__main__":
    main()
