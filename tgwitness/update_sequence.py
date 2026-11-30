import secrets
import time
from datetime import datetime, timezone

VERSION = 1
SEGMENT_LIMIT = 2000
DIFFERENCES_LISTED = 16
CHANNEL_BASE = -1000000000000
RETRY_SECONDS = 30
UNWRITABLE_LIMIT = 4 * SEGMENT_LIMIT
SEQUENCE_MEANING = ("Telegram numbers message-related updates with pts, one sequence for the account (private chats and "
                    "basic groups) and one per channel or supergroup. Each segment is a stretch of that sequence this "
                    "collector's Telegram client accepted without a hole: every update numbered after 'from' up to 'to' "
                    "arrived, pushed live or returned by a difference request. Stretches not written here are not "
                    "claimed.")
CLOSED_MEANING = ("The update sequence named here is whole again from whole_from_pts: the first stretch recorded after "
                  "the break starts there. Updates between the break and that position remain missing.")


def stamp(moment):
    return datetime.fromtimestamp(moment, timezone.utc).isoformat(timespec="milliseconds")


def chat_of(key):
    return None if key == "account" else CHANNEL_BASE - key


class SequenceLog:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.open, self.done, self.notes, self.unclaimed, self.closures, self.closed = {}, {}, {}, {}, {}, []
        self.held, self.pending, self.failed_at = 0, None, None

    def finish(self, key):
        current = self.open.pop(key, None)
        if current is not None:
            self.done.setdefault(key, []).append(current)
            self.held += 1

    def segment(self, key, start, method, began, now):
        self.finish(key)
        current = self.open[key] = {"from": start, "to": start, "updates": 0, "types": {}, "first_at": now,
                                    "last_at": now, "method": method, "start": began}
        if key in self.closures:
            gap = self.closures.pop(key)
            self.closed.append((key, {**gap, "whole_from_pts": start, "by": method, "at": now}))
        return current

    def update(self, key, pts, count, name, known, method):
        now, start = self.clock(), pts - count
        current = self.open.get(key)
        if current is None or current["method"] != method or current["to"] != start:
            current = self.segment(key, start, method, "known_state" if known else "first_update", now)
        current["to"], current["last_at"] = pts, now
        current["updates"] += 1
        current["types"][name] = current["types"].get(name, 0) + 1

    def difference(self, key, before, after, method, result, final, types):
        now, count = self.clock(), sum(types.values())
        current = self.open.get(key)
        if before == after and not count and current is not None and current["to"] == before:
            current["last_at"] = now
            current["empty_differences"] = current.get("empty_differences", 0) + 1
            return
        if current is None or current["method"] != method or current["to"] != before:
            current = self.segment(key, before, method, "known_state", now)
        current["to"], current["last_at"] = after, now
        current["updates"] += count
        for name, number in types.items():
            current["types"][name] = current["types"].get(name, 0) + number
        listed = current.setdefault("differences", [])
        if len(listed) < DIFFERENCES_LISTED:
            listed.append({"pts_before": before, "pts_after": after, "result": result, "final": final,
                           "updates": count, "at": now})
        current["differences_total"] = current.get("differences_total", 0) + 1

    def event(self, key, name, **values):
        self.notes.setdefault(key, []).append({"event": name, "at": self.clock(), **values})
        self.held += 1

    def gap(self, key, record, pts, reason):
        self.finish(key)
        self.closures[key] = {"gap_record": record, "pts_after_gap": pts, "reason": reason}

    def unclaim(self, key, start, end, count, reason):
        listed = self.unclaimed.setdefault(key, [])
        if listed and listed[-1]["to"] == start and listed[-1]["reason"] == reason:
            listed[-1]["to"], listed[-1]["updates"] = end, listed[-1]["updates"] + count
            return
        listed.append({"from": start, "to": end, "updates": count, "reason": reason})
        self.held += 1

    def discard(self, reason):
        for key in list(self.open):
            self.finish(key)
        for key, segments in self.done.items():
            for item in segments:
                self.unclaim(key, item["from"], item["to"], item["updates"], reason)
        self.done = {}
        self.held = sum(map(len, self.notes.values())) + sum(map(len, self.unclaimed.values()))

    def prepare(self, keep):
        """The stretches ready to record, as one batch with its own ID, or None when there is nothing to record.

        The batch leaves the live state, where updates arriving meanwhile keep collecting, but stays here until ack()
        confirms that the journal holds it; until then it is offered again, unchanged and under the same ID."""
        if self.pending is not None:
            return self.pending
        for key in list(self.open):
            self.finish(key)
        keys = list(dict.fromkeys([*self.done, *self.notes, *self.unclaimed]))
        sequences = []
        for key in keys:
            if not keep(key):
                continue
            entry = {"scope": "account" if key == "account" else "channel", "chat_id": chat_of(key)}
            if key != "account":
                entry["channel_id"] = key
            segments = [{**item, "first_at": stamp(item["first_at"]), "last_at": stamp(item["last_at"]),
                         **({"differences": [{**d, "at": stamp(d["at"])} for d in item["differences"]]}
                            if "differences" in item else {})} for item in self.done.get(key, [])]
            if segments:
                entry["segments"] = segments
            if self.notes.get(key):
                entry["events"] = [{**note, "at": stamp(note["at"])} for note in self.notes[key]]
            if self.unclaimed.get(key):
                entry["unclaimed"] = self.unclaimed[key]
            sequences.append(entry)
        closed = [(chat_of(key), {**item, "at": stamp(item["at"])}) for key, item in self.closed if keep(key)]
        self.done, self.notes, self.unclaimed, self.closed, self.held = {}, {}, {}, [], 0
        if not sequences and not closed:
            return None
        self.pending = {"id": secrets.token_hex(16), "sequences": sequences, "closed": closed,
                        "keys": [key for key in keys if keep(key)], "attempts": 0}
        return self.pending

    def ack(self, batch, record):
        """The journal holds the batch; record is its coverage.sequence record. A break whose state was dropped is
        documented by that record, so the break's closure refers to it."""
        if self.pending is batch:
            self.pending, self.failed_at = None, None
        if record is None:
            return
        for key in batch["keys"]:
            if key in self.closures and self.closures[key]["gap_record"] is None:
                self.closures[key]["gap_record"] = record
        self.closed = [(key, {**item, "gap_record": record} if item["gap_record"] is None and key in batch["keys"]
                        else item) for key, item in self.closed]

    def failed(self, now):
        """The batch could not be written. It is kept for the next attempt. When the journal stays unwritable while
        updates keep arriving, the stretches collected meanwhile are kept as not claimed, with the reason, so that
        memory stays bounded and a later record still states that this part of the sequence is not covered."""
        if self.pending is not None:
            self.pending["attempts"] += 1
        self.failed_at = now
        if self.held >= UNWRITABLE_LIMIT and self.done:
            self.discard("journal_unwritable")

    def retry_due(self, now):
        return self.failed_at is None or now - self.failed_at >= RETRY_SECONDS
