import json

from . import keyboard


def stable(value):
    if isinstance(value, dict):
        # Telegram can give the same file a date one second apart in an update and in history; its ID names the file
        changing = ("access_hash", "file_reference", "dc_id", *(("date",) if value.get("_") in ("Document", "Photo") else ()))
        return {k: stable(v) for k, v in value.items() if k not in changing}
    if isinstance(value, list):
        return [stable(v) for v in value]
    return value


GENERATED = {"MessageMediaWebPage": ("webpage",), "MessageMediaStory": ("story",),
             "MessageMediaPaidMedia": ("extended_media",), "MessageMediaInvoice": ("receipt_msg_id",)}


def edited_at(payload):
    """The edit time Telegram shows. A reaction or another change of the message's counters arrives as an edit with a new
    edit_date and edit_hide set: "do not show this message as edited"."""
    raw = payload.get("raw")
    return None if isinstance(raw, dict) and raw.get("edit_hide") is True else payload.get("edited_at")


def reaction_edit(kind, payload):
    """Journals of versions before 1.3 hold such updates as message.edited records without any change of content."""
    return kind == "message.edited" and isinstance(payload.get("raw"), dict) and payload["raw"].get("edit_hide") is True \
        and (payload.get("previous_version") or {}).get("changed") == ["edited_at"]


def reaction_counts(raw):
    found = (raw or {}).get("reactions") if isinstance(raw, dict) else None
    results = found.get("results") if isinstance(found, dict) else None
    return sorted((json.dumps(item.get("reaction"), sort_keys=True), item.get("count")) for item in results or []
                  if isinstance(item, dict))


def reading(content, payload):
    """How a new reading of a saved message relates to it: "same", "reactions" (only the reactions differ), "changed" or
    "unclear". Reactions move the edit date of a message that was edited before, so a new date that comes with other
    reactions and the same content is not reported as an edit. A copy read from the public
    web page has no edit time and another record of the attachment, so against one only the text is compared. The page
    withholds the content of some posts and gives an album's caption to its first item: neither proves a change."""
    if "public_web" not in (content["source"], payload.get("source")) or content["source"] == payload.get("source"):
        if content["observable"] != of_payload(payload):
            return "changed"
        reacted = content.get("reactions", []) != reaction_counts(payload.get("raw"))
        before, after = content["edited_at"], edited_at(payload)
        if before == after or after is None or before is not None and reacted:
            return "reactions" if reacted else "same"
        return "changed"
    if content.get("withheld") or (payload.get("public_page") or {}).get("withheld"):
        return "unclear"
    before, after = content["text"] or "", payload.get("text") or ""
    if before == after:
        return "same"
    return "unclear" if (content.get("grouped_id") or payload.get("grouped_id")) and not (before and after) else "changed"


def of_payload(payload):
    raw = payload.get("raw") or {}
    media = stable(raw.get("media"))
    if isinstance(media, dict) and media.get("_") == "MessageMediaPoll":
        media.pop("results", None)
    if isinstance(media, dict):
        for key in GENERATED.get(media.get("_"), ()):
            media.pop(key, None)
    return {"text": payload.get("text") or "", "buttons": keyboard.of_payload(payload),
            "media": media, "entities": raw.get("entities") or [],
            "action": stable(raw.get("action")), "invert_media": bool(raw.get("invert_media"))}
