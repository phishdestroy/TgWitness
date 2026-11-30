from . import evidence_graph, report_forwards, report_media

TIMES = "Times: observed = collector clock when the record was written, in UTC."
BASES = {"observed": "Observed: Telegram delivered this",
         "computed": "Computed: a comparison of saved data, not an observation",
         "analyst": "Analyst assessment: not an observation"}
MATCHES = {"document_id": "computed", "sha256": "computed", "dhash": "computed"}
LEAD = "Visual lead: equal dHashes compare how images look, not their file bytes."
REFERENCE = "Evidence reference"
REFERENCES = "Evidence references"
NOT_LISTED = "Further references not listed: {n}."
GRAPH = "Relationship graph"
GRAPH_NOTE = ("Each relation names its kind, its basis and the signed records it rests on. Observed, computed and "
              "analyst relations are listed separately. No relation identifies a person.")
GROUPS = {"observed": "Observed relations", "computed": "Computed relations", "analyst": "Analyst hypotheses"}
NO_PEER = "No peer ID"


def text_keys():
    return [TIMES, LEAD, REFERENCE, REFERENCES, NOT_LISTED, GRAPH, GRAPH_NOTE, NO_PEER, *BASES.values(),
            *GROUPS.values(), "Relation", "Basis", "From", "To", "Weight", "References"]


def citer(context):
    context = context or {}
    journal, signer = context.get("journal_identity"), context.get("fingerprint")

    def cite(seq, digest, chat=None, message=None, kind=""):
        if not journal or not signer or type(seq) is not int or not isinstance(digest, str):
            return None
        from .verify import evidence_ref, ref_text
        return ref_text(evidence_ref(journal, signer, {"seq": seq, "hash": digest, "chat_id": chat,
                                                       "message_id": message, "kind": kind or ""}))
    return cite


def ref_of(ref, cite, kind="message."):
    if not isinstance(ref, dict):
        return None
    if ref.get("ref"):
        return ref["ref"]
    return cite(ref.get("seq"), ref.get("hash"), ref.get("chat"), ref.get("message"), ref.get("record_kind") or kind)


def basis_of(row):
    value = row.get("basis")
    return value if value in BASES else MATCHES.get(row.get("match"), "observed")


def name_of(value, titles):
    title = titles.get(value) or titles.get(str(value))
    return str(title) + " (" + str(value) + ")" if title else str(value)


def seen_html(ref, cite, kind="message."):
    from .report import e, ref_key, ref_label, when
    text = ref_of(ref, cite, kind)
    return (when(ref.get("at")) + ' · <a href="#data" data-goto="' + e(ref_key(ref)) + '"'
            + (' title="' + e(text) + '"' if text else "") + ">" + e(ref_label(ref)) + "</a>")


def refs_html(say, refs, cite, not_listed=0, kind="message."):
    from .report import e
    shown = [text for text in (ref_of(ref, cite, kind) for ref in refs) if text]
    if not shown:
        return ""
    return ('<details class="evidence-refs"><summary>' + e(say(REFERENCES)) + " · " + str(len(shown))
            + "</summary><ol>" + "".join('<li><code class="ident" dir="ltr">' + e(text) + "</code></li>" for text in shown)
            + "</ol>" + ("<p>" + e(say(NOT_LISTED, n=not_listed)) + "</p>" if not_listed else "") + "</details>")


def seen_pdf(say, ref):
    from .report import utc_text
    return utc_text(ref.get("at")) + " · #" + str(ref.get("seq"))


def refs_pdf(lay, say, refs, cite, not_listed=0, kind="message.", limit=None):
    from .pdf_report import MUTED
    shown = [text for text in (ref_of(ref, cite, kind) for ref in refs) if text]
    if not shown:
        return
    lay.text(say(REFERENCES), size=7.4, style="B", color=MUTED)
    for text in shown[:limit]:
        lay.text(text, size=6.6, family="Mono", color=MUTED)
    rest = not_listed + max(0, len(shown) - (limit or len(shown)))
    if rest:
        lay.text(say(NOT_LISTED, n=rest), size=7.4, color=MUTED)


def media_html(say, number, data, titles, cite):
    from .report import e, section, table
    from .report_repeats import CHATS_SHOWN
    out = section(number, "repeated-media", say(report_media.TITLE), say(report_media.NOTE))
    out += ('<p>' + e(say(report_media.LISTED, n=data["total"], shown=len(data["rows"]))) + '</p><p class="hint">'
            + e(say(TIMES)) + "</p>")
    for row in data["rows"]:
        label = row.get("label") or say(report_media.LABELS.get(row["match"], row["match"]))
        out += ("<h3>" + e(label) + '</h3><p><span class="pill">' + e(say(BASES[basis_of(row)])) + "</span>"
                + (' <span class="pill warn">' + e(say(LEAD)) + "</span>" if row["match"] == "dhash" else "")
                + '</p><p><code class="ident" dir="ltr">' + e(row["value"]) + "</code></p>")
        chats = [report_media.chat_label(chat, titles) for chat in row["chats"][:CHATS_SHOWN]]
        if len(row["chats"]) > CHATS_SHOWN:
            chats.append('<bdi dir="ltr">+' + str(len(row["chats"]) - CHATS_SHOWN) + "</bdi>")
        out += table([say("Chats"), say("Messages"), say("First observed"), say("Last observed")],
                     [[", ".join(chats), str(row["messages"]), seen_html(row["first"], cite), seen_html(row["last"], cite)]])
        out += "<details><summary>" + e(say("Observation timeline")) + "</summary><ol>"
        for ref in row["timeline"]:
            out += "<li>" + seen_html(ref, cite) + " · " + report_media.chat_label(ref["chat"], titles) + "</li>"
        out += "</ol>"
        if row["timeline_not_listed"]:
            out += "<p>" + e(say(report_media.MORE, n=row["timeline_not_listed"])) + "</p>"
        out += "</details>" + refs_html(say, row["timeline"], cite, row["timeline_not_listed"])
    for line in evidence_graph.legend(say, data):
        out += '<p class="hint">' + e(line) + "</p>"
    if data["dropped"]:
        out += '<p class="hint">' + e(say(report_media.PARTIAL, n=data["dropped"])) + "</p>"
    return out + "</section>"


def media_pdf(lay, say, data, titles, cite):
    from .pdf_report import MUTED, WARN
    from .report_repeats import chat_names
    lay.section(say(report_media.TITLE), say(report_media.NOTE))
    lay.text(say(report_media.LISTED, n=data["total"], shown=len(data["rows"])), size=8.8)
    lay.text(say(TIMES), size=7.6, color=MUTED)
    for row in data["rows"]:
        lay.need(40)
        lay.heading(row.get("label") or say(report_media.LABELS.get(row["match"], row["match"])))
        lay.text(say(BASES[basis_of(row)]) + (" · " + say(LEAD) if row["match"] == "dhash" else ""), size=7.8,
                 color=WARN if row["match"] == "dhash" else MUTED)
        lay.text(row["value"], size=7.6, family="Mono")
        lay.grid([say("Chats"), say("Messages"), say("First observed"), say("Last observed")],
                 [[", ".join(chat_names(row["chats"], titles)), str(row["messages"]), seen_pdf(say, row["first"]),
                   seen_pdf(say, row["last"])]], (40, 12, 24, 24))
        refs_pdf(lay, say, [row["first"], row["last"]] if row["last"] is not row["first"] else [row["first"]], cite,
                 max(0, row["messages"] - 2))
        lay.gap(1)
    for line in evidence_graph.legend(say, data):
        lay.text(line, size=7.6, color=MUTED)
    if data["dropped"]:
        lay.callout(say(report_media.PARTIAL, n=data["dropped"]))


def source_name(say, row, titles):
    if row["peer_id"] is not None:
        return name_of(row["peer_id"], titles)
    return (row.get("from_name") or say(report_forwards.UNRESOLVED)) + " · " + say(NO_PEER)


def sources_html(say, number, data, titles, cite):
    from .report import e, section, table
    rows = [[report_media.chat_label(row["chat"], titles),
             report_media.chat_label(row["peer_id"], titles) if row["peer_id"] is not None
             else '<bdi dir="auto">' + e(row["from_name"] or say(report_forwards.UNRESOLVED)) + "</bdi> · " + e(say(NO_PEER)),
             e(say(BASES[basis_of(row)])), str(row["count"]), seen_html(row["first"], cite),
             seen_html(row["last"], cite) + refs_html(say, row.get("timeline") or [], cite,
                                                      row.get("references_not_listed", 0))]
            for row in data["rows"]]
    out = section(number, "forward-sources", say(report_forwards.TITLE), say(report_forwards.NOTE))
    out += ("<p>" + e(say(report_forwards.LISTED, n=data["total"], shown=len(rows))) + '</p><p class="hint">'
            + e(say(TIMES)) + "</p>")
    out += table([say("Observed chat"), say("Forward source"), say("Basis"), say("Messages"), say("First observed"),
                  say("Last observed")], rows)
    for line in evidence_graph.legend(say, data):
        out += '<p class="hint">' + e(line) + "</p>"
    if data["dropped"]:
        out += '<p class="hint">' + e(say(report_forwards.PARTIAL, n=data["dropped"])) + "</p>"
    return out + "</section>"


def sources_pdf(lay, say, data, titles, cite):
    from .pdf_report import MUTED
    lay.section(say(report_forwards.TITLE), say(report_forwards.NOTE))
    lay.text(say(report_forwards.LISTED, n=data["total"], shown=len(data["rows"])), size=8.8)
    lay.text(say(TIMES), size=7.6, color=MUTED)
    lay.grid([say("Observed chat"), say("Forward source"), say("Messages"), say("First observed"), say("Last observed")],
             [[name_of(row["chat"], titles), source_name(say, row, titles), str(row["count"]),
               seen_pdf(say, row["first"]), seen_pdf(say, row["last"])] for row in data["rows"]], (26, 30, 10, 17, 17))
    refs_pdf(lay, say, [row["first"] for row in data["rows"]], cite, limit=20)
    for line in evidence_graph.legend(say, data):
        lay.text(line, size=7.6, color=MUTED)
    if data["dropped"]:
        lay.callout(say(report_forwards.PARTIAL, n=data["dropped"]))


def graph_edges(graph):
    if not isinstance(graph, dict) or not isinstance(graph.get("edges"), list):
        return {}
    nodes = {item.get("id"): item.get("label") or item.get("id") for item in graph.get("nodes") or [] if isinstance(item, dict)}
    groups = {}
    for edge in graph["edges"]:
        if isinstance(edge, dict):
            groups.setdefault(edge.get("basis") if edge.get("basis") in BASES else "observed", []).append(
                {**edge, "from": nodes.get(edge.get("source"), edge.get("source")),
                 "to": nodes.get(edge.get("target"), edge.get("target"))})
    return {key: groups[key] for key in BASES if key in groups}


def graph_html(say, number, graph):
    from .report import e, section, table, when
    groups = graph_edges(graph)
    if not groups:
        return ""
    out = section(number, "relationship-graph", say(GRAPH), say(GRAPH_NOTE))
    for basis, edges in groups.items():
        out += "<h3>" + e(say(GROUPS[basis])) + '</h3><p class="hint">' + e(say(BASES[basis])) + "</p>"
        out += table([say("From"), say("To"), say("Relation"), say("Weight"), say("First observed"), say("Last observed"),
                      say("References")],
                     [['<bdi dir="auto">' + e(edge["from"]) + "</bdi>", '<bdi dir="auto">' + e(edge["to"]) + "</bdi>",
                       e(edge.get("label") or edge.get("relation") or edge.get("kind")) + (
                           '<br><small>' + e(edge["grounds"]) + "</small>" if edge.get("grounds") else ""),
                       e(edge.get("weight")) + ("+" if edge.get("weight_is_lower_bound") else ""),
                       when(edge.get("first_observed")), when(edge.get("last_observed")),
                       refs_html(say, edge.get("references") or [], lambda *_: None,
                                 edge.get("references_not_listed", 0))]
                      for edge in edges])
    sample = graph.get("sample") if isinstance(graph.get("sample"), dict) else {}
    if sample.get("statement"):
        out += '<p class="hint">' + e(sample["statement"]) + "</p>"
    return out + "</section>"


def graph_pdf(lay, say, graph):
    from .pdf_report import MUTED
    from .report import utc_text
    groups = graph_edges(graph)
    if not groups:
        return
    lay.section(say(GRAPH), say(GRAPH_NOTE))
    for basis, edges in groups.items():
        lay.heading(say(GROUPS[basis]))
        lay.text(say(BASES[basis]), size=7.8, color=MUTED)
        lay.grid([say("From"), say("To"), say("Relation"), say("Weight"), say("First observed"), say("References")],
                 [[str(edge["from"]), str(edge["to"]), str(edge.get("label") or edge.get("relation") or edge.get("kind")),
                   str(edge.get("weight")) + ("+" if edge.get("weight_is_lower_bound") else ""),
                   utc_text(edge["first_observed"]) if edge.get("first_observed") else "—",
                   " ".join("#" + str(ref.get("seq")) for ref in (edge.get("references") or [])[:6]
                            if isinstance(ref, dict))
                   + (" +" + str(len(edge.get("references") or []) - 6 + edge.get("references_not_listed", 0))
                      if len(edge.get("references") or []) > 6 or edge.get("references_not_listed") else "")]
                  for edge in edges], (22, 22, 18, 8, 15, 15))
        for edge in edges:
            if edge.get("grounds"):
                lay.text(str(edge.get("label") or edge.get("kind")) + ": " + str(edge["grounds"]), size=7.4, color=MUTED)
                break
    sample = graph.get("sample") if isinstance(graph.get("sample"), dict) else {}
    if sample.get("statement"):
        lay.text(sample["statement"], size=7.6, color=MUTED)
