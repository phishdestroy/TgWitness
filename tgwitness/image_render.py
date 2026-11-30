"""Chat images drawn on the server from the signed journal.

The panel draws images in the browser and asks the server to sign their SHA-256; the server then vouches for the image
bytes and the records named, not for what the picture shows. Here the server reads each message's recorded version
from the journal, draws the pages itself with the fonts shipped with TgWitness, computes every page's SHA-256 and signs
the result together with the renderer, template, language, style and the record of every shown version."""
import hashlib
import io
import json
import tempfile
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Literal

import PIL
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont, features
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import i18n
from .image_attestation import FORMAT_V2, SERVER_MEANING, journal_head
from .store import preview_media, utcnow
from .verify import fingerprint

RENDERER = "tgwitness-image-render"
RENDERER_VERSION = 1
TEMPLATE_VERSION = 1
MAX_MESSAGES = 2000
WIDTH, MARGIN, PAGE_HEIGHT = 1080, 48, 2400
FONTS = Path(__file__).with_name("fonts")
REGULAR = ("NotoSans-Regular.ttf", "NotoSansArabic-Regular.ttf", "NotoSansHebrew-Regular.ttf",
           "NotoSansDevanagari-Regular.ttf", "NotoSansBengali-Regular.ttf", "NotoSansThai-Regular.ttf",
           "NotoSansSymbols-Regular.ttf", "NotoSansSymbols2-Regular.ttf", "NotoSansMath-Regular.ttf",
           "NotoEmoji-Regular.ttf", "NotoSansOgham-Regular.ttf", "NotoSansMono-Regular.ttf")
BOLD = ("NotoSans-Bold.ttf",) + REGULAR[1:]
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


class Writer:
    """Draws text with the first shipped font that has each character and counts characters none of them has."""

    def __init__(self, size, bold=False):
        self.size, self.names, self.missing, self.used = size, BOLD if bold else REGULAR, 0, set()

    def runs(self, text, count=False):
        runs = []
        for char in text:
            code = ord(char)
            name = next((n for n in self.names if code in coverage(n)), None)
            if name is None:
                if count and not (char.isspace() or code < 32):
                    self.missing += 1
                name = self.names[0]
            if runs and runs[-1][0] == name:
                runs[-1][1] += char
            else:
                runs.append([name, char])
        return runs

    def width(self, text):
        return sum(font(name, self.size).getlength(part) for name, part in self.runs(text))

    def draw(self, canvas, x, y, text, fill):
        for name, part in self.runs(text, count=True):
            self.used.add(name)
            canvas.text((x, y), part, font=font(name, self.size), fill=fill)
            x += font(name, self.size).getlength(part)

    def wrap(self, text, width):
        lines = []
        for paragraph in (text or "").split("\n"):
            line = ""
            for word in paragraph.split(" "):
                candidate = word if not line else line + " " + word
                if self.width(candidate) <= width:
                    line = candidate
                    continue
                if line:
                    lines.append(line)
                line = ""
                for char in word:
                    if self.width(line + char) > width and line:
                        lines.append(line)
                        line = ""
                    line += char
            lines.append(line)
        return lines


def say(words, text, **values):
    out = words.get(text)
    out = out if isinstance(out, str) else text
    for key, value in values.items():
        out = out.replace("{" + key + "}", str(value))
    return out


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


def block(records, words):
    versions = [r for r in records if r["kind"] in CONTENT]
    current = versions[-1] if versions else None
    deleted = next((r for r in records if r["kind"] == "message.deleted"), None)
    missing = next((r for r in records if r["kind"] == "message.missing_on_recheck"), None)
    payload = current["payload"] if current else {}
    sender = payload.get("sender_observation") or {}
    author = sender.get("display_name") or (("@" + sender["username"]) if sender.get("username") else None) \
        or (str(payload["sender_id"]) if payload.get("sender_id") else None) or "—"
    stamp = payload.get("sent_at") or (current or records[0]).get("source_at") or (current or records[0])["observed_at"]
    time = str(stamp)[:19].replace("T", " ") + " UTC" if stamp else "—"
    status = [say(words, "Deleted") if deleted else say(words, "Not found at recheck") if missing else "",
              say(words, "Edited · {n} versions", n=len(versions)) if len(versions) > 1 else ""]
    if current is None:
        text = say(words, "Deleted before TgWitness could save it — only the deletion notice was recorded."
                   if deleted else "Content was not saved.")
    else:
        text = payload.get("text") or ""
    attachments = []
    kind, info = preview_media(payload.get("raw")) if current else (None, {})
    if kind or payload.get("media_capture"):
        name = info.get("file_name") or info.get("mime_type") or say(words, "File")
        attachments.append(say(words, "Attachment") + ": " + str(name))
    reply = payload.get("reply_to_message_id")
    shown = ([current] if current else []) + [r for r in (deleted, missing) if r]
    return {"message_id": records[0]["message_id"], "author": author, "time": time,
            "status": " · ".join(s for s in status if s), "text": text, "attachments": attachments,
            "reply": say(words, "Reply") + " #" + str(reply) if reply else "",
            "records": [{"seq": r["seq"], "hash": r["hash"], "kind": r["kind"], "message_id": r["message_id"],
                         **({"revision": versions.index(r) + 1, "revisions_saved": len(versions)}
                            if r in versions else {})} for r in shown]}


def lines_of(item, writers, width, colors, words):
    meta, body, head = writers
    out = [(head, item["author"], colors["text"]), (meta, item["time"] + "  ·  #" + str(item["message_id"]), colors["muted"])]
    if item["status"]:
        out.append((meta, item["status"], colors["warning"]))
    if item["reply"]:
        out.append((meta, item["reply"], colors["accent"]))
    out += [(body, line, colors["text"]) for line in body.wrap(item["text"], width)]
    out += [(meta, line, colors["accent"]) for text in item["attachments"] for line in meta.wrap(text, width)]
    out.append((meta, ", ".join(say(words, "Record #{n}", n=r["seq"]) + " " + r["hash"][:12] for r in item["records"]),
                colors["muted"]))
    return out


def render(store, vault, chat_id, message_ids, style, language="en", account_id=None):
    """Returns the PNG pages and the signed statement. The pages are drawn here; nothing comes from the browser."""
    words = i18n.words(language)
    colors = STYLES[style]
    head_writer, body_writer, meta_writer = Writer(30, bold=True), Writer(28), Writer(22)
    writers = (meta_writer, body_writer, head_writer)
    width = WIDTH - 2 * MARGIN
    items = [block(records, words) for records in messages(store, chat_id, message_ids)]
    title = next((t["title"] for t in store.targets() if t["chat_id"] == chat_id), None) or str(chat_id)
    key = fingerprint(vault.public_key)
    line_height = {id(head_writer): 42, id(body_writer): 40, id(meta_writer): 32}
    plans, current, height = [], [], 0
    usable = PAGE_HEIGHT - 2 * MARGIN - 140
    for item in items:
        lines = lines_of(item, writers, width, colors, words)
        need = sum(line_height[id(w)] for w, _, _ in lines) + 28
        if current and height + need > usable:
            plans.append(current)
            current, height = [], 0
        while need > usable:
            take, used = [], 0
            while lines and used + line_height[id(lines[0][0])] <= usable:
                used += line_height[id(lines[0][0])]
                take.append(lines.pop(0))
            plans.append([(item, take)])
            need = sum(line_height[id(w)] for w, _, _ in lines) + 28
        current.append((item, lines))
        height += need
    if current:
        plans.append(current)
    pages = []
    for index, plan in enumerate(plans, 1):
        for writer in writers:
            writer.missing = 0
        height = MARGIN + 92 + sum(sum(line_height[id(w)] for w, _, _ in lines) + 28 for _, lines in plan) + 72 + MARGIN
        image = Image.new("RGB", (WIDTH, height), colors["background"])
        canvas = ImageDraw.Draw(image)
        head_writer.draw(canvas, MARGIN, MARGIN, title, colors["text"])
        meta_writer.draw(canvas, MARGIN, MARGIN + 46, say(words, "Page {n}", n=index) + " / " + str(len(plans)),
                         colors["muted"])
        y = MARGIN + 92
        for item, lines in plan:
            canvas.line((MARGIN, y, WIDTH - MARGIN, y), fill=colors["rule"], width=2)
            y += 14
            for writer, text, fill in lines:
                writer.draw(canvas, MARGIN, y, text, fill)
                y += line_height[id(writer)]
            y += 14
        canvas.line((MARGIN, y, WIDTH - MARGIN, y), fill=colors["rule"], width=2)
        meta_writer.draw(canvas, MARGIN, y + 20, say(words, "Workspace key") + " " + key, colors["muted"])
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=False)
        data = buffer.getvalue()
        shown = {r["seq"]: r for item, _ in plan for r in item["records"]}
        pages.append({"bytes": data, "entry": {
            "page": index, "png_sha256": hashlib.sha256(data).hexdigest(), "width": WIDTH, "height": height,
            "missing_glyphs": sum(w.missing for w in writers), "records": [shown[seq] for seq in sorted(shown)]}})
    used = sorted({name for writer in writers for name in writer.used})
    statement = {"format": FORMAT_V2, "attestation_level": "server_rendered", "meaning": SERVER_MEANING,
                 "created_at": utcnow(), "chat": {"id": chat_id, "title": title}, "account_id": account_id,
                 "style": style, "language": language, "journal_head": journal_head(store),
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
