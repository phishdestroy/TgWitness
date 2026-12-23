from collections import OrderedDict, deque
from datetime import datetime

from .report_repeats import chat_names, normal

LEAST = 20
WINDOW = 10
MAX_TEXTS = 50_000
MAX_ROWS = 10_000
SHOWN = 20
SAMPLES = 3
EXCERPT = 120
TITLE = "Messages deleted in bulk"
NOTE = ("At least {least} deletion notices arrived in one chat within {window} seconds. A row lasts as long as notices keep "
        "arriving at that rate. Notices recovered after a break in observation and removals by a message's auto-delete timer "
        "are not counted. The notices do not say who deleted the messages.")
FOUND = "Bulk deletions: {n}. Deletion notices in them: {messages}. Messages whose content was saved before: {saved}."
LISTED = "Listed: the {shown} largest."


def text_keys():
    return [TITLE, NOTE, FOUND, LISTED, "Chat", "Time", "Duration", "Deletion notices", "Saved text", "{n} s"]


def moment(value):
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None


def excerpt(text):
    text = " ".join(text.split())
    return text if len(text) <= EXCERPT else text[:EXCERPT - 1].rstrip() + "…"


class BulkDeletions:
    def __init__(self):
        self.texts, self.recent, self.active, self.found = OrderedDict(), {}, {}, []
        self.total = self.messages = self.saved = 0

    def add(self, event, chat):
        message, payload = event["message_id"], event["payload"]
        if chat is None or type(message) is not int:
            return
        place = (chat, message)
        if event["kind"] != "message.deleted":
            text = payload.get("text")
            if isinstance(text, str) and text.strip():
                self.texts[place] = (excerpt(text), event["seq"])
                self.texts.move_to_end(place)
                if len(self.texts) > MAX_TEXTS:
                    self.texts.popitem(last=False)
            return
        sample, content = self.texts.pop(place, None), payload.get("deleted_content")
        timer, at = payload.get("auto_delete"), moment(event["observed_at"])
        if (payload.get("source") not in (None, "live_update") or isinstance(timer, dict) and timer.get("expected")
                or at is None):
            return
        recent = self.recent.setdefault(chat, deque())
        while recent and not 0 <= at - recent[0][0] <= WINDOW:
            recent.popleft()
        item = (at, event["seq"], event["observed_at"], isinstance(content, dict), sample)
        recent.append(item)
        if len(recent) < LEAST:
            self.active.pop(chat, None)
        elif chat in self.active:
            self.include(self.active[chat], item)
        else:
            row = self.active[chat] = {"chat": chat, "first": {"seq": recent[0][1], "at": recent[0][2]}, "last": None,
                                       "seconds": 0, "messages": 0, "saved": 0, "texts": []}
            self.total += 1
            self.found.append(row)
            for earlier in recent:
                self.include(row, earlier)
            if len(self.found) > MAX_ROWS:
                self.found.sort(key=order)
                self.found.pop()

    def include(self, row, item):
        at, seq, observed, saved, sample = item
        row["last"] = {"seq": seq, "at": observed}
        row["seconds"] = max(0, round(at - moment(row["first"]["at"])))
        row["messages"] += 1
        row["saved"] += saved
        self.messages += 1
        self.saved += saved
        if (sample and len(row["texts"]) < SAMPLES
                and all(normal(sample[0]) != normal(known["text"]) for known in row["texts"])):
            row["texts"].append({"text": sample[0], "seq": sample[1]})

    def result(self):
        return {"least": LEAST, "window_seconds": WINDOW, "total": self.total, "messages": self.messages,
                "saved": self.saved, "rows": sorted(self.found, key=order)[:SHOWN]}


def order(row):
    return -row["messages"], row["first"]["seq"]


def note(say, data):
    return say(NOTE, least=data["least"], window=data["window_seconds"])


def summary(say, data):
    text = say(FOUND, n=data["total"], messages=data["messages"], saved=data["saved"])
    return text + (" " + say(LISTED, shown=len(data["rows"])) if data["total"] > len(data["rows"]) else "")


def columns(say):
    return [say("Chat"), say("Time"), say("Duration"), say("Deletion notices"), say("Saved text")]


def html(say, number, data, titles):
    from .report import e, num, section, table, when
    from .report_swaps import interval
    if not data or not data.get("rows"):
        return ""

    def record(seq):
        return '<a href="#data" data-goto="r' + e(seq) + '">#' + e(seq) + "</a>"
    rows = [[e(chat_names([r["chat"]], titles)[0]), when(r["first"]["at"]) + " · " + record(r["first"]["seq"]),
             e(interval(say, r["seconds"])), num(r["messages"]),
             "<br>".join('<span dir="auto">' + e(t["text"]) + "</span> · " + record(t["seq"]) for t in r["texts"]) or "—"]
            for r in data["rows"]]
    return (section(number, "bulk-deletions", say(TITLE), note(say, data)) + '<p class="lead">' + e(summary(say, data))
            + "</p>" + table(columns(say), rows) + "</section>")


def pdf(lay, say, data, titles):
    from .report import utc_text
    from .report_swaps import interval
    if not data or not data.get("rows"):
        return
    lay.section(say(TITLE), note(say, data))
    lay.text(summary(say, data))
    lay.grid(columns(say), [[chat_names([r["chat"]], titles)[0],
                             utc_text(r["first"]["at"]) + " · #" + str(r["first"]["seq"]), interval(say, r["seconds"]),
                             str(r["messages"]), "\n".join(t["text"] + " · #" + str(t["seq"]) for t in r["texts"]) or "—"]
                            for r in data["rows"]], (20, 18, 10, 12, 40))
