import base64
import csv
import hashlib
import io
import json
import re
import uuid
import warnings
from datetime import datetime, timezone
from urllib.parse import urlsplit

from . import crypto_ids, keyboard

NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/phishdestroy/TgWitness#indicators")
MAX_INDICATORS = 20000
MAX_REFS = 50
KINDS = ("url", "domain", "wallet", "telegram", "telegram-invite", "email", "phone", "image", "transaction",
         "payment-uri")
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
BASE58_CHAINS = {0x00: "Bitcoin", 0x05: "Bitcoin", 0x30: "Litecoin", 0x32: "Litecoin", 0x1E: "Dogecoin",
                 0x41: "TRON"}
BECH32_CHAINS = {"bc": "Bitcoin", "ltc": "Litecoin"}
EVM_TEXT = "EVM (Ethereum, BNB Chain, Polygon…)"
CHAIN_IDS = {"Bitcoin": "bitcoin", "Litecoin": "litecoin", "Dogecoin": "dogecoin", "TRON": "tron", "Solana": "solana",
             "TON": "ton", "XRP Ledger": "xrp", "XRP": "xrp", "EVM": "evm", EVM_TEXT: "evm",
             **{chain: "evm:" + number for number, chain in crypto_ids.EVM_CHAIN_IDS.items()}}
CHAIN_BASIS = {"bech32": "bech32 prefix and checksum", "base58": "Base58Check version byte and checksum",
               "solana": "address shape only: a 32-byte Base58 key", "evm": "address shape only: the EVM network is not stated",
               "ton": "TON address checksum", "ton_raw": "raw TON address form", "xrp": "XRP Ledger address checksum",
               "uri": "payment link scheme", "uri_chain": "chain ID in the payment link",
               "stated": "chain recorded with the indicator", "unknown": "not determined"}
CHAINED = ("wallet", "transaction", "payment-uri")
TELEGRAM_HOSTS = ("t.me", "telegram.me", "telegram.dog")
TELEGRAM_PATHS = ("joinchat", "addstickers", "addemoji", "share", "proxy", "socks", "setlanguage", "login",
                  "iv", "s", "c", "contact", "boost", "giftcode", "addlist", "m", "bg", "addtheme")
FILE_ENDINGS = {"txt", "jpg", "jpeg", "png", "gif", "pdf", "doc", "docx", "xls", "xlsx", "csv", "json", "html", "htm",
                "js", "py", "exe", "dll", "apk", "ipa", "php", "mp4", "mp3", "webp", "svg", "log", "md", "ini", "cfg",
                "bat", "sh", "jar", "rar", "7z", "tar", "gz", "heic", "webm", "ogg", "wav", "tgs"}
TRAILING = ".,;:!?)]}>'\"»”’…"
URL = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>\"'`«»“”‘’]+")
HOST = re.compile(r"(?i)(?<![\w@./-])((?:[a-z0-9¡-￿](?:[a-z0-9¡-￿-]{0,61}[a-z0-9¡-￿])?\.)+"
                  r"(?:[a-z¡-￿]{2,24}|xn--[a-z0-9-]{2,59}))(/[^\s<>\"'`«»“”‘’]*)?")
EMAIL = re.compile(r"(?i)(?<![\w.+-])[a-z0-9._%+-]+@(?:[a-z0-9-]+\.)+[a-z]{2,24}\b")
USERNAME = re.compile(r"(?<![\w@/.])@([A-Za-z][A-Za-z0-9_]{3,31})\b")
PHONE = re.compile(r"(?<![\w+])\+\d[\d\s().-]{6,20}\d")
BASE58_WORD = re.compile(r"(?<![A-Za-z0-9])[1-9A-HJ-NP-Za-km-z]{25,44}(?![A-Za-z0-9])")
BECH32_WORD = re.compile(r"(?i)(?<![A-Za-z0-9])(?:bc|ltc)1[ac-hj-np-z02-9]{8,87}(?![A-Za-z0-9])")
EVM = re.compile(r"(?<![A-Za-z0-9])0x[0-9a-fA-F]{40}(?![A-Za-z0-9])")
WORD = re.compile(r"\S+")
# An address in a link to an explorer or a wallet stands after a slash; the checksum rules out other text.
TON = re.compile(r"(?<![A-Za-z0-9_+-])[EUk0]Q[A-Za-z0-9_+/-]{46}(?![A-Za-z0-9_+-])")
TON_RAW = re.compile(r"(?<![\w:-])(?:0|-1):[0-9a-fA-F]{64}(?![0-9a-fA-F])")

IMAGE_PIXELS = 40_000_000
IMAGE_BYTES = 64 * 1024**2


def b58decode(text):
    number = 0
    for char in text:
        number = number * 58 + B58.index(char)
    body = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    return b"\0" * (len(text) - len(text.lstrip("1"))) + body


def base58check_chain(text):
    try:
        data = b58decode(text)
    except ValueError:
        return None
    if len(data) != 25 or hashlib.sha256(hashlib.sha256(data[:-4]).digest()).digest()[:4] != data[-4:]:
        return None
    return BASE58_CHAINS.get(data[0])


def bech32_valid(text):
    text = text.lower()
    hrp, _, data = text.rpartition("1")
    if not hrp or len(data) < 6 or any(c not in BECH32 for c in data):
        return False
    values = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp] + [BECH32.index(c) for c in data]
    check = 1
    for value in values:
        top = check >> 25
        check = (check & 0x1FFFFFF) << 5 ^ value
        for bit, generator in enumerate((0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)):
            if top >> bit & 1:
                check ^= generator
    return check in (1, 0x2BC830A3)


def crc16(data):
    value = 0
    for byte in data:
        value ^= byte << 8
        for _ in range(8):
            value = (value << 1 ^ 0x1021 if value & 0x8000 else value << 1) & 0xFFFF
    return value


def ton_valid(text):
    try:
        data = base64.b64decode(text.replace("-", "+").replace("_", "/"), validate=True)
    except ValueError:
        return False
    return len(data) == 36 and crc16(data[:34]).to_bytes(2, "big") == data[34:]


def by_word(pattern, text, longest=1024):
    for word in WORD.finditer(text):
        if word.end() - word.start() <= longest:
            yield from pattern.finditer(text, word.start(), word.end())


def image_hash(path):
    try:
        from PIL import Image
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as picture:
                if picture.width * picture.height > IMAGE_PIXELS:
                    return None
                picture.draft("L", (64, 64))
                small = picture.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
                pixels = list(small.tobytes())
    except Exception:
        return None
    bits = [pixels[row * 9 + column] > pixels[row * 9 + column + 1] for row in range(8) for column in range(8)]
    return "%016x" % int("".join("1" if b else "0" for b in bits), 2)


def strip(value):
    while value and value[-1] in TRAILING:
        if value[-1] == ")" and value.count("(") >= value.count(")"):
            break
        value = value[:-1]
    return value


def host_of(url):
    try:
        host = urlsplit(url if "://" in url else "http://" + url).hostname or ""
    except ValueError:
        return ""
    return host.rstrip(".").lower()


def defang(kind, value):
    if kind == "url":
        scheme, sep, rest = value.partition("://")
        host_end = len(rest.split("/", 1)[0])
        rest = rest[:host_end].replace(".", "[.]") + rest[host_end:]
        return (scheme.replace("http", "hxxp") + "[://]" + rest) if sep else rest
    if kind == "domain":
        return value.replace(".", "[.]")
    if kind == "email":
        name, _, host = value.partition("@")
        return name + "[@]" + host.replace(".", "[.]")
    if kind == "telegram-invite":
        return defang("url", value)
    return value


def chain_id(chain):
    if not chain:
        return "unknown"
    return CHAIN_IDS.get(chain) or "other:" + (re.sub(r"[^a-z0-9]+", "-", str(chain).lower()).strip("-") or "unnamed")


def identity(kind, value, extra):
    if kind == "wallet":
        return "wallet:" + chain_id(extra.get("chain")) + ":" + crypto_ids.normalise(value, extra.get("chain"))
    if kind == "transaction":
        return "transaction:" + chain_id(extra.get("chain")) + ":" + value.lower()
    return kind + ":" + (value.lower() if kind in ("domain", "email", "telegram") else value)


class Indicators:
    def __init__(self):
        self.found, self.dropped, self.noted = {}, 0, None

    def note(self, kind, value, source, ref, at, **extra):
        if self.noted is not None:
            self.noted.add((kind, value))
        if kind in CHAINED:
            extra["chain_id"] = chain_id(extra.get("chain"))
            extra.setdefault("chain_basis", CHAIN_BASIS["stated" if extra.get("chain") else "unknown"])
        key = identity(kind, value, extra)
        item = self.found.get(key)
        if item is None:
            if len(self.found) >= MAX_INDICATORS:
                self.dropped += 1
                return
            item = self.found[key] = {"kind": kind, "value": value, **extra, "identity": key, "count": 0,
                                      "first_seen": at, "last_seen": at, "sources": [], "refs": []}
        item["count"] += 1
        if at and (not item["first_seen"] or at < item["first_seen"]):
            item["first_seen"] = at
        if at and (not item["last_seen"] or at > item["last_seen"]):
            item["last_seen"] = at
        if source not in item["sources"]:
            item["sources"].append(source)
        if ref and ref not in item["refs"] and len(item["refs"]) < MAX_REFS:
            item["refs"].append(ref)

    def link(self, url, source, ref, at):
        url = strip(url.strip())
        if not url:
            return
        if not re.match(r"(?i)https?://", url):
            url = "http://" + url
        host = host_of(url)
        if not host:
            return
        if host in TELEGRAM_HOSTS:
            self.telegram_link(url, source, ref, at)
        self.note("url", url, source, ref, at)
        self.domain(host, source, ref, at)

    def domain(self, host, source, ref, at):
        host = host.rstrip(".").lower()
        if host in TELEGRAM_HOSTS:
            return
        try:
            ascii_host = host.encode("idna").decode("ascii")
        except UnicodeError:
            ascii_host = host
        extra = {"punycode": ascii_host} if ascii_host != host else {}
        self.note("domain", host, source, ref, at, **extra)

    def telegram_link(self, url, source, ref, at):
        path = [p for p in (urlsplit(url).path or "").split("/") if p]
        if not path:
            return
        if path[0].startswith("+") or path[0] == "joinchat":
            self.note("telegram-invite", url, source, ref, at)
        elif path[0] not in TELEGRAM_PATHS and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", path[0]):
            self.note("telegram", "@" + path[0], source, ref, at)
        elif path[0] == "s" and len(path) > 1 and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", path[1]):
            self.note("telegram", "@" + path[1], source, ref, at)

    def text(self, text, source, ref, at):
        if not isinstance(text, str) or not text:
            return
        taken = []
        for match in URL.finditer(text):
            self.link(match.group(0), source, ref, at)
            taken.append(match.span())
        for match in by_word(EMAIL, text):
            self.note("email", match.group(0).lower(), source, ref, at)
            self.domain(match.group(0).split("@", 1)[1], source, ref, at)
            taken.append(match.span())
        inside = lambda span: any(a <= span[0] and span[1] <= b for a, b in taken)
        for match in by_word(HOST, text):
            if inside(match.span()):
                continue
            host, path = match.group(1).lower(), match.group(2) or ""
            if host.rsplit(".", 1)[-1] in FILE_ENDINGS and not path:
                continue
            if host in TELEGRAM_HOSTS and path:
                self.telegram_link("https://" + host + strip(path), source, ref, at)
            self.domain(host, source, ref, at)
        for match in USERNAME.finditer(text):
            self.note("telegram", "@" + match.group(1), source, ref, at)
        for match in PHONE.finditer(text):
            digits = re.sub(r"\D", "", match.group(0))
            if 8 <= len(digits) <= 15:
                self.note("phone", "+" + digits, source, ref, at)
        self.wallets(text, source, ref, at)

    def wallets(self, text, source, ref, at):
        for match in BECH32_WORD.finditer(text):
            if bech32_valid(match.group(0)):
                address = match.group(0).lower()
                self.note("wallet", address, source, ref, at, chain=BECH32_CHAINS[address.split("1", 1)[0]],
                          checksum="valid", chain_basis=CHAIN_BASIS["bech32"])
        for match in BASE58_WORD.finditer(text):
            word = match.group(0)
            chain = base58check_chain(word) if len(word) <= 35 else None
            if chain:
                self.note("wallet", word, source, ref, at, chain=chain, checksum="valid", chain_basis=CHAIN_BASIS["base58"])
            elif len(word) >= 32 and not word.startswith("T") and len(b58decode(word)) == 32 \
                    and re.search(r"\d", word) and re.search(r"[a-z]", word) and re.search(r"[A-Z]", word):
                self.note("wallet", word, source, ref, at, chain="Solana", checksum="none",
                          chain_basis=CHAIN_BASIS["solana"])
        for match in EVM.finditer(text):
            address = match.group(0)
            checksum = crypto_ids.evm_checksum(address)
            if checksum == "failed":
                continue
            self.note("wallet", address, source, ref, at, chain=EVM_TEXT,
                      checksum=checksum, normalized=address.lower(), chain_basis=CHAIN_BASIS["evm"],
                      chain_note="The same address exists on every EVM network; the chain follows from the context.")
        for match in TON.finditer(text):
            if ton_valid(match.group(0)):
                self.note("wallet", match.group(0), source, ref, at, chain="TON", checksum="valid",
                          normalized=crypto_ids.normalise(match.group(0), "TON"), chain_basis=CHAIN_BASIS["ton"],
                          chain_note="One TON account has several spellings; the raw form identifies it.")
        for match in TON_RAW.finditer(text):
            self.note("wallet", match.group(0).lower(), source, ref, at, chain="TON", checksum="none",
                      normalized=crypto_ids.normalise(match.group(0), "TON"), chain_basis=CHAIN_BASIS["ton_raw"])
        for match in crypto_ids.XRP_WORD.finditer(text):
            if crypto_ids.xrp_valid(match.group(0)):
                self.note("wallet", match.group(0), source, ref, at, chain="XRP Ledger", checksum="valid",
                          chain_basis=CHAIN_BASIS["xrp"],
                          chain_note="Exchange deposits on the XRP Ledger also need the destination tag.")
        for item in crypto_ids.transactions(text):
            self.note("transaction", item["value"], source, ref, at,
                      chain_basis=CHAIN_BASIS["evm" if item.get("chain") else "unknown"],
                      **{key: item[key] for key in ("chain", "form", "explorer", "note") if item.get(key)})
        for item in crypto_ids.payment_uris(text):
            basis = CHAIN_BASIS["uri_chain" if item.get("chain") in crypto_ids.EVM_CHAIN_IDS.values() else "uri"]
            self.note("payment-uri", item["uri"], source, ref, at, chain_basis=basis,
                      **{key: item[key] for key in ("chain", "address", "amount", "token", "token_contract", "label")
                         if item.get(key)})
            if item.get("address") and len(item["address"]) >= 20:
                self.note("wallet", item["address"], source, ref, at, chain=item.get("chain"), checksum="from payment link",
                          chain_basis=basis, chain_note="Taken from a payment link in the message.",
                          **({"normalized": crypto_ids.normalise(item["address"], "TON")}
                             if item.get("chain") == "TON" and ton_valid(item["address"]) else {}))

    def image(self, sha256, path, ref, at):
        try:
            if path.is_symlink():
                return None
            with path.open("rb") as stream:
                data = stream.read(IMAGE_BYTES + 1)
        except OSError:
            return None
        if len(data) > IMAGE_BYTES or hashlib.sha256(data).hexdigest() != sha256:
            return None
        dhash = image_hash(io.BytesIO(data))
        if dhash:
            self.note("image", sha256, "attachment", ref, at, dhash=dhash)
        return dhash

    def message(self, text, details, ref, at):
        """Note everything in one message and return its (kind, value) pairs."""
        self.noted = set()
        self.text(text, "text", ref, at)
        details = details if isinstance(details, dict) else {}
        for entity in details.get("text_entities") or []:
            kind, shown = entity.get("type"), entity.get("text") or ""
            if kind == "text_link" and entity.get("href"):
                self.link(entity["href"], "hidden link", ref, at)
            elif kind == "phone":
                digits = re.sub(r"\D", "", shown)
                if 7 <= len(digits) <= 15:
                    self.note("phone", ("+" if shown.strip().startswith("+") else "") + digits, "text", ref, at)
            elif kind == "bank_card":
                continue
        for field, value in keyboard.texts(details.get("buttons")):
            if field == "url":
                self.link(value, "button", ref, at)
            else:
                self.text(value, "button " + field, ref, at)
        preview = (details.get("media_info") or {}).get("url")
        if isinstance(preview, str):
            self.link(preview, "link preview", ref, at)
        noted, self.noted = self.noted, None
        return noted

    def result(self):
        items = sorted(self.found.values(), key=lambda i: (KINDS.index(i["kind"]), i["first_seen"] or "", i["value"],
                                                           i["identity"]))
        return {"items": items, "total": len(items), "not_listed": self.dropped}


CSV_COLUMNS = ("kind", "value", "defanged", "chain", "checksum", "dhash", "count", "first_seen", "last_seen", "sources",
               "messages", "chain_id", "chain_basis", "identity", "evidence_refs")


def item_identity(item):
    return item.get("identity") or identity(item["kind"], item["value"], item)


def portable_refs(item, context):
    journal, signer = (context or {}).get("journal_identity"), (context or {}).get("fingerprint")
    if not journal or not signer:
        return []
    from .verify import evidence_ref, ref_text as reference_text
    found = []
    for ref in item.get("refs") or []:
        if type(ref.get("seq")) is not int or not isinstance(ref.get("hash"), str):
            continue
        event = {"seq": ref["seq"], "hash": ref["hash"], "chat_id": ref["chat"] if type(ref.get("chat")) is int else None,
                 "message_id": ref.get("message"), "kind": ref.get("record_kind") or ""}
        found.append(reference_text(evidence_ref(journal, signer, event)))
    return found


def provenance(item, context=None):
    return {"identity": item_identity(item), "kind": item["kind"], "chain_id": item.get("chain_id"),
            "chain_basis": item.get("chain_basis"), "count": int(item.get("count") or 0),
            "first_seen": stix_time(item.get("first_seen")), "last_seen": stix_time(item.get("last_seen")),
            "sources": list(item.get("sources") or []), "records": [ref_text(r) for r in item.get("refs") or []],
            "evidence_refs": portable_refs(item, context), "references_listed": len(item.get("refs") or []),
            "reference_limit": MAX_REFS}


def csv_bytes(items, context=None):
    from .evidence import safe_cell
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    for item in items:
        found = provenance(item, context)
        row = {**item, "defanged": defang(item["kind"], item["value"]), "sources": "; ".join(found["sources"]),
               "messages": " ".join(found["records"]), "identity": found["identity"],
               "evidence_refs": " ".join(found["evidence_refs"]),
               "first_seen": found["first_seen"] or item.get("first_seen"),
               "last_seen": found["last_seen"] or item.get("last_seen")}
        writer.writerow([safe_cell(row.get(c)) for c in CSV_COLUMNS])
    return b"\xef\xbb\xbf" + out.getvalue().encode("utf-8")


def ref_text(ref):
    text = "message " + str(ref.get("message")) if ref.get("message") is not None else ""
    if ref.get("chat") is not None:
        text = "chat " + str(ref["chat"]) + (":" + text if text else "")
    return text + (" (#" + str(ref["seq"]) + ")" if ref.get("seq") is not None else "")


def stix_value(value):
    return value.replace("\\", "\\\\").replace("'", "\\'")


def stix_pattern(item):
    value = stix_value(item["value"])
    if item["kind"] in ("url", "telegram-invite"):
        return "[url:value = '" + value + "']"
    if item["kind"] == "domain":
        return "[domain-name:value = '" + stix_value(item.get("punycode") or item["value"]) + "']"
    if item["kind"] == "email":
        return "[email-addr:value = '" + value + "']"
    if item["kind"] == "telegram":
        return "[user-account:account_type = 'telegram' AND user-account:account_login = '" + value[1:] + "']"
    if item["kind"] == "phone":
        return "[x-phone-number:value = '" + value + "']"
    if item["kind"] == "image":
        return "[file:hashes.'SHA-256' = '" + value + "']"
    chain = stix_value(item.get("chain_id") or chain_id(item.get("chain")))
    if item["kind"] == "transaction":
        return "[x-cryptocurrency-transaction:hash = '" + value + "' AND x-cryptocurrency-transaction:chain = '" \
            + chain + "']"
    if item["kind"] == "payment-uri":
        return "[url:value = '" + value + "']"
    address = stix_value(crypto_ids.normalise(item["value"], item.get("chain")))
    return "[x-cryptocurrency-wallet:address = '" + address + "' AND x-cryptocurrency-wallet:chain = '" + chain + "']"


def item_id(item):
    if item["kind"] in ("wallet", "transaction"):
        return str(uuid.uuid5(NAMESPACE, item_identity(item)))
    return str(uuid.uuid5(NAMESPACE, item["kind"] + ":" + item["value"]))


def chain_text(item):
    if item["kind"] not in CHAINED:
        return ""
    return ((item.get("chain") or "Unknown chain") + " [" + (item.get("chain_id") or chain_id(item.get("chain"))) + "; "
            + (item.get("chain_basis") or CHAIN_BASIS["unknown"]) + "]")


def sample_text(listed, not_listed):
    return ("Indicators listed: " + str(listed) + ". Not listed because of the limit of " + str(MAX_INDICATORS) + ": "
            + str(not_listed) + ". Each indicator lists up to " + str(MAX_REFS) + " record references.")


def stix_time(value):
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    moment = moment.astimezone(timezone.utc) if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (moment.microsecond // 1000)


def stix_bundle(items, context):
    created, case = stix_time(context["created_at"]), context.get("case") or {}
    who = case.get("organization") or "TgWitness workspace " + context["fingerprint"][:16]
    identity = {"type": "identity", "spec_version": "2.1", "id": "identity--" + str(uuid.uuid5(NAMESPACE, who)),
                "created": created, "modified": created, "name": who, "identity_class": "organization"}
    indicators = []
    for item in items:
        found = provenance(item, context)
        indicator = {"type": "indicator", "spec_version": "2.1", "id": "indicator--" + item_id(item), "created": created,
                     "modified": created, "created_by_ref": identity["id"],
                     "name": ((item.get("chain") or "Unknown chain") + " address " if item["kind"] == "wallet"
                              else item["kind"] + " ") + item["value"],
                     "description": "Seen " + str(found["count"]) + " time(s) in Telegram messages recorded by TgWitness ("
                                    + ", ".join(found["sources"]) + "); first " + str(found["first_seen"] or item["first_seen"])
                                    + ", last " + str(found["last_seen"] or item["last_seen"]) + "."
                                    + (" Chain: " + chain_text(item) + "." if item["kind"] in CHAINED else "")
                                    + (" Perceptual hash (dHash, 64 bits): " + item["dhash"] + "." if item.get("dhash") else "")
                                    + " Not assessed: analyst review needed.",
                     "indicator_types": ["unknown"], "pattern": stix_pattern(item), "pattern_type": "stix",
                     "valid_from": found["first_seen"] or created,
                     **{"x_tgwitness_" + key: found[key] for key in ("identity", "kind", "count", "first_seen", "last_seen",
                                                                      "sources", "records", "references_listed",
                                                                      "reference_limit")}}
        if item["kind"] in CHAINED:
            indicator.update(x_tgwitness_chain_id=found["chain_id"], x_tgwitness_chain_basis=found["chain_basis"])
        references = [{"source_name": "tgwitness", "external_id": ref} for ref in found["evidence_refs"]] \
            or [{"source_name": "tgwitness", "description": text} for text in found["records"] if text]
        if references:
            indicator["external_references"] = references
        indicators.append({key: value for key, value in indicator.items() if value not in (None, [], "")})
    from . import evidence_graph
    graph = evidence_graph.stix_objects(context.get("graph"), identity["id"], created)
    objects = [identity] + indicators + graph
    if indicators or graph:
        report = {"type": "report", "spec_version": "2.1", "id": "report--" + context["report_id"], "created": created,
                  "modified": created, "created_by_ref": identity["id"],
                  "name": case.get("title") or "TgWitness indicators", "published": created,
                  "report_types": ["observed-data"], "object_refs": [i["id"] for i in indicators + graph],
                  "description": "Indicators found in Telegram messages of a signed TgWitness export (report "
                                 + context["report_id"] + ", key " + context["fingerprint"] + "). "
                                 + sample_text(len(items), context.get("indicators_not_listed", 0))
                                 + (" " + context["graph"]["sample"]["statement"] if graph else ""),
                  "x_tgwitness_indicator_sample": {"listed": len(items),
                                                   "not_listed": context.get("indicators_not_listed", 0),
                                                   "limit": MAX_INDICATORS, "references_per_indicator": MAX_REFS}}
        if case.get("id"):
            report["external_references"] = [{"source_name": "case", "external_id": case["id"]}]
        objects.append(report)
    return {"type": "bundle", "id": "bundle--" + context["report_id"], "objects": objects}


MISP_TYPES = {"url": ("url", "Network activity"), "telegram-invite": ("url", "Network activity"),
              "domain": ("domain", "Network activity"), "email": ("email", "Social network"),
              "phone": ("phone-number", "Person"), "telegram": ("text", "Social network"),
              "image": ("sha256", "External analysis"), "transaction": ("text", "Financial fraud"),
              "payment-uri": ("text", "Financial fraud")}


def misp_event(items, context):
    case = context.get("case") or {}
    attributes = []
    for item in items:
        found = provenance(item, context)
        if item["kind"] == "wallet":
            kind, category = ("btc" if found["chain_id"] == "bitcoin" else "text"), "Financial fraud"
        else:
            kind, category = MISP_TYPES[item["kind"]]
        value = item.get("punycode") or item["value"] if item["kind"] == "domain" else item["value"]
        tags = [{"name": "tgwitness:identity=\"" + found["identity"] + "\""}, {"name": "tgwitness:kind=\"" + item["kind"] + "\""}]
        if item["kind"] in CHAINED:
            tags.append({"name": "tgwitness:chain-id=\"" + found["chain_id"] + "\""})
        attribute = {"uuid": item_id(item), "type": kind, "category": category, "value": value, "to_ids": False,
                     "comment": ((chain_text(item) + " address; " if item["kind"] == "wallet" else "")
                                 + (chain_text(item) + " transaction hash; " if item["kind"] == "transaction" else "")
                                 + ("payment link, " + chain_text(item) + "; " if item["kind"] == "payment-uri" else "")
                                 + ("Telegram username; " if item["kind"] == "telegram" else "")
                                 + ("image, dHash " + item["dhash"] + "; " if item.get("dhash") else "")
                                 + "seen " + str(found["count"]) + " time(s): " + ", ".join(found["sources"])
                                 + "; identity " + found["identity"]
                                 + ("; records: " + " ".join(found["records"]) if found["records"] else "")
                                 + ("; references: " + " ".join(found["evidence_refs"]) if found["evidence_refs"] else "")),
                     "Tag": tags}
        for key in ("first_seen", "last_seen"):
            if found[key]:
                attribute[key] = found[key]
        attributes.append(attribute)
    from . import evidence_graph
    graph = evidence_graph.misp_objects(context.get("graph"))
    sample = sample_text(len(items), context.get("indicators_not_listed", 0)) \
        + (" " + context["graph"]["sample"]["statement"] if graph else "")
    attributes.append({"uuid": str(uuid.uuid5(NAMESPACE, context["report_id"] + ":sample")), "type": "comment",
                       "category": "Other", "value": sample, "to_ids": False, "comment": "Sample limits of this export"})
    info = (case.get("title") or "TgWitness indicators") + (" (" + case["id"] + ")" if case.get("id") else "")
    event = {"uuid": context["report_id"], "info": info, "date": context["created_at"][:10],
             "threat_level_id": "4", "analysis": "0", "distribution": "0", "published": False, "Attribute": attributes}
    if graph:
        event["Object"] = graph
    return {"Event": event}


def files(result, context):
    items = result["items"]
    edges = (context.get("graph") or {}).get("edges")
    if not items and not edges:
        return []
    context = {**context, "indicators_not_listed": result.get("not_listed", 0)}
    dump = lambda value: (json.dumps(value, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    listed = [("indicators.csv", csv_bytes(items, context))] if items else []
    return listed + [("indicators.stix.json", dump(stix_bundle(items, context))),
                     ("indicators.misp.json", dump(misp_event(items, context)))]
