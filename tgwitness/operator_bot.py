import asyncio
import json
import logging
import re
import secrets
import shutil
import time
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import alerts, i18n, netclient, watchlists
from .public_channels import NewChannel
from .store import utcnow
from .workers import complete_in_thread

LOG = logging.getLogger(__name__)
CURSOR, WORDS = "operator_bot_cursor", "operator_bot"
PAIRING_SECONDS, NOTICE_SECONDS, REPEAT_SECONDS, NOTICE_ROWS = 900, 10, 3600, 2000
LOW_BYTES, ENOUGH_BYTES = 2 * 1024 ** 3, 3 * 1024 ** 3
SHOWN, EXCERPT = 8, 200
LOSSES = ("message.deleted", "message.missing_on_recheck")
# A timestamp service that did not answer is asked again by itself, so it is no reason to disturb anyone at once
PROBLEMS = tuple(kind for kind in alerts.PROBLEM_KINDS if kind not in ("anchor.completed", "storage.ok"))
TEXTS = {
    "en": {
        "connected": "Connected. I will write when something needs your attention. Everything else is behind the buttons.",
        "help": "What to do?", "on": "Recording: on", "paused": "Recording: paused",
        "off": "Recording: stopped", "lost": "Recording: stopped, Telegram ended the sign-in",
        "messages": "Messages saved", "files": "Files", "space": "Free space",
        "status": "Status", "today": "Last 24 hours", "pause": "Pause recording", "resume": "Resume recording",
        "words": "Words", "channel": "Follow a channel", "evidence": "Collect evidence", "alerts_on": "Messages: on",
        "alerts_off": "Messages: off", "back": "Back", "add_word": "Add a word",
        "day": "Last 24 hours", "day_deleted": "Deleted", "day_edited": "Edited", "day_timer": "By the chat timer",
        "day_words": "Words found", "day_none": "Nothing was deleted or edited.",
        "read": "The texts are in the panel: Chats.",
        "no_words": "No words are tracked yet.", "tracked": "Tracked words:",
        "ask_word": "Send the word as an answer to this message. A star finds any ending: refund*",
        "ask_channel": "Send the link to a public channel as an answer to this message, for example t.me/durov. "
                       "No Telegram account is used for it.",
        "word_added": "Added. Saved messages were searched too, matches: {n}",
        "channel_added": "The channel is followed: {title}", "choose": "Which chat? The package stays on your server.",
        "no_chats": "No chat has saved messages yet.", "preparing": "Preparing the evidence: {title}",
        "prepared": "Ready: {title}, {size}\nSHA-256 {sha}\nDownload it in the panel: Exports, Prepared exports.",
        "failed": "It did not work: {reason}", "done_pause": "The recording is paused.",
        "done_resume": "The recording is on again.", "starting": "The recording is starting.",
        "note_stopped": "The recording stopped.",
        "note_deleted": "{chat}: {n} deleted", "note_word": "{word} was found in {chat}: {n}",
        "note_space": "Little space is left on the server: {size}. When it runs out, the recording stops.",
        "none": "—",
    },
    "ru": {
        "connected": "Подключено. Напишу, когда что-то потребует внимания. Остальное — по кнопкам.",
        "help": "Что сделать?", "on": "Запись: идёт", "paused": "Запись: на паузе",
        "off": "Запись: не идёт", "lost": "Запись: не идёт, Telegram завершил вход",
        "messages": "Сохранено сообщений", "files": "Файлов", "space": "Свободно места",
        "status": "Состояние", "today": "За сутки", "pause": "Поставить на паузу", "resume": "Продолжить запись",
        "words": "Слова", "channel": "Следить за каналом", "evidence": "Собрать доказательства",
        "alerts_on": "Уведомления: включены", "alerts_off": "Уведомления: выключены", "back": "Назад",
        "add_word": "Добавить слово",
        "day": "За последние сутки", "day_deleted": "Удалено", "day_edited": "Изменено", "day_timer": "По таймеру чата",
        "day_words": "Найдено слов", "day_none": "Ничего не удаляли и не меняли.",
        "read": "Тексты — в панели, в разделе «Чаты».",
        "no_words": "Слов для отслеживания пока нет.", "tracked": "Отслеживаемые слова:",
        "ask_word": "Пришлите слово ответом на это сообщение. Звёздочка ищет любое окончание: дрейн*",
        "ask_channel": "Пришлите ссылку на публичный канал ответом на это сообщение, например t.me/durov. "
                       "Аккаунт Telegram для этого не нужен.",
        "word_added": "Добавлено. Сохранённые сообщения тоже проверены, совпадений: {n}",
        "channel_added": "Слежу за каналом: {title}", "choose": "Какой чат? Архив останется на вашем сервере.",
        "no_chats": "Сохранённых чатов пока нет.", "preparing": "Собираю доказательства: {title}",
        "prepared": "Готово: {title}, {size}\nSHA-256 {sha}\nСкачать можно в панели: «Экспорт», «Готовые экспорты».",
        "failed": "Не получилось: {reason}", "done_pause": "Запись на паузе.", "done_resume": "Запись снова идёт.",
        "starting": "Запись запускается.",
        "note_stopped": "Запись остановилась.",
        "note_deleted": "{chat}: удалено {n}", "note_word": "{word} — найдено в «{chat}»: {n}",
        "note_space": "На сервере мало места: {size}. Когда оно кончится, запись остановится.",
        "none": "—",
    },
}


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    chat_id: str = Field(default="", pattern=r"^$|^-?\d{1,20}$")
    user_ids: list[int] = Field(default_factory=list, max_length=20)
    commands: Literal["status", "manage"] = "status"
    alerts: bool = False
    deletions: bool = False
    include_text: bool = False
    language: Literal["en", "ru"] = "en"


def word_entry(word):
    """A star at the end finds every ending of the word; a name with @ is looked for as a Telegram name."""
    if re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{3,31}", word):
        return watchlists.Entry(kind="username", value=word, note=word)
    if len(word) > 3 and word.endswith("*"):
        return watchlists.Entry(kind="regex", value=r"(?<!\w)" + re.escape(word[:-1]) + r"\w*", note=word)
    return watchlists.Entry(value=word, note=word)


class OperatorBot:
    def __init__(self, state):
        self.state = state
        self.started = int(time.time())
        self.cooldown, self.waiting, self.told = {}, {}, {}
        self.pairing, self.low, self.tasks = None, False, set()

    @property
    def settings(self):
        return Settings.model_validate(self.state.store.get_setting("operator_bot", {})).model_dump()

    @property
    def token(self):
        return self.state.vault.read("operator_bot").get("token", "")

    def public(self):
        return {"settings": self.settings, "has_token": bool(self.token), "connection": self.connection(),
                "last": self.state.store.get_setting("operator_bot_last")}

    async def call(self, method, payload, token=None):
        token = token or self.token
        if not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,200}", token):
            raise ValueError("Save a valid bot token from BotFather.")
        _, _, data = await netclient.request("POST", "https://api.telegram.org/bot" + token + "/" + method,
            self.state.collector.outside_route(), {"Content-Type": "application/json"}, json.dumps(payload).encode(),
            timeout=35, limit=512 * 1024)
        answer = json.loads(data)
        if not answer.get("ok"):
            raise ValueError("Telegram refused the bot request. Check its token and permissions.")
        return answer.get("result")

    # Connecting: the person pastes the token and presses Start, no numbers to look up --------------------------------

    def connection(self):
        cfg, pairing = self.settings, self.pairing
        if pairing and pairing["until"] < time.monotonic():
            pairing = self.pairing = None
        saved = self.state.store.get_setting("operator_bot_name", None)
        return {"state": "pairing" if pairing else "on" if cfg["enabled"] else "off",
                "name": pairing["name"] if pairing else saved if cfg["enabled"] else None,
                "link": "https://t.me/" + pairing["name"] + "?start=" + pairing["code"] if pairing else None,
                "alerts": cfg["alerts"], "deletions": cfg["deletions"], "include_text": cfg["include_text"], "manage": cfg["commands"] == "manage",
                "problem": (self.state.store.get_setting("operator_bot_last") or {}).get("error") if cfg["enabled"] and not pairing else None}

    async def connect(self, token, language):
        if not re.fullmatch(r"\d{1,20}:[A-Za-z0-9_-]{20,200}", token):
            raise ValueError("Paste the whole token from BotFather.")
        try:
            me = await self.call("getMe", {}, token)
            hook = await self.call("getWebhookInfo", {}, token)
        except netclient.HTTPError:
            raise ValueError("Telegram does not know this token. Copy it from BotFather again.") from None
        except (OSError, TimeoutError, netclient.RouteError):
            raise ValueError("Telegram did not answer in time. Try again later.") from None
        if hook.get("url"):
            raise ValueError("This bot already works for another service. Create a separate one in BotFather.")
        self.pairing = {"token": token, "name": me["username"], "code": secrets.token_urlsafe(18), "language": language,
                        "until": time.monotonic() + PAIRING_SECONDS, "offset": 0}

    def disconnect(self, forget):
        self.pairing = None
        if forget:
            with self.state.store.transaction():
                self.state.store.set_setting("operator_bot", {**self.settings, "enabled": False})
                self.state.store.append("operator_bot.settings", {"enabled": False, "commands": "status", "allowed_users": 0})
            self.state.vault.save("operator_bot", {})

    def change(self, name, on):
        if name == "alerts" and on:
            self.catch_up()
        self.state.store.set_setting("operator_bot", {**self.settings, name: on})

    def catch_up(self):
        """Only what happens from now on is news."""
        self.state.store.set_setting(CURSOR, (self.state.store.stats().get("head") or {}).get("seq", 0))

    async def pair(self, update):
        """Whoever sends the code shown in the panel becomes the only person the bot answers."""
        pairing, message = self.pairing, update.get("message") or {}
        sender, chat, text = message.get("from") or {}, message.get("chat") or {}, str(message.get("text", "")).strip()
        if chat.get("type") != "private" or sender.get("is_bot") or sender.get("id") != chat.get("id") \
                or not secrets.compare_digest(text.encode(), ("/start " + pairing["code"]).encode()):
            return
        chosen = Settings(enabled=True, chat_id=str(chat["id"]), user_ids=[sender["id"]], commands="manage", alerts=True,
                          language=pairing["language"]).model_dump()

        def write():
            store = self.state.store
            self.state.vault.save("operator_bot", {"token": pairing["token"]})
            with store.transaction():
                store.set_setting("operator_bot", chosen)
                store.set_setting("operator_bot_name", pairing["name"])
                store.set_setting("operator_bot_offset", update["update_id"] + 1)
                store.set_setting("operator_bot_last", None)
                store.append("operator_bot.settings", {"enabled": True, "commands": "manage", "allowed_users": 1})
                self.catch_up()
        await complete_in_thread(write)
        self.pairing, self.started = None, int(time.time())
        await self.say(self.words["connected"], self.menu())

    # What the bot says ------------------------------------------------------------------------------------------------

    @property
    def words(self):
        return TEXTS[self.settings["language"]]

    async def say(self, text, buttons=None, answer=None):
        payload = {"chat_id": self.settings["chat_id"], "text": text[:4000], "disable_web_page_preview": True}
        if answer:
            payload["reply_markup"] = {"force_reply": True}
        elif buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        return await self.call("sendMessage", payload)

    def menu(self):
        words, cfg = self.words, self.settings

        def key(name, label=None):
            return {"text": words[label or name], "callback_data": name}
        rows = [[key("status"), key("today")]]
        if cfg["commands"] == "manage":
            rows.append([key("pause") if self.recording() == "on" else key("resume")])
            rows.append([key("channel"), key("words")])
            rows.append([key("evidence")])
            rows.append([key("alerts", "alerts_on" if cfg["alerts"] else "alerts_off")])
        return rows

    def back(self, *rows):
        return [*rows, [{"text": self.words["back"], "callback_data": "menu"}]]

    def recording(self):
        collector = self.state.collector
        if collector.running:
            return "on"
        if collector.authorization_required:
            return "lost"
        return "paused" if collector.status().get("operator_paused") else "off"

    def status_text(self):
        store, words = self.state.store, self.words
        with store.reading() as db:
            total = dict(db.execute("SELECT kind,total FROM event_kind_counts").fetchall())
        saved = sum(total.get(kind, 0) for kind in ("message.new", "message.snapshot", "message.recovered"))
        return "\n".join((
            "TgWitness · " + alerts.workspace_name(store), words[self.recording()],
            words["messages"] + ": " + str(saved), words["files"] + ": " + str(total.get("media.saved", 0)),
            words["space"] + ": " + alerts.human_size(shutil.disk_usage(store.root).free)))

    def title(self, chat_id):
        return next((t["title"] for t in self.state.store.targets() if t["chat_id"] == chat_id), None) or str(chat_id)

    def day_text(self):
        words, since = self.words, (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        chats, total = {}, {"deleted": 0, "edited": 0, "timer": 0, "words": 0}
        with self.state.store.reading() as db:
            for chat, kind, timer, count in db.execute(
                    "SELECT chat_id,kind,coalesce(json_extract(payload,'$.auto_delete.expected'),0),"
                    "count(DISTINCT message_id) FROM events WHERE kind IN ('message.deleted','message.missing_on_recheck',"
                    "'message.edited','watchlist.hit') AND observed_at>? GROUP BY 1,2,3", (since,)):
                name = "edited" if kind == "message.edited" else "words" if kind == "watchlist.hit" \
                    else "timer" if timer else "deleted"
                total[name] += count
                if name in ("deleted", "edited"):
                    chats[chat] = chats.get(chat, 0) + count
        if not any(total.values()):
            return words["day"] + "\n" + words["day_none"]
        rows = [words["day"]] + [words["day_" + name] + ": " + str(count) for name, count in total.items() if count]
        rows += [""] + [self.title(chat) + ": " + str(count)
                        for chat, count in sorted(chats.items(), key=lambda item: -item[1])[:SHOWN]] if chats else []
        return "\n".join([*rows, "", words["read"]])

    def chats(self):
        """Chats with the newest changes first: evidence is wanted for those."""
        with self.state.store.reading() as db:
            return [row[0] for row in db.execute(
                "SELECT chat_id FROM chat_state_index WHERE saved>0 ORDER BY deleted+missing+edited DESC,saved DESC LIMIT ?",
                (SHOWN,))]

    # What the bot does ------------------------------------------------------------------------------------------------

    def known(self, sender, chat):
        cfg = self.settings
        return cfg["enabled"] and str(chat) == cfg["chat_id"] and sender in cfg["user_ids"]

    async def press(self, query):
        """A button. Its text is replaced in place, so the chat with the bot stays one short page."""
        message, sender = query.get("message") or {}, (query.get("from") or {}).get("id")
        if not self.known(sender, (message.get("chat") or {}).get("id")):
            return
        # Telegram stops accepting the answer after a while: a button pressed long ago does nothing now
        await self.call("answerCallbackQuery", {"callback_query_id": query["id"]})
        name, _, value = str(query.get("data", "")).partition(":")
        if name not in ("menu", "status", "today") and self.settings["commands"] != "manage":
            return
        try:
            shown = await self.act(name, value)
        except Exception as exc:
            LOG.info("A bot button did not work: %s", type(exc).__name__)
            shown = self.failure(exc), self.back()
        if shown:
            try:
                await self.call("editMessageText", {
                    "chat_id": self.settings["chat_id"], "message_id": message["message_id"], "text": shown[0][:4000],
                    "reply_markup": {"inline_keyboard": shown[1]}, "disable_web_page_preview": True})
            except netclient.HTTPError:
                pass  # Pressed twice: the page already says the same

    def failure(self, exc):
        reason = exc.detail if isinstance(exc, HTTPException) else exc if isinstance(exc, ValueError) else type(exc).__name__
        return self.words["failed"].format(reason=reason)

    async def act(self, name, value=""):
        words = self.words
        if name == "status":
            return await complete_in_thread(self.status_text), self.menu()
        if name == "today":
            return await complete_in_thread(self.day_text), self.back()
        if name in ("pause", "resume"):
            await self.recorded(name == "pause")
            running = self.recording() == "on"
            return words["done_pause" if name == "pause" else "done_resume" if running else "starting"], self.menu()
        if name == "alerts":
            await complete_in_thread(self.change, "alerts", not self.settings["alerts"])
        elif name == "words":
            tracked = await complete_in_thread(self.tracked)
            text = words["tracked"] + "\n" + "\n".join(tracked) if tracked else words["no_words"]
            return text, self.back([{"text": words["add_word"], "callback_data": "word"}])
        elif name in ("word", "channel"):
            asked = await self.say(words["ask_" + name], answer=True)
            self.waiting = {asked["message_id"]: name}
            return None
        elif name == "evidence" and value:
            task = asyncio.create_task(self.collect(int(value)))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
            return words["preparing"].format(title=self.title(int(value))), self.back()
        elif name == "evidence":
            rows = [[{"text": self.title(chat)[:60], "callback_data": "evidence:" + str(chat)}]
                    for chat in await complete_in_thread(self.chats)]
            return words["choose" if rows else "no_chats"], self.back(*rows)
        return words["help"], self.menu()

    async def recorded(self, pause):
        await self.state.api_context.operation(self.state.collector.pause if pause else self.state.collector.start)
        self.state.store.append("operator_bot.command", {"command": "/pause" if pause else "/resume"})

    async def collect(self, chat_id):
        try:
            size, digest = await self.state.api_context.prepare_chat_extract(chat_id, self.settings["language"])
            text = self.words["prepared"].format(title=self.title(chat_id), size=alerts.human_size(size), sha=digest)
        except Exception as exc:
            LOG.info("Evidence for the bot was not prepared: %s", type(exc).__name__)
            text = self.failure(exc)
        await self.say(text, self.back())

    def tracked(self):
        return [entry["note"] or entry["value"] for item in watchlists.lists(self.state.store) if item["enabled"]
                for entry in item["entries"]]

    def track(self, word):
        """The words sent to the bot are one watchlist of the panel; what is already saved is searched as well."""
        store, entry = self.state.store, word_entry(word)
        found = next((item for item in watchlists.lists(store) if item.get("origin") == WORDS), None) or watchlists.add_list(
            store, watchlists.Listing(name="Telegram bot", note="Words sent to the operator bot"), WORDS, origin=WORDS)
        added = watchlists.add_entries(store, found["id"], [entry], WORDS)["added"]
        if not added:
            return 0
        watchlists.rescan(store)
        with store.reading() as db:
            return db.execute("SELECT count(*) FROM events WHERE kind='watchlist.hit' AND json_extract(payload,'$.entry_id')=?",
                              (added[0]["id"],)).fetchone()[0]

    async def answered(self, name, text):
        """The word or the link the person sent as an answer."""
        words = self.words
        try:
            if name == "word":
                return words["word_added"].format(n=await complete_in_thread(self.track, " ".join(text.split())[:200]))
            channels = self.state.public_channels
            chat_id = await channels.add(NewChannel(link=text[:300]))
            return words["channel_added"].format(title=channels.entries[chat_id]["title"])
        except Exception as exc:
            return self.failure(exc)

    async def handle(self, update):
        cfg, msg = self.settings, update.get("message") or {}
        sender, chat = (msg.get("from") or {}).get("id"), (msg.get("chat") or {}).get("id")
        if (not self.known(sender, chat)
                or msg.get("sender_chat") or msg.get("forward_origin") or msg.get("forward_from")
                or msg.get("forward_date") or msg.get("via_bot") or msg.get("date", 0) < self.started - 30):
            return None
        text = str(msg.get("text", "")).strip()
        asked = self.waiting.pop((msg.get("reply_to_message") or {}).get("message_id"), None)
        if asked and text and cfg["commands"] == "manage":
            return await self.answered(asked, text), self.menu()
        parsed = re.fullmatch(r"(/(?:start|help|status|stats|pause|resume|copy))(?:@[A-Za-z0-9_]{5,32})?", text)
        if not parsed:
            return (self.words["help"], self.menu()) if (msg.get("chat") or {}).get("type") == "private" and text else None
        command = parsed[1]
        if time.monotonic() - self.cooldown.get(sender, 0) < 3:
            return None
        self.cooldown[sender] = time.monotonic()
        if command in ("/start", "/help"):
            return self.words["help"], self.menu()
        if command in ("/status", "/stats"):
            return await self.act("status" if command == "/status" else "today")
        if cfg["commands"] != "manage":
            return "Enable control commands in the panel to use this command.", None
        if command in ("/pause", "/resume"):
            try:
                return await self.act(command[1:])
            except (HTTPException, ValueError) as exc:
                return self.failure(exc), self.menu()
        manager = self.state.storage
        if manager.lock.locked() or (manager.task and not manager.task.done()):
            return "A storage task is already running. Use /status or check Storage in the panel.", None
        if manager.public()["settings"]["enabled"]:
            manager.task = asyncio.create_task(manager.sync())
        elif self.state.store.get_setting("replica", {}).get("enabled"):
            self.state.replica_wakeup.set()
        else:
            return "Enable and test a storage destination in the panel first.", None
        self.state.store.append("operator_bot.command", {"command": command})
        return "Storage copy requested. Check the result in Storage.\n" + self.status_text(), None

    # What the bot tells by itself -------------------------------------------------------------------------------------

    def news(self):
        """Lines about what was recorded since the last look. Counts and names of chats; texts only if the person allowed."""
        store, words, cfg = self.state.store, self.words, self.settings
        head = (store.stats().get("head") or {}).get("seq", 0)
        cursor = store.get_setting(CURSOR, None)
        if cursor is None:
            self.catch_up()
            return []
        kinds = (*PROBLEMS, *LOSSES, "watchlist.hit", "observation.stopped")
        events = store.events_of(kinds, limit=NOTICE_ROWS, after=cursor, before=head + 1)[::-1]
        titles = {target["chat_id"]: target["title"] for target in store.targets()}
        starred = {target["chat_id"] for target in store.targets() if target["priority"]} if cfg["deletions"] else ()
        known, lines, lost, hits, texts = i18n.words(cfg["language"]), [], {}, {}, []
        notes = {entry["id"]: entry["note"] for item in watchlists.lists(store) for entry in item["entries"]}
        for event in events:
            kind, payload, chat = event["kind"], event["payload"], event["chat_id"]
            title = titles.get(chat, str(chat))
            if kind in LOSSES:
                if chat in starred and not (payload.get("auto_delete") or {}).get("expected"):
                    lost.setdefault(title, set()).add(event["message_id"])
                    if cfg["include_text"]:
                        texts.append(alerts.excerpt_line(store, event, title, known, EXCERPT))
            elif kind == "watchlist.hit":
                hits.setdefault((notes.get(payload.get("entry_id")) or payload.get("value"), title), set()).add(event["message_id"])
            elif kind == "observation.stopped":
                if payload.get("reason") != "shutdown" and self.recording() == "off":
                    lines.append(words["note_stopped"])
            elif text := alerts.problem_line(event, titles, known):
                lines.append(text)
        # Another deletion or word can read exactly like the one before it, so only problems are held back as repeated.
        found = [words["note_word"].format(word=word, chat=title, n=len(ids)) for (word, title), ids in hits.items()]
        found += [words["note_deleted"].format(chat=title, n=len(ids)) for title, ids in lost.items()]
        found += texts[:SHOWN]
        free = shutil.disk_usage(store.root).free
        if free < LOW_BYTES and not self.low:
            lines.append(words["note_space"].format(size=alerts.human_size(free)))
        low = free < LOW_BYTES or self.low and free < ENOUGH_BYTES
        now = time.monotonic()
        self.told = {line: at for line, at in self.told.items() if now - at < REPEAT_SECONDS}
        fresh = [line for line in dict.fromkeys(lines) if line not in self.told]
        return fresh + found, head, low

    async def tell(self):
        """Runs beside the answers, because a request for updates waits for a long time."""
        while True:
            await asyncio.sleep(NOTICE_SECONDS)
            cfg = self.settings
            if not cfg["enabled"] or not cfg["alerts"] or self.pairing:
                continue
            try:
                await complete_in_thread(watchlists.scan_new, self.state.store, False)
                found = await complete_in_thread(self.news)
                if not found:
                    continue
                lines, head, low = found
                if lines:
                    await self.say("\n".join(lines), self.menu())
                    self.told.update(dict.fromkeys(lines, time.monotonic()))
                self.low = low
                await complete_in_thread(self.state.store.set_setting, CURSOR, head)
            except Exception as exc:  # The place is kept, so nothing is lost: it is told when Telegram answers again
                LOG.info("The bot could not send its notice: %s", type(exc).__name__)

    async def loop(self):
        news = asyncio.create_task(self.tell())
        try:
            await self.listen()
        finally:
            news.cancel()
            for task in self.tasks:
                task.cancel()

    async def listen(self):
        while True:
            pairing = self.pairing
            if pairing:
                try:
                    for update in await self.call("getUpdates", {"offset": pairing["offset"], "timeout": 3, "limit": 20,
                                                                 "allowed_updates": ["message", "callback_query"]},
                                                  pairing["token"]):
                        if self.pairing is not pairing:
                            break
                        pairing["offset"] = update["update_id"] + 1
                        await self.pair(update)
                except Exception as exc:
                    LOG.info("The bot could not be asked for its messages: %s", type(exc).__name__)
                    await asyncio.sleep(2)
                if self.pairing is pairing and pairing["until"] < time.monotonic():
                    self.pairing = None
                continue
            cfg = self.settings
            if not cfg["enabled"]:
                await asyncio.sleep(1)
                continue
            try:
                token = self.token
                offset = self.state.store.get_setting("operator_bot_offset", 0)
                updates = await self.call("getUpdates", {"offset": offset, "timeout": 20, "limit": 20,
                                                         "allowed_updates": ["message", "callback_query"]}, token)
                if self.pairing or not self.settings["enabled"] or self.token != token:
                    continue
                for update in updates:
                    if not self.settings["enabled"] or self.token != token:
                        break
                    self.state.store.set_setting("operator_bot_offset", update["update_id"] + 1)
                    if update.get("callback_query"):
                        try:
                            await self.press(update["callback_query"])
                        except netclient.HTTPError:
                            pass  # Too old to be answered, see press()
                        continue
                    answer = await self.handle(update)
                    if answer and self.settings["enabled"] and self.token == token:
                        await self.say(*answer)
                self.state.store.set_setting("operator_bot_last", {"at": utcnow(), "error": None})
            except Exception as exc:
                self.state.store.set_setting("operator_bot_last", {"at": utcnow(), "error": type(exc).__name__})
                await asyncio.sleep(15)
