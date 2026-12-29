import csv
import hashlib
import io
import json
import re
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import continuity, message_details, pdf_report, report, tuning, verification_kit
from .dossier import PHONE
from . import viewer
from .evidence import english_original, producer, report_entry, safe_cell, write_indicators, write_pdf, write_viewer
from .store import canonical, utcnow
from .verify import Coverage, fingerprint, verify_events

FORMAT = "tgwitness-handover-v1"
EMAIL = re.compile(r"(?i)(?<![\w.+-])[\w.+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+(?![\w-])")
MENTION = re.compile(r"(?<![\w@])@([A-Za-z][A-Za-z0-9_]{3,31})(?!\w)")
PROFILE_LINK = re.compile(r"(?i)(?<![\w.@-])(?:https?://)?(?:www\.)?(?:(?:t\.me|telegram\.(?:me|dog))/(?:s/)?@?([a-z]\w{3,31})(?!\w)"
                          r"|([a-z]\w{3,31})\.t\.me(?![\w-])/?)")
APP_LINK = re.compile(r"(?i)tg:(?://)?(?:resolve/?\?(?:[^\s#]*&)?domain=([a-z]\w{3,31})(?!\w)"
                      r"|(?:user/?\?(?:[^\s#]*&)?id|openmessage/?\?(?:[^\s#]*&)?user_id)=(\d+))[^\s]*")
MESSAGE_KINDS = ("message.new", "message.snapshot", "message.recovered", "message.edited")
GONE_KINDS = ("message.deleted", "message.missing_on_recheck")
MEDIA_KINDS = ("media.saved", "media.skipped", "media.failed", "media.retry")
GLOBAL_KEEP = frozenset((
    "process.started", "process.stopped", "observation.stopped", "coverage.gap", "connection.restored",
    "connection.retry", "connection.retry_failed", "collector.heartbeat", "clock.discontinuity", "telegram.backoff",
    "network.changed", "network.route_assigned", "network.route_rotated", "network.route_unavailable",
    "network.route_fallback", "network.policy_changed", "account.authorized", "account.signed_out",
    "monitoring.changed", "capture.changed", "parameters.changed", "recheck.changed", "evidence.changed",
    "anchor.completed", "anchor.unreachable", "storage.low", "storage.ok"))
GLOBAL_FIELDS = {kind: frozenset(fields.split()) for kind, fields in {
    "process.started": "version previous_observation run coverage",
    "process.stopped": "reason",
    "observation.started": "run_id monotonic_ns account client route clock capture monitoring scope parameters targets "
                           "coverage catch_up_from restart_note",
    "observation.stopped": "reason operation run_id media_jobs_preserved",
    "coverage.gap": "reason completeness meaning synthetic run_id operation error_type cause telegram_error "
                    "saved_records_retained dc_id route before_loss pending_handlers concurrent_sessions sessions "
                    "scope pts_before pts_after telegram_top_message latest_messages_returned telegram_pts_before "
                    "telegram_pts silent_since detected updates_while_paused updates_not_recorded buffer_limit "
                    "updates_dropped chats chats_not_listed n token found_by waited_seconds ack_sent_at "
                    "ack_delay_seconds probe_chat_id probe_message_id ack_message_id witness_account_id",
    "connection.restored": "reason completeness detected diverted_since missed_since n synthetic",
    "connection.retry": "attempt",
    "connection.retry_failed": "attempt error_type retry_at_unix",
    "collector.heartbeat": "connected run_id monotonic_ns media_jobs interval_seconds meaning",
    "clock.discontinuity": "run_id wall_minus_monotonic_seconds meaning",
    "telegram.backoff": "operation context method wrappers failed_method flood_key error_type retry_after_seconds "
                        "seconds retry_at wait_until observed_at activity",
    "network.changed": "kind has_credentials fallback_to_direct",
    "network.route_assigned": "kind proxy_id source returned_from_direct fallback_to_direct meaning",
    "network.route_rotated": "kind from_proxy_id to_proxy_id source reason error_type previous_cooldown_seconds "
                             "fallback_to_direct",
    "network.route_unavailable": "kind previous_proxy_id reason error_type fallback_to_direct meaning",
    "network.route_fallback": "kind to reason exposure without_proxy_seconds fallback_to_direct meaning",
    "network.policy_changed": "exposure outside_enabled outside_proxy outside_route before source meaning",
    "account.authorized": "account_id key_origin client login_method session_origin meaning",
    "account.signed_out": "account_id telegram_session_ended error_type kept",
    "monitoring.changed": "before after applies_to coverage history_snapshots",
    "capture.changed": "download_media include_avatars media_action oversized_media messages_first "
                       "preserve_ephemeral_media record_disabled_media max_media_mb types",
    "parameters.changed": "before after applies",
    "recheck.changed": "recheck_minutes recheck_other_minutes meaning",
    "evidence.changed": "enabled tsa_urls ots_calendars interval_minutes drand devices gateway fingerprint",
    "anchor.completed": "checkpoint results covered deferred meaning",
    "anchor.unreachable": "since hours services errors meaning",
    "storage.low": "free_bytes threshold_bytes media_jobs",
    "storage.ok": "free_bytes media_jobs",
    "scope.applied": "mode folder types own_actions added paused resumed excluded dialogs_inspected dialog_refresh_failed "
                     "coverage",
    "scope.changed": "before after acknowledged warning coverage",
    "recheck.completed": "chats duration_seconds recovered edited missing checked meaning"}.items()}
PROBE_FIELDS = ("probe_chat_id", "probe_message_id", "ack_message_id", "witness_account_id")
CHAT_KEEP = frozenset((
    "target.changed", "target.priority", "target.removed", "source.added", "source.discovered", "coverage.gap",
    "snapshot.started", "snapshot.completed", "snapshot.interrupted", "chat_export.started", "chat_export.completed",
    "chat_export.interrupted", "source.access_unconfirmed", "dossier.changed", "public_channel.added",
    "public_channel.changed", "public_channel.checked", "public_channel.available", "public_channel.paused",
    "public_channel.resumed", "public_channel.removed"))
CHAT_PEOPLE = ("reaction.", "membership.", "chat.service", "source.profile")
LIMITS = [
    "This extract is part of a journal: chosen chats, period and people. Records left out are counted, not shown.",
    "Records marked as minimised have content withheld; their signature authenticates the original record, "
    "whose content can be confirmed against the complete journal by its hash.",
    "Pseudonyms (P01, P02…) are stable within this extract only; the mapping to real people is not included.",
    "Names written inside message texts are not detected; mentions of known participants are replaced.",
    "Coverage is computed from the complete journal for the chosen chats.",
    "Each record is an observation by this workspace's Telegram client, signed with the collector key in the manifest.",
]


class EmptySelection(ValueError):
    pass


class HiddenPeer(ValueError):
    pass


class RemoteAttachment(ValueError):
    pass


class MissingAttachment(FileNotFoundError):
    pass


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    purpose: str = Field(min_length=3, max_length=1000)
    chats: list[int] = Field(min_length=1, max_length=200)
    since: datetime | None = None
    until: datetime | None = None
    subjects: list[int] = Field(default_factory=list, max_length=500)
    others: Literal["show", "pseudonymize", "omit"] = "pseudonymize"
    text: Literal["all", "subjects", "none"] = "all"
    attachments: Literal["subjects", "all", "none"] = "subjects"
    avatars: bool = False
    mask_contacts: bool = False
    case_board: Literal["off", "bookmarks", "comments"] = "off"
    board_pseudonyms: bool = True

    @field_validator("purpose")
    @classmethod
    def printable(cls, value):
        if any(ord(char) in report.HIDDEN_CODEPOINTS for char in value.replace("\n", " ").replace("\r", " ")):
            raise ValueError("Remove control and text-direction characters")
        return value

    @field_validator("since", "until")
    @classmethod
    def utc(cls, value):
        return value if value is None or value.tzinfo else value.replace(tzinfo=timezone.utc)

    @model_validator(mode="after")
    def coherent(self):
        if self.since and self.until and self.until <= self.since:
            raise ValueError("The end of the period must be after its start.")
        if self.others == "omit" and not self.subjects:
            raise ValueError("Choose the people to include, or show or pseudonymize everyone else.")
        self.chats, self.subjects = list(dict.fromkeys(self.chats)), list(dict.fromkeys(self.subjects))
        return self


def replace_ranges(text, ranges):
    data, merged = text.encode("utf-16-le"), []
    for offset, length, value in sorted(ranges):
        if merged and offset < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], offset + length)
        else:
            merged.append([offset, offset + length, value])
    for start, end, value in reversed(merged):
        data = data[:2 * start] + value.encode("utf-16-le") + data[2 * end:]
    return data.decode("utf-16-le", errors="replace")


def moment(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def username_list(sender):
    listed = sender.get("usernames") if isinstance(sender.get("usernames"), list) else []
    found = [sender.get("username"), *(item.get("username") if isinstance(item, dict) else item for item in listed)]
    return {name.casefold() for name in found if isinstance(name, str) and name}


class Survey:
    def __init__(self, chats, gap_settings=None):
        self.chats, self.people = set(chats), {}
        self.coverage = Coverage(gap_settings, chats_selected=True)
        self.requests, self.result_chats, self.head = {}, {}, None

    def add(self, event):
        chat, kind, payload = event["chat_id"], event["kind"], event["payload"]
        self.head = event
        if chat is None or chat in self.chats:
            self.coverage.add(event)
        if kind in MESSAGE_KINDS and chat in self.chats:
            sender = payload.get("sender_observation") if isinstance(payload.get("sender_observation"), dict) else {}
            person = payload.get("sender_id", sender.get("id"))
            if isinstance(person, int):
                known = self.people.setdefault(person, {"id": person, "username": None, "usernames": set(),
                                                         "display_name": None, "messages": 0})
                known["usernames"].update(username_list(sender))
                known["username"] = sender.get("username") or known["username"]
                known["display_name"] = sender.get("display_name") or known["display_name"]
                known["messages"] += kind != "message.edited"
        elif kind == "interaction.requested":
            self.requests[event["seq"]] = (chat, payload.get("preview_event"))
        elif kind == "interaction.result":
            self.result_chats[payload.get("request_event")] = payload.get("chat_id", chat)

    def interactions(self):
        wanted = {seq for seq, (chat, _) in self.requests.items()
                  if chat in self.chats or self.result_chats.get(seq) in self.chats}
        return wanted, {self.requests[seq][1] for seq in wanted if self.requests[seq][1] is not None}


class Minimiser:
    def __init__(self, options, observer, people, requests=(), previews=()):
        self.o, self.observer = options, observer
        self.chats, self.subjects = set(options.chats), set(options.subjects)
        self.requests, self.previews = set(requests), set(previews)
        self.action_text = {}
        self.mentioned = {name: p["id"] for p in people.values() for name in p.get("usernames") or ()}
        self.mentioned.update({p["username"].casefold(): p["id"] for p in people.values() if p.get("username")})
        self.labels, self.messages, self.roles, self.files = {}, set(), {}, set()
        self.counts = {"unchanged": 0, "minimised": 0, "left_out": 0}

    def label(self, person):
        if person not in self.labels:
            self.labels[person] = "P%02d" % (len(self.labels) + 1)
        return self.labels[person]

    def shown(self, person):
        return self.o.others == "show" or person in self.subjects or person == self.observer \
            or not isinstance(person, int) or person < 0

    def role(self, person, outgoing):
        if outgoing or (person is not None and person == self.observer):
            return "observer"
        return "subject" if person in self.subjects else "other"

    def alias(self, found):
        groups = found.groups()
        person = int(groups[1]) if found.re is APP_LINK and groups[1] \
            else self.mentioned.get(next(name for name in groups if name).casefold())
        return found[0] if person is None or self.shown(person) else self.label(person)

    def clean(self, text):
        if self.o.others != "show":
            for pattern in (APP_LINK, PROFILE_LINK, MENTION):
                text = pattern.sub(self.alias, text)
        if self.o.mask_contacts:
            text = EMAIL.sub("[e-mail]", PHONE.sub("[phone]", text))
        return text

    def keep(self, event):
        self.counts["unchanged"] += 1
        return dict(event)

    def leave(self):
        self.counts["left_out"] += 1
        return None

    def minimise(self, event, payload, withheld, hide_actor=False):
        self.counts["minimised"] += 1
        record = {k: v for k, v in event.items() if k != "payload"}
        if hide_actor and record.get("actor_id") is not None:
            record["actor_id"] = None
            withheld = [*withheld, "actor_id"]
        record["payload"], record["minimised"] = payload, sorted(set(withheld))
        return record

    def present(self, event):
        kind, chat = event["kind"], event["chat_id"]
        if chat is None:
            if kind in GLOBAL_KEEP or kind in ("observation.started", "scope.applied", "scope.changed", "recheck.completed"):
                return self.other_chats_removed(event)
            if kind == "interaction.preview" and event["seq"] in self.previews:
                return self.interaction(event)
            if kind == "interaction.requested" and event["seq"] in self.requests:
                return self.interaction(event)
            if kind == "interaction.result" and event["payload"].get("request_event") in self.requests:
                return self.interaction(event)
            return self.leave()
        if chat not in self.chats:
            return self.leave()
        if kind in MESSAGE_KINDS:
            return self.message(event)
        if kind in GONE_KINDS:
            # A notice about a message that was never saved names nobody, so it is left out where people are hidden.
            return self.keep(event) if (chat, event["message_id"]) in self.messages or self.o.others == "show" and self.within(
                event.get("source_at") or event["observed_at"]) else self.leave()
        if kind in MEDIA_KINDS:
            return self.attachment(event)
        if kind == "media.qr_decoded":
            whole = self.o.others == "show" and self.o.text == "all" and self.o.attachments == "all" and not self.o.mask_contacts
            return self.keep(event) if whole and (chat, event["message_id"]) in self.messages else self.leave()
        if kind == "actor.avatar_saved":
            person = event["payload"].get("peer_id", event.get("actor_id"))
            if self.o.avatars and person in self.subjects | {self.observer}:
                self.files.add(event["payload"].get("media_sha256"))
                return self.keep(event)
            return self.leave()
        if kind in ("interaction.requested", "interaction.result"):
            return self.interaction(event) if (event["seq"] in self.requests
                                               or event["payload"].get("request_event") in self.requests) else self.leave()
        if kind == "actor.profile" and event["payload"].get("source") == "participant_collection":
            return self.keep(event) if self.o.others == "show" and self.within(event["observed_at"]) else self.leave()
        if kind in CHAT_KEEP:
            return self.keep(event)
        if kind.startswith(CHAT_PEOPLE) and self.o.others == "show" and (
                (chat, event["message_id"]) in self.messages or self.within(event.get("source_at") or event["observed_at"])):
            return self.keep(event)
        return self.leave()

    def within(self, value):
        at = moment(value)
        return at is not None and (not self.o.since or at >= self.o.since) and (not self.o.until or at < self.o.until)

    def interaction(self, event):
        payload, kind = event["payload"], event["kind"]

        def fields(value, names):
            return {key: self.clean(item) if isinstance(item, str) else item
                    for key, item in value.items() if key in names and
                    (item is None or isinstance(item, (str, int, float, bool)))}

        in_period = self.within(event["observed_at"])

        def visible_text(role):
            return in_period and not (role == "other" and self.o.others == "omit") and (
                self.o.text == "all" or self.o.text == "subjects" and role != "other")

        if kind == "interaction.preview":
            shown = fields(payload, {"link", "title", "kind", "already_member", "request_needed"})
        elif kind == "interaction.requested":
            request = payload.get("request") if isinstance(payload.get("request"), dict) else {}
            role = self.roles.get(request.get("keyboard_event"), "other") if request.get("action") == "press" else "observer"
            allowed = visible_text(role)
            self.action_text[event["seq"]] = allowed
            shown = fields(payload, {"account_id", "observation_running", "own_actions", "preview_event",
                                     "queued_until"})
            shown["request"] = fields(request, {"request_id", "action", "preview_id", "observe", "chat_id", "reply_to",
                                                 "message_id", "keyboard_event", "row", "column"})
            if request.get("action") == "send" and allowed and isinstance(request.get("text"), str):
                shown["request"]["text"] = self.clean(request["text"])
            button = payload.get("button")
            if isinstance(button, dict):
                shown["button"] = fields(button, {"type", "text"} if allowed else {"type"})
            elif button is None:
                shown["button"] = None
        else:
            shown = fields(payload, {"request_id", "request_event", "status", "chat_id", "message_id",
                                     "message_event", "error_type", "retry_after", "already_member"})
            answer = payload.get("answer")
            if isinstance(answer, dict):
                names = {"cache_time", "alert", "has_url", "native_ui"}
                if in_period and self.action_text.get(payload.get("request_event"), False):
                    names |= {"message", "url"}
                shown["answer"] = fields(answer, names)
        hide_actor = event.get("actor_id") is not None and not self.shown(event["actor_id"])
        if shown == payload and not hide_actor:
            return self.keep(event)
        return self.minimise(event, shown, ["interaction details"], hide_actor)

    def other_chats_removed(self, event):
        payload, chats = event["payload"], self.chats
        shown = dict(payload)

        def selected(items):
            ids = (t.get("chat_id") if isinstance(t, dict) else t for t in items)
            return [t for t, chat in zip(items, ids) if type(chat) is int and chat in chats]

        if isinstance(payload.get("targets"), list):
            shown["targets"] = selected(payload["targets"])
        if isinstance(payload.get("run"), dict) and isinstance(payload["run"].get("targets"), list):
            shown["run"] = {**payload["run"], "targets": selected(payload["run"]["targets"])}
        for field in ("scope", "before", "after"):
            if isinstance(payload.get(field), dict) and isinstance(payload[field].get("exclude"), list):
                shown[field] = {**payload[field], "exclude": [t for t in payload[field]["exclude"] if t in chats]}
        for field in ("exclude", "excluded", "paused", "resumed"):
            if isinstance(payload.get(field), list):
                shown[field] = [t for t in payload[field] if t in chats]
        if isinstance(payload.get("added"), list):
            shown["added"] = [t for t in payload["added"] if isinstance(t, dict) and t.get("chat_id") in chats]
        if isinstance(payload.get("chats"), list):
            listed = [t for t in payload["chats"] if isinstance(t, dict)
                      and (t.get("chat_id") in chats or event["kind"] == "coverage.gap" and t.get("chat_id") is None)]
            shown["chats"] = listed
            if listed != payload["chats"] or "chats_not_listed" in payload:
                shown.pop("chats_not_listed", None)
                totals = ("updates_dropped",) if event["kind"] == "coverage.gap" else ("recovered", "edited", "missing", "checked")
                field_of = {"updates_dropped": "updates"}
                for total in totals:
                    if isinstance(payload.get(total), int):
                        part = field_of.get(total, total)
                        shown[total] = sum(t[part] for t in listed if type(t.get(part)) is int)
        if payload.get("probe_chat_id") not in chats:
            for field in PROBE_FIELDS:
                shown.pop(field, None)
        allowed = GLOBAL_FIELDS.get(event["kind"], ())
        shown = {k: v for k, v in shown.items() if k in allowed}
        withheld = [] if shown == payload else ["other chats"]
        witness = shown.get("witness_account_id")
        if witness is not None and not self.shown(witness):
            shown["witness_account_id"], withheld = self.label(witness), withheld + ["sender"]
        if not withheld:
            return self.keep(event)
        return self.minimise(event, shown, withheld)

    def message(self, event):
        payload, key = event["payload"], (event["chat_id"], event["message_id"])
        person = payload.get("sender_id", event.get("actor_id"))
        role = self.role(person, payload.get("outgoing"))
        in_period = self.within(payload.get("sent_at") or event["observed_at"])
        if not (in_period or key in self.messages) or (role == "other" and self.o.others == "omit"):
            return self.leave()
        self.messages.add(key)
        self.roles[event["seq"]] = role
        text = payload.get("text") if isinstance(payload.get("text"), str) else ""
        show_text = self.o.text == "all" or (self.o.text == "subjects" and role != "other")
        raw = payload.get("raw") if isinstance(payload.get("raw"), dict) else {}
        reply = raw.get("reply_to") if isinstance(raw.get("reply_to"), dict) else {}
        quoted = self.o.text == "subjects" and any(reply.get(key) for key in ("quote_text", "reply_from", "reply_media"))
        cleaned = self.clean(replace_ranges(text, self.hidden_names(raw))) if show_text else None
        if self.o.others == "show" and show_text and not self.o.mask_contacts and not quoted and cleaned == text:
            return self.keep(event)
        hidden = role == "other" and self.o.others != "show"
        observed = payload.get("sender_observation") if isinstance(payload.get("sender_observation"), dict) else {}
        withheld = ["raw"] + (["text"] if text and not show_text else []) + (["sender"] if hidden else []) \
            + (["mentions or contact details"] if show_text and cleaned != text else [])
        shown = {"text": cleaned, "text_withheld": bool(text) and not show_text,
                 "sender_id": None if hidden else person,
                 "sender_observation": {"display_name": self.label(person)} if hidden
                 else {k: self.clean(observed[k]) if isinstance(observed[k], str) else observed[k]
                       for k in ("id", "username", "display_name", "flags") if k in observed},
                 "details": self.details(raw, role, show_text),
                 **{k: payload.get(k) for k in ("outgoing", "reply_to_message_id", "grouped_id", "sent_at", "edited_at",
                                                "has_media", "source")}}
        return self.minimise(event, shown, withheld, hide_actor=hidden)

    def hidden_names(self, raw):
        ranges = []
        for entity in (raw or {}).get("entities") or []:
            if isinstance(entity, dict) and entity.get("_") in ("MessageEntityMentionName", "InputMessageEntityMentionName") \
                    and isinstance(entity.get("offset"), int) and isinstance(entity.get("length"), int):
                person = entity.get("user_id")
                if isinstance(person, dict):
                    person = person.get("user_id")
                if person is not None and not self.shown(person):
                    ranges.append((entity["offset"], entity["length"], self.label(person)))
        return ranges

    def entities(self, raw):
        """The entities of a message, each with any part that covers a hidden person's name replaced by the label."""
        text, names = raw.get("message") or "", self.hidden_names(raw)
        for entity in raw.get("entities") or []:
            for item in message_details.entities(text, [entity]):
                start, end = entity["offset"], entity["offset"] + entity["length"]
                covered = [(max(offset, start) - start, min(offset + length, end) - max(offset, start), label)
                           for offset, length, label in names if offset < end and offset + length > start]
                if covered:
                    item["text"] = replace_ranges(item["text"], covered)
                    item.pop("href", None)
                yield item

    def details(self, raw, role, show_text):
        found = {k: v for k, v in message_details.details(raw).items() if k in (
            "forwarded_from", "via_bot_id", "author", "views", "forwards", "buttons",
            "replies", "reactions", "auto_delete_seconds", "protected", "album_id", "media_info")}
        entities = []
        for item in self.entities(raw) if show_text else []:
            item = {k: self.clean(v) if isinstance(v, str) else v for k, v in item.items()
                    if k in ("type", "text", "href", "user_id", "language", "document_id", "deceptive", "risk")}
            if isinstance(item.get("user_id"), dict):
                item["user_id"] = item["user_id"].get("user_id")
            hidden = item.get("user_id") is not None and not self.shown(item["user_id"])
            if hidden:
                item["user_id"] = item["text"] = self.label(item["user_id"])
                item.pop("href", None)
            elif item["type"] in ("phone", "email") and self.o.mask_contacts:
                item["text"] = "[phone]" if item["type"] == "phone" else "[e-mail]"
            else:
                item["text"] = self.clean(item["text"])
            entities.append(item)
        if entities:
            found["text_entities"] = entities
        forward = dict(found.get("forwarded_from") or {})
        for field in ("from_id", "saved_from_id"):
            if forward.get(field) is not None and not self.shown(forward[field]):
                forward[field] = self.label(forward[field])
        if self.o.others != "show" or not show_text:
            for field in ("from_name", "post_author"):
                forward.pop(field, None)
        else:
            forward = {k: self.clean(v) if isinstance(v, str) else v for k, v in forward.items()}
        found.pop("forwarded_from", None)
        if forward:
            found["forwarded_from"] = forward
        if found.get("via_bot_id") is not None and not self.shown(found["via_bot_id"]):
            found["via_bot_id"] = self.label(found["via_bot_id"])
        if not show_text or (role == "other" and self.o.others != "show"):
            found.pop("author", None)
        elif isinstance(found.get("author"), str):
            found["author"] = self.clean(found["author"])
        if not show_text:
            found.pop("buttons", None)
        elif found.get("buttons"):
            rows = []
            for row in found["buttons"].get("rows", []):
                buttons = []
                for button in row:
                    item = {k: self.clean(v) if isinstance(v, str) else v for k, v in button.items()
                            if k in ("type", "text", "url", "query", "copy_text", "user_id", "fwd_text")}
                    if item.get("user_id") is not None and not self.shown(item["user_id"]):
                        item["user_id"] = item["text"] = self.label(item["user_id"])
                    buttons.append(item)
                rows.append(buttons)
            found["buttons"] = {"inline": bool(found["buttons"].get("inline")), "rows": rows}
        if found.get("media_info"):
            technical = {"kind", "mime_type", "size", "document_id", "photo_id", "dc_id", "width", "height",
                         "duration_seconds", "self_destruct_seconds", "ephemeral_media", "spoiler"}
            textual = {"url", "site_name", "title", "file_name"} if show_text else set()
            if role == "other" and self.o.others != "show":
                textual.discard("file_name")
            found["media_info"] = {k: self.clean(v) if isinstance(v, str) else v
                                   for k, v in found["media_info"].items() if k in technical | textual}
        return found

    def attachment(self, event):
        payload = event["payload"]
        role = self.roles.get(payload.get("message_event"))
        if role is None:
            return self.leave()
        allowed = self.o.attachments == "all" or (self.o.attachments == "subjects" and role != "other")
        if event["kind"] == "media.saved":
            if not allowed:
                return self.leave()
            self.files.add(payload.get("media_sha256"))
        if role == "other" and self.o.others != "show" and payload.get("original_name"):
            return self.minimise(event, {k: v for k, v in payload.items() if k != "original_name"}, ["file name"])
        return self.keep(event)


def selection_text(options, titles, people, minimiser):
    subject = lambda person: " · ".join(x for x in ((people.get(person) or {}).get("display_name"),
                                                    "@" + people[person]["username"] if (people.get(person) or {}).get("username") else "",
                                                    "id " + str(person)) if x)
    return {"chats": [titles.get(chat) or str(chat) for chat in options.chats],
            "since": options.since.isoformat() if options.since else None,
            "until": options.until.isoformat() if options.until else None,
            "subjects": [subject(person) for person in options.subjects],
            "others": options.others, "text": options.text, "attachments": options.attachments,
            "avatars": options.avatars, "mask_contacts": options.mask_contacts,
            "pseudonyms": len(minimiser.labels)}


def people_csv(records):
    """Everyone who wrote or was listed by Telegram as a member, one line each, named by the latest record of them."""
    people, seen = {}, set()
    for event in records:
        payload, kind = event["payload"], event["kind"]
        listed = kind == "actor.profile"
        user_id, profile = (payload["user_id"], payload["profile"]) if listed else (
            payload.get("sender_id"), payload.get("sender_observation")) if kind in MESSAGE_KINDS else (None, None)
        if user_id is None:
            continue
        person = people.setdefault((event["chat_id"], user_id), {"profile": {}, "messages": 0, "times": [], "listed": "", "seq": 0})
        if profile:
            person["profile"], person["seq"] = profile, event["seq"]
        if listed:
            person["listed"] = event["observed_at"]
        elif kind != "message.edited" and (event["chat_id"], event["message_id"]) not in seen:
            seen.add((event["chat_id"], event["message_id"]))
            person["messages"] += 1
            sent = payload.get("sent_at")
            if sent:
                person["times"] = [min([sent, *person["times"]]), max([sent, *person["times"]])]
    if not people:
        return None
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(("chat_id", "user_id", "username", "name", "messages", "first_message_at", "last_message_at", "listed_as_member_at",
                     "bot", "premium", "marked_scam", "marked_fake", "deleted_account", "record"))
    for (chat, user_id), person in sorted(people.items(), key=lambda item: (item[0][0], -item[1]["messages"], item[0][1])):
        profile = person["profile"]
        flags = profile.get("flags") or {}
        writer.writerow([safe_cell(value) for value in (
            chat, user_id, profile.get("username"), profile.get("display_name"), person["messages"],
            *(person["times"] or ("", "")), person["listed"],
            *("yes" if flags.get(name) else "" for name in ("bot", "premium", "scam", "fake", "deleted")), person["seq"] or "")])
    return b"\xef\xbb\xbf" + out.getvalue().encode("utf-8")


def export(store, vault, options, report_options=None, people=None):
    report_options = report_options or report.resolved()
    directory = store.root / "temporary-exports"
    directory.mkdir(mode=0o700, exist_ok=True)
    temp = tempfile.NamedTemporaryFile(prefix="tgwitness-handover-", suffix=".zip", dir=directory, delete=False)
    path = Path(temp.name)
    temp.close()
    records_path, proofs_path = path.with_suffix(".jsonl"), path.with_suffix(".proofs")
    try:
        account = store.get_setting("account", None) or {}
        with store.snapshot() as snapshot:
            from .gap_analysis import settings as gap_settings
            survey = Survey(options.chats, gap_settings(store))

            def surveyed(events):
                for event in events:
                    survey.add(event)
                    yield event
            checked = verify_events(surveyed(snapshot.events()), vault.public_key)
            if options.others != "show" and any(
                    chat > 0 and chat != account.get("id") and chat not in options.subjects for chat in options.chats):
                raise HiddenPeer("A private chat is identified by the other person's ID and name. Add that person to the "
                                 "people to include, show everyone, or leave the chat out.")
            requests, previews = survey.interactions()
            minimiser = Minimiser(options, account.get("id"), survey.people, requests, previews)
            with records_path.open("wb") as out:
                for event in snapshot.events():
                    shown = minimiser.present(event)
                    if shown is not None:
                        out.write(canonical(shown) + b"\n")
            tree, count = continuity.Tree(snapshot.connection), checked["events"]
            merkle_root = tree.root(0, count).hex()
            with records_path.open("rb") as handle, proofs_path.open("wb") as out:
                for line in handle:
                    seq = json.loads(line)["seq"]
                    out.write(canonical({"seq": seq, "path": tree.inclusion(seq - 1, count)}) + b"\n")
                out.write(canonical({"seq": count, "head": True, "path": tree.inclusion(count - 1, count)}) + b"\n")
            titles = {t["chat_id"]: t["title"] for t in store.targets()
                      if t["chat_id"] in minimiser.chats and t.get("title")}
            from .board_handover import prepare as prepare_board
            board_export = prepare_board(snapshot, records_path, vault, options, minimiser, people)
        if not minimiser.messages:
            raise EmptySelection("No message in the journal matches these chats, period and people.")
        head = survey.head or {}
        journal = {"event_count": checked["events"], "head_hash": checked["head_hash"],
                   "head_signature": head.get("signature"), "merkle_root": merkle_root}
        coverage = survey.coverage.result()

        def records():
            with records_path.open("rb") as handle:
                for line in handle:
                    yield json.loads(line)

        digest = report.Digest()
        for record in records():
            digest.add(record)
        digest.hash_images(store.root / "media")
        summary = digest.result()
        summary["titles"] = {**titles, **summary["titles"]}
        selection = selection_text(options, summary["titles"], survey.people, minimiser)
        hashes, total, limit = {}, 0, tuning.value(store, "export_max_gib") * 1024**3
        created = utcnow()
        context = {"kind": "handover", "options": report_options, "report_id": str(uuid.uuid4()), "created_at": created,
                   "producer": producer(), "limits": LIMITS, "public_key": vault.public_key,
                   "fingerprint": checked["fingerprint"], "event_count": checked["events"],
                   "head_hash": checked["head_hash"], "digest": summary, "anchors": [], "files": {},
                   "account": account or None, "archive": True, "sign": vault.sign, "events_again": records,
                   "journal_verified": True,
                   "handover": {"purpose": options.purpose, "selection": selection, "counts": dict(minimiser.counts)}}
        if board_export:
            context["case_board"] = board_export["statement"]["material"]
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            def write_member(name, values):
                nonlocal total
                sha = hashlib.sha256()
                entry = zipfile.ZipInfo(name)
                entry.compress_type = zipfile.ZIP_STORED if name.startswith("media/") else zipfile.ZIP_DEFLATED
                with archive.open(entry, "w", force_zip64=True) as outgoing:
                    for chunk in values:
                        total += len(chunk)
                        if total > limit - 4 * 1024**2:
                            raise ValueError("Bundle exceeds the uncompressed size limit set in Parameters")
                        outgoing.write(chunk)
                        sha.update(chunk)
                hashes[name] = sha.hexdigest()
                return hashes[name]

            with records_path.open("rb") as handle:
                write_member("records.jsonl", iter(lambda: handle.read(1024 * 1024), b""))
            with proofs_path.open("rb") as handle:
                write_member("proofs.jsonl", iter(lambda: handle.read(1024 * 1024), b""))
            write_member("coverage.json", [json.dumps(coverage, ensure_ascii=False, indent=1).encode("utf-8")])
            if board_export:
                write_member("case-board.json", [canonical(board_export)])
            write_member("verify.py", [Path(__file__).with_name("verify.py").read_bytes()])
            verification_kit.write(write_member, report_options.get("language", "en"))
            write_indicators(write_member, summary.get("indicators"), context)
            if options.others == "show" and (listed := people_csv(records())):
                write_member("people.csv", [listed])
            for name in sorted(x for x in minimiser.files if isinstance(x, str) and re.fullmatch("[0-9a-f]{64}", x)):
                source = store.root / "media" / name
                if not source.is_file():
                    if (store.root / "storage.sqlite3").exists():
                        from .storage import Receipts
                        receipts = Receipts(store.root)
                        try:
                            receipt = receipts.get(name)
                        finally:
                            receipts.close()
                        if receipt and receipt["evicted"]:
                            raise RemoteAttachment("A selected attachment is in remote storage. Open Storage → Restore all files, "
                                                   "then create the handover again, or explicitly omit attachments.")
                    raise MissingAttachment("A selected attachment is missing. Restore the file, then create the "
                                            "handover again, or explicitly omit attachments.")
                with source.open("rb") as incoming:
                    if write_member("media/" + name, iter(lambda: incoming.read(1024 * 1024), b"")) != name:
                        raise ValueError("Attachment changed: " + name)
            context["records_sha256"] = hashes["records.jsonl"]
            write_member("custody.json", [json.dumps(report.custody(context), ensure_ascii=False,
                                                     indent=1).encode("utf-8")])
            if report_options.get("timeline"):
                context["viewer"] = write_viewer(write_member, "journal",
                    (viewer.journal_item(event, report_options.get("raw_records", True)) for event in records()),
                    None, summary.get("indicators"), report_options)
            english_original(context, write_member, hashes, "report",
                             lambda english: pdf_report.report_pdf(report.report_data(records, coverage, english),
                                                                   english, vault, records()),
                             lambda english: report.evidence_chunks(records(), coverage, english))
            context["files"] = dict(hashes)
            data = report.report_data(records, coverage, context)
            write_member("report.json", [report.sealed_json(data, context)])
            write_pdf(write_member, "report.pdf", lambda: pdf_report.report_pdf(data, context, vault, records()))
            context["files"] = dict(hashes)
            write_member("report.html", report.evidence_chunks(records(), coverage, context))
            listed = {**hashes, **dict.fromkeys(("README.txt", "SHA256SUMS", "manifest.json", "manifest.sig"), "")}
            write_member("README.txt", [report.readme(context, listed, "\n".join(LIMITS) + "\n")])
            write_member("SHA256SUMS", [report.sha256sums(hashes)])
            manifest = {"format": FORMAT, "created_at": created, "public_key": vault.public_key,
                        "fingerprint": fingerprint(vault.public_key), "producer": producer(),
                        "case": report.case_of(report_options), "purpose": options.purpose,
                        "journal": journal, "selection": options.model_dump(mode="json"),
                        "counts": dict(minimiser.counts), "pseudonyms": len(minimiser.labels), "limitations": LIMITS,
                        "report": report_entry(context, report_options), "files": hashes,
                        "case_assessment": data["case_assessment"]}
            manifest_bytes = canonical(manifest)
            archive.writestr("manifest.json", manifest_bytes)
            archive.writestr("manifest.sig", vault.sign(manifest_bytes))
        summary_record = {"purpose": options.purpose, "selection": options.model_dump(mode="json"),
                          "counts": dict(minimiser.counts), "pseudonyms": len(minimiser.labels),
                          "journal_event_count": checked["events"], "journal_head_hash": checked["head_hash"]}
        return path, summary_record
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    finally:
        records_path.unlink(missing_ok=True)
        proofs_path.unlink(missing_ok=True)
