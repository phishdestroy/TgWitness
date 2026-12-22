import hashlib
from datetime import datetime

from .report_repeats import chat_names, excerpt, normal

SHORT_CHARS = 8
LONG_CHARS = 24
MAX_WAITING = 200_000
MAX_TEXTS = 50_000
SHOWN = 20
TITLE = "Short messages edited into longer texts"
NOTE = ("A text of at most {short} characters was replaced by a text of at least {long} characters in the same message. "
        "Each row is one replacement text with its first case. The interval runs from the time Telegram gives for "
        "sending to the time it gives for the edit. This is a lead: such an edit can also be an ordinary correction.")
FOUND = "Messages edited this way: {n}. With a later deletion notice: {gone}."
LISTED = "Different replacement texts: {n}. Listed: the {shown} found in the largest number of messages."
PARTIAL = "Comparison limits reached: {n} additional occurrences were not compared. Counts are lower bounds."
INTERVAL = "Sending to edit"


def text_keys():
    return [TITLE, NOTE, FOUND, LISTED, PARTIAL, INTERVAL, "Before", "After", "Chats", "Messages", "First observed",
            "{n} s"]


def seconds_between(sent, edited):
    try:
        seconds = (datetime.fromisoformat(edited) - datetime.fromisoformat(sent)).total_seconds()
    except (TypeError, ValueError):
        return None
    return round(seconds) if seconds >= 0 else None


class Swaps:
    def __init__(self):
        self.waiting, self.swapped, self.texts = {}, {}, {}
        self.total = self.deleted = self.dropped = 0

    def add(self, event, chat):
        message, payload = event["message_id"], event["payload"]
        if chat is None or type(message) is not int:
            return
        place = (chat, message)
        if event["kind"] == "message.deleted":
            self.waiting.pop(place, None)
            if place in self.swapped and not self.swapped[place]:
                self.swapped[place] = True
                self.deleted += 1
            return
        text = payload.get("text")
        if not isinstance(text, str) or place in self.swapped:
            return
        compared = normal(text)
        if 0 < len(compared) <= SHORT_CHARS:
            if place in self.waiting or len(self.waiting) < MAX_WAITING:
                self.waiting[place] = (excerpt(text), event["seq"])
            else:
                self.dropped += 1
            return
        before = self.waiting.pop(place, None)
        if before is None or len(compared) < LONG_CHARS:
            return
        key = hashlib.blake2b(compared.encode("utf-8"), digest_size=16).digest()
        if len(self.swapped) >= MAX_WAITING or key not in self.texts and len(self.texts) >= MAX_TEXTS:
            self.dropped += 1
            return
        group = self.texts.setdefault(key, {
            "before": before[0], "before_seq": before[1], "after": excerpt(text), "chats": set(), "messages": 0,
            "seconds": seconds_between(payload.get("sent_at"), payload.get("edited_at")),
            "first": {"at": event["observed_at"], "seq": event["seq"], "chat": chat, "message": message}})
        group["chats"].add(chat)
        group["messages"] += 1
        self.swapped[place] = False
        self.total += 1

    def result(self):
        groups = sorted(self.texts.values(), key=lambda g: (-g["messages"], -len(g["chats"]), g["first"]["seq"]))
        return {"short_chars": SHORT_CHARS, "long_chars": LONG_CHARS, "messages": self.total, "deleted": self.deleted,
                "dropped": self.dropped, "total": len(groups),
                "rows": [{**group, "chats": sorted(group["chats"], key=str)} for group in groups[:SHOWN]]}


def interval(say, seconds):
    from .report import duration_text
    if seconds is None:
        return "—"
    return say("{n} s", n=seconds) if seconds < 60 else duration_text(say, seconds)


def note(say, data):
    return say(NOTE, short=data["short_chars"], long=data["long_chars"])


def summary(say, data):
    text = say(FOUND, n=data["messages"], gone=data["deleted"])
    if data["total"] > len(data["rows"]):
        text += " " + say(LISTED, n=data["total"], shown=len(data["rows"]))
    return text


def columns(say):
    return [say("Before"), say("After"), say("Chats"), say("Messages"), say(INTERVAL), say("First observed")]


def html(say, number, data, titles):
    from .report import e, num, section, table, when
    if not data or not data.get("rows"):
        return ""

    def record(seq):
        return '<a href="#data" data-goto="r' + e(seq) + '">#' + e(seq) + "</a>"
    rows = [['<span dir="auto">' + e(r["before"]) + "</span> · " + record(r["before_seq"]),
             '<span dir="auto">' + e(r["after"]) + "</span>", e(", ".join(chat_names(r["chats"], titles))),
             num(r["messages"]), e(interval(say, r["seconds"])),
             when(r["first"]["at"]) + " · " + record(r["first"]["seq"])] for r in data["rows"]]
    out = (section(number, "replaced-texts", say(TITLE), note(say, data)) + '<p class="lead">' + e(summary(say, data))
           + "</p>" + table(columns(say), rows))
    if data.get("dropped"):
        out += '<p class="hint">' + e(say(PARTIAL, n=data["dropped"])) + "</p>"
    return out + "</section>"


def pdf(lay, say, data, titles):
    from .report import utc_text
    if not data or not data.get("rows"):
        return
    lay.section(say(TITLE), note(say, data))
    lay.text(summary(say, data))
    lay.grid(columns(say), [[r["before"] + " · #" + str(r["before_seq"]), r["after"],
                             ", ".join(chat_names(r["chats"], titles)), str(r["messages"]), interval(say, r["seconds"]),
                             utc_text(r["first"]["at"]) + " · #" + str(r["first"]["seq"])] for r in data["rows"]],
             (13, 35, 18, 9, 10, 15))
    if data.get("dropped"):
        lay.text(say(PARTIAL, n=data["dropped"]), size=9)
