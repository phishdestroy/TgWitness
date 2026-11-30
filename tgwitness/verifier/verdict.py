from .witness import english

VERDICT_FORMAT = "tgwitness-evidence-verdict-v1"
VERDICT_STATUSES = ("met", "partial", "missing", "unchecked", "failed", "not_applicable")
# Stable check identifiers, in the order every view lists them, with what each establishes and how it is checked.
VERDICT_CHECKS = {
    "archive_integrity": ("Archive integrity", "The files are the ones the collector signed in the manifest.",
                          "manifest signature and the SHA-256 of every file"),
    "journal_integrity": ("Journal integrity", "No record was changed, removed or inserted after it was signed.",
                          "record signatures and the hash chain"),
    "signer_binding": ("Signer identity binding", "The signing key is the collector key the recipient retained.",
                       "--fingerprint with the fingerprint obtained from the sender through another channel"),
    "source_provenance": ("Source provenance", "How the collector obtained the records.",
                          "the source recorded with each record and the collection software records"),
    "collection_completeness": ("Collection completeness", "Which periods and message numbers were observed.",
                                "coverage periods, recorded gaps and message numbers not observed"),
    "independent_timestamp": ("Independent timestamp", "A third party confirms that the records existed by a time.",
                              "RFC 3161 with --tsa-ca, OpenTimestamps with --check-bitcoin"),
    "independent_witness": ("Independent witness", "A key other than the collector key retained the journal head.",
                            "--witness with --witness-fingerprint, or a checkpoint retained before this archive"),
    "environment_attestation": ("Environment attestation", "The records were collected in an attested environment.",
                                "--sealed-attestation; Intel TDX: python -m tgwitness.cloud verify"),
    "certificate_trust": ("Certificate trust", "The timestamp authority's certificate chains to a root the "
                          "recipient trusts.", "--tsa-ca with the authority's root certificate"),
    "certificate_revocation": ("Certificate revocation", "The authority's certificate was not revoked when it "
                               "stamped.", "OCSP or CRL responses stored with the timestamp"),
    "rendering_attestation": ("Rendering attestation", "What a signed image shows was drawn from the records.",
                              "the attestation level of the image signature file"),
}
VERDICT_LABELS = {"met": "met", "partial": "partly met", "missing": "not met", "unchecked": "not checked",
                  "failed": "failed", "not_applicable": "does not apply"}
SIGNATURE_LIMIT = ("A valid signature shows that the collector recorded these bytes. It does not show who wrote a "
                   "message or what Telegram displayed to others.")
COMPLETENESS_LIMIT = "Completeness covers what this collector could observe, not messages Telegram never delivered to it."
QUALIFIED_LIMIT = "A valid certificate chain is a technical result; it does not by itself establish a qualified legal status."


def verdict_check(cid, status, reason, text, evidence=(), limitations=(), **values):
    if status not in VERDICT_STATUSES:
        raise ValueError("Unknown verdict status: " + str(status))
    title, scope, method = VERDICT_CHECKS[cid]
    return {"id": cid, "status": status, "reason": reason, "title": title, "scope": scope, "method": method,
            "evidence": list(evidence), "limitations": list(limitations), "text": text, "values": values,
            "detail": english(text, **values)}


def verdict(checks, **summary):
    ordered = sorted(checks, key=lambda item: list(VERDICT_CHECKS).index(item["id"]))
    return {"format": VERDICT_FORMAT, "checks": ordered, **summary}


def from_condition(cid, row, reasons, evidence=(), limitations=()):
    """A check taken over from the evidence conditions, so that both say the same."""
    status = {"met": "met", "partial": "partial", "missing": "missing", "unchecked": "unchecked"}.get(row["status"],
                                                                                                   "unchecked")
    return verdict_check(cid, status, reasons[status], row["text"], evidence, limitations, **row["values"])


def evidence_verdict(result, kind="evidence", evidence=None):
    """The verdict of a checked archive, from the verification result itself; views only present it."""
    from .witness import evidence_conditions
    evidence = evidence or evidence_conditions(result, kind)
    rows = {row["id"]: row for row in evidence["conditions"]}
    events, files = result.get("events"), result.get("files_checked")
    checks = [verdict_check("archive_integrity", "met", "manifest_and_files_match",
                            "{files} files match the signed manifest" if files is not None else "the signed manifest matches",
                            ("manifest.json", "manifest.sig"), files=files)]
    if events is None:
        checks.append(verdict_check("journal_integrity", "not_applicable", "no_journal_records",
                                    "this archive carries no journal records"))
    else:
        checks.append(verdict_check("journal_integrity", "met", "signatures_and_chain_verified",
                                    "{records} record signatures and hash links verified", ("events.jsonl",),
                                    records=events))
    checks.append(from_condition("signer_binding", rows["signer"], {
        "met": "fingerprint_matches", "partial": "fingerprint_not_supplied", "missing": "fingerprint_not_supplied",
        "unchecked": "fingerprint_not_supplied"}))
    coverage = result.get("coverage") or {}
    sources = coverage.get("record_sources") or {}
    if sources:
        checks.append(verdict_check("source_provenance", "partial", "sources_recorded_authorship_not_established",
                                    "{records} records name how the collector received them: {sources}",
                                    ("events.jsonl", "coverage.json"), (SIGNATURE_LIMIT,),
                                    records=sum(value for value in sources.values() if isinstance(value, int)),
                                    sources=", ".join(sorted(map(str, sources)))))
    else:
        checks.append(verdict_check("source_provenance", "unchecked", "sources_not_listed",
                                    "this archive does not list how its records were received", (), (SIGNATURE_LIMIT,)))
    if coverage:
        gaps = len(coverage.get("gaps") or [])
        unobserved = sum(item.get("not_observed", 0) for item in coverage.get("unobserved_ids") or []
                         if isinstance(item, dict))
        checks.append(verdict_check(
            "collection_completeness", "partial" if gaps or unobserved else "met",
            "gaps_or_numbers_not_observed" if gaps or unobserved else "no_gap_recorded",
            "{gaps} recorded gaps, {unobserved} message numbers not observed", ("coverage.json",), (COMPLETENESS_LIMIT,),
            gaps=gaps, unobserved=unobserved))
    else:
        checks.append(verdict_check("collection_completeness", "unchecked", "coverage_not_included",
                                    "this archive carries no coverage summary", (), (COMPLETENESS_LIMIT,)))
    checks.append(from_condition("independent_timestamp", rows["external_time"], {
        "met": "timestamp_covers_last_record", "partial": "timestamp_covers_part", "missing": "no_timestamp",
        "unchecked": "timestamp_not_validated"}, ("anchors/",)))
    witness = rows.get("head_binding")
    if rows.get("checkpoint") and rows["checkpoint"]["status"] == "met" and (witness or {}).get("status") != "met":
        witness = rows["checkpoint"]
    checks.append(from_condition("independent_witness", witness, {
        "met": "head_retained_by_other_key", "partial": "part_retained_by_other_key", "missing": "no_independent_key",
        "unchecked": "no_independent_key"}))
    checks.append(from_condition("environment_attestation", rows["environment"], {
        "met": "attested_run_checked", "partial": "attestation_partly_checked", "missing": "no_attested_run",
        "unchecked": "attestation_not_checked"}))
    stamps = [a for a in result.get("anchors") or [] if a.get("kind") == "rfc3161"]
    trusted = [a for a in stamps if str(a.get("signature", "")).startswith("checked against")]
    if not stamps:
        checks.append(verdict_check("certificate_trust", "not_applicable", "no_certificate_timestamp",
                                    "no certificate-based timestamp in this archive"))
        checks.append(verdict_check("certificate_revocation", "not_applicable", "no_certificate_timestamp",
                                    "no certificate-based timestamp in this archive"))
    else:
        checks.append(verdict_check(
            "certificate_trust", "met" if len(trusted) == len(stamps) else "partial" if trusted else "unchecked",
            "chain_to_supplied_root" if len(trusted) == len(stamps) else "some_chains_checked" if trusted
            else "roots_not_supplied", "{checked} of {total} timestamp certificates chain to the roots supplied",
            ("anchors/",), (QUALIFIED_LIMIT,), checked=len(trusted), total=len(stamps)))
        states = [(a.get("revocation") or {}).get("status") for a in stamps]
        good = sum(state in ("good", "revoked_after") for state in states)
        checks.append(verdict_check(
            "certificate_revocation", "met" if good == len(states) else "partial" if good else "unchecked",
            "not_revoked_at_stamp_time" if good == len(states) else "revocation_partly_checked" if good
            else "no_revocation_data", "{checked} of {total} timestamp certificates checked against stored OCSP or CRL",
            ("anchors/",), checked=good, total=len(states)))
    checks.append(verdict_check("rendering_attestation", "not_applicable", "no_signed_images",
                                "signed images are checked with their own signature file"))
    return verdict(checks, minimum_met=evidence["minimum_met"], profile=evidence["profile"])


def image_verdict(result):
    checks = [verdict_check("archive_integrity", "met", "images_match_signed_digests",
                            "{pages} images match the SHA-256 in the signature file", ("pages.sig.json",),
                            pages=len(result.get("checked") or ())),
              verdict_check("signer_binding", "met" if result.get("key_pinned") else "missing",
                            "fingerprint_matches" if result.get("key_pinned") else "fingerprint_not_supplied",
                            "signer {fingerprint}… matches the fingerprint you supplied" if result.get("key_pinned")
                            else "signer {fingerprint}… not compared with a retained fingerprint",
                            fingerprint=(result.get("fingerprint") or "")[:16])]
    if result.get("content_rendered_by_signer"):
        checks.append(verdict_check("rendering_attestation", "met", "drawn_by_signer_from_records",
                                    "the signer drew the pages from the listed records", ("pages.sig.json",),
                                    result.get("limitations") or ()))
    else:
        checks.append(verdict_check("rendering_attestation", "partial", "content_not_checked_by_signer",
                                    "the image bytes and records are signed; what the pages show was not checked",
                                    ("pages.sig.json",), result.get("limitations") or ()))
    checks.append(verdict_check(
        "source_provenance", "partial" if result.get("evidence_records_matched") is not None else "unchecked",
        "records_found_in_archive" if result.get("evidence_records_matched") is not None else "archive_not_supplied",
        "{records} shown records found in the signed archive" if result.get("evidence_records_matched") is not None
        else "the evidence archive was not supplied (--evidence)", ("events.jsonl",), (SIGNATURE_LIMIT,),
        records=result.get("evidence_records_matched")))
    return verdict(checks)


def verdict_lines(result_verdict, t=None):
    t = t or english
    lines = []
    for item in result_verdict["checks"]:
        lines.append(t(item["title"]) + ": " + t(VERDICT_LABELS[item["status"]]) + " · " + t(item["text"], **item["values"])
                     + ("" if item["status"] in ("met", "not_applicable") else " · " + t(item["method"])))
        lines += ["  " + t(limit) for limit in item["limitations"]]
    return lines
