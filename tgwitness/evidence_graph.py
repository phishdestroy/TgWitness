import json
import re
import uuid
import xml.etree.ElementTree as ET

FORMAT = "tgwitness-evidence-graph-v1"
NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/phishdestroy/TgWitness#graph")
STIX_SCO = uuid.UUID("00abedb4-aa42-466c-9c01-fed23315a9b7")
REFERENCES = 100
MEANING = ("Each edge names its kind, the basis of the relation and the signed journal records it rests on. "
           "Observed edges repeat what Telegram delivered; computed edges compare saved data; analyst edges are "
           "assessments. No edge identifies a person.")
KINDS = {"forwarded_from": ("observed", "Telegram delivered a forward header that names this source on the cited messages."),
         "recommended": ("observed", "Telegram suggested this channel as similar to the observed channel. Telegram computes "
                                     "suggestions from its own signals."),
         "file_match": ("computed", "The cited messages carry the same Telegram document ID or saved files with the same "
                                    "SHA-256."),
         "visual_similarity": ("computed", "Saved images in the cited messages have equal 64-bit dHashes. The match "
                                           "compares how the images look, not their file bytes."),
         "hypothesis": ("analyst", "An analyst recorded this link on the Case Board as a hypothesis. It is an assessment, "
                                   "not an observation.")}
LABELS = {"forwarded_from": "Confirmed forward", "recommended": "Telegram recommendation", "file_match": "File match",
          "visual_similarity": "Visual similarity", "hypothesis": "Analytic hypothesis"}
RELATIONS = {"forwarded_from": "forwarded-from", "recommended": "recommended", "file_match": "file-match",
             "visual_similarity": "visual-similarity", "hypothesis": "hypothesis"}
SAMPLE = ("Sample limits: {listed} graph edges listed, {omitted} not listed; up to {references} record references per "
          "edge, {unlisted} further references not listed; {dropped} occurrences not compared.")
GROUPS = "Media match groups listed: {groups}. Total: {media}."
MEDIA_SAMPLE = ("Sample limits: media match groups: {groups} listed, {media} in total; up to {references} record references per "
                "group, {unlisted} further references not listed; {dropped} occurrences not compared.")
COMPLETE = "No sample limit was reached: every compared relation of this selection is listed."
PARTIAL = "Counts are lower bounds because a sample limit was reached."
CONFIDENCE = {"low": 15, "medium": 50, "high": 85}
EXTENSION = "extension-definition--" + str(uuid.uuid5(NAMESPACE, "x-tgwitness-entity"))
MESSAGE_RECORDS = {"forwarded_from", "document_id"}


def text_keys():
    return [MEANING, SAMPLE, GROUPS, MEDIA_SAMPLE, COMPLETE, PARTIAL, *LABELS.values(),
            *(grounds for _, grounds in KINDS.values())]


def describe(kind):
    basis, grounds = KINDS[kind]
    return {"kind": kind, "label": LABELS[kind], "basis": basis, "grounds": grounds}


def reference(ref, journal=None, signer=None, record=""):
    ref = ref if isinstance(ref, dict) else {}
    found = {key: ref.get(key) for key in ("seq", "hash", "chat", "message", "at")}
    if journal and signer and type(found["seq"]) is int and isinstance(found["hash"], str):
        from .verify import evidence_ref, ref_text
        chat = found["chat"] if type(found["chat"]) is int else None
        found["ref"] = ref_text(evidence_ref(journal, signer, {"seq": found["seq"], "hash": found["hash"], "chat_id": chat,
                                                               "message_id": found["message"], "kind": record or ""}))
    return found


def sample_of(listed, omitted, references, unlisted, dropped, groups=0, media=0):
    complete = not (omitted or unlisted or dropped or groups < media)
    statement = SAMPLE.format(listed=listed, omitted=omitted, references=references, unlisted=unlisted, dropped=dropped)
    if media:
        statement += " " + GROUPS.format(groups=groups, media=media)
    return {"complete": complete, "edges_listed": listed, "edges_not_listed": omitted, "references_per_edge": references,
            "references_not_listed": unlisted, "media_groups_listed": groups, "media_groups_total": media,
            "occurrences_not_compared": dropped, "statement": statement + " " + (COMPLETE if complete else PARTIAL)}


def media_sample(groups, media, references, unlisted, dropped):
    complete = not (unlisted or dropped or groups < media)
    statement = MEDIA_SAMPLE.format(groups=groups, media=media, references=references, unlisted=unlisted, dropped=dropped)
    return {"complete": complete, "groups_listed": groups, "groups_total": media, "references_per_group": references,
            "references_not_listed": unlisted, "occurrences_not_compared": dropped,
            "statement": statement + " " + (COMPLETE if complete else PARTIAL)}


def sample_words(say, sample):
    if "groups_total" in sample:
        text = say(MEDIA_SAMPLE, groups=sample["groups_listed"], media=sample["groups_total"],
                   references=sample["references_per_group"], unlisted=sample["references_not_listed"],
                   dropped=sample["occurrences_not_compared"])
    else:
        text = say(SAMPLE, listed=sample["edges_listed"], omitted=sample["edges_not_listed"],
                   references=sample["references_per_edge"], unlisted=sample["references_not_listed"],
                   dropped=sample["occurrences_not_compared"])
        if sample.get("media_groups_total"):
            text += " " + say(GROUPS, groups=sample["media_groups_listed"], media=sample["media_groups_total"])
    return text + " " + say(COMPLETE if sample["complete"] else PARTIAL)


def legend(say, data):
    present = {item.get("kind") for key in ("rows", "edges") for item in data.get(key) or [] if isinstance(item, dict)}
    lines = [say(LABELS[kind]) + ": " + say(KINDS[kind][1]) for kind in KINDS if kind in present]
    if isinstance(data.get("sample"), dict):
        lines.append(sample_words(say, data["sample"]))
    return lines


def build(analysis, journal=None, signer=None, links=(), lookup=None):
    analysis = analysis if isinstance(analysis, dict) else {}
    titles = analysis.get("titles") or {}
    nodes, edges = {}, []

    def node(key, kind, label, **extra):
        nodes.setdefault(key, {"id": key, "kind": kind, "label": str(label), **extra})
        return key

    def peer(value, kind="chat"):
        title = titles.get(value) or titles.get(str(value))
        return node(str(value), kind, title or value, peer_id=value)

    def entity(end):
        end = end if isinstance(end, dict) else {}
        kind, value = str(end.get("kind") or "entity"), str(end.get("value") or "")
        if kind in ("chat", "account") and re.fullmatch(r"-?[0-9]+", value):
            return peer(int(value), kind)
        return node(kind + ":" + value, kind, value, value=value)

    def edge(source, target, kind, relation, refs, weight, not_listed, first, last, record, **detail):
        refs = [ref for ref in refs if isinstance(ref, dict)]
        listed = [reference(ref, journal, signer, record(ref) if callable(record) else record) for ref in refs[:REFERENCES]]
        edges.append({"id": str(len(edges)), "source": source, "target": target, **describe(kind), "relation": relation,
                      "weight": weight, "first_observed": (first or {}).get("at"), "last_observed": (last or {}).get("at"),
                      "references": listed, "references_not_listed": not_listed + max(0, len(refs) - REFERENCES),
                      **detail})

    sources = analysis.get("forward_sources") if isinstance(analysis.get("forward_sources"), dict) else {}
    for row in sources.get("edges") or []:
        kind = row.get("type")
        if kind not in KINDS or row.get("peer_id") is None:
            continue
        edge(peer(row["chat"]), peer(row["peer_id"]), kind, kind, row.get("timeline") or [], row.get("count", 0),
             row.get("references_not_listed", 0), row.get("first"), row.get("last"),
             "message." if kind == "forwarded_from" else "graph.suggestions", weight_is_lower_bound=bool(sources.get("dropped")))
    media = analysis.get("repeated_media") if isinstance(analysis.get("repeated_media"), dict) else {}
    for row in media.get("rows") or []:
        match, value = row.get("match"), str(row.get("value"))
        if match == "dhash":
            target = node("image:dhash:" + value, "image", "dHash " + value, match=match, value=value,
                          files=list(row.get("files") or []))
        elif match == "sha256":
            target = node("file:sha256:" + value, "file", "SHA-256 " + value, match=match, value=value)
        elif match == "document_id":
            target = node("file:document_id:" + value, "file", "Telegram document " + value, match=match, value=value)
        else:
            continue
        kind = "visual_similarity" if match == "dhash" else "file_match"
        partial = bool(row.get("timeline_not_listed") or media.get("dropped"))
        for chat in row.get("chats") or []:
            listed = [ref for ref in row.get("timeline") or [] if ref.get("chat") == chat]
            edge(peer(chat), target, kind, match, listed, len(listed), 0, listed[0] if listed else None,
                 listed[-1] if listed else None, "message." if match in MESSAGE_RECORDS else "",
                 weight_is_lower_bound=partial, match=match, value=value)
    for item in links or []:
        if (not isinstance(item, dict) or item.get("kind") != "board.link" or item.get("removed")
                or item.get("origin") != "hypothesis"):
            continue
        refs = []
        for value in item.get("references") or []:
            found = lookup(value) if lookup else None
            refs.append({"seq": found["seq"], "hash": value, "chat": found["chat_id"], "message": found["message_id"],
                         "at": found["observed_at"], "record_kind": found["kind"]} if found
                        else {"seq": None, "hash": value, "chat": None, "message": None, "at": None})
        edge(entity(item.get("from_entity")), entity(item.get("to_entity")), "hypothesis", item.get("relation"), refs, 1, 0,
             None, None, lambda ref: ref.get("record_kind") or "", link_id=item.get("id"),
             confidence=item.get("confidence"), note=item.get("note") or "", author=item.get("created_access_label"),
             created_at=item.get("created_at"), case_id=item.get("case_id"))
    omitted = sources.get("edges_not_listed", 0) if isinstance(sources.get("edges_not_listed"), int) else 0
    dropped = sum(part.get("dropped", 0) for part in (sources, media) if isinstance(part.get("dropped"), int))
    groups = len(media.get("rows") or [])
    total = media.get("total", groups) if isinstance(media.get("total"), int) else groups
    unlisted = sum(e["references_not_listed"] for e in edges) + sum(
        row.get("timeline_not_listed", 0) for row in media.get("rows") or [] if isinstance(row.get("timeline_not_listed"), int))
    sample = sample_of(len(edges), omitted, REFERENCES, unlisted, dropped, groups, total)
    sample["limits"] = {"forward_sources": sources.get("limits"), "repeated_media": media.get("limits")}
    used = {e["source"] for e in edges} | {e["target"] for e in edges}
    return {"format": FORMAT, "meaning": MEANING, "kinds": [describe(kind) for kind in KINDS],
            "nodes": [item for key, item in nodes.items() if key in used], "edges": edges, "sample": sample}


def ref_labels(edge):
    return [ref.get("ref") or ("#" + str(ref["seq"]) if ref.get("seq") is not None else str(ref.get("hash")))
            for ref in edge["references"]]


def xml_text(value):
    return "".join(char for char in str(value) if char in "\t\n\r" or "\x20" <= char <= "\ud7ff"
                   or "\ue000" <= char <= "\ufffd" or "\U00010000" <= char <= "\U0010ffff")


def gexf(graph):
    root = ET.Element("gexf", {"xmlns": "http://gexf.net/1.3", "version": "1.3"})
    meta = ET.SubElement(root, "meta")
    ET.SubElement(meta, "creator").text = "TgWitness"
    ET.SubElement(meta, "description").text = xml_text(graph["meaning"] + " " + graph["sample"]["statement"])
    body = ET.SubElement(root, "graph", {"mode": "static", "defaultedgetype": "directed"})
    attributes = ET.SubElement(body, "attributes", {"class": "node"})
    for key in ("kind", "value"):
        ET.SubElement(attributes, "attribute", {"id": "node_" + key, "title": key, "type": "string"})
    attributes = ET.SubElement(body, "attributes", {"class": "edge"})
    names = ("relation", "records", "record_hashes", "first_observed", "last_observed", "references_not_listed", "kind",
             "basis", "grounds", "references", "weight_is_lower_bound", "detail")
    for key in names:
        ET.SubElement(attributes, "attribute", {"id": key, "title": key, "type": "string"})
    nodes, edges = ET.SubElement(body, "nodes"), ET.SubElement(body, "edges")
    for item in graph["nodes"]:
        element = ET.SubElement(nodes, "node", {"id": xml_text(item["id"]), "label": xml_text(item["label"])})
        values = ET.SubElement(element, "attvalues")
        for key in ("kind", "value"):
            found = item.get(key, item.get("peer_id")) if key == "value" else item.get(key)
            ET.SubElement(values, "attvalue", {"for": "node_" + key, "value": xml_text("" if found is None else found)})
    for item in graph["edges"]:
        element = ET.SubElement(edges, "edge", {"id": item["id"], "source": xml_text(item["source"]),
                                                "target": xml_text(item["target"]), "weight": str(item["weight"]),
                                                "label": item["kind"], "kind": item["kind"]})
        detail = {key: value for key, value in item.items() if key not in (
            "id", "source", "target", "kind", "label", "basis", "grounds", "relation", "weight", "first_observed",
            "last_observed", "references", "references_not_listed", "weight_is_lower_bound")}
        values = {"relation": item["relation"] or "", "records": json.dumps([ref["seq"] for ref in item["references"]]),
                  "record_hashes": json.dumps({str(ref["seq"]): ref["hash"] for ref in item["references"]}),
                  "first_observed": item["first_observed"] or "", "last_observed": item["last_observed"] or "",
                  "references_not_listed": str(item["references_not_listed"]), "kind": item["kind"],
                  "basis": item["basis"], "grounds": item["grounds"],
                  "references": json.dumps(ref_labels(item), ensure_ascii=False),
                  "weight_is_lower_bound": "true" if item.get("weight_is_lower_bound") else "false",
                  "detail": json.dumps(detail, ensure_ascii=False, sort_keys=True, default=str)}
        attvalues = ET.SubElement(element, "attvalues")
        for key in names:
            ET.SubElement(attvalues, "attvalue", {"for": key, "value": xml_text(values[key])})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def sco_id(kind, values):
    return kind + "--" + str(uuid.uuid5(STIX_SCO, json.dumps(values, ensure_ascii=False, sort_keys=True,
                                                             separators=(",", ":"))))


def stix_node(item):
    kind, value = item["kind"], item.get("value")
    if kind in ("chat", "account") and "peer_id" in item:
        values = {"account_type": "telegram", "user_id": str(item["peer_id"])}
        return {"type": "user-account", "spec_version": "2.1", "id": sco_id("user-account", values), **values,
                "display_name": item["label"]}
    if kind == "url":
        return {"type": "url", "spec_version": "2.1", "id": sco_id("url", {"value": value}), "value": value}
    if kind == "domain":
        value = value.lower()
        return {"type": "domain-name", "spec_version": "2.1", "id": sco_id("domain-name", {"value": value}), "value": value}
    if kind == "file" and item.get("match") == "sha256" or kind == "media" and re.fullmatch(r"[0-9a-f]{64}", value or ""):
        hashes = {"SHA-256": value}
        return {"type": "file", "spec_version": "2.1", "id": sco_id("file", {"hashes": hashes}), "hashes": hashes}
    entity = {"type": "x-tgwitness-entity", "spec_version": "2.1",
              "id": "x-tgwitness-entity--" + str(uuid.uuid5(NAMESPACE, item["id"])), "entity_kind": kind,
              "value": str(value if value is not None else item["id"]), "label": item["label"],
              "extensions": {EXTENSION: {"extension_type": "new-sco"}}}
    if item.get("files"):
        entity["sha256_files"] = item["files"]
    return entity


def stix_objects(graph, creator, created):
    if not graph or not graph.get("edges"):
        return []
    nodes = {item["id"]: stix_node(item) for item in graph["nodes"]}
    objects = []
    if any(item["type"] == "x-tgwitness-entity" for item in nodes.values()):
        objects.append({"type": "extension-definition", "spec_version": "2.1", "id": EXTENSION, "created": created,
                        "modified": created, "created_by_ref": creator, "name": "TgWitness graph entity",
                        "description": "A graph endpoint without a STIX Cyber-observable type: a journal record, Case "
                                       "Board card or finding, a Telegram document ID or a group of images with equal "
                                       "dHash. entity_kind names it and value holds its identifier.",
                        "schema": "https://github.com/phishdestroy/TgWitness/blob/main/docs/INVESTIGATION.md",
                        "version": "1.0", "extension_types": ["new-sco"]})
    objects.extend(dict(item) for item in {item["id"]: item for item in nodes.values()}.values())
    relationships = []
    for item in graph["edges"]:
        key = "|".join(str(part) for part in (item["kind"], item["relation"], item["source"], item["target"],
                                              item.get("link_id") or ""))
        references = [{"source_name": "tgwitness", "external_id": ref["ref"]} if ref.get("ref") else
                      {"source_name": "tgwitness", "description": label}
                      for ref, label in zip(item["references"], ref_labels(item))]
        relationship = {"type": "relationship", "spec_version": "2.1",
                        "id": "relationship--" + str(uuid.uuid5(NAMESPACE, key)), "created": created,
                        "modified": created, "created_by_ref": creator, "relationship_type": RELATIONS[item["kind"]],
                        "source_ref": nodes[item["source"]]["id"], "target_ref": nodes[item["target"]]["id"],
                        "description": item["label"] + ": " + item["grounds"] + " Weight " + str(item["weight"])
                                       + (" (lower bound)" if item.get("weight_is_lower_bound") else "") + ".",
                        "x_tgwitness_kind": item["kind"], "x_tgwitness_relation": item["relation"],
                        "x_tgwitness_basis": item["basis"], "x_tgwitness_grounds": item["grounds"],
                        "x_tgwitness_weight": item["weight"],
                        "x_tgwitness_weight_is_lower_bound": bool(item.get("weight_is_lower_bound")),
                        "x_tgwitness_records": [{key: ref[key] for key in ("seq", "hash", "chat", "message", "at")}
                                                for ref in item["references"]],
                        "x_tgwitness_references_not_listed": item["references_not_listed"]}
        if references:
            relationship["external_references"] = references
        if item["kind"] == "hypothesis":
            if item.get("confidence") in CONFIDENCE:
                relationship["confidence"] = CONFIDENCE[item["confidence"]]
            relationship.update(x_tgwitness_note=item.get("note") or "", x_tgwitness_author=item.get("author"))
        relationship["x_tgwitness_records"] = [{key: value for key, value in record.items() if value is not None}
                                               for record in relationship["x_tgwitness_records"]]
        relationships.append({key: value for key, value in relationship.items() if value not in (None, [], "")})
    objects.extend(relationships)
    objects.append({"type": "note", "spec_version": "2.1", "id": "note--" + str(uuid.uuid5(NAMESPACE, created + json.dumps(
                        [r["id"] for r in relationships]))), "created": created, "modified": created,
                    "created_by_ref": creator, "abstract": "Graph sample limits",
                    "content": graph["meaning"] + " " + graph["sample"]["statement"],
                    "object_refs": [r["id"] for r in relationships],
                    "x_tgwitness_sample": {key: value for key, value in graph["sample"].items() if key != "limits"}})
    return objects


def misp_objects(graph):
    if not graph or not graph.get("edges"):
        return []
    template = str(uuid.uuid5(NAMESPACE, "tgwitness-graph-node"))
    found = {}
    for item in graph["nodes"]:
        identifier = str(uuid.uuid5(NAMESPACE, "node:" + item["id"]))
        attributes = [{"object_relation": relation, "type": "text", "category": "Other", "value": str(value),
                       "uuid": str(uuid.uuid5(NAMESPACE, identifier + ":" + relation)), "to_ids": False}
                      for relation, value in (("node-id", item["id"]), ("node-kind", item["kind"]), ("label", item["label"]))]
        if item["kind"] == "file" and item.get("match") == "sha256":
            attributes.append({"object_relation": "sha256", "type": "sha256", "category": "External analysis",
                               "value": item["value"], "uuid": str(uuid.uuid5(NAMESPACE, identifier + ":sha256")),
                               "to_ids": False})
        found[item["id"]] = {"name": "tgwitness-graph-node", "meta-category": "misc", "uuid": identifier,
                             "description": "An endpoint of the TgWitness evidence graph.", "template_uuid": template,
                             "template_version": "1", "distribution": "0", "Attribute": attributes, "ObjectReference": []}
    for item in graph["edges"]:
        source = found[item["source"]]
        comment = ("kind=" + item["kind"] + "; basis=" + item["basis"] + "; grounds=" + item["grounds"]
                   + "; weight=" + str(item["weight"]) + (" (lower bound)" if item.get("weight_is_lower_bound") else "")
                   + "; relation=" + str(item["relation"]) + "; references=" + " ".join(ref_labels(item))
                   + "; references_not_listed=" + str(item["references_not_listed"]))
        source["ObjectReference"].append({"uuid": str(uuid.uuid5(NAMESPACE, "edge:" + item["source"] + "|" + item["target"]
                                                                  + "|" + item["kind"] + "|" + str(item["relation"])
                                                                  + "|" + str(item.get("link_id") or ""))),
                                          "object_uuid": source["uuid"], "referenced_uuid": found[item["target"]]["uuid"],
                                          "relationship_type": RELATIONS[item["kind"]], "comment": comment})
    return list(found.values())
