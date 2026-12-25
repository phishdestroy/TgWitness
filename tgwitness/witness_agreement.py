"""A signed report on what the witnesses of one public channel recorded: where they agree, how much later each one noticed
the same thing, and what one of them has no record of although it was watching.

The report names records by number and hash and copies none of them. The key of each witness signs the list of its own
records; the key of the workspace that made the report signs the whole. verify.py checks both, and with the archives of the
witnesses it finds the named records there."""
import csv
import hashlib
import html
import io
import json
import statistics
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import channel_witnesses as together
from .group_overview import iso
from .i18n import words
from .store import canonical, utcnow
from .verify import AGREEMENT_FORMAT, AGREEMENT_LIST, agreement_digest, agreement_text, fingerprint

VERIFIER = Path(__file__).with_name("verify.py")
MOST, SHOWN, BATCH = 50_000, 5_000, 400
KINDS = together.CONTENT + together.GONE
NAMES = {"message.new": "New post", "message.snapshot": "Post saved", "message.edited": "Rewritten",
         "message.recovered": "Returned", "message.missing_on_recheck": "Disappeared", "message.deleted": "Deleted"}
MEANING = ("A fact is a text of a post, its disappearance or its return. It is 'together' when several witnesses recorded it, "
           "'missed' when a witness that was watching has no record of it, and 'alone' when only one witness was in a position "
           "to record it. A post that only one witness loaded from history is left out. A missing record alone shows neither deletion nor concealment. The witnesses run in one program and "
           "share its clock.")
COLUMNS = ("post", "what", "status", "sent_at", "first_recorded_at", "text", "witness", "recorded_at", "later_seconds",
           "from_history", "record_seq", "record_hash")


def gather(witnesses, chat_id, days=None):
    """The witnesses of the channel, the time the report covers and the facts recorded in it, oldest first."""
    now = datetime.now(timezone.utc)
    those = [one for one in witnesses if one.knows(chat_id) and one.since(chat_id)]
    if len(those) < 2:
        raise ValueError("Only one witness has records of this channel. Add another one first.")
    since = sorted(one.since(chat_id) for one in those)[1]
    if days:
        since = max(since, now - timedelta(days=days))
    posts = set()
    for one in those:
        with one.store.reading() as db:
            posts.update(row[0] for row in db.execute(
                "SELECT DISTINCT message_id FROM events WHERE chat_id=? AND message_id IS NOT NULL AND observed_at>=? AND "
                "observed_at<=? AND kind IN (" + ",".join("?" * len(KINDS)) + ")", (chat_id, iso(since), iso(now), *KINDS)))
    if len(posts) > MOST:
        raise ValueError("There is too much for one report. Choose a shorter period.")
    places, facts, posts = {one.workspace: place for place, one in enumerate(those, 1)}, [], sorted(posts)
    for start in range(0, len(posts), BATCH):
        for number, fact in together.facts_by_post(those, [(chat_id, number) for number in posts[start:start + BATCH]]):
            live = [one["at"] for one in fact["records"] if one["kind"] != "message.snapshot"]
            first = min(live or [one["at"] for one in fact["records"]])
            if not any(since <= one["at"] <= now for one in fact["records"]) or not live and len(fact["records"]) < 2:
                # A post only one witness loaded from history says nothing about the others.
                continue
            missing = together.absent(fact, those, chat_id, number)
            facts.append({
                "post": number, "what": fact["lead"]["kind"], "history": not live, "at": iso(first),
                "sent_at": next((one["source_at"] for one in fact["records"] if one["source_at"]), None),
                "status": "missed" if missing else "together" if len(fact["records"]) > 1 else "alone",
                "text": fact["text"], "last_text": fact["was"], "text_sha256": agreement_text(fact["text"]),
                "records": [{
                    "witness": places[one["workspace"]], "seq": one["seq"], "hash": one["hash"], "kind": one["kind"],
                    "at": one["observed_at"], "text_sha256": None if one["kind"] in together.GONE else agreement_text(together.words(one)),
                    "later": None if one["kind"] == "message.snapshot" else round((one["at"] - first).total_seconds(), 3)}
                    for one in sorted(fact["records"], key=lambda one: (one["kind"] == "message.snapshot", one["at"]))],
                "absent": sorted(places[key] for key in missing)})
    facts.sort(key=lambda fact: (fact["at"], fact["post"]))
    return those, since, now, facts


def described(those, chat_id, since, until, facts):
    """Each witness with the list of its records under its own key, its interruptions and its delays."""
    periods = {one.workspace: together.stretches(one, chat_id, max(since, one.since(chat_id)), until)
               for one in those if one.kind(chat_id)}
    places, result = {one.workspace: place for place, one in enumerate(those, 1)}, []
    for place, one in enumerate(those, 1):
        mine = {record["seq"]: record["hash"] for fact in facts for record in fact["records"] if record["witness"] == place}
        delays = [record["later"] for fact in facts if len(fact["records"]) > 1 for record in fact["records"]
                  if record["witness"] == place and record["later"] is not None]
        vault = one.app.state.vault
        with one.store.reading() as db:
            head = db.execute("SELECT seq,hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        statement = {"format": AGREEMENT_LIST, "public_key": vault.public_key, "chat_id": chat_id, "since": iso(since),
                     "until": iso(until), "records": len(mine), "records_sha256": agreement_digest(mine),
                     "journal": {"event_count": head["seq"], "head_hash": head["hash"]}}
        found = together.gaps_of(one, those, periods, chat_id, max(since, one.since(chat_id)), until) \
            if one.workspace in periods else []
        result.append({
            "number": place, "label": one.label, "reads": one.kind(chat_id), "watching_since": iso(one.since(chat_id)),
            "fingerprint": fingerprint(vault.public_key), "list": {"statement": statement, "signature": vault.sign(canonical(statement))},
            "first": sum(later == 0 for later in delays),
            "median_later_seconds": round(statistics.median(later for later in delays if later), 1) if any(delays) else None,
            "interruptions": [{**gap, "covered_by": [places[key] for key in gap["covered_by"]]} for gap in found]})
    return result


def table(facts, people):
    from .evidence import safe_cell
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(COLUMNS)
    for fact in facts:
        shared = [fact["post"], fact["what"], fact["status"], fact["sent_at"], fact["at"], fact["text"] or fact["last_text"]]
        rows = [[people[one["witness"]], one["at"], one["later"], "yes" if one["later"] is None else "", one["seq"], one["hash"]]
                for one in fact["records"]] + [[people[place], "no record", "", "", "", ""] for place in fact["absent"]]
        writer.writerows([safe_cell(cell) for cell in shared + row] for row in rows)
    return ("\ufeff" + text.getvalue()).encode("utf-8")


STYLE = """:root{color-scheme:light}*{box-sizing:border-box}body{font:15px/1.55 system-ui,"Segoe UI",sans-serif;margin:0 auto;padding:28px;
max-width:1180px;color:#17202c;background:#fff}h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:32px 0 10px}p{margin:6px 0}
.quiet{color:#5a6675}.sums,.people{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));margin:16px 0}
.sums div,.people section{border:1px solid #d9e0e8;border-radius:12px;padding:12px 14px}.sums b{display:block;font-size:26px}
.sums .miss b{color:#a35300}code{font:12px/1.5 ui-monospace,Consolas,monospace;word-break:break-all}.wide{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:13.5px}th,td{text-align:start;vertical-align:top;padding:7px 9px;border-bottom:1px solid #e4e9ef}
th{background:#f4f7fa;position:sticky;top:0}td.text{min-width:240px;max-width:460px;overflow-wrap:anywhere}td.time{white-space:nowrap}
tr{break-inside:avoid}.none{color:#a35300;font-weight:600}pre{background:#f4f7fa;border-radius:8px;padding:10px;overflow-x:auto}
ul{margin:4px 0;padding-inline-start:20px}@media print{body{padding:0;max-width:none}th{position:static}}"""


def lasted(seconds):
    whole = int(round(seconds))
    return "%d:%02d:%02d" % (whole // 3600, whole % 3600 // 60, whole % 60)


def page(statement, facts, lang):
    known, e = words(lang), html.escape

    def t(text, **values):
        text = known.get(text, text)
        for name, value in values.items():
            text = text.replace("{" + name + "}", str(value))
        return e(text)

    def when(value):
        return e(value[:19].replace("T", " ")) if value else "—"
    people, chat, counts = statement["witnesses"], statement["chat"], statement["counts"]
    labels = {one["number"]: one["label"] for one in people}

    def cards():
        for one in people:
            gaps = "".join("<li>" + when(gap["from"]) + " · " + lasted(gap["seconds"]) + " · " + (
                t("Covered by {names}", names=", ".join(labels[key] for key in gap["covered_by"])) if gap["covered_by"]
                else "<span class=\"none\">" + t("Nobody else was watching") + "</span>") + "</li>" for gap in one["interruptions"])
            yield ("<section><b>" + e(one["label"]) + "</b><br><span class=\"quiet\">"
                   + (t("Web page") if one["reads"] == "page" else t("Account") if one["reads"] else t("Not watching this channel"))
                   + "</span><p>" + t("Watching since {time}", time=one["watching_since"][:16].replace("T", " ")) + "<br>"
                   + t("Records: {n}", n=one["list"]["statement"]["records"]) + "<br>" + t("First to record") + ": " + str(one["first"])
                   + ("<br>" + t("Median delay") + ": " + lasted(one["median_later_seconds"]) if one["median_later_seconds"] else "")
                   + "</p><p class=\"quiet\">" + t("Interruptions") + ": " + str(len(one["interruptions"])) + "</p>"
                   + ("<ul>" + gaps + "</ul>" if gaps else "") + "<p class=\"quiet\">" + t("Signing key fingerprint")
                   + "<br><code>" + one["fingerprint"] + "</code></p></section>")

    def rows(chosen):
        for fact in chosen:
            cells = {one["witness"]: one for one in fact["records"]}
            yield ("<tr><td class=\"time\">" + when(fact["at"]) + "</td><td>#" + str(fact["post"]) + "</td><td>" + t(NAMES[fact["what"]])
                   + "</td><td class=\"text\" dir=\"auto\">" + e((fact["text"] or fact["last_text"] or "")[:600]) + "</td>" + "".join(
                       "<td class=\"time\">" + (("<span class=\"none\">" + t("No record") + "</span>" if one["number"] in fact["absent"] else "—")
                                 if one["number"] not in cells else t("From history") if cells[one["number"]]["later"] is None
                                 else when(cells[one["number"]]["at"])[11:] if cells[one["number"]]["later"] == 0
                                 else "+" + lasted(cells[one["number"]]["later"])) + "</td>" for one in people) + "</tr>")

    def listing(chosen):
        return ("<div class=\"wide\"><table><thead><tr><th>" + t("Time") + " (UTC)</th><th>№</th><th></th><th>" + t("Text") + "</th>"
                + "".join("<th>" + e(one["label"]) + "</th>" for one in people) + "</tr></thead><tbody>" + "".join(rows(chosen))
                + "</tbody></table></div>")
    missed, newest = [fact for fact in facts if fact["status"] == "missed"], facts[-SHOWN:]
    sums = "".join("<div" + (" class=\"miss\"" if name == "Not seen by everyone" and value else "") + "><b>" + str(value) + "</b>" + t(name)
                   + "</div>" for name, value in (("Recorded by several witnesses", counts["together"]),
                                                  ("Not seen by everyone", counts["missed"]),
                                                  ("Only one witness could see it", counts["alone"])))
    title = t("Agreement report") + " · " + e(chat["title"])
    return ("<!doctype html><html lang=\"" + lang + "\" dir=\"" + ("rtl" if lang in ("ar", "fa", "he", "ur") else "ltr")
            + "\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>" + title
            + "</title><style>" + STYLE + "</style></head><body><h1>" + title + "</h1><p class=\"quiet\">@" + e(chat["name"]) + " · "
            + when(statement["since"])[:16] + " – " + when(statement["until"])[:16] + " UTC</p><p>"
            + t("The report covers the time since at least two witnesses were watching. Old posts that only one of them loaded from history are "
                "left out.") + "</p><div class=\"sums\">" + sums
            + "</div><h2>" + t("Witnesses") + "</h2><div class=\"people\">" + "".join(cards()) + "</div>"
            + ("<h2>" + t("Not seen by everyone") + "</h2><p>" + t(
                "A witness was watching but has no record of these. Only an account that joined the channel gets every change at "
                "once; otherwise the channel is read at intervals, and what changed in between is missed. Deletion or concealment "
                "takes more evidence than a missing record.") + "</p>" + listing(missed[-SHOWN:]) if missed else "")
            + "<h2>" + t("Records") + "</h2>" + listing(newest)
            + ("<p class=\"quiet\">" + str(len(newest)) + " / " + str(len(facts)) + " · facts.csv</p>" if len(newest) < len(facts) else "")
            + "<h2>" + t("Limitations") + "</h2><p>" + t(
                "The witnesses run on one computer and share its clock. The report shows that several sessions received the same "
                "thing, not that independent parties confirm it.") + "</p><h2>" + t("How to check this package") + "</h2><p>" + t(
                "The key of each witness signed the list of its own records. With --archive the check also finds these records in "
                "the archives the witnesses export.") + "</p><pre dir=\"ltr\">python verify.py witnesses REPORT.zip --fingerprint "
            + statement["fingerprint"] + "\npython verify.py witnesses REPORT.zip --archive WITNESS-1.zip --archive WITNESS-2.zip</pre>"
            + "</body></html>").encode("utf-8")


def package(witnesses, chat_id, chat, days=None, lang="en"):
    """The report as a ZIP archive next to the other temporary exports of the workspace that makes it."""
    those, since, until, facts = gather(witnesses, chat_id, days)
    people = described(those, chat_id, since, until, facts)
    home, vault = witnesses[0].store.root, witnesses[0].app.state.vault
    statement = {
        "format": AGREEMENT_FORMAT, "created_at": utcnow(), "public_key": vault.public_key,
        "fingerprint": fingerprint(vault.public_key), "chat": {"id": chat_id, **chat}, "since": iso(since), "until": iso(until),
        "witnesses": people, "facts": len(facts),
        "counts": {status: sum(fact["status"] == status for fact in facts) for status in ("together", "missed", "alone")},
        "rules": {"account_seconds": together.GRACE.total_seconds(), "account_not_joined_seconds": together.ASKED.total_seconds()},
        "meaning": MEANING}
    files = {
        "facts.jsonl": "".join(json.dumps(fact, ensure_ascii=False, separators=(",", ":")) + "\n" for fact in facts).encode("utf-8"),
        "facts.csv": table(facts, {one["number"]: one["label"] for one in people}),
        "report.html": page(statement, facts, lang), "verify.py": VERIFIER.read_bytes()}
    statement["files"] = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    directory = home / "temporary-exports"
    directory.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix="tgwitness-witnesses-", suffix=".zip", dir=directory, delete=False) as temp:
        target = Path(temp.name)
    try:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(name, data)
            archive.writestr("agreement.json", canonical({"statement": statement, "signature": vault.sign(canonical(statement))}))
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target
