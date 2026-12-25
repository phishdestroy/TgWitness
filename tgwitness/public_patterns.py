"""What saved posts have in common: one text in several channels, posts whose text or contact was replaced, channels that
lost many posts at once and contacts that several channels name."""
import hashlib
import json
import re
import struct
import time
import unicodedata
from collections import deque
from itertools import combinations
from zlib import crc32

from . import report_bulk_deletions, report_forwards, report_swaps
from .indicators import defang
from .report_analytics import _time
from .report_contacts import KINDS as CONTACTS, NOT_CONTACTS
from .report_repeats import normal

GROUPS = ("texts", "swaps", "wipes", "contacts")
GONE = ("message.missing_on_recheck", "message.deleted")
LETTERS = 24
SHARED = (*CONTACTS, "wallet")
REPLACED = (*SHARED, "domain")
TELEGRAM = frozenset(("t.me", "telegram.me", "telegram.org"))
# How many posts within how many seconds count as wiped. The public page shows a removal only when it is checked, so its
# notices come minutes apart; an account receives them at once and follows the rule of the reports.
WIPES = {"message.missing_on_recheck": (10, 3600),
         "message.deleted": (report_bulk_deletions.LEAST, report_bulk_deletions.WINDOW)}
SAMPLES, COPIES, EXCERPT = 3, 20, 1200
UNSEEN = re.compile("[\u00ad\u200b-\u200f\u2060-\u2064\ufeff]")
# An address or a domain is tried only from its beginning, so a post of thousands of dots or letters is read at once.
VALUES = re.compile(r"(?:https?://|tg://|ton://)\S+|(?<![\w.+-])[\w.+-]{1,64}@[\w-]+(?:\.[\w-]+)+|@\w+"
                    r"|(?<![\w-])(?<!\w\.)(?:[\w-]+\.)+[a-z]{2,}/\S*"
                    r"|\b(?=\w*\d)\w{16,}\b|\d+(?:[.,:]\d+)*", re.IGNORECASE)
# Every value holds one of these.
HINT = re.compile(r"[@/\d]")
# Chinese, Japanese and Thai do not put spaces between words, so there every character counts as one.
JOINED = "\u0e00-\u0e7f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff"
WORDS = re.compile("[" + JOINED + "]|[^\\W\\d_" + JOINED + "]+")
# Two texts are the same when they share this part of all their runs of three words.
ALIKE, COMPARED, CROWD, SIGNED, ENDING = .6, 200, 50, 3, 3
SLOTS = 32
BANDS = struct.Struct("%dq" % (SLOTS // 2))
# Comparing the texts of a very large journal takes a while; the last result is then shown for this many times as long.
SLOW, REUSED = 1, 10


def plain(text):
    return UNSEEN.sub("", unicodedata.normalize("NFKC", text))


def words_of(text):
    """The words of a text without its links, @names, wallets, numbers, signs and emoji."""
    text = plain(text)
    return WORDS.findall((VALUES.sub(" ", text) if HINT.search(text) else text).casefold())


def values_of(text, names=()):
    """What words_of leaves out, apart from the channels' own names."""
    own = re.compile(r"(?:^@|(?:^|[/.])t(?:elegram)?\.me/(?:s/)?)(?:" + "|".join(map(re.escape, names)) + r")(?!\w)") if names else None
    return {value for value in (found.casefold().rstrip(".,;:!?)") for found in VALUES.findall(plain(text)))
            if own is None or not own.search(value)}


def digest(words, size=12):
    return hashlib.blake2b(" ".join(words).encode("utf-8"), digest_size=size).hexdigest()


def runs(words):
    """Every three words in a row, as numbers."""
    return {crc32(" ".join(words[at:at + 3]).encode("utf-8")) for at in range(max(1, len(words) - 2))}


def sketch(words):
    """A few numbers that two similar texts are very likely to share at least one of, so that not every text has to be
    compared with every other."""
    least = [None] * SLOTS
    for one in runs(words[:COMPARED]):
        slot, rest = one % SLOTS, one // SLOTS
        if least[slot] is None or rest < least[slot]:
            least[slot] = rest
    filled = []
    for at in range(SLOTS):
        # A slot that a short text leaves empty takes the value of the next one that is not.
        step = next(step for step in range(SLOTS) if least[(at + step) % SLOTS] is not None)
        filled.append((step, least[(at + step) % SLOTS]))
    return BANDS.pack(*(hash((at, *filled[at], *filled[at + 1])) for at in range(0, SLOTS, 2)))


def repeated(sketches):
    """Tells which numbers come up in more than one sketch; now and then also names one that does not. Two bits for each
    number are enough for that, so a journal of half a million posts needs little memory."""
    size = max(16, (len(sketches) * SLOTS // 2 * 16).bit_length())
    once, twice, mask = bytearray(1 << size - 3), bytearray(1 << size - 3), (1 << size) - 1
    for one in sketches:
        for band in BANDS.unpack(one):
            band &= mask
            at, bit = band >> 3, 1 << (band & 7)
            if once[at] & bit:
                twice[at] |= bit
            else:
                once[at] |= bit
    return lambda band: twice[(band & mask) >> 3] & 1 << (band & 7)


class ChatPatterns:
    """The facts of one chat, kept up to date by the reader of findings."""
    def __init__(self):
        self.texts, self.sketches, self.endings = {}, {}, {}
        self.forwarded, self.swaps, self.gone = set(), [], []

    def content(self, row, payload, before, named, found):
        """One version of a post: before is the text it replaced, named and found are the values of both versions."""
        text, number = payload.get("text"), row["message_id"]
        if report_forwards.header(payload):
            self.forwarded.add(number)
        else:
            self.forwarded.discard(number)
        if not isinstance(text, str):
            return
        lines = [words_of(line) for line in text.split("\n")]
        words = [word for line in lines for word in line]
        if sum(map(len, words)) >= LETTERS:
            key = digest(words)
            self.texts.setdefault(key, {}).setdefault(number, (row["at"], row["seq"]))
        else:
            key = None
        endings = [digest(line, 8) for line in [found for found in lines if found][-ENDING:]]
        for ending in endings:
            # Most last lines come up once: only one that comes up again gets a set.
            seen = self.endings.setdefault(ending, number)
            if isinstance(seen, set):
                if len(seen) < SIGNED:
                    seen.add(number)
            elif seen != number:
                self.endings[ending] = {seen, number}
        if key and key not in self.sketches:
            signed = self.signed(lines)
            self.sketches[key] = [endings, self.signature(endings),
                                  sketch([word for at, line in enumerate(lines) if at not in signed for word in line])]
        if before is None:
            return
        short = 0 < len(normal(before)) <= report_swaps.SHORT_CHARS and len(normal(text)) >= report_swaps.LONG_CHARS
        replaced = []
        for kind in REPLACED:
            was, now = ({key: item["value"] for key, item in values.items()
                         if item["kind"] == kind and item["value"].lower() not in TELEGRAM} for values in (named, found))
            if set(was) - set(now) and set(now) - set(was):
                replaced.append({"kind": kind, "before": [was[key] for key in was if key not in now],
                                 "after": [now[key] for key in now if key not in was]})
        if short or replaced:
            self.swaps.append({
                "message": number, "seq": row["seq"], "before_seq": payload["previous_version"]["seq"], "at": row["observed_at"],
                "short": short, "replaced": replaced,
                "seconds": report_swaps.seconds_between(payload.get("sent_at"), payload.get("edited_at") or row["observed_at"])})

    def signature(self, endings):
        """Which of these last lines the channel is known to put under its posts."""
        return [ending for ending in endings if self.known(ending)]

    def known(self, ending):
        seen = self.endings.get(ending)
        return isinstance(seen, set) and len(seen) >= SIGNED

    def signed(self, lines):
        """The numbers of the last lines this channel puts under its posts. Lines without words, such as a wallet, stay."""
        found = set()
        for at in reversed(range(len(lines))):
            if lines[at] and not self.known(digest(lines[at], 8)):
                break
            if lines[at]:
                found.add(at)
        return found if sum(len(word) for at, line in enumerate(lines) if at not in found for word in line) >= LETTERS else ()

    def unsigned(self, text):
        """A post without the channel's signature."""
        parts = text.split("\n")
        signed = self.signed([words_of(part) for part in parts])
        return "\n".join(part for at, part in enumerate(parts) if at not in signed)

    def removed(self, row, payload):
        timer = payload.get("auto_delete")
        if row["kind"] == "message.deleted" and (payload.get("source") not in (None, "live_update")
                                                 or isinstance(timer, dict) and timer.get("expected")):
            return
        saved = payload.get("last_saved_event") or payload.get("deleted_content") or {}
        self.gone.append((row["seq"], row["observed_at"], row["message_id"], row["kind"], saved.get("seq")))

    def wipes(self):
        """Stretches of notices that keep coming at the rate of the rule for their kind."""
        found = []
        for kind, (least, window) in WIPES.items():
            recent, active = deque(), None
            for item in self.gone:
                moment = _time(item[1])
                if item[3] != kind or moment is None:
                    continue
                at = moment.timestamp()
                while recent and not 0 <= at - recent[0][0] <= window:
                    recent.popleft()
                recent.append((at, item))
                if len(recent) < least:
                    active = None
                elif active is None:
                    active = [one for _, one in recent]
                    found.append(active)
                else:
                    active.append(item)
        return found


def saved_text(findings, seq):
    with findings.store.reading() as db:
        row = db.execute("SELECT payload FROM events WHERE seq=?", (seq,)).fetchone()
    return (json.loads(row[0]).get("text") if row else None) or ""


def alike(findings, chats):
    """Groups of texts of more than one chat that are the same but for a few words or a channel's signature. The result
    is kept until one of the chats has a new record, and a little longer when it took long to find."""
    mark, (last, kept_groups, until), begun = {chat: findings.chats[chat]["seq"] for chat in chats}, findings.alike, time.monotonic()
    if last == mark or last is not None and last.keys() == mark.keys() and begun < until:
        return kept_groups
    homes, near, root, known = {}, {}, {}, {}
    for chat in chats:
        patterns = findings.chats[chat]["patterns"]
        for key, kept in patterns.sketches.items():
            homes.setdefault(key, []).append(chat)
            if (signature := patterns.signature(kept[0])) != kept[1]:
                # The first posts were read before their last line turned out to be the channel's signature.
                text = saved_text(findings, min(patterns.texts[key].values())[1])
                kept[1:] = signature, sketch(words_of(patterns.unsigned(text)))
    again = repeated([kept[2] for chat in chats for kept in findings.chats[chat]["patterns"].sketches.values()])
    for chat in chats:
        for key, kept in findings.chats[chat]["patterns"].sketches.items():
            for band in filter(again, BANDS.unpack(kept[2])):
                near.setdefault(band, {})[key] = None

    def top(key):
        while key in root:
            key = root[key]
        return key

    def compared(key):
        if key not in known:
            patterns = findings.chats[homes[key][0]]["patterns"]
            seq = min(patterns.texts[key].values())[1]
            known[key] = runs(words_of(patterns.unsigned(saved_text(findings, seq)))[:COMPARED])
        return known[key]

    tried = set()
    for keys in near.values():
        if not 1 < len(keys) <= CROWD:
            continue
        for pair in combinations(sorted(keys), 2):
            one, other = pair
            if pair in tried or homes[one] == homes[other] and len(homes[one]) == 1:
                continue
            tried.add(pair)
            if top(one) != top(other):
                first, second = compared(one), compared(other)
                if len(first & second) >= ALIKE * len(first | second):
                    root[top(one)] = top(other)
    groups = {}
    for key in homes:
        groups.setdefault(top(key), []).append(key)
    found = [keys for keys in groups.values() if len({chat for key in keys for chat in homes[key]}) > 1]
    ended = time.monotonic()
    findings.alike = mark, found, ended + (REUSED * (ended - begun) if ended - begun > SLOW else 0)
    return found


def texts(findings, names):
    """Texts of more than one chat, those in most chats first."""
    found, gone = [], {}
    for keys in alike(findings, list(names)):
        copies, removed, forwarded, count, wordings, values = [], 0, 0, 0, set(), set()
        for chat in names:
            patterns, posts = findings.chats[chat]["patterns"], {}
            for key in keys:
                for number, seen in patterns.texts.get(key, {}).items():
                    posts[number] = min(posts.get(number, seen), seen)
            if not posts:
                continue
            lost = gone.setdefault(chat, findings.gone(chat))
            number = min(posts, key=posts.get)
            copies.append({"chat": chat, "message": number, "at": posts[number][0], "seq": posts[number][1],
                           "forwarded": number in patterns.forwarded, "gone": number in lost})
            count += len(posts)
            removed += len(lost & posts.keys())
            forwarded += len(patterns.forwarded & posts.keys())
        copies.sort(key=lambda copy: (copy["at"], copy["seq"]))
        own = [name.lower() for name in (names[copy["chat"]] for copy in copies) if name]
        for copy in copies[:COPIES]:
            text = findings.chats[copy["chat"]]["patterns"].unsigned(saved_text(findings, copy["seq"]))
            wordings.add(digest(words_of(text)))
            values.add(digest(sorted(values_of(text, own))))
        first = next(key for key in keys if copies[0]["message"] in
                     findings.chats[copies[0]["chat"]]["patterns"].texts.get(key, ()))
        found.append({"identity": "text:" + first, "chats": [copy["chat"] for copy in copies], "copies": copies, "count": count,
                      "removed": removed, "forwarded": forwarded, "varied": len(values) > 1, "reworded": len(wordings) > 1,
                      "at": copies[-1]["at"], "text_seq": copies[0]["seq"]})
    found.sort(key=lambda item: item["at"], reverse=True)
    return sorted(found, key=lambda item: -len(item["chats"]))


def swaps(findings, names):
    found = []
    for chat, name in names.items():
        own = "@" + name.lower() if name else None
        for swap in findings.chats[chat]["patterns"].swaps:
            # A channel that writes its own name another way replaced nothing.
            replaced = [one for one in swap["replaced"]
                        if own is None or not {own} & {value.lower() for value in one["before"] + one["after"]}]
            if swap["short"] or replaced:
                found.append({**swap, "replaced": replaced, "identity": "post:" + str(chat) + ":" + str(swap["message"]),
                              "chats": [chat]})
    return sorted(found, key=lambda item: item["seq"], reverse=True)


def wipes(findings, names):
    found = []
    for chat in names:
        lost = None
        for group in findings.chats[chat]["patterns"].wipes():
            lost = findings.gone(chat) if lost is None else lost
            posts = {item[2] for item in group}
            found.append({"identity": "wipe:%d:%d:%d" % (chat, group[0][0], group[-1][0]), "chats": [chat],
                          "count": len(posts), "returned": len(posts - lost), "first_at": group[0][1], "last_at": group[-1][1],
                          "seq": group[-1][0], "saved": [item[4] for item in group if item[4]]})
    return sorted(found, key=lambda item: item["seq"], reverse=True)


def contacts(items):
    return [item for item in items if item["kind"] in SHARED and len(item["chats"]) > 1
            and item["value"].lower() not in NOT_CONTACTS]


def posts(findings, chat_ids, identity):
    """The posts behind one pattern as (chat, post) pairs, or None when this is not the name of a pattern."""
    kind, _, rest = identity.partition(":")
    if kind == "text":
        kept = {chat: findings.read(chat)["patterns"].texts for chat in chat_ids}
        keys = next((group for group in alike(findings, list(chat_ids)) if rest in group), [rest])
        return sorted({(chat, number) for chat, saved in kept.items() for key in keys for number in saved.get(key, ())})
    if kind not in ("post", "wipe"):
        return None
    if not re.fullmatch(r"-?\d{1,18}(?::\d{1,18}){" + ("1" if kind == "post" else "2") + "}", rest):
        return []
    chat, *numbers = map(int, rest.split(":"))
    if chat not in chat_ids:
        return []
    if kind == "post":
        return [(chat, numbers[0])]
    return sorted({(chat, item[2]) for item in findings.read(chat)["patterns"].gone if numbers[0] <= item[0] <= numbers[1]})


def page(findings, names, group, limit, text="", chats=None, only=None, seconds=None):
    """One group of patterns across these chats {chat_id: @name or ""}. With only, those this chat takes part in. chats
    limits whose watchlists are shown."""
    items, waiting = findings.collected(names, seconds, forwards=False)
    text, words = text.strip().casefold(), {}

    def said(seq):
        """The text of a saved version."""
        if seq not in words:
            words[seq] = saved_text(findings, seq)
        return words[seq]

    with findings.lock:
        found = {"texts": texts(findings, names), "swaps": swaps(findings, names), "wipes": wipes(findings, names),
                 "contacts": contacts(items)}
    if only is not None:
        found = {key: [item for item in part if only in item["chats"]] for key, part in found.items()}
    if text:
        sources = {"texts": lambda item: [said(item["text_seq"])], "swaps": lambda item: [said(item["before_seq"]), said(item["seq"])],
                   "wipes": lambda item: map(said, item["saved"]), "contacts": lambda item: [item["value"]]}
        found = {key: [item for item in part if any(text in one.casefold() for one in sources[key](item))]
                 for key, part in found.items()}
    chosen = found[group]
    if group == "contacts":
        shown = findings.marked(chosen[:limit], chats)
    else:
        cut = lambda value: value if len(value) <= EXCERPT else value[:EXCERPT - 1].rstrip() + "…"
        shown = []
        for item in chosen[:limit]:
            if group == "texts":
                extra = {"text": cut(said(item["text_seq"])), "copies": item["copies"][:COPIES]}
            elif group == "swaps":
                extra = {"before": cut(said(item["before_seq"])), "text": cut(said(item["seq"])), "replaced": [
                    {side: [defang(one["kind"], value) for value in one[side]] for side in ("before", "after")}
                    for one in item["replaced"]]}
            else:
                samples = dict.fromkeys(filter(None, (" ".join(said(seq).split())[:200] for seq in item["saved"][:50])))
                extra = {"samples": list(samples)[:SAMPLES]}
            shown.append({**{key: value for key, value in item.items() if key != "saved"}, **extra})
    return {"totals": {key: len(part) for key, part in found.items()}, "items": shown, "more": len(chosen) > limit,
            "waiting_chats": waiting}
