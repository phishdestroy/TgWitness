import copy
import html as escaping
import json

from . import board

MEANING = "Team notes and bookmarks"
ANALYTIC = ("Card titles, team notes and comments are the team's assessments. Only the quoted journal text and the record "
            "it cites are observations.")
STATES = {"open": "Not reviewed", "review": "In review", "confirmed": "Confirmed", "dismissed": "Dismissed"}


def version(connection, target, through=None):
    from .report import VERSION_KINDS
    from .report_history import revision_numbers
    if target is None or target["chat_id"] is None or target["message_id"] is None:
        return None
    rows = list(connection.execute("SELECT seq,kind,payload FROM events WHERE chat_id=? AND message_id=? AND kind IN (?,?,?,?)"
                                   + ("" if through is None else " AND seq<=?") + " ORDER BY seq",
                                   (target["chat_id"], target["message_id"], *VERSION_KINDS,
                                    *(() if through is None else (through,)))))
    numbers, count = revision_numbers([(kind, json.loads(payload).get("text") or "") for _, kind, payload in rows])
    number = max((found for (seq, _, _), found in zip(rows, numbers) if seq <= target["seq"]), default=0)
    return {"number": number, "count": count} if number else None


def journal_quote(card):
    payload = (card.get("observation") or {}).get("payload") or {}
    if card["kind"] != "board.highlight":
        return payload.get("text") if isinstance(payload.get("text"), str) else None
    text, selection = payload.get(card["range"]["field"]), card["range"]
    if not isinstance(text, str) or not isinstance(selection.get("start"), int) or not isinstance(selection.get("length"), int):
        return None
    return text[selection["start"]:selection["start"]+selection["length"]]


def provenance(card, say, titles=None):
    from .report import kind_label
    target, titles = card["target"], titles or {}
    chat = target.get("chat_id")
    title = titles.get(chat) or titles.get(str(chat))
    parts = [say("Chat") + ": " + (title + " (" + str(chat) + ")" if title else str(chat))] if chat is not None else []
    if target.get("message_id") is not None:
        parts.append(say("Message ID") + ": " + str(target["message_id"]))
    if card.get("version"):
        parts.append(say("Revision {n} / {m}", n=card["version"]["number"], m=card["version"]["count"]))
    return " · ".join([*parts, say("Record #{n}", n=target["seq"]), kind_label(say, target["kind"])])


def times(card, say):
    from .report import utc_text
    observation = card.get("observation") or {}
    payload = observation.get("payload") if isinstance(observation.get("payload"), dict) else {}
    parts = [say("Observed: {time} (collector clock)", time=utc_text(observation["observed_at"]))
             ] if observation.get("observed_at") else []
    if isinstance(payload.get("sent_at"), str) and payload["sent_at"]:
        parts.append(say("Sent: {time} (Telegram date)", time=utc_text(payload["sent_at"])))
    if isinstance(payload.get("edited_at"), str) and payload["edited_at"]:
        parts.append(say("Edited: {time} (Telegram edit date)", time=utc_text(payload["edited_at"])))
    return " · ".join(parts)


def utc(value):
    from .report import utc_text
    return utc_text(value) if value else "—"


def noted(card, say):
    state = card.get("state")
    return " · ".join(str(part) for part in (card.get("access_label"), say("Noted: {time}", time=utc(card.get("at"))),
                                             say(STATES[state]) if state in STATES else state) if part)


def reference(card, cite):
    target = card.get("target") or {}
    if cite is None or card.get("dangling"):
        return None
    return cite(target.get("seq"), target.get("event_hash"), target.get("chat_id"), target.get("message_id"),
                target.get("kind") or "")


def quote_of(card):
    if "quote" in card:
        return card["quote"]
    return card.get("range", {}).get("quote") if card["kind"] == "board.highlight" else (card.get("observation") or {}).get("payload", {}).get("text")


def material(connection, statement, options, through=None):
    mode = options.get("case_board", "bookmarks")
    if mode == "off" or not statement:
        return None
    state = statement["state"]
    items = {item["id"]: copy.deepcopy(item) for item in state["items"] if not item["removed"]}
    cards = [item for item in items.values() if item["kind"] in {"board.bookmark", "board.highlight", "board.slice"}]
    for item in cards:
        if item.get("target"):
            target = board.event_by_hash(connection, item["target"]["event_hash"], through)
            item["observation"] = target
            item["dangling"] = target is None
            item["quote"] = journal_quote(item)
            item["version"] = version(connection, target, through)
        else:
            item["current"] = board.board_slice_summary(connection, item["query"], through)
            item["diff"] = {"added": item["current"]["record_count"]-item["snapshot"]["record_count"], "removed": 0}
        item["comments"] = []
    lookup = {item["id"]: item for item in cards}
    if mode == "comments":
        for comment in items.values():
            if comment["kind"] != "board.comment":
                continue
            parent = items.get(comment["parent_id"])
            while parent and parent["kind"] == "board.comment":
                parent = items.get(parent["parent_id"])
            if parent and parent["id"] in lookup:
                lookup[parent["id"]]["comments"].append(comment)
    selection = options.get("selection") or {}
    if selection.get("enabled"):
        from .report_selection import Selection, compile_selection
        selected = compile_selection(Selection.model_validate(selection))
        cards = [item for item in cards if item.get("observation") and selected(item["observation"])]
    collection_ids = {item.get("collection_id") for item in cards}
    collections = [{"id": item["id"], "title": item["title"], "description": item.get("description", ""), "order": item.get("order", 0)}
                   for item in items.values() if item["kind"] == "board.collection" and item["id"] in collection_ids]
    return {"meaning": MEANING, "annotations_head": state["annotations_head"], "mode": mode,
            "collections": sorted(collections, key=lambda item: (item["order"], item["title"])), "cards": cards}


def groups(data):
    known = {item["id"] for item in data["collections"]}
    for collection in [{"id": None, "title": "Inbox", "description": ""}, *data["collections"]]:
        cards = [item for item in data["cards"] if (item.get("collection_id") if item.get("collection_id") in known else None) == collection["id"]]
        if cards:
            yield collection, cards


def html(data, say, titles=None, number=None, cite=None):
    if not data or not data["cards"]:
        return ""
    e = lambda value: escaping.escape(str(value if value is not None else ""))
    if number is None:
        out = '<section id="case-board" class="section board-report"><div class="section-heading"><span class="eyebrow">CASE BOARD</span><h2>' + e(say("Case Board")) + '</h2></div><p class="lead">' + e(say(MEANING)) + '</p>'
    else:
        from .report import section
        out = section(number, "case-board", say("Case Board"), say(MEANING))
    out += '<p class="hint">' + e(say(ANALYTIC)) + '</p>'
    for collection, cards in groups(data):
        out += '<h3>' + e(collection["title"]) + '</h3><p>' + e(collection["description"]) + '</p>'
        for card in cards:
            out += '<article class="board-report-card"><div class="board-report-meta">' + e(noted(card, say)) + '</div><h4><bdi dir="auto">' + e(card.get("title") or card["kind"]) + '</bdi></h4>'
            if target := card.get("target"):
                out += '<p class="board-report-provenance">' + e(provenance(card, say, titles)) + '</p>'
                if times(card, say):
                    out += '<p class="board-report-meta">' + e(times(card, say)) + '</p>'
                out += '<code class="board-report-hash ident" dir="ltr">SHA-256 ' + e(target["event_hash"]) + '</code>'
                ref = reference(card, cite)
                if ref:
                    out += '<p class="board-report-label"><b>' + e(say("Evidence reference")) + '</b></p><code class="board-report-hash ident" dir="ltr">' + e(ref) + '</code>'
                quote = quote_of(card)
                if quote:
                    out += '<p class="board-report-label"><b>' + e(say("Journal text")) + '</b></p><blockquote class="board-report-quote" dir="auto">' + e(quote) + '</blockquote>'
                if card["kind"] == "board.highlight":
                    out += '<p class="lead">' + e(say("Highlight is tied to this saved version.")) + '</p>'
                if card.get("dangling"):
                    out += '<p class="callout">' + e(say("Dangling reference: the source observation is missing.")) + '</p>'
            else:
                out += '<p>' + e(say("Slice recomputed: +{added} / −{removed} records since bookmark.", **card["diff"])) + '</p><table><thead><tr><th>' + e(say("Kind")) + '</th><th>' + e(say("Records")) + '</th></tr></thead><tbody>'
                for kind, count in card["current"]["counts"].items():
                    out += '<tr><td>' + e(kind) + '</td><td>' + e(count) + '</td></tr>'
                out += '</tbody></table>'
                if card.get("disclosure"):
                    out += '<p>' + e(card["disclosure"]) + '</p>'
                else:
                    out += '<p><code>board/slices/' + e(card["id"]) + '.json</code></p>'
            if card.get("note"):
                out += '<div class="board-report-note"><b>' + e(say("Team note")) + '</b><p dir="auto">' + e(card["note"]) + '</p></div>'
            if card["comments"]:
                out += '<p class="board-report-label"><b>' + e(say("Team comments")) + '</b></p>'
            for comment in card["comments"]:
                out += '<div class="board-report-comment"><small>' + e(comment["access_label"]) + ' · ' + e(say("Noted: {time}", time=utc(comment.get("at")))) + '</small><p dir="auto">' + e(comment["text"]) + '</p></div>'
            out += '</article>'
    return out + '</section>'


def pdf(lay, data, titles=None, cite=None):
    if not data or not data["cards"]:
        return
    from .pdf_report import MUTED
    say = lay.say
    lay.need(60)
    lay.section(say("Case Board"), say(MEANING))
    lay.text(say(ANALYTIC), size=8, color=MUTED)
    for collection, cards in groups(data):
        lay.heading(collection["title"])
        if collection["description"]:
            lay.text(collection["description"], size=9)
        for card in cards:
            lay.gap(5)
            lay.need(32)
            lay.text(card.get("title") or card["kind"], size=12, style="B")
            lay.gap(2)
            lay.text(noted(card, say), size=8, color=MUTED)
            if card.get("target"):
                lay.text(provenance(card, say, titles), size=9)
                if times(card, say):
                    lay.text(times(card, say), size=8, color=MUTED)
                quote = quote_of(card)
                if quote:
                    lay.gap(2)
                    if len(quote) <= 800:
                        lay.need(45)
                    lay.text(say("Journal text"), size=8, style="B")
                    if len(quote) <= 800:
                        lay.callout(quote, color=(175,146,90))
                    else:
                        lay.text(quote, size=10)
                if card["kind"] == "board.highlight":
                    lay.text(say("Highlight is tied to this saved version."), size=8)
                if card.get("dangling"):
                    lay.callout(say("Dangling reference: the source observation is missing."))
                lay.text("SHA-256 " + card["target"]["event_hash"], size=6.8, family="Mono", color=MUTED)
                ref = reference(card, cite)
                if ref:
                    lay.text(say("Evidence reference"), size=7.4, style="B", color=MUTED)
                    lay.text(ref, size=6.6, family="Mono", color=MUTED)
            else:
                lay.text(say("Slice recomputed: +{added} / −{removed} records since bookmark.", **card["diff"]), size=9)
                lay.grid([say("Kind"), say("Records")], [[kind, str(count)] for kind, count in card["current"]["counts"].items()], (75, 25))
            if card.get("note"):
                lay.gap(2)
                lay.text(say("Team note"), size=8, style="B")
                lay.text(card["note"], size=9)
            if card["comments"]:
                lay.gap(2)
                lay.text(say("Team comments"), size=8, style="B")
            for comment in card["comments"]:
                lay.gap(2)
                lay.text(comment["access_label"] + " · " + say("Noted: {time}", time=utc(comment.get("at"))), size=8)
                lay.text(comment["text"], size=9)
