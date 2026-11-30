"""Chat images drawn on the server from the signed journal.

The panel draws images in the browser and asks the server to sign their SHA-256; the server then vouches for the image
bytes and the records named, not for what the picture shows. Here the server reads each message's recorded version
from the journal, draws the pages itself with the fonts shipped with TgWitness, computes every page's SHA-256 and signs
the result together with the renderer, template, language, style and the record of every shown version."""
import hashlib
import io
import json
import tempfile
import unicodedata
import zipfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal

import PIL
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont, features
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import i18n
from .image_attestation import FORMAT_V3, SERVER_MEANING, journal_head
from .store import preview_media, utcnow
from .verify import fingerprint

RENDERER = "tgwitness-image-render"
RENDERER_VERSION = 2
TEMPLATE_VERSION = 2
MAX_MESSAGES = 2000
WIDTH, MARGIN, PAGE_HEIGHT = 1080, 48, 2400
TITLE_LINES = 3
FONTS = Path(__file__).with_name("fonts")
REGULAR = ("NotoSans-Regular.ttf", "NotoSansArabic-Regular.ttf", "NotoSansHebrew-Regular.ttf",
           "NotoSansDevanagari-Regular.ttf", "NotoSansBengali-Regular.ttf", "NotoSansThai-Regular.ttf",
           "NotoSansSymbols-Regular.ttf", "NotoSansSymbols2-Regular.ttf", "NotoSansMath-Regular.ttf",
           "NotoEmoji-Regular.ttf", "NotoSansOgham-Regular.ttf", "NotoSansMono-Regular.ttf")
BOLD = ("NotoSans-Bold.ttf",) + REGULAR[1:]
MONO = ("NotoSansMono-Regular.ttf",) + REGULAR[:-1]
STYLES = {
    "light": {"background": "#ffffff", "text": "#111827", "muted": "#6b7280", "accent": "#1d4ed8", "rule": "#e5e7eb",
              "warning": "#b91c1c"},
    "dark": {"background": "#111827", "text": "#f3f4f6", "muted": "#9ca3af", "accent": "#93c5fd", "rule": "#374151",
             "warning": "#fca5a5"},
    "classic": {"background": "#fbfaf6", "text": "#1f2937", "muted": "#5f5f5f", "accent": "#1f4e79", "rule": "#d6d3c7",
                "warning": "#9b1c1c"},
}
CONTENT = ("message.new", "message.snapshot", "message.recovered", "message.edited")
STATES = ("message.deleted", "message.missing_on_recheck")
IGNORABLE = frozenset("\u200c\u200d\ufe0e\ufe0f")
BREAKS = frozenset("/-?&=._,:;|\\")
TAB = 4
TIME_BASIS = {"zone": "UTC",
              "sent": "Telegram message date as recorded in the journal",
              "edited": "Telegram edit date as recorded in the journal",
              "recorded": "Collector clock when TgWitness wrote the record",
              "drawn": "Server clock when the pages were drawn"}


class ServerImage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    style: Literal["light", "dark", "classic"]
    message_ids: list[int] = Field(min_length=1, max_length=MAX_MESSAGES)
    language: str | None = None

    @field_validator("language")
    @classmethod
    def known(cls, value):
        if value is not None and value != "en" and value not in i18n.LOCALE_FILES:
            raise ValueError("Unsupported panel language")
        return value


@lru_cache(maxsize=None)
def coverage(name):
    with TTFont(FONTS / name, lazy=True) as font:
        return frozenset(font.getBestCmap())


@lru_cache(maxsize=None)
def font_digest(name):
    return hashlib.sha256((FONTS / name).read_bytes()).hexdigest()


def layout():
    return "raqm" if features.check("raqm") else "basic"


@lru_cache(maxsize=None)
def font(name, size):
    engine = ImageFont.Layout.RAQM if layout() == "raqm" else ImageFont.Layout.BASIC
    return ImageFont.truetype(str(FONTS / name), size, layout_engine=engine)


def regional(char):
    return 0x1F1E6 <= ord(char) <= 0x1F1FF


def joins(cluster, char):
    previous, code = cluster[-1], ord(char)
    if previous == "\r" and char == "\n":
        return True
    if previous in "\r\n" or char in "\r\n\t":
        return False
    if previous == "\u200d" or char in IGNORABLE or char == "\u20e3":
        return True
    if unicodedata.category(char) in ("Mn", "Me", "Mc"):
        return True
    if 0x1F3FB <= code <= 0x1F3FF or 0xE0020 <= code <= 0xE007F:
        return True
    if regional(char) and len(cluster) == 1 and regional(cluster):
        return True
    return unicodedata.combining(previous) == 9 and unicodedata.category(char) == "Lo"


def clusters(text):
    found = []
    for char in text:
        if found and joins(found[-1], char):
            found[-1] += char
        else:
            found.append(char)
    return found


def bidi_class(cluster):
    for char in cluster:
        kind = unicodedata.bidirectional(char)
        if kind not in ("NSM", "BN"):
            return kind
    return "NSM"


def base_level(kinds):
    for kind in kinds:
        if kind == "L":
            return 0
        if kind in ("R", "AL"):
            return 1
    return 0


def levels(kinds, base):
    edge = "R" if base else "L"
    kinds = list(kinds)
    for index, kind in enumerate(kinds):
        if kind == "NSM":
            kinds[index] = kinds[index - 1] if index else "ON"
    strong = edge
    for index, kind in enumerate(kinds):
        if kind in ("L", "R", "AL"):
            strong = kind
        elif kind == "EN" and strong == "AL":
            kinds[index] = "AN"
    kinds = ["R" if kind == "AL" else kind for kind in kinds]
    for index in range(1, len(kinds) - 1):
        before, after = kinds[index - 1], kinds[index + 1]
        if kinds[index] == "ES" and before == after == "EN":
            kinds[index] = "EN"
        elif kinds[index] == "CS" and before == after and before in ("EN", "AN"):
            kinds[index] = before
    index = 0
    while index < len(kinds):
        end = index
        while end < len(kinds) and kinds[end] == "ET":
            end += 1
        if end > index and (index and kinds[index - 1] == "EN" or end < len(kinds) and kinds[end] == "EN"):
            kinds[index:end] = ["EN"] * (end - index)
        index = max(end, index + 1)
    strong = edge
    for index, kind in enumerate(kinds):
        if kind in ("L", "R"):
            strong = kind
        elif kind == "EN" and strong == "L":
            kinds[index] = "L"
    index = 0
    while index < len(kinds):
        if kinds[index] in ("L", "R", "EN", "AN"):
            index += 1
            continue
        end = index
        while end < len(kinds) and kinds[end] not in ("L", "R", "EN", "AN"):
            end += 1
        before = edge if index == 0 else "L" if kinds[index - 1] == "L" else "R"
        after = edge if end == len(kinds) else "L" if kinds[end] == "L" else "R"
        kinds[index:end] = [before if before == after else edge] * (end - index)
        index = end
    if base:
        return [1 if kind == "R" else 2 for kind in kinds]
    return [0 if kind == "L" else 1 if kind == "R" else 2 for kind in kinds]


def reorder(runs):
    found = [run[1] for run in runs]
    odd = [level for level in found if level % 2]
    if not odd:
        return runs
    runs = list(runs)
    for level in range(max(found), min(odd) - 1, -1):
        index = 0
        while index < len(runs):
            if runs[index][1] < level:
                index += 1
                continue
            end = index
            while end < len(runs) and runs[end][1] >= level:
                end += 1
            runs[index:end] = runs[index:end][::-1]
            index = end
    return runs


class Line:
    def __init__(self, items, marks, base, soft):
        self.items, self.levels, self.base, self.soft = items, list(marks), base, soft
        end = len(items)
        while end and (items[end - 1].isspace()):
            end -= 1
            self.levels[end] = base

    @property
    def text(self):
        return "".join(self.items)


class Writer:
    """Draws text with the first shipped font that has each character and counts characters none of them has."""

    def __init__(self, size, bold=False, mono=False):
        self.size, self.names, self.missing, self.used = size, MONO if mono else BOLD if bold else REGULAR, 0, set()
        self.ascent = font(self.names[0], size).getmetrics()[0]

    def pick(self, cluster):
        needed = [ord(char) for char in cluster if char not in IGNORABLE] or [ord(cluster[0])]
        found = next((name for name in self.names if all(code in coverage(name) for code in needed)), None)
        return found or next((name for name in self.names if ord(cluster[0]) in coverage(name)), None)

    def shaped(self, items, level):
        if layout() == "raqm":
            return "".join(items), {"direction": "rtl" if level % 2 else "ltr"}
        return "".join(items[::-1] if level % 2 else items), {}

    def span(self, name, items, level):
        if name == "\t":
            return len(items) * TAB * font(self.names[0], self.size).getlength(" ")
        text, options = self.shaped(items, level)
        return font(name, self.size).getlength(text, **options)

    def runs(self, line, count=False):
        runs = []
        for cluster, level in zip(line.items, line.levels):
            if cluster == "\t":
                name = "\t"
            else:
                name = self.pick(cluster)
                if name is None:
                    if count and not (cluster.isspace() or ord(cluster[0]) < 32):
                        self.missing += 1
                    name = self.names[0]
            if runs and runs[-1][0] == name and runs[-1][1] == level:
                runs[-1][2].append(cluster)
            else:
                runs.append([name, level, [cluster]])
        return reorder(runs)

    def measure(self, items, base=0):
        return self.width(Line(items, [base] * len(items), base, False))

    def width(self, line):
        if isinstance(line, str):
            line = self.paragraph(line)
        return sum(self.span(name, items, level) for name, level, items in self.runs(line))

    def paragraph(self, text):
        items = clusters(text)
        kinds = [bidi_class(item) for item in items]
        base = base_level(kinds)
        return Line(items, levels(kinds, base), base, False)

    def draw(self, canvas, x, y, line, fill, width=None):
        if isinstance(line, str):
            line = self.paragraph(line)
        runs = self.runs(line, count=True)
        if line.base and width is not None:
            x += max(0, width - sum(self.span(name, items, level) for name, level, items in runs))
        baseline = y + self.ascent
        for name, level, items in runs:
            if name != "\t":
                self.used.add(name)
                text, options = self.shaped(items, level)
                canvas.text((x, baseline), text, font=font(name, self.size), fill=fill, anchor="ls", **options)
            x += self.span(name, items, level)

    def fit(self, items, start, end, width):
        used, index = 0.0, start
        while index < end:
            used += self.measure([items[index]])
            if used > width and index > start:
                break
            index += 1
        if index >= end:
            return end
        for cut in range(index, start + max(1, (index - start) // 2), -1):
            if items[cut - 1] in BREAKS:
                return cut
        return index

    def wrap(self, text, width):
        lines = []
        for paragraph in (text or "").replace("\r\n", "\n").split("\n"):
            whole = self.paragraph(paragraph)
            items, marks, base = whole.items, whole.levels, whole.base
            tokens = []
            for index, item in enumerate(items):
                space = item.isspace()
                if tokens and tokens[-1][2] == space:
                    tokens[-1][1] = index + 1
                else:
                    tokens.append([index, index + 1, space])
            found, start, used = [], 0, 0.0
            for first, last, space in tokens:
                size = self.measure(items[first:last], base)
                if space or used + size <= width:
                    used += size
                    continue
                if first > start:
                    found.append((start, first, False))
                    start, used = first, 0.0
                if size <= width:
                    used = size
                    continue
                while start < last:
                    cut = self.fit(items, start, last, width)
                    if cut >= last:
                        used = self.measure(items[start:last], base)
                        break
                    found.append((start, cut, True))
                    start = cut
            found.append((start, len(items), False))
            lines += [Line(items[a:b], marks[a:b], base, soft) for a, b, soft in found]
        return lines


def say(words, text, **values):
    out = words.get(text)
    out = out if isinstance(out, str) else text
    for key, value in values.items():
        out = out.replace("{" + key + "}", str(value))
    return out


def stamp(value):
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") + " UTC"


def messages(store, chat_id, message_ids):
    """Each message's recorded versions and state notices, from the journal, in record order."""
    wanted, found = sorted(set(message_ids)), {}
    kinds = CONTENT + STATES
    with store.reading() as db:
        for start in range(0, len(wanted), 500):
            part = wanted[start:start + 500]
            for row in db.execute(
                    "SELECT seq,hash,kind,message_id,payload,observed_at,source_at FROM events WHERE chat_id=? AND message_id IN (%s) "
                    "AND kind IN (%s) ORDER BY seq" % (",".join("?" * len(part)), ",".join("?" * len(kinds))),
                    (chat_id, *part, *kinds)):
                found.setdefault(row[3], []).append({"seq": row[0], "hash": row[1], "kind": row[2], "message_id": row[3],
                                                     "payload": json.loads(row[4]), "observed_at": row[5],
                                                     "source_at": row[6]})
    missing = [mid for mid in wanted if mid not in found]
    if missing:
        raise ValueError("Some messages have no saved record in this chat. Refresh the chat and choose them again.")
    return [found[mid] for mid in wanted]


def recorded(words, record):
    return (say(words, "Record #{n}", n=record["seq"]) + " · "
            + say(words, "Recorded: {time} (collector clock)", time=stamp(record["observed_at"])))


def block(records, words):
    versions = [r for r in records if r["kind"] in CONTENT]
    current = versions[-1] if versions else None
    deleted = next((r for r in records if r["kind"] == "message.deleted"), None)
    missing = next((r for r in records if r["kind"] == "message.missing_on_recheck"), None)
    payload = current["payload"] if current else {}
    sender = payload.get("sender_observation") or {}
    author = sender.get("display_name") or (("@" + sender["username"]) if sender.get("username") else None) \
        or (str(payload["sender_id"]) if payload.get("sender_id") else None) or "—"
    sent = next((v["payload"].get("sent_at") for v in versions if v["payload"].get("sent_at")), None)
    heading = say(words, "Message #{id}", id=records[0]["message_id"]) \
        + (" · " + say(words, "Sent: {time} (Telegram date)", time=stamp(sent)) if sent else "")
    status = [say(words, "Deleted") if deleted else say(words, "Not found at recheck") if missing else "",
              say(words, "Edited · {n} versions", n=len(versions)) if len(versions) > 1 else ""]
    shown, previous = [], None
    for number, version in enumerate(versions, 1):
        body = version["payload"]
        text = body.get("text") if isinstance(body.get("text"), str) else ""
        label = ""
        if len(versions) > 1:
            label = say(words, "Revision {n} / {m}", n=number, m=len(versions))
            if version["kind"] == "message.edited" and body.get("edited_at"):
                label += " · " + say(words, "Edited: {time} (Telegram edit date)", time=stamp(body["edited_at"]))
        notes = []
        if number == 1 and version["kind"] == "message.edited":
            notes.append(say(words, "The earlier version was not captured."))
        attachments = []
        kind, info = preview_media(body.get("raw"))
        if kind or body.get("media_capture"):
            name = info.get("file_name") or info.get("mime_type") or say(words, "File")
            attachments.append(say(words, "Attachment") + ": " + str(name))
        same = previous is not None and previous == text
        shown.append({"label": label, "notes": notes, "text": None if same else text,
                      "unchanged": say(words, "Text unchanged from revision {n}", n=number - 1) if same else "",
                      "attachments": attachments, "record": recorded(words, version), "hash": version["hash"]})
        previous = text
    if current is None:
        shown.append({"label": "", "notes": [], "attachments": [], "unchanged": "", "record": "", "hash": "",
                      "text": say(words, "Deleted before TgWitness could save it — only the deletion notice was recorded."
                                  if deleted else "Content was not saved.")})
    notices = []
    if deleted:
        notices.append({"text": say(words, "Deletion notice received from Telegram."), "record": recorded(words, deleted),
                        "hash": deleted["hash"]})
    if missing:
        notices.append({"text": say(words, "Not returned at a later check. Recorded as missing, not as deleted."),
                        "record": recorded(words, missing), "hash": missing["hash"]})
    reply = payload.get("reply_to_message_id")
    listed = versions + [r for r in (deleted, missing) if r]
    return {"message_id": records[0]["message_id"], "author": author, "heading": heading,
            "status": " · ".join(s for s in status if s), "versions": shown, "notices": notices,
            "reply": say(words, "Reply") + " #" + str(reply) if reply else "",
            "records": [{"seq": r["seq"], "hash": r["hash"], "kind": r["kind"], "message_id": r["message_id"],
                         **({"revision": versions.index(r) + 1, "revisions_saved": len(versions)}
                            if r in versions else {})} for r in listed]}


def lines_of(item, writers, width, colors, words):
    meta, body, head, mono = writers
    out = []

    def add(writer, text, fill):
        out.extend((writer, line, fill) for line in writer.wrap(text, width))

    add(head, item["author"], colors["text"])
    add(meta, item["heading"], colors["muted"])
    if item["status"]:
        add(meta, item["status"], colors["warning"])
    if item["reply"]:
        add(meta, item["reply"], colors["accent"])
    for version in item["versions"]:
        if version["label"]:
            add(meta, version["label"], colors["accent"])
        for note in version["notes"]:
            add(meta, note, colors["muted"])
        if version["text"] is not None:
            add(body, version["text"], colors["text"])
        else:
            add(meta, version["unchanged"], colors["muted"])
        for text in version["attachments"]:
            add(meta, text, colors["accent"])
        if version["record"]:
            add(meta, version["record"], colors["muted"])
            add(mono, "SHA-256 " + version["hash"], colors["muted"])
    for notice in item["notices"]:
        add(meta, notice["text"], colors["warning"])
        add(meta, notice["record"], colors["muted"])
        add(mono, "SHA-256 " + notice["hash"], colors["muted"])
    return out


def marker(canvas, x, y, height, fill, left):
    middle = y + height // 2
    if left:
        canvas.line((x - 26, middle - 8, x - 26, middle + 4, x - 12, middle + 4), fill=fill, width=2)
        canvas.line((x - 16, middle, x - 12, middle + 4, x - 16, middle + 8), fill=fill, width=2)
    else:
        canvas.line((x + 26, middle - 8, x + 26, middle + 4, x + 12, middle + 4), fill=fill, width=2)
        canvas.line((x + 16, middle, x + 12, middle + 4, x + 16, middle + 8), fill=fill, width=2)


def title_lines(writer, title, width):
    lines = writer.wrap(title, width)
    if len(lines) <= TITLE_LINES:
        return lines
    last = lines[TITLE_LINES - 1]
    items = list(last.items)
    while items and writer.measure(items + ["…"], last.base) > width:
        items.pop()
    return lines[:TITLE_LINES - 1] + [Line(items + ["…"], last.levels[:len(items)] + [last.base], last.base, False)]


def render(store, vault, chat_id, message_ids, style, language="en", account_id=None):
    """Returns the PNG pages and the signed statement. The pages are drawn here; nothing comes from the browser."""
    words = i18n.words(language)
    colors = STYLES[style]
    head_writer, body_writer, meta_writer, mono_writer = Writer(30, bold=True), Writer(28), Writer(22), Writer(20, mono=True)
    writers = (meta_writer, body_writer, head_writer, mono_writer)
    width = WIDTH - 2 * MARGIN
    created = utcnow()
    items = [block(records, words) for records in messages(store, chat_id, message_ids)]
    title = next((t["title"] for t in store.targets() if t["chat_id"] == chat_id), None) or str(chat_id)
    key = fingerprint(vault.public_key)
    line_height = {id(head_writer): 42, id(body_writer): 40, id(meta_writer): 32, id(mono_writer): 30}
    heading = title_lines(head_writer, title, width)
    top = MARGIN + 42 * len(heading) + 50
    closing = [meta_writer.wrap(text, width) for text in (
        say(words, "Workspace key") + " " + key,
        say(words, "All times UTC. Sent and edited: Telegram dates as recorded. Recorded: collector clock."),
        say(words, "Drawn: {time} (server clock)", time=stamp(created)))]
    bottom = 20 + 32 * sum(len(lines) for lines in closing) + MARGIN

    def tall(lines):
        return sum(line_height[id(w)] for w, _, _ in lines)

    plans, current, height = [], [], 0
    usable = PAGE_HEIGHT - top - bottom
    for item in items:
        lines = lines_of(item, writers, width, colors, words)
        need = tall(lines) + 28
        if current and height + need > usable:
            plans.append(current)
            current, height = [], 0
        if need <= usable:
            current.append((item, lines, 1, 1))
            height += need
            continue
        chunks = []
        while lines:
            take, used = [], line_height[id(meta_writer)] + 28
            while lines and (not take or used + line_height[id(lines[0][0])] <= usable):
                used += line_height[id(lines[0][0])]
                take.append(lines.pop(0))
            chunks.append(take)
        for number, chunk in enumerate(chunks, 1):
            label = say(words, "Message #{id} · part {n} / {m}", id=item["message_id"], n=number, m=len(chunks))
            entry = (item, [(meta_writer, meta_writer.wrap(label, width)[0], colors["accent"])] + chunk, number, len(chunks))
            if number < len(chunks):
                plans.append([entry])
            else:
                current, height = [entry], tall(entry[1]) + 28
    if current:
        plans.append(current)
    pages = []
    for index, plan in enumerate(plans, 1):
        for writer in writers:
            writer.missing = 0
        height = top + sum(tall(lines) + 28 for _, lines, _, _ in plan) + bottom
        image = Image.new("RGB", (WIDTH, height), colors["background"])
        canvas = ImageDraw.Draw(image)
        y = MARGIN
        for line in heading:
            head_writer.draw(canvas, MARGIN, y, line, colors["text"], width)
            y += 42
        meta_writer.draw(canvas, MARGIN, y + 4, say(words, "Page {n}", n=index) + " / " + str(len(plans)),
                         colors["muted"])
        y = top
        for item, lines, _, _ in plan:
            canvas.line((MARGIN, y, WIDTH - MARGIN, y), fill=colors["rule"], width=2)
            y += 14
            for writer, line, fill in lines:
                writer.draw(canvas, MARGIN, y, line, fill, width)
                if line.soft:
                    marker(canvas, MARGIN if line.base else MARGIN + width, y, line_height[id(writer)], colors["muted"],
                           bool(line.base))
                y += line_height[id(writer)]
            y += 14
        canvas.line((MARGIN, y, WIDTH - MARGIN, y), fill=colors["rule"], width=2)
        y += 20
        for lines in closing:
            for line in lines:
                meta_writer.draw(canvas, MARGIN, y, line, colors["muted"], width)
                y += 32
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=False)
        data = buffer.getvalue()
        shown = {r["seq"]: r for item, _, _, _ in plan for r in item["records"]}
        pages.append({"bytes": data, "entry": {
            "page": index, "png_sha256": hashlib.sha256(data).hexdigest(), "width": WIDTH, "height": height,
            "missing_glyphs": sum(w.missing for w in writers), "records": [shown[seq] for seq in sorted(shown)],
            "messages": [{"message_id": item["message_id"], "part": part, "parts": parts,
                          "revisions_shown": sum(1 for r in item["records"] if "revision" in r)}
                         for item, _, part, parts in plan]}})
    used = sorted({name for writer in writers for name in writer.used})
    statement = {"format": FORMAT_V3, "attestation_level": "server_rendered", "meaning": SERVER_MEANING,
                 "created_at": created, "chat": {"id": chat_id, "title": title}, "account_id": account_id,
                 "style": style, "language": language, "journal_head": journal_head(store), "time_basis": TIME_BASIS,
                 "renderer": {"name": RENDERER, "version": RENDERER_VERSION, "template": TEMPLATE_VERSION,
                              "layout": layout(), "pillow": PIL.__version__, "width": WIDTH,
                              "fonts": {name: font_digest(name) for name in used}},
                 "pages": [page["entry"] for page in pages]}
    return [page["bytes"] for page in pages], statement


def package(store, pages, attested):
    """The signed images as one ZIP: pages, pages.sig.json and a README with the check command."""
    directory = store.root / "temporary-exports"
    directory.mkdir(mode=0o700, exist_ok=True)
    digits = max(2, len(str(len(pages))))
    names = ["page-" + str(index).zfill(digits) + ".png" for index in range(1, len(pages) + 1)]
    readme = "\n".join([
        "TgWitness drew these PNG pages on the server from signed journal records of chat "
        + str(attested["statement"]["chat"]["id"]) + ".",
        "pages.sig.json binds the SHA-256 of every page to the record of each message version it shows, names the",
        "renderer, template, language and style, and is signed with the workspace key " + attested["fingerprint"] + ".",
        "", "Check the pages:", "  python verify.py " + " ".join(names) + " pages.sig.json", "",
        "Add --fingerprint with the collector fingerprint you obtained from the sender through another channel,",
        "and --evidence with the evidence ZIP to confirm that every record is in the signed archive.",
        "The images show saved records; they do not show what Telegram displayed to anyone.", ""])
    temp = tempfile.NamedTemporaryFile(prefix="tgwitness-images-", suffix=".zip", dir=directory, delete=False)
    path = Path(temp.name)
    try:
        with zipfile.ZipFile(temp, "w", zipfile.ZIP_STORED) as archive:
            for name, data in zip(names, pages):
                archive.writestr(name, data)
            archive.writestr("pages.sig.json", json.dumps(attested, ensure_ascii=False, indent=1) + "\n")
            archive.writestr("README.txt", readme)
        temp.close()
    except BaseException:
        temp.close()
        path.unlink(missing_ok=True)
        raise
    return path
