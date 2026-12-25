"""Reads the public web page of a Telegram channel (t.me/s/<name>) into records shaped like the account's own."""
import base64
import json
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

SOURCE = "public_web"
CHANNEL_BASE = -1000000000000
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,31}")
LINK_HOSTS = ("t.me", "telegram.me", "telegram.dog")
NOT_CHANNELS = {"joinchat", "addstickers", "addemoji", "addtheme", "addlist", "share", "proxy", "socks", "login",
                "invoice", "setlanguage", "confirmphone", "boost", "giftcode", "contact", "bg"}
MEDIA_HOST = re.compile(r"(?:[a-z0-9-]+\.)?(?:telesco\.pe|cdn-telegram\.org|telegram-cdn\.org)")
BACKGROUND = re.compile(r"background-image:\s*url\((['\"]?)(.*?)\1\)")
STYLES = {"b": "Bold", "strong": "Bold", "i": "Italic", "em": "Italic", "u": "Underline", "ins": "Underline",
          "s": "Strike", "strike": "Strike", "del": "Strike", "code": "Code", "tg-spoiler": "Spoiler"}
FILES = ("photo", "video", "animation", "video_note", "voice", "audio", "sticker", "document")
SCALE = {"": 1, "K": 1000, "M": 1000000, "B": 1000000000}


UNKNOWN = ["unknown"]


class PageError(ValueError):
    pass


class Node:
    __slots__ = ("tag", "attrs", "children", "parent", "classes")

    def __init__(self, tag, attrs=(), parent=None):
        self.tag, self.attrs, self.parent, self.children = tag, dict(attrs), parent, []
        self.classes = (self.attrs.get("class") or "").split()

    def walk(self):
        stack = list(reversed(self.children))
        while stack:
            item = stack.pop()
            if isinstance(item, Node):
                yield item
                stack.extend(reversed(item.children))

    def all(self, name):
        return [node for node in self.walk() if name in node.classes]

    def first(self, *names):
        for name in names:
            for node in self.walk():
                if name in node.classes:
                    return node
        return None

    def inside(self, *names):
        node = self.parent
        while node is not None:
            if any(name in node.classes for name in names):
                return True
            node = node.parent
        return False

    def text(self):
        parts, stack = [], list(reversed(self.children))
        while stack:
            item = stack.pop()
            if isinstance(item, str):
                parts.append(item)
            elif item.tag == "br":
                parts.append("\n")
            else:
                stack.extend(reversed(item.children))
        return "".join(parts)

    def line(self):
        return " ".join(self.text().split())


class Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = self.at = Node("")

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.at)
        self.at.children.append(node)
        if tag not in VOID:
            self.at = node

    def handle_startendtag(self, tag, attrs):
        self.at.children.append(Node(tag, attrs, self.at))

    def handle_endtag(self, tag):
        node = self.at
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:
            self.at = node.parent

    def handle_data(self, data):
        self.at.children.append(data)


def tree(document):
    parser = Tree()
    parser.feed(document)
    parser.close()
    return parser.root


def channel_name(value):
    """The username in a link or @name the user pasted. Raises PageError with the reason when there is none."""
    value = (value or "").strip()
    if value.startswith("@"):
        name = value[1:]
    elif "/" not in value and "." not in value and ":" not in value:
        name = value
    else:
        parts = urlsplit(value if "://" in value else "https://" + value)
        host = (parts.hostname or "").lower().removeprefix("www.")
        if parts.scheme == "tg" and host == "resolve":
            name = (parse_qs(parts.query).get("domain") or [""])[0]
        elif host in LINK_HOSTS:
            path = [part for part in parts.path.split("/") if part]
            if path and (path[0].startswith("+") or path[0] in ("joinchat", "c")):
                raise PageError("This is a private link. Only a connected account that is in the chat can read it.")
            name = path[1] if len(path) > 1 and path[0] == "s" else path[0] if path else ""
        elif host.endswith(LINK_HOSTS) and host.partition(".")[2] in LINK_HOSTS:
            name = host.partition(".")[0]
        else:
            raise PageError("Paste a channel link such as t.me/durov or its @name.")
    if not NAME.fullmatch(name) or name.lower() in NOT_CHANNELS:
        raise PageError("Paste a channel link such as t.me/durov or its @name.")
    return name


def amount(value):
    found = re.fullmatch(r"([\d.,\s]+)([KMB]?)", (value or "").strip())
    if not found:
        return None
    try:
        return round(float(re.sub(r"[,\s]", "", found[1])) * SCALE[found[2]])
    except ValueError:
        return None


def units(value):
    return len(value.encode("utf-16-le", "surrogatepass")) // 2


def bare(value):
    return re.sub(r"^[a-z][a-z0-9+.-]*://", "", value.strip().lower()).rstrip("/")


def link_entity(shown, href):
    if href.startswith("?q=") and shown[:1] in "#$":
        return {"_": "MessageEntityHashtag" if shown[0] == "#" else "MessageEntityCashtag"}
    if href.startswith("mailto:"):
        return {"_": "MessageEntityEmail"}
    if href.startswith("tel:"):
        return {"_": "MessageEntityPhone"}
    if shown.startswith("@") and bare(href) == "t.me/" + shown[1:].lower():
        return {"_": "MessageEntityMention"}
    if bare(shown) == bare(href):
        return {"_": "MessageEntityUrl"}
    return {"_": "MessageEntityTextUrl", "url": href}


def formatted(node):
    """Text and entities with UTF-16 offsets, the way Telegram's API counts them."""
    parts, entities, size = [], [], 0

    def add(value):
        nonlocal size
        parts.append(value)
        size += units(value)

    def visit(item):
        if isinstance(item, str):
            add(item)
            return
        if item.tag == "br":
            add("\n")
            return
        start, at = size, len(parts)
        if item.tag == "i" and "emoji" in item.classes:
            add(item.text())
            return
        slot = len(entities)
        for child in item.children:
            visit(child)
        if size == start:
            return
        if item.tag in STYLES:
            if item.tag == "code" and item.parent is not None and item.parent.tag == "pre":
                return
            found = {"_": "MessageEntity" + STYLES[item.tag]}
        elif item.tag == "pre":
            code = next((child for child in item.walk() if child.tag == "code"), item)
            language = next((name[9:] for name in code.classes if name.startswith("language-")), "")
            found = {"_": "MessageEntityPre", "language": language}
        elif item.tag == "blockquote":
            found = {"_": "MessageEntityBlockquote", "collapsed": "expandable" in item.attrs}
        elif item.tag == "tg-emoji" and (item.attrs.get("emoji-id") or "").isdigit():
            found = {"_": "MessageEntityCustomEmoji", "document_id": int(item.attrs["emoji-id"])}
        elif item.tag == "a" and item.attrs.get("href"):
            found = link_entity("".join(parts[at:]), item.attrs["href"])
        else:
            return
        name = found.pop("_")
        entities.insert(slot, {"_": name, "offset": start, "length": size - start, **found})

    for child in node.children:
        visit(child)
    return "".join(parts), entities


def picture(node):
    found = BACKGROUND.search((node.attrs.get("style") or "") if node is not None else "")
    return media_url(found[2]) if found else None


def media_url(value):
    if not value:
        return None
    value = "https:" + value if value.startswith("//") else value
    parts = urlsplit(value)
    return value if parts.scheme == "https" and MEDIA_HOST.fullmatch(parts.hostname or "") else None


def pixels(node, name):
    found = re.search(r"(?:^|;)\s*" + name + r":\s*(\d+)px", node.attrs.get("style") or "")
    return int(found[1]) if found else None


def seconds(value):
    total = 0
    for part in (value or "").strip().split(":"):
        if not part.isdigit():
            return None
        total = total * 60 + int(part)
    return total


def document(mime, *attributes):
    return {"_": "MessageMediaDocument",
            "document": {"_": "Document", "mime_type": mime, "attributes": [a for a in attributes if a]}}


def ratio(node):
    if value := node.attrs.get("data-ratio"):
        return value
    inner = next((child for child in node.walk() if "padding-top" in (child.attrs.get("style") or "")), node)
    found = re.search(r"padding-top:\s*([\d.]+)%", inner.attrs.get("style") or "")
    return found[1] if found else None


def photo_item(node):
    identity = next((int(name) for name in node.classes if name.isdigit()), None)
    media = {"_": "MessageMediaPhoto", "photo": {"_": "Photo", **({"id": identity} if identity else {})}}
    return {"type": "photo", "media": media, "url": picture(node), "mark": ["photo", identity or ratio(node)]}


def video_item(node):
    source = next((child for child in node.walk() if child.tag == "video"), None)
    round_video = "tgme_widget_message_roundvideo_player" in node.classes
    length = node.first("message_video_duration", "tgme_widget_message_roundvideo_duration")
    wrap = node.first("tgme_widget_message_video_wrap", "tgme_widget_message_roundvideo_wrap")
    duration = seconds(length.line()) if length else None
    animation = duration is None and not round_video
    kind = "video_note" if round_video else "animation" if animation else "video"
    return {"type": kind, "url": media_url(source.attrs.get("src")) if source is not None else None,
            "media": document("video/mp4", {"_": "DocumentAttributeAnimated"} if animation else {
                "_": "DocumentAttributeVideo", "duration": duration, "round_message": round_video,
                **({"w": pixels(wrap, "width")} if wrap is not None and pixels(wrap, "width") else {})}),
            "mark": [kind, duration]}


def voice_item(node):
    source = next((child for child in node.walk() if child.tag == "audio"), None)
    length = node.first("tgme_widget_message_voice_duration")
    duration = seconds(length.line()) if length else None
    return {"type": "voice", "url": media_url(source.attrs.get("src")) if source is not None else None,
            "media": document("audio/ogg", {"_": "DocumentAttributeAudio", "voice": True, "duration": duration}),
            "mark": ["voice", duration]}


def sticker_item(node):
    source = next((child for child in node.walk() if child.tag in ("img", "video", "source", "tg-sticker")
                   or child.attrs.get("data-webp")), None)
    attrs = {**node.attrs, **(source.attrs if source is not None else {})}
    url = media_url(attrs.get("data-webp") or attrs.get("src") or attrs.get("srcset")) or picture(node)
    return {"type": "sticker", "url": url, "mark": ["sticker"],
            "media": document("image/webp", {"_": "DocumentAttributeSticker", "alt": ""})}


def file_item(node):
    title = node.first("tgme_widget_message_document_title")
    extra = node.first("tgme_widget_message_document_extra")
    icon = node.first("tgme_widget_message_document_icon")
    name, note = title.line() if title else "", extra.line() if extra else ""
    if icon is not None and "audio" in icon.classes:
        media = document("audio/mpeg", {"_": "DocumentAttributeAudio", "title": name, "performer": note})
        return {"type": "audio", "url": None, "media": media, "mark": ["audio", name, note]}
    return {"type": "document", "url": None, "mark": ["document", name, note],
            "media": document("application/octet-stream", {"_": "DocumentAttributeFilename", "file_name": name})}


def poll_item(node):
    question, kind = node.first("tgme_widget_message_poll_question"), node.first("tgme_widget_message_poll_type")
    answers = [option.line() for option in node.all("tgme_widget_message_poll_option_text")]
    shares = [option.line() for option in node.all("tgme_widget_message_poll_option_percent")]
    text, kind = question.line() if question else "", kind.line() if kind else ""
    poll = {"_": "Poll", "question": text, "answers": [{"_": "PollAnswer", "text": answer} for answer in answers],
            "quiz": "quiz" in kind.lower(), "closed": "final" in kind.lower()}
    return {"type": "poll", "url": None, "mark": ["poll", text, answers],
            "media": {"_": "MessageMediaPoll", "poll": poll, "results": {"shown": shares}}}


def preview_item(node):
    def line(name):
        found = node.first(name)
        return found.line() if found else None

    page = {"_": "WebPage", "url": node.attrs.get("href"), "site_name": line("link_preview_site_name"),
            "title": line("link_preview_title"), "description": line("link_preview_description")}
    return {"type": "preview", "url": None, "mark": None,
            "media": {"_": "MessageMediaWebPage", "webpage": {k: v for k, v in page.items() if v}}}


READERS = (("tgme_widget_message_photo_wrap", photo_item), ("tgme_widget_message_video_player", video_item),
           ("tgme_widget_message_roundvideo_player", video_item), ("tgme_widget_message_voice_player", voice_item),
           ("tgme_widget_message_sticker_wrap", sticker_item), ("tgme_widget_message_document_wrap", file_item),
           ("tgme_widget_message_poll", poll_item), ("tgme_widget_message_link_preview", preview_item))


def attachments(node, message_id):
    found, album = [], {}
    for item in node.walk():
        reader = next((read for name, read in READERS if name in item.classes), None)
        if reader is None or item.inside("tgme_widget_message_reply", "tgme_widget_message_link_preview"):
            continue
        result = reader(item)
        if "grouped_media_wrap" in item.classes:
            number = re.search(r"/(\d+)(?:\?|$)", item.attrs.get("href") or "")
            album[int(number[1]) if number else message_id] = result
        else:
            found.append(result)
    return found, album


def buttons(node):
    rows = []
    for row in node.all("tgme_widget_message_inline_row"):
        shown = []
        for button in row.all("tgme_widget_message_inline_button"):
            label = button.first("tgme_widget_message_inline_button_text") or button
            href = button.attrs.get("href")
            shown.append({"_": "KeyboardButtonUrl" if href else "KeyboardButton", "text": label.line(),
                          **({"url": href} if href else {})})
        if shown:
            rows.append({"_": "KeyboardButtonRow", "buttons": shown})
    return {"_": "ReplyInlineMarkup", "rows": rows} if rows else None


def reactions(node):
    results = []
    for item in node.all("tgme_reaction"):
        custom = next((child for child in item.walk() if child.tag == "tg-emoji"), None)
        emoji = item.first("emoji")
        count = amount("".join(child for child in item.children if isinstance(child, str)))
        if count is None:
            continue
        if "tgme_reaction_paid" in item.classes:
            reaction = {"_": "ReactionPaid"}
        elif custom is not None and (custom.attrs.get("emoji-id") or "").isdigit():
            reaction = {"_": "ReactionCustomEmoji", "document_id": int(custom.attrs["emoji-id"])}
        elif emoji is not None:
            reaction = {"_": "ReactionEmoji", "emoticon": emoji.text()}
        else:
            continue
        results.append({"_": "ReactionCount", "reaction": reaction, "count": count})
    return {"_": "MessageReactions", "results": results} if results else None


def forwarded(node, sent_at):
    found = node.first("tgme_widget_message_forwarded_from")
    if found is None:
        return None
    name, author = (found.first("tgme_widget_message_forwarded_from_" + part) for part in ("name", "author"))
    link = re.search(r"/(\d+)$", (name.attrs.get("href") or "") if name is not None else "")
    header = {"_": "MessageFwdHeader", "from_name": name.line() if name else "",
              "post_author": author.line() if author else "", "channel_post": int(link[1]) if link else None}
    return {key: value for key, value in header.items() if value not in (None, "")}


def reference(value):
    try:
        found = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        return found if isinstance(found, dict) else {}
    except (TypeError, ValueError):
        return {}


def post(node):
    name, _, number = (node.attrs.get("data-post") or "").partition("/")
    if not number.isdigit():
        return None
    message_id, facts = int(number), reference(node.attrs.get("data-view"))
    channel = facts.get("c")
    dates = [item for item in node.walk() if item.tag == "time" and item.attrs.get("datetime")]
    sent_at = dates[-1].attrs["datetime"] if dates else None
    body = next((item for item in node.all("js-message_text")
                 if not item.inside("tgme_widget_message_reply")), None)
    text, entities = formatted(body) if body is not None else ("", [])
    meta, views = node.first("tgme_widget_message_meta"), node.first("tgme_widget_message_views")
    label = "".join(child for child in meta.children if isinstance(child, str)) if meta is not None else ""
    author, reply = node.first("tgme_widget_message_from_author"), node.first("tgme_widget_message_reply")
    replied = re.search(r"/(\d+)(?:\?|$)", (reply.attrs.get("href") or "") if reply is not None else "")
    found, album = attachments(node, message_id)
    media = next((item for item in found if item["type"] != "preview"), found[0] if found else None)
    media = album.pop(message_id, None) or media
    # When the other items of an album are deleted, the page draws an empty frame in place of the one that is left.
    hidden = media is None and node.first("tgme_widget_message_grouped_wrap") is not None
    # The "open Telegram to view" label also sits hidden beside content the page does show.
    withheld = not text and media is None and node.first("message_media_not_supported") is not None
    return {"name": name, "id": message_id, "channel_id": -channel if type(channel) is int and channel < 0 else None,
            "sent_at": sent_at, "text": text, "entities": entities, "edited": "edited" in label.lower(),
            "service": "service_message" in node.classes, "author": author.line() if author else None,
            "views": amount(views.line()) if views else None, "reply_to": int(replied[1]) if replied else None,
            "forward": forwarded(node, sent_at), "buttons": buttons(node), "reactions": reactions(node),
            "media": media, "album": album, "withheld": withheld, "hidden": hidden,
            "partial": withheld or hidden or bool(media) and media["type"] in FILES and not media["url"]}


def page(document_text):
    """The channel and its posts on one page, oldest first. posts is empty when the channel shows none here."""
    root = tree(document_text)
    posts = {}
    for node in root.walk():
        if "data-post" in node.attrs and "tgme_widget_message" in node.classes:
            if (found := post(node)) and found["id"] not in posts:
                posts[found["id"]] = found
    header = root.first("tgme_channel_info")
    info = {}
    if header is not None:
        for key, name in (("title", "tgme_channel_info_header_title"), ("about", "tgme_channel_info_description")):
            if node := header.first(name):
                info[key] = node.line() if key == "title" else node.text().strip()
        if node := header.first("tgme_channel_info_header_username"):
            info["username"] = node.line().lstrip("@")
        for counter in header.all("tgme_channel_info_counter"):
            value, kind = counter.first("counter_value"), counter.first("counter_type")
            if value and kind and kind.line().startswith("subscriber"):
                info["subscribers"] = value.line()
    more = root.first("tme_messages_more")
    before = (more.attrs.get("data-before") or "") if more is not None else ""
    error = root.first("tgme_widget_message_error")
    ordered = [posts[number] for number in sorted(posts)]
    return {"channel": info or None, "posts": ordered, "before": int(before) if before.isdigit() else None,
            "error": error.line() if error else None}


def messages(found):
    """One record per message ID: every album item of a post is a message of its own, as in Telegram."""
    records = [found]
    for number, item in sorted(found["album"].items()):
        records.append({**found, "id": number, "text": "", "entities": [], "media": item, "buttons": None,
                        "reactions": None, "reply_to": None, "partial": not item["url"], "service": False, "edited": False,
                        "withheld": False})
    grouped = found["id"] if found["album"] else None
    # The page labels an edited album once, not the item that was edited.
    return [{**record, "grouped_id": grouped, "relabeled": found["edited"]} for record in records]


def unnamed_file(record):
    """The address of a file that could be replaced without a visible sign: the page gives an ID only to a photo
    posted alone, so for the others an edited label is the only hint."""
    media = record["media"]
    if not record["relabeled"] or not media or media["type"] not in FILES or not media["url"]:
        return None
    return None if (media["media"].get("photo") or {}).get("id") else urlsplit(media["url"]).path


def payload(record, chat_id):
    """The same fields a message captured by an account has, filled from the page; what the page omits is absent."""
    media = record["media"]
    raw = {"_": "Message", "id": record["id"], "peer_id": {"_": "PeerChannel", "channel_id": CHANNEL_BASE - chat_id},
           "post": True, "date": record["sent_at"], "message": record["text"], "entities": record["entities"],
           "views": record["views"], "post_author": record["author"], "fwd_from": record["forward"],
           "reply_markup": record["buttons"], "reactions": record["reactions"], "grouped_id": record["grouped_id"],
           "media": media["media"] if media else None}
    if record["service"]:
        raw.update(message="", entities=[], action={"_": "MessageActionCustomAction", "message": record["text"]})
    raw = {key: value for key, value in raw.items() if value is not None}
    return {"text": "" if record["service"] else record["text"], "sender_id": chat_id, "sender_observation": None,
            "outgoing": False, "reply_to_message_id": record["reply_to"], "grouped_id": record["grouped_id"],
            "sent_at": record["sent_at"], "edited_at": None, "has_media": bool(media) or record["hidden"],
            "reaction_visibility": "rounded totals from the public page; identities are not shown",
            "service_action": "MessageActionCustomAction" if record["service"] else None, "raw": raw,
            "public_page": {"edited_label": record["edited"], "partial": record["partial"],
                            "withheld": record["withheld"],
                            "media": media["type"] if media else None, "mark": media["mark"] if media else UNKNOWN if record["hidden"] else None}}


def compared(value):
    """What an edit can change, without what the page itself changes between two readings: file addresses, counters,
    and link previews."""
    raw, seen = value.get("raw") or {}, value.get("public_page") or {}
    rows = (raw.get("reply_markup") or {}).get("rows") or []
    return {"text": value.get("text") or "", "action": raw.get("action"), "entities": raw.get("entities") or [],
            "buttons": [[(item.get("text"), item.get("url")) for item in row["buttons"]] for row in rows],
            "media": seen.get("mark")}


def unlike(first, second):
    """True for the two records the page gives of one photo: by its ID when posted alone, by its shape in an album.
    When an album shrinks to one photo, the record changes and the photo does not; only the files can be compared."""
    return bool(first and second) and first[0] == second[0] == "photo" and (type(first[1]) is int) != (type(second[1]) is int)


def unsure_photo(before, after):
    old = before.get("public_page")
    return bool(old) and unlike(old.get("mark"), after["public_page"]["mark"])


def recaptioned(before, after, saved, shown):
    """Whether the text differs from a copy saved by an account. The page gives an album's caption to its first item,
    whichever item holds it, so an album is compared as a whole: saved are the captions the journal holds for its
    items, shown is the caption the page gives now."""
    own, text = before.get("text") or "", after["text"]
    if after["public_page"]["withheld"] or own == text:
        return False
    if not after["grouped_id"]:
        return True
    return text not in saved and len(saved) < 2 if text else not shown


def changes(before, after, saved=frozenset(), shown=""):
    """Names of the fields that differ between two readings of one post, empty when nothing was edited."""
    old, new = before.get("public_page"), after["public_page"]
    if not old:
        return ["text"] if recaptioned(before, after, saved, shown) else []
    first, second = compared(json.loads(json.dumps(before))), compared(json.loads(json.dumps(after)))
    found = [] if old["withheld"] or new["withheld"] else [
        key for key in second if first[key] != second[key] and not (
            key == "media" and (UNKNOWN in (first[key], second[key]) or unlike(first[key], second[key])))]
    if new["edited_label"] and not old["edited_label"]:
        found.append("edited_label")
    return found
