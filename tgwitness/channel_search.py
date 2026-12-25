"""Finding public channels by words through a catalogue outside Telegram.

The words show what somebody is looking into, so the search stays off until the operator turns it on, the words are kept
out of the journal, and nothing the catalogue says becomes a record: a found channel is read from t.me like any other."""

import asyncio
import json
import time
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from . import netclient, public_page
from .network import NetworkConfig

SETTING, HOST, AGENT = "public_channels_search", "qusou.app", "Mozilla/5.0 (compatible)"
LIMIT, SECONDS, KEPT, REMEMBERED = 50, 30, 3600, 50
OFF = "Channel search is turned off. Turn it on first."
SPENT = "qusou.app has no free searches left for this address today. Try again tomorrow, or add a channel by its link."
SILENT = "qusou.app did not answer. Try again later, or add a channel by its link."


class Words(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    words: str = Field(min_length=1, max_length=80)


class Permission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: StrictBool


class SearchError(ValueError):
    pass


def found(data):
    """The channels of an answer that have a usable @name, each once; places the catalogue sells go last."""
    hits = data.get("hits") if isinstance(data, dict) else None
    if not isinstance(hits, list):
        raise SearchError(SILENT)
    channels = {}
    for hit in sorted((hit for hit in hits if isinstance(hit, dict)), key=lambda hit: hit.get("pinned") is True):
        name, members = hit.get("username"), hit.get("member_count")
        if hit.get("kind") != "channel" or not isinstance(name, str) or not public_page.NAME.fullmatch(name):
            continue
        channels.setdefault(name.lower(), {
            "name": name, "title": " ".join(str(hit.get("title") or name).split())[:200],
            "about": " ".join(str(hit.get("about") or "").split())[:300],
            "subscribers": members if type(members) is int and members > 0 else None})
    return list(channels.values())


class ChannelSearch:
    def __init__(self, channels):
        self.channels, self.store = channels, channels.store
        self.asking, self.answers = asyncio.Lock(), {}

    def policy(self):
        return self.store.get_setting("route_policy", None)

    def allowed(self):
        """The permission ends when the workspace's connection policy is changed, like the one for t.me."""
        saved = self.store.get_setting(SETTING, None)
        return bool(saved) and saved["policy"] == self.policy()

    def allow(self, on):
        with self.store.transaction():
            self.store.set_setting(SETTING, {"policy": self.policy()} if on else None)
            self.store.append("public_channel.search", {
                "on": on, "catalogue": HOST,
                "meaning": "The operator allowed searching for public channels on " + HOST + "; it receives the words and "
                           "the address the requests come from. The words are not recorded here." if on
                           else "Searching for public channels on " + HOST + " was turned off."})
        self.answers.clear()

    def route(self):
        route = self.channels.collector.outside_route()
        return NetworkConfig(kind="direct") if route.kind == "none" and self.channels.can_allow() else route

    async def find(self, words):
        words = " ".join(words.split())
        async with self.asking:
            if not self.allowed():
                raise SearchError(OFF)
            # The catalogue counts requests per day, so an answer is used again for an hour.
            at, answer = self.answers.get(words.lower(), (0, None))
            if answer is None or time.monotonic() - at > KEPT:
                answer = await self.ask(words)
                while len(self.answers) >= REMEMBERED:
                    self.answers.pop(next(iter(self.answers)))
                self.answers[words.lower()] = (time.monotonic(), answer)
            return answer

    async def ask(self, words):
        query = urlencode({"q": words, "type": "channel", "sort": "relevance", "limit": LIMIT, "compact": 1})
        try:
            _, _, data = await netclient.request("GET", "https://" + HOST + "/api/search?" + query, self.route(),
                                                 headers={"User-Agent": AGENT, "Accept": "application/json"},
                                                 timeout=SECONDS)
        except netclient.HTTPError as exc:
            raise SearchError(SPENT if exc.status in (402, 429) else SILENT) from None
        except netclient.RouteError:
            raise
        except (OSError, ValueError, TimeoutError, EOFError):
            raise SearchError(SILENT) from None
        try:
            return found(json.loads(data))
        except (ValueError, RecursionError):
            raise SearchError(SILENT) from None
