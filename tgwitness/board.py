import copy
import json
import re
import uuid
from urllib.parse import urlsplit

from . import board_projection as projection
from .access import Refused
from .board_models import MODELS
from .store import ZERO, canonical, utcnow
from .verify import (ANNOTATION_FIELDS, annotation_hash, board_prepare, board_replay, board_scope,
                     board_slice_summary, board_where, fingerprint)

MAX_THREAD_DEPTH = 50
SELECTION_CARDS = 50000


def initialize(db):
    for statement in (
        "CREATE TABLE IF NOT EXISTS annotations(seq INTEGER PRIMARY KEY, hash TEXT UNIQUE NOT NULL, record TEXT NOT NULL)",
        "CREATE TRIGGER IF NOT EXISTS annotations_immutable_update BEFORE UPDATE ON annotations"
        " BEGIN SELECT RAISE(ABORT, 'Annotations are append-only'); END",
        "CREATE TRIGGER IF NOT EXISTS annotations_immutable_delete BEFORE DELETE ON annotations"
        " BEGIN SELECT RAISE(ABORT, 'Annotations are append-only'); END",
        "CREATE INDEX IF NOT EXISTS event_hash_lookup ON events(hash)",
    ):
        db.execute(statement)
    projection.initialize(db)


def records(connection, through=None):
    if through is None:
        rows = connection.execute("SELECT record FROM annotations ORDER BY seq")
    else:
        rows = connection.execute("SELECT record FROM annotations WHERE seq<=? ORDER BY seq", (through,))
    return (json.loads(row[0]) for row in rows)


def head(connection):
    row = connection.execute("SELECT seq,hash FROM annotations ORDER BY seq DESC LIMIT 1").fetchone()
    return {"seq": row[0], "hash": row[1]} if row else {"seq": 0, "hash": ZERO}


def journal_head(connection, through=None):
    if through is None:
        row = connection.execute("SELECT seq,hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    else:
        row = connection.execute("SELECT seq,hash FROM events WHERE seq<=? ORDER BY seq DESC LIMIT 1", (through,)).fetchone()
    return {"seq": row[0], "hash": row[1]} if row else {"seq": 0, "hash": ZERO}


def event_by_hash(connection, value, through=None):
    row = connection.execute("SELECT * FROM events WHERE hash=?" + ("" if through is None else " AND seq<=?"),
                             (value,) if through is None else (value, through)).fetchone()
    if row:
        value = dict(row)
        value["payload"] = json.loads(value["payload"])
        return value
    return None


def admin_record(target):
    return target is not None and target["kind"].startswith(("access.", "profile."))


def visible_target(target, principal):
    if principal.admin or not admin_record(target):
        return target
    return {**target, "payload": {}}


def require_scope(principal, workspace, scope):
    if not principal.opens(workspace) or not principal.may("view") or not principal.may("board.read"):
        raise Refused("This access does not open the Case Board.")
    allowed = principal.chats(workspace)
    if allowed is not None and (scope is None or not scope <= allowed):
        raise Refused("This card is not open to this access.")


def visible(state, principal, workspace):
    lookup = {item["id"]: item for item in state["items"]}
    shown = []
    for item in state["items"]:
        try:
            require_scope(principal, workspace, board_scope(item, lookup))
        except Refused:
            continue
        shown.append(copy.deepcopy(item))
    ids = {item["id"] for item in shown}
    for item in shown:
        if item.get("collection_id") not in ids:
            item["collection_id"] = None
        if item["kind"] == "board.collection":
            item["card_ids"] = [key for key in item.get("card_ids", []) if key in ids]
    return {"items": shown, "status_history": [entry for entry in state["status_history"] if entry["card_id"] in ids]}


def reaction_delta(previous, current):
    def values(event):
        raw = event["payload"].get("raw") or {}
        data = raw.get("reactions") or {}
        counts = {canonical(item.get("reaction")).decode(): item.get("count", 0)
                  for item in data.get("results", []) if isinstance(item, dict) and type(item.get("count")) is int}
        return counts, data.get("recent_reactions") or []
    counts, actors = values(current)
    old = values(previous)[0] if previous else {}
    changes = [{"reaction": json.loads(key), "delta": counts.get(key, 0) - old.get(key, 0)}
               for key in sorted(counts.keys() | old.keys()) if counts.get(key, 0) != old.get(key, 0)] if previous else []
    return {"basis": "snapshot comparison", "from": previous["observed_at"] if previous else None,
            "to": current["observed_at"], "previous_seq": previous["seq"] if previous else None,
            "count_changes": changes, "recent_actor_observations": actors,
            "complete_actor_list": False, "exact_change_time": None,
            "note": "Changes occurred between observations; recent actor lists may be incomplete."}


class Board:
    def __init__(self, store, workspace="default"):
        self.store, self.workspace = store, workspace

    def state(self, connection):
        board_prepare(connection)
        return board_replay(records(connection), self.store.signer.public_key)

    def read(self, connection, principal):
        require_scope(principal, self.workspace, set())
        return visible(self.state(connection), principal, self.workspace)

    def feed(self, connection, principal, **filters):
        require_scope(principal, self.workspace, set())
        return projection.feed(connection, principal.chats(self.workspace), **filters)

    def card(self, connection, principal, identifier):
        require_scope(principal, self.workspace, set())
        card = projection.visible_card(connection, principal.chats(self.workspace), identifier)
        if card is None:
            raise KeyError(identifier)
        return card

    def selection(self, connection, principal, filters=None, picked=None):
        require_scope(principal, self.workspace, set())
        allowed = principal.chats(self.workspace)
        excluded = []
        if picked is None:
            cards = projection.matching_cards(connection, allowed, SELECTION_CARDS, **filters)
            if len(cards) > SELECTION_CARDS:
                raise ValueError("A report selection holds at most 50,000 cards. Narrow the filters.")
        else:
            found = projection.chosen_cards(connection, allowed, [item["id"] for item in picked])
            cards = []
            for item in picked:
                card = found.get(item["id"])
                if card is None or card["annotation_hash"] != item["annotation_hash"]:
                    excluded.append({"id": item["id"], "annotation_hash": item["annotation_hash"],
                                     "reason": "unavailable" if card is None else "changed"})
                else:
                    cards.append(card)
            cards.sort(key=lambda card: card["annotation_seq"])
        lookup = projection.Lookup(connection)
        comments = projection.comment_counts(connection, [card["id"] for card in cards])
        pinned, messages = [], set()
        for card in cards:
            target = event_by_hash(connection, card["target"]["event_hash"]) if card.get("target") else None
            reason = ("slice" if card["kind"] == "board.slice" else "dangling" if target is None
                      else "not_message" if target["chat_id"] is None or target["message_id"] is None else None)
            if reason:
                excluded.append({"id": card["id"], "annotation_hash": card["annotation_hash"], "reason": reason})
                continue
            scope = board_scope(card, lookup)
            pinned.append({"id": card["id"], "annotation_hash": card["annotation_hash"],
                           "annotation_seq": card["annotation_seq"], "kind": card["kind"], "state": card["state"],
                           "at": card["at"], "comments": comments.get(card["id"], 0),
                           "scope": None if scope is None else sorted(scope),
                           "target": {"event_hash": target["hash"],
                                      **{key: target[key] for key in ("seq", "chat_id", "message_id", "kind")}}})
            messages.add((target["chat_id"], target["message_id"]))
        reasons = {}
        for item in excluded:
            reasons[item["reason"]] = reasons.get(item["reason"], 0) + 1
        return {"created_at": utcnow(), "workspace": self.workspace, "journal_head": journal_head(connection),
                "annotations_head": head(connection), "cards": pinned, "excluded": excluded,
                "excluded_reasons": reasons,
                "counts": {"cards": len(pinned), "messages": len(messages),
                           "comments": sum(item["comments"] for item in pinned), "excluded": len(excluded)}}

    def append(self, action, body, principal, authorize=None):
        if not principal.may("board.write"):
            raise Refused("This access cannot write to the Case Board.")
        model = MODELS[action].model_validate(body)
        payload = model.model_dump(by_alias=True, exclude_none=True)
        payload["id"] = payload.get("id") or uuid.uuid4().hex
        with self.store.transaction():
            if authorize:
                principal = authorize()
                if not principal.may("board.write"):
                    raise Refused("This access cannot write to the Case Board.")
            db = self.store.db
            if not projection.current(db):
                projection.rebuild(db, records(db), self.store.signer.public_key)
            lookup = projection.Lookup(db)
            old = lookup.get(payload["id"])
            if old:
                require_scope(principal, self.workspace, board_scope(old, lookup))
                if old["created_access_id"] != principal.owner and not principal.may("board.manage"):
                    raise Refused("Only the author or a board manager can revise this card.")
                if old["kind"] != "board." + action or payload.get("supersedes") != old["annotation_hash"]:
                    raise ValueError("The card changed. Reload before saving a revision.")
            elif payload.get("supersedes"):
                raise ValueError("The previous annotation is missing.")
            if action in {"bookmark", "highlight"}:
                target = event_by_hash(db, model.target.event_hash)
                if target is None:
                    raise ValueError("The referenced observation was not found.")
                if admin_record(target) and not principal.admin:
                    raise Refused("Panel access and workspace records are open only to the main administrator.")
                require_scope(principal, self.workspace, {target["chat_id"]} if target["chat_id"] is not None else None)
                for key in ("seq", "chat_id", "message_id", "kind"):
                    hint = getattr(model.target, key)
                    if hint is not None and hint != target[key]:
                        raise ValueError("Target metadata does not match the referenced observation.")
                payload["target"] = {"event_hash": target["hash"], **{key: target[key] for key in ("seq", "chat_id", "message_id", "kind")}}
                if action == "highlight":
                    text, selection = target["payload"].get(model.range.field), model.range
                    if (not isinstance(text, str) or text[selection.start:selection.start+selection.length] != selection.quote
                            or len(selection.quote) != selection.length or selection.version not in (None, target["hash"])):
                        raise ValueError("The quote must match the exact saved version and Unicode code-point range.")
                    payload["range"]["version"] = target["hash"]
            if action == "slice":
                require_scope(principal, self.workspace, None if model.query.include_unscoped else set(model.query.chats()))
                payload["snapshot"] = {"computed_at": utcnow(), "journal_head": journal_head(db),
                                       **board_slice_summary(db, payload["query"])}
            if action == "link":
                payload["chat_ids"] = link_chats(db, principal, self.workspace, model, lookup)
            if action == "collection":
                if not principal.may("board.manage"):
                    raise Refused("Managing collections requires board.manage.")
                scope = set(model.chat_ids) or None
                require_scope(principal, self.workspace, scope)
                for key in model.card_ids:
                    card = lookup.get(key)
                    if not card or card.get("removed"):
                        raise ValueError("A collection card is missing.")
                    card_scope = board_scope(card, lookup)
                    require_scope(principal, self.workspace, card_scope)
                    if scope is not None and (card_scope is None or not card_scope <= scope):
                        raise ValueError("Collection scope must include every card's chats.")
            if action in {"comment", "status", "move", "remove"}:
                parent = lookup.get(payload.get("parent_id") or payload.get("card_id"))
                if not parent or parent.get("removed"):
                    raise ValueError("The referenced card is missing.")
                require_scope(principal, self.workspace, board_scope(parent, lookup))
                if action in {"status", "move"} and parent["kind"] not in {"board.bookmark", "board.highlight", "board.slice"}:
                    raise ValueError("Choose a bookmark, highlight or slice.")
                if ((action == "status" and model.state in {"confirmed", "dismissed"}) or
                    (action == "remove" and (parent["created_access_id"] != principal.owner or parent["kind"] == "board.collection"))):
                    if not principal.may("board.manage"):
                        raise Refused("This action requires board.manage.")
                if action == "comment":
                    if old and old["parent_id"] != model.parent_id:
                        raise ValueError("A comment revision cannot change its parent.")
                    depth, above = 0, parent
                    while above and above["kind"] == "board.comment":
                        depth += 1
                        if depth >= MAX_THREAD_DEPTH:
                            raise ValueError("Replies can be nested at most " + str(MAX_THREAD_DEPTH) + " levels deep.")
                        above = lookup.get(above.get("parent_id"))
                if action == "move" and model.collection_id:
                    collection = lookup.get(model.collection_id)
                    if not collection or collection["kind"] != "board.collection" or collection.get("removed"):
                        raise ValueError("The collection is missing.")
                    scope = board_scope(collection, lookup)
                    require_scope(principal, self.workspace, scope)
                    child_scope = board_scope(parent, lookup)
                    if scope is not None and (child_scope is None or not child_scope <= scope):
                        raise ValueError("Collection scope must include every card's chats.")
                if action == "move":
                    payload["collection_id"] = model.collection_id
            item = {**payload, "kind": "board." + action}
            require_scope(principal, self.workspace, board_scope(item, lookup))
            if old and board_scope(item, lookup) != board_scope(old, lookup):
                raise ValueError("A revision cannot change a card's chat scope.")
            tail = projection.state(db)
            record = dict(seq=tail["seq"]+1, at=utcnow(), access_id=principal.owner,
                access_label="Main administrator" if principal.admin else principal.label,
                kind="board." + action, payload=payload, previous_hash=tail["hash"])
            assert tuple(record) == ANNOTATION_FIELDS
            record["hash"] = annotation_hash(record)
            record["signature"] = self.store.signer.sign(bytes.fromhex(record["hash"]))
            projection.apply(db, record)
            db.execute("INSERT INTO annotations VALUES(?,?,?)", (record["seq"], record["hash"], canonical(record).decode()))
            return record

    def detail(self, connection, principal, identifier):
        card = self.card(connection, principal, identifier)
        allowed = principal.chats(self.workspace)
        target = event_by_hash(connection, card["target"]["event_hash"]) \
            if card["kind"] in ("board.bookmark", "board.highlight") else None
        target = visible_target(target, principal)
        return {"card": card, "target": target,
                "dangling": card["kind"] in ("board.bookmark", "board.highlight") and target is None,
                "thread": projection.thread(connection, card),
                "status_history": projection.status_history(connection, identifier),
                "related": projection.related(connection, allowed, card, target),
                "fingerprint": fingerprint(self.store.signer.public_key)}

    def slice(self, connection, principal, identifier, offset=0, limit=5000):
        card = self.detail(connection, principal, identifier)["card"]
        if card["kind"] != "board.slice" or card["removed"]:
            raise KeyError(identifier)
        query, snapshot = card["query"], card["snapshot"]
        current = board_slice_summary(connection, query)
        where, args = board_where(query)
        result = []
        for row in connection.execute("SELECT * FROM events WHERE " + where + " ORDER BY seq LIMIT ? OFFSET ?", (*args, limit, offset)):
            event = dict(row)
            event["payload"] = json.loads(event["payload"])
            item = {"event": event, "added_since_bookmark": event["seq"] > snapshot["journal_head"]["seq"],
                    "unscoped": event["chat_id"] is None}
            if event["kind"] == "reaction.snapshot":
                row = connection.execute("SELECT * FROM events WHERE kind='reaction.snapshot' AND chat_id=? AND message_id=? AND seq<? ORDER BY seq DESC LIMIT 1",
                    (event["chat_id"], event["message_id"], event["seq"])).fetchone()
                previous = dict(row) if row else None
                if previous:
                    previous["payload"] = json.loads(previous["payload"])
                item["reaction_delta"] = reaction_delta(previous, event)
            result.append(item)
        return {"card": card, "current": current, "records": result, "offset": offset,
                "next_offset": offset+len(result) if offset+len(result) < current["record_count"] else None,
                "diff": {"added": current["record_count"] - snapshot["record_count"], "removed": 0}}

    def journal_window(self, connection, principal, identifier, before=None, after=None, limit=200, added=False):
        card = self.detail(connection, principal, identifier)["card"]
        if card["kind"] != "board.slice" or card["removed"]:
            raise KeyError(identifier)
        where, args = board_where(card["query"])
        if added:
            where += " AND seq>?"
            args.append(card["snapshot"]["journal_head"]["seq"])
        total = connection.execute("SELECT count(*) FROM events WHERE " + where, args).fetchone()[0]
        condition = where + (" AND seq<?" if before is not None else " AND seq>?" if after is not None else "")
        params = [*args, *([before] if before is not None else [after] if after is not None else [])]
        rows = list(connection.execute("SELECT * FROM events WHERE " + condition + " ORDER BY seq " +
                    ("ASC" if after is not None else "DESC") + " LIMIT ?", (*params, limit)))
        if after is not None:
            rows.reverse()
        events = []
        for row in rows:
            event = dict(row)
            event["payload"] = json.loads(event["payload"])
            events.append(event)
        older = newer = None
        if events:
            if connection.execute("SELECT 1 FROM events WHERE " + where + " AND seq<? LIMIT 1", (*args, events[-1]["seq"])).fetchone():
                older = events[-1]["seq"]
            if connection.execute("SELECT 1 FROM events WHERE " + where + " AND seq>? LIMIT 1", (*args, events[0]["seq"])).fetchone():
                newer = events[0]["seq"]
        return {"events": events, "next_before": older, "next_after": newer, "matched": total,
                "count_exact": True, "slice": {"id": identifier, "title": card["title"], "query": card["query"]}}


def link_chats(db, principal, workspace, model, lookup):
    """The chats an analyst's link rests on: chats it names, the chats of the message versions and journal records it
    cites and the chat scope of a card it names. Each must be open to the author; a link without any chat is open
    only to accesses that see the whole workspace."""
    chats = set()
    for end in (model.from_entity, model.to_entity):
        if end.kind == "chat":
            chats.add(int(end.value))
        elif end.kind == "annotation":
            card = lookup.get(end.value)
            if not card or card.get("removed"):
                raise ValueError("The linked card is missing.")
            scope = board_scope(card, lookup)
            require_scope(principal, workspace, scope)
            chats |= scope or set()
    for value in [end.value for end in (model.from_entity, model.to_entity) if end.kind == "message"] + list(model.references):
        found = event_by_hash(db, value)
        if found is None:
            raise ValueError("A linked or cited journal record was not found.")
        if admin_record(found) and not principal.admin:
            raise Refused("Panel access and workspace records are open only to the main administrator.")
        if found["chat_id"] is not None:
            chats.add(found["chat_id"])
    if model.case_id:
        case = lookup.get(model.case_id)
        if not case or case["kind"] != "board.collection" or case.get("removed"):
            raise ValueError("The case is missing.")
        require_scope(principal, workspace, board_scope(case, lookup))
    require_scope(principal, workspace, chats or None)
    return sorted(chats)


URL = re.compile(r"https?://[^\s<>\"')\]]{1,2000}")


def graph(connection, principal, workspace, case=None, relations=(), origins=()):
    """Entities and relations of the open investigation: links analysts recorded, each with its type, grounds, author,
    time, confidence and cited records; relations observed in the cited messages (who sent them, in which chat); and
    URLs and domains extracted automatically from their text. Each edge names its provenance."""
    require_scope(principal, workspace, set())
    allowed = principal.chats(workspace)
    nodes, edges, cited = {}, [], {}

    def node(kind, value, label=None):
        key = kind + ":" + str(value)
        nodes.setdefault(key, {"id": key, "kind": kind, "value": str(value), "label": label or str(value)})
        return key

    def record(value):
        if value not in cited:
            cited[value] = visible_target(event_by_hash(connection, value), principal)
        return cited[value]

    def reference(value):
        found = record(value)
        return {"hash": value, "seq": found and found["seq"], "chat_id": found and found["chat_id"],
                "message_id": found and found["message_id"], "kind": found and found["kind"], "available": bool(found)}
    links = projection.links(connection, allowed, case)
    names = sorted({link["relation"] for link in links})
    for link in links:
        if relations and link["relation"] not in relations or origins and link["origin"] not in origins:
            continue
        edges.append({"id": link["id"], "source": node(link["from_entity"]["kind"], link["from_entity"]["value"]),
                      "target": node(link["to_entity"]["kind"], link["to_entity"]["value"]), "relation": link["relation"],
                      "origin": link["origin"], "provenance": "analyst", "confidence": link["confidence"],
                      "note": link.get("note", ""), "author": link["created_access_label"], "created_at": link["created_at"],
                      "revised_by": link["access_label"], "revised_at": link["at"], "case_id": link.get("case_id"),
                      "references": [reference(value) for value in link.get("references", [])]})
    messages = {item["value"] for item in nodes.values() if item["kind"] == "message"}
    messages |= {ref["hash"] for edge in edges for ref in edge["references"]
                 if ref["kind"] and ref["kind"].startswith("message.")}
    for value in sorted(messages):
        found = record(value)
        if not found:
            continue
        message = node("message", value, "#" + str(found["message_id"]) if found["message_id"] is not None else value[:12])
        ground = [reference(value)]
        sender = found.get("actor_id") if found.get("actor_id") is not None else found["payload"].get("sender_id")
        observed = not origins or "observed" in origins
        if observed and (not relations or "sent" in relations) and type(sender) is int:
            edges.append({"id": "sent:" + value, "source": node("account", sender), "target": message, "relation": "sent",
                          "origin": "observed", "provenance": "journal", "references": ground})
        if observed and (not relations or "posted in" in relations) and found["chat_id"] is not None:
            title = connection.execute("SELECT title FROM targets WHERE chat_id=?", (found["chat_id"],)).fetchone()
            edges.append({"id": "chat:" + value, "source": message,
                          "target": node("chat", found["chat_id"], title[0] if title else None),
                          "relation": "posted in", "origin": "observed", "provenance": "journal", "references": ground})
        if origins and "extracted" not in origins:
            continue
        text = " ".join(str(found["payload"].get(key) or "") for key in ("text", "caption"))
        for url in list(dict.fromkeys(URL.findall(text)))[:20]:
            host = (urlsplit(url).hostname or "").lower()
            if not relations or "mentions" in relations:
                edges.append({"id": "url:" + value + ":" + url, "source": message, "target": node("url", url),
                              "relation": "mentions", "origin": "extracted", "provenance": "text", "references": ground})
            if host and (not relations or "on domain" in relations):
                edges.append({"id": "domain:" + url, "source": node("url", url), "target": node("domain", host),
                              "relation": "on domain", "origin": "extracted", "provenance": "text", "references": ground})
    unique = list({edge["id"]: edge for edge in edges}.values())
    used = {edge["source"] for edge in unique} | {edge["target"] for edge in unique}
    return {"nodes": [item for key, item in nodes.items() if key in used], "edges": unique,
            "relations": sorted(set(names) | {"sent", "posted in", "mentions", "on domain"}),
            "origins": ["observed", "extracted", "hypothesis"],
            "cases": [{"id": item["id"], "title": item["title"]} for item in projection.collections(connection, allowed)]}


def export_state(connection, vault, through=None, annotations=None):
    state = board_replay(records(connection, annotations), vault.public_key)
    statement = {"format": "tgwitness-case-board-v1", "public_key": vault.public_key,
                 "created_at": utcnow(), "journal_head": journal_head(connection, through), "state": state,
                 "meaning": "Team notes and bookmarks"}
    return {"statement": statement, "signature": vault.sign(canonical(statement))}


def export_slices(connection, state, through=None):
    for item in state["items"]:
        if item["kind"] != "board.slice" or item["removed"]:
            continue
        query, snapshot = item["query"], item["snapshot"]
        where, args = board_where(query, through)
        yield item["id"], {"id": item["id"], "query": query, "snapshot": snapshot,
            "current": board_slice_summary(connection, query, through),
            "event_hashes": [row[0] for row in connection.execute("SELECT hash FROM events WHERE " + where + " ORDER BY hash", args)],
            "added_seq": [row[0] for row in connection.execute("SELECT seq FROM events WHERE " + where + " AND seq>? ORDER BY seq", (*args, snapshot["journal_head"]["seq"]))],
            "removed_seq": []}


def soft_limits(store, counts):
    from . import tuning
    return {key: {"count": counts[key], "limit": tuning.value(store, "board_max_" + key),
                  "exceeded": counts[key] > tuning.value(store, "board_max_" + key)} for key in ("cards", "comments")}


def notifications(store, after, principal, workspace):
    if not principal or not principal.may("board.read"):
        return [], after
    projection.ensure(store)
    with store.snapshot() as snapshot:
        db = snapshot.connection
        if head(db)["seq"] <= after:
            return [], after
        lookup = projection.Lookup(db)
        result, cursor = [], after
        for row in db.execute("SELECT record FROM annotations WHERE seq>? ORDER BY seq LIMIT 100", (after,)):
            record = json.loads(row[0])
            cursor = record["seq"]
            item = {**record["payload"], "kind": record["kind"]}
            try:
                require_scope(principal, workspace, board_scope(item, lookup))
            except Refused:
                continue
            result.append({"seq": record["seq"], "kind": record["kind"], "id": item["id"],
                           "parent_id": item.get("parent_id") or item.get("card_id")})
        return result, cursor
