from . import report_analytics, report_forwards
from .indicators import defang, identity
from .report_repeats import chat_names

SENDERS = 3
CHATS = 3
MAX_CONTACTS = 100_000
MAX_OCCURRENCES = 500_000
SHOWN = 20
NAMES_SHOWN = 5
NAMES_KEPT = 50
NAME_LENGTH = 40
KINDS = ("telegram", "telegram-invite", "phone", "email")
NOT_CONTACTS = frozenset("@" + name for name in (
    "admin", "admins", "all", "everyone", "here", "telegram", "gmail", "mail", "yahoo", "hotmail", "outlook", "icloud"))
TITLE = "One contact posted by different senders"
NOTE = ("The same Telegram name or link, phone number or email address was posted by at least {senders} senders in at least "
        "{chats} chats. Forwarded messages are not counted. This is a lead: the senders may be connected, but many people also "
        "mention a well-known account, bot or channel.")
FOUND = "Contacts found this way: {n}."
LISTED = "Listed: the {shown} posted in the largest number of chats."
PARTIAL = "Comparison limits reached: {n} additional occurrences were not compared. Counts are lower bounds."


def text_keys():
    return [TITLE, NOTE, FOUND, LISTED, PARTIAL, "Contact", "Senders", "Chats", "Messages", "First observed", "Last observed"]


def sender(event):
    observed = event["payload"].get("sender_observation")
    name = observed.get("display_name") if isinstance(observed, dict) else None
    name = " ".join(name.split())[:NAME_LENGTH] if isinstance(name, str) and name.strip() else None
    person = report_analytics.sender_id(event)
    return person if person is not None else name, name


class Contacts:
    def __init__(self):
        self.found = {}
        self.occurrences = self.dropped = 0

    def add(self, event, chat, noted):
        place = report_analytics.message_place(event)
        if chat is None or place is None:
            return
        contacts = {identity(kind, value, {}): (kind, value) for kind, value in sorted(noted)
                    if kind in KINDS and value.lower() not in NOT_CONTACTS}
        if not contacts or report_forwards.header(event["payload"]):
            return
        person, name = sender(event)
        if person is None:
            return
        moment = {"seq": event["seq"], "at": event["observed_at"]}
        for key, (kind, value) in contacts.items():
            group = self.found.get(key)
            if group is not None and (chat, place) in group["places"]:
                continue
            if self.occurrences >= MAX_OCCURRENCES or group is None and len(self.found) >= MAX_CONTACTS:
                self.dropped += 1
                continue
            if group is None:
                group = self.found[key] = {"kind": kind, "value": value, "places": set(), "chats": set(), "senders": set(),
                                           "names": {}, "first": moment, "last": moment}
            self.occurrences += 1
            group["places"].add((chat, place))
            group["chats"].add(chat)
            group["senders"].add(person)
            if name and len(group["names"]) < NAMES_KEPT:
                group["names"].setdefault(name)
            group["last"] = moment

    def result(self):
        groups = [group for group in self.found.values()
                  if len(group["senders"]) >= SENDERS and len(group["chats"]) >= CHATS]
        groups.sort(key=lambda g: (-len(g["chats"]), -len(g["senders"]), g["first"]["seq"]))
        return {"min_senders": SENDERS, "min_chats": CHATS, "total": len(groups), "dropped": self.dropped,
                "rows": [{"kind": g["kind"], "value": g["value"], "senders": len(g["senders"]),
                          "names": list(g["names"])[:NAMES_SHOWN], "chats": sorted(g["chats"], key=str),
                          "messages": len(g["places"]), "first": g["first"], "last": g["last"]} for g in groups[:SHOWN]]}


def note(say, data):
    return say(NOTE, senders=data["min_senders"], chats=data["min_chats"])


def summary(say, data):
    return say(FOUND, n=data["total"]) + (" " + say(LISTED, shown=len(data["rows"])) if data["total"] > len(data["rows"]) else "")


def columns(say):
    return [say("Contact"), say("Senders"), say("Chats"), say("Messages"), say("First observed"), say("Last observed")]


def shown_names(row):
    from .report import visible_name
    return [visible_name(name) for name in row["names"]] + (["…"] if row["senders"] > len(row["names"]) else [])


def html(say, number, data, titles):
    from .report import e, num, section, table, when
    if not data or not data.get("rows"):
        return ""

    def seen(item):
        return when(item["at"]) + ' · <a href="#data" data-goto="r' + e(item["seq"]) + '">#' + e(item["seq"]) + "</a>"
    rows = [['<bdi dir="ltr">' + e(defang(r["kind"], r["value"])) + "</bdi>",
             num(r["senders"]) + (": " + ", ".join('<bdi dir="auto">' + e(name) + "</bdi>" for name in shown_names(r))
                                  if r["names"] else ""),
             num(len(r["chats"])) + ": " + e(", ".join(chat_names(r["chats"], titles))), num(r["messages"]),
             seen(r["first"]), seen(r["last"])] for r in data["rows"]]
    out = (section(number, "shared-contacts", say(TITLE), note(say, data)) + '<p class="lead">' + e(summary(say, data))
           + "</p>" + table(columns(say), rows))
    if data.get("dropped"):
        out += '<p class="hint">' + e(say(PARTIAL, n=data["dropped"])) + "</p>"
    return out + "</section>"


def pdf(lay, say, data, titles):
    from .report import utc_text
    if not data or not data.get("rows"):
        return

    def seen(item):
        return utc_text(item["at"]) + " · #" + str(item["seq"])
    lay.section(say(TITLE), note(say, data))
    lay.text(summary(say, data))
    lay.grid(columns(say), [[defang(r["kind"], r["value"]),
                             str(r["senders"]) + (": " + ", ".join(shown_names(r)) if r["names"] else ""),
                             str(len(r["chats"])) + ": " + ", ".join(chat_names(r["chats"], titles)), str(r["messages"]),
                             seen(r["first"]), seen(r["last"])] for r in data["rows"]], (19, 23, 22, 10, 13, 13))
    if data.get("dropped"):
        lay.text(say(PARTIAL, n=data["dropped"]), size=9)
