"""Portable evidence references in the running panel: the journal identity of a workspace, references for the records
it serves, and resolution of a reference under the access rules of the panel."""
from .verify import evidence_ref, fingerprint, parse_ref, ref_text


def journal_identity(store):
    """The hash of a workspace's first journal record; it names the journal in every reference."""
    found = getattr(store, "journal_identity", None)
    if found:
        return found
    with store.reading() as db:
        row = db.execute("SELECT hash FROM events WHERE seq=1").fetchone()
    if row:
        store.journal_identity = row[0]
    return row[0] if row else None


def reference(store, vault, event):
    journal = journal_identity(store)
    if not journal:
        return None
    ref = evidence_ref(journal, fingerprint(vault.public_key), event)
    return {**ref, "text": ref_text(ref)}


def add_refs(value, journal, signer):
    """Adds the reference text to every record source in an archive answer."""
    if isinstance(value, dict):
        if type(value.get("event_seq")) is int and isinstance(value.get("hash"), str) and "workspace" in value:
            event = {"seq": value["event_seq"], "hash": value["hash"], "chat_id": value.get("chat_id"),
                     "message_id": value.get("message_id"), "kind": "message." if value.get("message_id") is not None else ""}
            value["ref"] = ref_text(evidence_ref(journal, signer, event))
        for item in value.values():
            add_refs(item, journal, signer)
    elif isinstance(value, list):
        for item in value:
            add_refs(item, journal, signer)
    return value


def resolve(entries, principal, value):
    """Finds the workspace whose journal and key a reference names and returns the record if this access may read it;
    otherwise only why it is not shown."""
    from .board import admin_record
    ref = parse_ref(value)
    for workspace, app in entries:
        if app is None or not principal.opens(workspace):
            continue
        store, vault = app.state.store, app.state.vault
        if journal_identity(store) != ref["journal"]:
            continue
        if fingerprint(vault.public_key) != ref["signer"]:
            return {"resolved": False, "reason": "signed_by_another_key", "workspace": workspace, "ref": ref}
        with store.reading() as db:
            row = db.execute("SELECT * FROM events WHERE seq=?", (ref["seq"],)).fetchone()
        if not row or row["hash"] != ref["hash"]:
            return {"resolved": False, "reason": "hash_differs" if row else "record_not_found", "workspace": workspace,
                    "ref": ref}
        event = dict(row)
        allowed = principal.chats(workspace)
        if allowed is not None and event["chat_id"] not in allowed or admin_record(event) and not principal.admin:
            return {"resolved": False, "reason": "not_open_to_this_access", "ref": ref}
        message = ref.get("message")
        if message and (event["chat_id"], event["message_id"]) != (message["chat_id"], message["message_id"]):
            return {"resolved": False, "reason": "message_differs", "workspace": workspace, "ref": ref}
        return {"resolved": True, "workspace": workspace, "ref": ref,
                "record": {key: event.get(key) for key in ("seq", "hash", "kind", "observed_at", "source_at", "chat_id",
                                                           "message_id", "actor_id")},
                "href": "/journal/event/" + str(event["seq"]) + "?ws=" + workspace}
    return {"resolved": False, "reason": "journal_not_here", "ref": ref}
