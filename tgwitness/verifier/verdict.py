from .witness import english

VERDICT_FORMAT = "tgwitness-evidence-verdict-v1"
VERDICT_STATUSES = ("met", "partial", "missing", "unchecked", "failed", "not_applicable")
# Stable check identifiers, in the order every view lists them, with what each establishes and how it is checked.
VERDICT_CHECKS = {
    "archive_integrity": ("Archive integrity", "The files are the ones the collector signed in the manifest.",
                          "manifest signature and the SHA-256 of every file"),
    "journal_integrity": ("Journal integrity", "No record was changed, removed or inserted after it was signed.",
                          "record signatures and the hash chain"),
    "document_integrity": ("Document integrity", "The supplied document or images are the bytes the signer signed.",
                           "the document's own signature, or the SHA-256 of each image in its signature file"),
    "image_set_completeness": ("Image set completeness", "Every page of the signed image set was supplied and checked.",
                               "give every page listed in the signature file"),
    "package_composition": ("Package composition", "Every requested file is in the package, or the signed manifest "
                            "states why it is absent.", "the list of absent files in the signed manifest"),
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
VERDICT_DIMENSIONS = {"archive_integrity": "integrity", "journal_integrity": "integrity", "document_integrity": "integrity",
                      "image_set_completeness": "completeness", "package_composition": "completeness",
                      "collection_completeness": "completeness", "signer_binding": "authenticity",
                      "source_provenance": "provenance", "rendering_attestation": "provenance",
                      "independent_timestamp": "independent_confirmation", "independent_witness": "independent_confirmation",
                      "environment_attestation": "independent_confirmation",
                      "certificate_trust": "independent_confirmation", "certificate_revocation": "independent_confirmation"}
SCOPE_CHECKS = ("archive_integrity", "journal_integrity", "document_integrity", "image_set_completeness")
OVERALL_LABELS = {"verified": "verified", "verified_in_part": "verified in part", "failed": "failed"}
DOCUMENT_KINDS = ("report", "selection", "board", "proof", "history", "dossier", "attestation", "account_loss")
COMPOSITION_LIMIT = ("The collector states in the signed manifest why a file is absent; attachments that were not saved "
                     "are also recorded in the signed journal.")
SIGNATURE_LIMIT = ("A valid signature shows that the collector recorded these bytes. It does not show who wrote a "
                   "message or what Telegram displayed to others.")
COMPLETENESS_LIMIT = "Completeness covers what this collector could observe, not messages Telegram never delivered to it."
QUALIFIED_LIMIT = "A valid certificate chain is a technical result; it does not by itself establish a qualified legal status."


def verdict_check(cid, status, reason, text, evidence=(), limitations=(), **values):
    if status not in VERDICT_STATUSES:
        raise ValueError("Unknown verdict status: " + str(status))
    title, scope, method = VERDICT_CHECKS[cid]
    return {"id": cid, "status": status, "reason": reason, "title": title, "scope": scope, "method": method,
            "dimension": VERDICT_DIMENSIONS[cid], "evidence": list(evidence), "limitations": list(limitations),
            "text": text, "values": values, "detail": english(text, **values)}


def verdict(checks, subject=None, **summary):
    ordered = sorted(checks, key=lambda item: list(VERDICT_CHECKS).index(item["id"]))
    if subject is None:
        return {"format": VERDICT_FORMAT, "checks": ordered, **summary}
    scoped = [item for item in ordered if item["id"] in SCOPE_CHECKS]
    unfinished = [item["id"] for item in scoped if item["status"] not in ("met", "not_applicable")]
    overall = ("failed" if any(item["status"] == "failed" for item in scoped)
               else "verified_in_part" if unfinished else "verified")
    return {"format": VERDICT_FORMAT, "checks": ordered, "subject": subject, "overall": overall,
            "overall_open": unfinished, **summary}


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
    described = result.get("evidence_checked") if files is None and events is None else None
    if files is None and described is not None:
        checks = [verdict_check("archive_integrity", "met" if described else "unchecked",
                                "source_archive_verified" if described else "source_archive_not_supplied",
                                "the source archive this document describes matches its signed manifest" if described
                                else "the source archive this document describes was not supplied (--evidence)")]
    elif files is None and kind in DOCUMENT_KINDS:
        checks = [verdict_check("archive_integrity", "not_applicable", "single_signed_document",
                                "this input is one signed document, not an archive with a manifest")]
    elif result.get("salvaged"):
        checks = [verdict_check("archive_integrity", "partial", "archive_not_closed",
                                "{files} files match the page seals; the archive was not closed, so no manifest shows "
                                "what followed them", ("live/seals/",), files=files)]
    else:
        checks = [verdict_check("archive_integrity", "met", "manifest_and_files_match",
                                "{files} files match the signed manifest" if files is not None
                                else "the signed manifest matches", ("manifest.json", "manifest.sig"), files=files)]
    if files is None and kind in DOCUMENT_KINDS:
        signed = kind != "selection" or result.get("selection_signed") is not False
        checks.append(verdict_check("document_integrity", "met" if signed else "missing",
                                    "document_signature_verified" if signed else "document_not_signed",
                                    "the document matches its own signature" if signed
                                    else "the selection file is not signed; its items match the signed source archive"))
    if events is None and described is not None:
        checks.append(verdict_check("journal_integrity", "met" if described else "unchecked",
                                    "source_records_verified" if described else "source_archive_not_supplied",
                                    "the records of the source archive this document describes were verified" if described
                                    else "the records this document describes were not checked (--evidence)"))
    elif events is None:
        checks.append(verdict_check("journal_integrity", "not_applicable", "no_journal_records",
                                    "this archive carries no journal records"))
    else:
        checks.append(verdict_check("journal_integrity", "met", "signatures_and_chain_verified",
                                    "{records} record signatures and hash links verified", ("events.jsonl",),
                                    records=events))
    checks.append(composition_check(result, kind))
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
    return verdict(checks, kind, minimum_met=evidence["minimum_met"], profile=evidence["profile"])


def absence_items(entries):
    return "; ".join(str(entry.get("file")) + " (" + str(entry.get("status")).replace("_", " ") + ": "
                     + str(entry.get("reason")) + ")" for entry in entries)


def composition_check(result, kind):
    absences = result.get("absences")
    if kind != "evidence" or not isinstance(absences, dict):
        return verdict_check("package_composition", "not_applicable", "no_absence_list",
                             "this input type does not list absent files")
    if not absences.get("recorded"):
        if absences.get("unexplained"):
            return verdict_check("package_composition", "unchecked", "absence_not_explained",
                                 "{files} not in this archive; it predates the signed list of absent files",
                                 ("manifest.json",), (COMPOSITION_LIMIT,), files=", ".join(absences["unexplained"]))
        return verdict_check("package_composition", "met", "standard_files_present",
                             "no standard file is missing; this archive predates the signed list of absent files",
                             ("manifest.json",), (COMPOSITION_LIMIT,))
    files, attachments = absences.get("files") or [], absences.get("attachments") or []
    requested = [entry for entry in files + attachments if entry.get("status") != "excluded"]
    count = sum(entry.get("count", 0) for entry in attachments)
    if not files and not count:
        return verdict_check("package_composition", "met", "all_requested_files_present",
                             "every requested file and saved attachment is in the package", ("manifest.json",),
                             (COMPOSITION_LIMIT,))
    return verdict_check(
        "package_composition", "partial" if requested else "met",
        "requested_files_absent" if requested else "absent_files_excluded",
        "{files} file(s) and {attachments} attachment(s) are not in this package, each with a signed reason: {items}",
        ("manifest.json",), (COMPOSITION_LIMIT,), files=len(files), attachments=count,
        items=absence_items(files + [{"file": "attachments ×" + str(entry.get("count")), "status": entry.get("status"),
                                      "reason": entry.get("reason") or entry.get("record_kind")}
                                     for entry in attachments]))


def image_verdict(result):
    pages = {item["page"] for item in result.get("checked") or ()}
    total, source = result.get("pages_total") or 0, result.get("evidence_archive")
    checks = [verdict_check("document_integrity", "met", "images_match_signed_digests",
                            "{pages} supplied images match the SHA-256 in the signature file", ("pages.sig.json",),
                            pages=len(result.get("checked") or ())),
              verdict_check("image_set_completeness", "met" if len(pages) == total else "partial",
                            "every_signed_page_checked" if len(pages) == total else "signed_pages_not_supplied",
                            "signed pages supplied and checked: {checked} of {total}", ("pages.sig.json",),
                            checked=len(pages), total=total),
              verdict_check("archive_integrity", "met" if source else "unchecked",
                            "manifest_and_files_match" if source else "source_archive_not_supplied",
                            "{files} files of the evidence archive match its signed manifest" if source
                            else "the evidence archive was not supplied (--evidence)", ("manifest.json",),
                            files=(source or {}).get("files")),
              verdict_check("journal_integrity", "met" if source else "unchecked",
                            "signatures_and_chain_verified" if source else "source_archive_not_supplied",
                            "{records} record signatures and hash links of the evidence archive verified" if source
                            else "the source journal of the images was not checked (--evidence)", ("events.jsonl",),
                            records=(source or {}).get("events")),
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
    return verdict(checks, "image_set")


def overall_line(result_verdict, t=None):
    t = t or english
    if not result_verdict.get("overall"):
        return None
    titles = {item["id"]: item["title"] for item in result_verdict["checks"]}
    unfinished = [t(titles.get(cid, cid)) for cid in result_verdict.get("overall_open") or ()]
    return (t("Overall") + ": " + t(OVERALL_LABELS.get(result_verdict["overall"], result_verdict["overall"])) + " · "
            + (t("not checked or incomplete: {items}", items=", ".join(unfinished)) if unfinished
               else t("every part of this input and the source it names was checked")))


def verdict_lines(result_verdict, t=None):
    t = t or english
    lines = [overall_line(result_verdict, t)] if result_verdict.get("overall") else []
    for item in result_verdict["checks"]:
        lines.append(t(item["title"]) + ": " + t(VERDICT_LABELS[item["status"]]) + " · " + t(item["text"], **item["values"])
                     + ("" if item["status"] in ("met", "not_applicable") else " · " + t(item["method"])))
        lines += ["  " + t(limit) for limit in item["limitations"]]
    return lines
