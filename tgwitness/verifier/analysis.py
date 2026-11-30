from .common import (
    Ed25519PublicKey,
    InvalidSignature,
    Path,
    argparse,
    base64,
    failure_detail,
    fingerprint_argument,
    hashlib,
    json,
    os,
    read_json_file,
    sys,
)

from .chain import canonical, fingerprint
ANALYSIS_SCHEMA = "tgwitness.analysis/1"
ANALYSIS_SEAL = "tgwitness.analysis-seal/1"
ANALYSIS_REVISIONS = "tgwitness.analysis-revisions/1"
ANALYSIS_DERIVED = ("schema", "chronology", "entities", "changes", "retrieval_partial")
ANALYSIS_CHANGE_KINDS = ("message.edited", "message.deleted", "message.missing_on_recheck")
ANALYSIS_MEANING = ("A valid seal shows which saved records the model was sent, what it answered and how analysts "
                    "revised the report, unchanged since they were signed. A quotation that matches its saved record "
                    "proves the quotation, not the conclusion drawn from it: model findings and analyst conclusions "
                    "remain opinions.")
ANALYSIS_CONCLUSIONS = {"model_inference": "a model inference; not verified",
                        "contradictory_evidence": "the model's reading that the cited sources disagree; not verified",
                        "insufficient_evidence": "the model's reading that the sources do not settle it; not verified",
                        "analyst_conclusion": "an analyst's conclusion; not verified"}
ANALYSIS_SEAL_FIELDS = {"answer_sha256": "The model's answer changed since the analysis was sealed",
                        "generation_sha256": "The recorded model and provider changed since the analysis was sealed",
                        "manifest_sha256": "The context manifest changed since the analysis was sealed",
                        "sources_sha256": "The saved context changed since the analysis was sealed",
                        "coverage_sha256": "The saved context changed since the analysis was sealed",
                        "question_sha256": "The question changed since the analysis was sealed",
                        "derived_sha256": "The chronology or extracted values changed since the analysis was sealed"}
ANALYSIS_DEFAULT_REVIEW = {"state": "unreviewed", "by": None, "at": None}


def analysis_digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def analysis_signed(public_key, signature, statement, what):
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True)).verify(
            base64.b64decode(signature, validate=True), canonical(statement))
    except (InvalidSignature, ValueError, TypeError):
        raise ValueError("The " + what + " signature does not verify with the workspace key") from None


def analysis_seal_statement(report, public_key, previous_seal=None):
    return {"format": ANALYSIS_SEAL, "analysis_id": report["id"], "public_key": public_key,
            "fingerprint": fingerprint(public_key), "created_at": report["created_at"], "workspace": report["workspace"],
            "question_sha256": hashlib.sha256(report["question"].encode()).hexdigest(), "template": report.get("template"),
            "manifest_sha256": analysis_digest(report["manifest"]) if report.get("manifest") is not None else None,
            "sources_sha256": analysis_digest(report["sources"]), "coverage_sha256": analysis_digest(report["coverage"]),
            "answer_sha256": analysis_digest(report["model_summary"]),
            "generation_sha256": analysis_digest(report["generation"]),
            "derived_sha256": analysis_digest({key: report.get(key) for key in ANALYSIS_DERIVED}),
            "version": report.get("version", 1), "previous": report.get("previous"), "lineage": report.get("lineage"),
            "previous_seal_sha256": previous_seal, "revisions": ANALYSIS_REVISIONS, "meaning": ANALYSIS_MEANING}


def analysis_revisions_statement(report, public_key, unsealed_before=0):
    return {"format": ANALYSIS_REVISIONS, "analysis_id": report["id"], "public_key": public_key,
            "seal_sha256": analysis_digest(report["seal"]["statement"]) if report.get("seal") else None,
            "entries": [analysis_digest(entry) for entry in report["analyst_revisions"]],
            "unsealed_before": unsealed_before, "title": report["title"], "review": report.get("review")}


def analysis_context(report):
    sources, manifest = report["sources"], report.get("manifest")
    if manifest is None:
        return "absent"
    if report.get("manifest_sha256") != analysis_digest(manifest):
        raise ValueError("The context manifest changed since it was written")
    items = manifest.get("sources") or []
    if (manifest.get("analysis_id") != report["id"]
            or manifest.get("question_sha256") != hashlib.sha256(report["question"].encode()).hexdigest()
            or len(items) != len(sources)
            or any(item.get("id") != source.get("id") or item.get("position") != position
                   or item.get("record_hash") != source["source"].get("hash")
                   or item.get("record_seq") != source["source"].get("event_seq")
                   or item.get("text_sha256") != hashlib.sha256(source["text"].encode()).hexdigest()
                   or item.get("text_offset") != source.get("text_offset", 0)
                   or item.get("text_truncated") != bool(source.get("text_truncated"))
                   for position, (item, source) in enumerate(zip(items, sources), 1))
            or manifest.get("coverage_records") != [event["source"] for event in report["coverage"]["events"]]):
        raise ValueError("The saved context does not match its manifest")
    return "signed" if report.get("manifest_signature") else "unsigned"


def analysis_citations(report):
    available = {source["id"]: source for source in report["sources"]}
    claims = []
    for claim in report["model_summary"]:
        for ref in claim.get("citations") or []:
            source = available.get(ref.get("id"))
            if source is None or ref.get("source") != source["source"]:
                raise ValueError("A model finding cites a source reference outside the saved context")
            quote = ref.get("quote")
            if not isinstance(quote, str) or quote not in source["text"] or (source["text"] and not quote):
                raise ValueError("A model quotation does not match its saved source")
        if not claim.get("citations"):
            raise ValueError("A model finding cites no saved source")
        claims.append({"category": claim.get("category"), "citations": len(claim["citations"]),
                       "quotations": "each quotation appears in the saved record it cites",
                       "conclusion": ANALYSIS_CONCLUSIONS.get(claim.get("category"), "not verified")})
    expected = [{"category": "observed_fact", "observed_at": s["observed_at"], "kind": s["kind"], "quote": s["text"],
                 "source": s["source"]} for s in sorted(report["sources"], key=lambda s: s["source"]["event_seq"])]
    if report.get("chronology") != expected:
        raise ValueError("The chronology does not repeat the saved records")
    if report.get("changes") != [s["source"] for s in report["sources"] if s["kind"] in ANALYSIS_CHANGE_KINDS]:
        raise ValueError("The listed edits and deletions do not repeat the saved records")
    conclusions = 0
    for entry in report.get("analyst_revisions") or []:
        for item in entry.get("conclusions") or []:
            for ref in item.get("sources") or []:
                source = available.get(ref.get("id"))
                if source is None or ref.get("source") != source["source"]:
                    raise ValueError("An analyst conclusion cites a source reference outside the saved context")
            conclusions += 1
    return claims, conclusions


def verify_analysis_report(report, public_key=None, previous=None, expected_fingerprint=None):
    if not isinstance(report, dict) or report.get("schema") != ANALYSIS_SCHEMA:
        raise ValueError("Not a TgWitness analysis report")
    seal = report.get("seal")
    sealed_key = (seal or {}).get("statement", {}).get("public_key") if isinstance(seal, dict) else None
    key = public_key or sealed_key
    if public_key and sealed_key and sealed_key != public_key:
        raise ValueError("The analysis was sealed with another key")
    if expected_fingerprint and (not key or fingerprint(key) != expected_fingerprint):
        raise ValueError("Analysis signer fingerprint mismatch")
    context = analysis_context(report)
    manifest = report.get("manifest") or {}
    if context == "signed":
        if key is None:
            context = "not checked: the report names no key"
        else:
            analysis_signed(key, report["manifest_signature"], manifest, "context manifest")
    claims, conclusions = analysis_citations(report)
    result = {"format": "tgwitness.analysis-verification/1", "analysis_id": report["id"],
              "fingerprint": fingerprint(key) if key else None, "context": context, "answer": "not signed",
              "revisions": {"entries": len(report.get("analyst_revisions") or []), "sealed": 0, "unsealed_before": None},
              "reanalysis": None, "claims": claims, "analyst_conclusions": conclusions, "meaning": ANALYSIS_MEANING}
    if manifest.get("answer_seal") and not seal:
        raise ValueError("The analysis seal named by its signed context manifest is missing")
    if seal:
        statement = seal.get("statement")
        if not isinstance(statement, dict) or statement.get("format") != ANALYSIS_SEAL:
            raise ValueError("The analysis seal is malformed")
        analysis_signed(key, seal.get("signature"), statement, "analysis seal")
        expected = analysis_seal_statement(report, statement["public_key"], statement.get("previous_seal_sha256"))
        if statement != expected:
            changed = next((name for name in expected if statement.get(name) != expected[name]), None)
            raise ValueError(ANALYSIS_SEAL_FIELDS.get(changed, "The analysis changed since it was sealed"))
        result["answer"] = "signed"
    sealed_revisions = report.get("revisions_seal")
    if sealed_revisions:
        statement = sealed_revisions.get("statement")
        if not isinstance(statement, dict) or statement.get("format") != ANALYSIS_REVISIONS or key is None:
            raise ValueError("The analyst revision seal is malformed")
        analysis_signed(key, sealed_revisions.get("signature"), statement, "analyst revision")
        before = statement.get("unsealed_before")
        if type(before) is not int or statement != analysis_revisions_statement(report, key, before):
            raise ValueError("The analyst revision history changed since it was sealed")
        result["revisions"].update(sealed=len(report["analyst_revisions"]) - before, unsealed_before=before)
    elif seal and (report.get("analyst_revisions") or report.get("title") != report["question"][:160]
                   or (report.get("review") or ANALYSIS_DEFAULT_REVIEW) != ANALYSIS_DEFAULT_REVIEW):
        raise ValueError("The analyst revision history changed without a seal")
    if report.get("previous"):
        result["reanalysis"] = {"previous": report["previous"], "checked": False}
        if previous is not None:
            if (previous.get("id") != report["previous"] or report.get("version") != previous.get("version", 1) + 1
                    or report.get("lineage") != (previous.get("lineage") or previous.get("id"))):
                raise ValueError("A re-analysis names another report than the one given")
            if (analysis_digest(previous["sources"]) != analysis_digest(report["sources"])
                    or analysis_digest(previous["coverage"]) != analysis_digest(report["coverage"])
                    or previous.get("question") != report["question"]):
                raise ValueError("A re-analysis does not repeat the saved context of the report it names")
            earlier = previous.get("seal")
            if seal and seal["statement"].get("previous_seal_sha256") != (
                    analysis_digest(earlier["statement"]) if isinstance(earlier, dict) else None):
                raise ValueError("A re-analysis names another version of the report it repeats")
            result["reanalysis"] = {"previous": report["previous"], "checked": True, "same_context": True,
                                    "previous_sealed": isinstance(earlier, dict)}
    return result


def analysis_command(argv):
    from .console import Console, console_language
    parser = argparse.ArgumentParser(prog="verify.py analysis REPORT.json",
                                     description="Check a downloaded TgWitness AI analysis report offline.")
    parser.add_argument("report", type=Path)
    parser.add_argument("--previous", type=Path, help="The downloaded report this re-analysis repeats")
    parser.add_argument("--fingerprint", type=fingerprint_argument, help="Public key fingerprint retained independently")
    parser.add_argument("--json", action="store_true", help="Only a JSON answer, for scripts")
    parser.add_argument("--lang", default="auto", help="Language of the readable answer")
    args = parser.parse_args(argv)
    console = Console(sys.stdout, console_language(args.lang), sys.stdout.isatty() and not os.environ.get("NO_COLOR"))
    try:
        report = read_json_file(args.report)
        if not isinstance(report, dict) or not isinstance(report.get("seal"), dict):
            raise ValueError("This report carries no analysis seal; open it in the panel, which checks its context "
                             "manifest with the workspace key")
        earlier = read_json_file(args.previous) if args.previous else None
        if earlier is not None:
            verify_analysis_report(earlier, report["seal"]["statement"].get("public_key"))
        result = verify_analysis_report(report, None, earlier, args.fingerprint)
    except Exception as exc:
        if args.json:
            print(json.dumps({"verified": False, "error": type(exc).__name__ + ": " + failure_detail(exc)}, indent=2))
        else:
            console.check("bad", "AI analysis report", failure_detail(exc))
        raise SystemExit(1)
    result["signer_pinned"] = bool(args.fingerprint)
    if args.json:
        print(json.dumps({"verified": True, "result": result}, indent=2, ensure_ascii=False))
        return 0
    console.banner()
    console.signer(result["fingerprint"])
    console.check("ok" if args.fingerprint else "warn", "Signer fingerprint",
                  "matches the given fingerprint" if args.fingerprint
                  else "not pinned: compare it with the fingerprint retained independently")
    console.check("ok", "Context manifest", console.t("signed; {n} saved sources match it", n=len(report["sources"])))
    console.check("ok", "Model answer", console.t("signed; {n} findings, each quotation found in its saved record",
                                                  n=len(result["claims"])))
    revisions = result["revisions"]
    console.check("ok" if not revisions["unsealed_before"] else "warn", "Analyst revisions",
                  console.t("{n} revisions sealed, {m} written before revision seals",
                            n=revisions["sealed"], m=revisions["unsealed_before"] or 0))
    if result["reanalysis"]:
        console.check("ok" if result["reanalysis"]["checked"] else "warn", "Re-analysis",
                      "repeats the saved context of the report it names" if result["reanalysis"]["checked"]
                      else "the report it repeats was not given (use --previous)")
    console.check("none", "What this does not show", ANALYSIS_MEANING)
    return 0
