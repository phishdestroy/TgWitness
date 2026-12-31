"""Keeps encrypted copies of saved files in a private channel or in Saved Messages of the connected account."""
import asyncio
import hashlib
import sqlite3
import time

from telethon import types, utils
from telethon.errors import RPCError
from telethon.tl import functions

from .. import interactions, replica
from ..scope import STORAGE_CHANNEL as CHANNEL, STORED_FILE
from ..store import utcnow
from ..telegram_client import FLOOD_ERRORS, lane

TITLE = "TgWitness storage"
ABOUT = "Encrypted files of a TgWitness workspace. Do not delete this channel or its messages."
MAX_BYTES = 2000 * 1024**2
PART_KB = 512
SEND_GAP = 3
LONGEST_WAIT = 120
AT_ONCE = 100
GATHERED_FOR = 600
NO_ACCOUNT = "No Telegram account is connected."
NO_CHANNEL = "Create the private channel for files first."
OTHER_ACCOUNT = "The stored files belong to another Telegram account. Connect that account to use them."
NO_ACCESS = "The private channel for files cannot be opened. It was deleted, or the account left it."
MISSING = "This file is no longer in Telegram. If its local copy was removed, it cannot be restored from there."


def account_id(store):
    found = (store.get_setting("account", None) or {}).get("id")
    if not found:
        raise ValueError(NO_ACCOUNT)
    return found


def writable(collector):
    """Read-only, a pause and a frozen account stop uploads. A limit on writing to strangers does not: nobody but the
    account sees these files. For the same reason the evidence goal, which turns off actions in other people's chats,
    does not stop them either."""
    if interactions.read_only(collector.store):
        raise ValueError("This account is read-only. Turn it off on the account page.")
    interactions.check_restriction(collector.store, conversation=True)
    interactions.check_pause(collector)


def waiting(exc):
    return ValueError("Telegram asks to wait " + str(getattr(exc, "seconds", 0) or 60) + " seconds before the next "
                      "upload. Files stay on this disk and the next pass continues.")


CANNOT_CREATE = ("Telegram does not let this account create channels. Choose a cloud drive or S3, or connect an account "
                 "without limits.")
TOO_MANY = "This account already has as many channels as Telegram allows. Leave one or choose another destination."


class NoChannel(ValueError):
    """Telegram refused a new channel; Saved Messages of the account can be used instead."""


async def use_saved_messages(collector):
    """The account's own chat with itself, for accounts that Telegram does not let create channels."""
    store = collector.store
    owner, known = account_id(store), store.get_setting(CHANNEL, None)
    if known and known["account_id"] == owner:
        return known
    if known and store.get_setting("storage", {}).get("backend") == "telegram":
        raise ValueError(OTHER_ACCOUNT)
    with lane("operator"):
        await asyncio.wait_for(collector.restore(), 60)
        writable(collector)
    if account_id(store) != owner:
        raise ValueError(OTHER_ACCOUNT)
    value = {"chat_id": owner, "account_id": owner, "title": "Saved Messages", "saved": True, "created_at": utcnow()}
    with store.transaction():
        store.set_setting(CHANNEL, value)
        store.append("storage.channel_created", value)
    return value


async def create_channel(collector):
    store = collector.store
    owner, known = account_id(store), store.get_setting(CHANNEL, None)
    if known and known["account_id"] == owner:
        return known
    if known and store.get_setting("storage", {}).get("backend") == "telegram":
        raise ValueError(OTHER_ACCOUNT)
    try:
        with lane("operator"):
            await asyncio.wait_for(collector.restore(), 60)
            writable(collector)
            if interactions.restriction(store):
                raise NoChannel(CANNOT_CREATE)
            response = await asyncio.wait_for(collector.client(functions.channels.CreateChannelRequest(
                title=TITLE, about=ABOUT, broadcast=True)), 60)
    except FLOOD_ERRORS as exc:
        raise waiting(exc) from None
    except RPCError as exc:
        interactions.note_restriction(store, exc)
        if type(exc).__name__ in interactions.RESTRICTIONS:
            raise NoChannel(CANNOT_CREATE) from None
        if type(exc).__name__ == "ChannelsTooMuchError":
            raise NoChannel(TOO_MANY) from None
        raise ValueError("Telegram did not create the channel: " + type(exc).__name__ + ".") from None
    created = [chat for chat in response.chats if isinstance(chat, types.Channel) and chat.creator]
    if len(created) != 1:
        raise ValueError("Telegram did not confirm the new channel. Look for “" + TITLE + "” in Telegram before trying again.")
    chat_id = utils.get_peer_id(created[0])
    value = {"chat_id": chat_id, "account_id": owner, "title": TITLE, "created_at": utcnow()}
    with store.transaction():
        store.set_setting(CHANNEL, value)
        # An automatic scope may have noticed the new channel first. Its own files must never be saved again.
        for target in store.targets():
            if target["chat_id"] == chat_id:
                store.set_target(chat_id, target["title"], target["kind"], False)
        store.append("storage.channel_created", value)
    collector.dialog_cache.pop(chat_id, None)
    return value


class Stream:
    """A file for Telethon that passes every part on; Telethon waits for what `write` returns."""

    def __init__(self, sink):
        self.sink = sink

    def write(self, data):
        return self.sink(bytes(data))


def file_title(name):
    """The name of an object in Telegram, which cuts names longer than about 60 characters."""
    return hashlib.sha256(name.encode()).hexdigest()[:40] + ".tgwr"


class TelegramBackend:
    limit = MAX_BYTES
    sent_at = 0

    def __init__(self, collector):
        if collector is None:
            raise ValueError("Files in a Telegram channel can be restored only in the panel, with their account connected.")
        self.collector, self.store, self.entity, self.sent = collector, collector.store, None, None
        self.gathered, self.gathered_at = {}, 0
        self.channel = self.store.get_setting(CHANNEL, None)
        if not self.channel:
            raise ValueError(NO_CHANNEL)
        if self.channel["account_id"] != account_id(self.store):
            raise ValueError(OTHER_ACCOUNT)

    async def open(self):
        """The channel of this workspace; it is used only while the account that created it is connected."""
        if self.entity is None:
            await asyncio.wait_for(self.collector.restore(), 60)
            if account_id(self.store) != self.channel["account_id"]:
                raise ValueError(OTHER_ACCOUNT)
            if self.channel.get("saved"):
                self.entity = types.InputPeerSelf()
                return self.entity
            entity = await self.collector.lookup_entity(self.channel["chat_id"])
            if entity is None:
                async for dialog in self.collector.client.iter_dialogs():
                    if dialog.id == self.channel["chat_id"]:
                        entity = dialog.entity
                        break
            if not isinstance(entity, types.Channel) or getattr(entity, "left", False):
                raise ValueError(NO_ACCESS)
            if entity.username or not entity.creator:
                raise ValueError("The channel for files is not private any more. Make it private in Telegram before using it.")
            self.entity = entity
        return self.entity

    async def telegram(self, work):
        """Runs one step of a transfer; a short wait asked by Telegram is made here, a long one ends the pass."""
        try:
            with lane("background"):
                for attempt in range(3):
                    try:
                        return await work()
                    except FLOOD_ERRORS as exc:
                        if attempt == 2 or exc.seconds > LONGEST_WAIT:
                            raise
                        await asyncio.sleep(exc.seconds + 1)
        except FLOOD_ERRORS as exc:
            raise waiting(exc) from None
        except RPCError as exc:
            interactions.note_restriction(self.store, exc)
            raise ValueError("Telegram refused the transfer: " + type(exc).__name__ + ".") from None

    def database(self):
        path = self.store.root / "storage.sqlite3"
        if replica.filesystem_link(path):
            raise ValueError("Linked storage receipts are not accepted.")
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE IF NOT EXISTS telegram_objects (channel INTEGER, object TEXT, message_id INTEGER NOT NULL, "
                   "PRIMARY KEY(channel, object))")
        return db

    def remember(self, rows):
        db = self.database()
        try:
            with db:
                db.executemany("INSERT OR REPLACE INTO telegram_objects VALUES (?,?,?)",
                               ((self.channel["chat_id"], name, number) for name, number in rows))
        finally:
            db.close()

    def number(self, name):
        db = self.database()
        try:
            row = db.execute("SELECT message_id FROM telegram_objects WHERE channel=? AND object=?",
                             (self.channel["chat_id"], name)).fetchone()
        finally:
            db.close()
        return row and row[0]

    @staticmethod
    def file_name(message):
        document = getattr(getattr(message, "media", None), "document", None)
        return next((item.file_name for item in getattr(document, "attributes", None) or ()
                     if isinstance(item, types.DocumentAttributeFilename)), None)

    async def put(self, name, path):
        size = path.stat().st_size
        if size > self.limit:
            raise ValueError("This file is larger than Telegram accepts. It stays on this disk.")
        short = file_title(name)

        async def work():
            writable(self.collector)
            entity, client = await self.open(), self.collector.client
            uploaded = await client.upload_file(str(path), part_size_kb=PART_KB, file_name=short)
            await asyncio.sleep(max(0, TelegramBackend.sent_at + SEND_GAP - time.monotonic()))
            TelegramBackend.sent_at = time.monotonic()
            return await client.send_file(entity, uploaded, force_document=True, silent=True, file_size=size,
                                          mime_type="application/octet-stream",
                                          attributes=[types.DocumentAttributeFilename(short)])
        message = await self.telegram(work)
        if self.file_name(message) != short:
            raise ValueError("Telegram did not confirm the uploaded file. The local file is kept.")
        self.remember([(short, message.id)])
        self.sent = (short, message.media.document)

    async def gather(self, names):
        """Asks for the messages with these files in one request instead of one for each file."""
        numbers = [number for number in (self.number(file_title(name)) for name in names) if number]

        async def work():
            return await self.collector.client.get_messages(await self.open(), ids=numbers)
        found = await self.telegram(work) if numbers else []
        self.gathered = {self.file_name(message): message for message in found if self.file_name(message)}
        self.gathered_at = time.monotonic()

    async def find(self, name):
        """The message with this file. Without the local list of messages, for example after a recovery, the files in
        the chat itself are read once and the list is written again."""
        short, entity = file_title(name), await self.open()
        message = self.gathered.pop(short, None)
        if message and time.monotonic() - self.gathered_at < GATHERED_FOR:
            return message
        if number := self.number(short):
            message = await self.collector.client.get_messages(entity, ids=number)
            if self.file_name(message) == short:
                return message
        found, rows = None, []
        async for message in self.collector.client.iter_messages(entity, filter=types.InputMessagesFilterDocument()):
            known = self.file_name(message)
            if not STORED_FILE.fullmatch(known or ""):
                continue
            rows.append((known, message.id))
            if known == short:
                found = message
        self.remember(rows)
        if found is None:
            raise ValueError(MISSING)
        return found

    async def get(self, name, sink):
        async def work():
            message = await self.find(name)
            return message.media.document
        # Reading back right after sending needs no search: Telegram named the document in its answer.
        sent, self.sent = self.sent, None
        document = sent[1] if sent and sent[0] == file_title(name) else await self.telegram(work)

        async def download():
            # Attachments come over connections that stay open; one of its own for every file costs 20 seconds.
            await self.collector.client.download_media(document, file=Stream(sink))
        # A second try would send the first bytes twice, so a wait during the download ends this file.
        try:
            with lane("background"):
                await download()
        except FLOOD_ERRORS as exc:
            raise waiting(exc) from None
        except RPCError as exc:
            raise ValueError("Telegram refused the transfer: " + type(exc).__name__ + ".") from None
