from . import evidence_graph, message_details, report_analytics
from .report_media import reference, sequence

MAX_OCCURRENCES = 200_000
SHOWN = 20
GRAPH_EDGES = 1000
REFERENCES = 100
TITLE = "Observed forwarding sources"
NOTE = ("Sources come from saved forward headers. Names remain text. Counts use distinct messages. "
        "Graph arrows point from the observed chat to the referenced peer.")
LISTED = "Source groups: {n}. Listed: {shown}."
PARTIAL = "Source comparison limit reached: {n} additional occurrences were not compared."
UNRESOLVED = "Source without a peer ID"


def text_keys():
    return [TITLE, NOTE, LISTED, PARTIAL, UNRESOLVED, "Observed chat", "Forward source", "Messages",
            "First observed", "Last observed", *evidence_graph.text_keys()]


def header(payload):
    raw = payload.get("raw")
    raw = raw if isinstance(raw, dict) else {}
    supplied = raw.get("fwd_from")
    found = message_details.forward(supplied)
    if not found:
        details = payload.get("details")
        found = details.get("forwarded_from") if isinstance(details, dict) else None
    if not isinstance(found, dict):
        return None
    result = {key: found[key] for key in ("from_id", "from_name", "date", "channel_post", "post_author",
              "saved_from_id", "saved_from_message_id", "imported") if key in found}
    if isinstance(supplied, dict):
        result.update(saved_from_sender_id=message_details.peer_id(supplied.get("saved_from_id")),
                      saved_from_name=supplied.get("saved_from_name"), saved_date=supplied.get("saved_date"))
    return result or None


class Sources:
    def __init__(self):
        self.groups = {}
        self.occurrences = self.dropped = 0

    def note(self, kind, peer, name, ref, detail=None):
        if ref["chat"] is None or type(ref["seq"]) is not int:
            return
        peer = peer if type(peer) is int and peer != 0 else None
        name = name if isinstance(name, str) else None
        key = (kind, ref["chat"], peer, name if peer is None else None, bool((detail or {}).get("imported")))
        place = ref["seq"] if kind == "recommended" else ref["message"]
        if kind == "forwarded_from" and type(place) is not int:
            return
        places = self.groups.get(key)
        item = {**ref, "forward": detail} if detail else ref
        if places is not None and place in places:
            if sequence(item) < sequence(places[place]):
                places[place] = item
            return
        if self.occurrences >= MAX_OCCURRENCES:
            self.dropped += 1
            return
        if places is None:
            places = self.groups[key] = {}
        places[place] = item
        self.occurrences += 1

    def add(self, event):
        payload, kind = event["payload"], event["kind"]
        ref = {**reference(event), "sender": report_analytics.sender_id(event)}
        if kind in ("message.new", "message.snapshot", "message.recovered", "message.edited"):
            if found := header(payload):
                self.note("forwarded_from", found.get("from_id"), found.get("from_name"), ref, found)
        elif kind == "graph.suggestions":
            for item in payload.get("channels") or []:
                if isinstance(item, dict) and type(item.get("chat_id")) is int:
                    self.note("recommended", item["chat_id"], None, ref)

    def result(self, sender=None, shown=SHOWN):
        rows, edges = [], []
        for (kind, chat, peer, name, imported), places in self.groups.items():
            timeline = sorted((ref for ref in places.values() if sender is None or ref["sender"] == sender), key=sequence)
            if not timeline:
                continue
            entry = {"type": kind, **evidence_graph.describe(kind), "chat": chat, "peer_id": peer, "from_name": name,
                     "imported": imported,
                     "count": len(timeline), "first": timeline[0], "last": timeline[-1],
                     "records": [ref["seq"] for ref in timeline[:REFERENCES]], "timeline": timeline[:REFERENCES],
                     "references_not_listed": max(0, len(timeline) - REFERENCES)}
            if kind == "forwarded_from":
                rows.append(entry)
            if peer is not None and not imported:
                edges.append(entry)
        rank = lambda row: (-row["count"], row["first"]["seq"], str(row["peer_id"]))
        rows.sort(key=rank)
        edges.sort(key=rank)
        listed = edges[:GRAPH_EDGES]
        sample = evidence_graph.sample_of(len(listed), max(0, len(edges) - GRAPH_EDGES), REFERENCES,
                                          sum(edge["references_not_listed"] for edge in listed), self.dropped)
        return {"format": "tgwitness-observed-sources-v1", "meaning": NOTE, "sample": sample,
                "kinds": [evidence_graph.describe(kind) for kind in ("forwarded_from", "recommended")],
                "total": len(rows), "rows": rows[:shown], "not_listed": max(0, len(rows) - shown),
                "edges": edges[:GRAPH_EDGES], "edges_not_listed": max(0, len(edges) - GRAPH_EDGES),
                "dropped": self.dropped, "complete": not self.dropped,
                "limits": {"occurrences": MAX_OCCURRENCES, "references": REFERENCES, "edges": GRAPH_EDGES}}

    def people(self, shown=SHOWN):
        people = {}
        for key, places in self.groups.items():
            if key[0] != "forwarded_from":
                continue
            for place, ref in places.items():
                if ref["sender"] is not None:
                    person = people.setdefault(ref["sender"], Sources())
                    person.groups.setdefault(key, {})[place] = ref
        result = {}
        for sender, person in people.items():
            person.dropped = self.dropped
            result[sender] = {key: value for key, value in person.result(shown=shown).items()
                              if key not in ("edges", "edges_not_listed")}
        return result


def gexf(data, titles, graph=None):
    return evidence_graph.gexf(graph or evidence_graph.build({"forward_sources": data, "titles": titles}))
