from . import keyboard


def stable(value):
    if isinstance(value, dict):
        return {k: stable(v) for k, v in value.items()
                if k not in ("access_hash", "file_reference", "dc_id")}
    if isinstance(value, list):
        return [stable(v) for v in value]
    return value


GENERATED = {"MessageMediaWebPage": ("webpage",), "MessageMediaStory": ("story",),
             "MessageMediaPaidMedia": ("extended_media",), "MessageMediaInvoice": ("receipt_msg_id",)}


def reading(content, payload):
    """How a new reading of a saved message relates to it: "same", "changed" or "unclear". A copy read from the public
    web page has no edit time and another record of the attachment, so against one only the text is compared. The page
    withholds the content of some posts and gives an album's caption to its first item: neither proves a change."""
    if "public_web" not in (content["source"], payload.get("source")) or content["source"] == payload.get("source"):
        return "same" if content["observable"] == of_payload(payload) \
            and content["edited_at"] == payload.get("edited_at") else "changed"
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
            "action": raw.get("action"), "invert_media": bool(raw.get("invert_media"))}
