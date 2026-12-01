import heapq
import html
import hashlib
import json
import struct
import tempfile
from itertools import islice
import re
from datetime import datetime

from . import activity_maps, case_assessment, i18n, message_details, report_layouts, sealed_index, snapshot_analytics
from .report_analytics import Presentation
from .report import DOSSIER_CSS, RECEIVED_RENAMED, RECEIVED_WHERE, Words, file_purpose, isolated, media_name, media_text, reactions_text, utc_text
from .store import canonical

MEDIA_PATH = re.compile(r'media/[0-9a-f]{64}\Z')


def delivered_file(identifier, sharing=False):
    """The name the panel and the download address deliver an account export, or with sharing its sharing copy, under;
    their verify commands point at it."""
    prefix = 'tgwitness-disclosure-' if sharing else 'tgwitness-account-export-'
    return prefix + re.sub(r'[^A-Za-z0-9_-]', '', str(identifier or '')) + '.zip'


COUNT_LABELS = {'messages': 'Messages', 'chats': 'Chats', 'media': 'Media files included',
                'media_saved': 'Media files included', 'media_skipped': 'Files skipped or unavailable',
                'media_hashed': 'Files with server hashes',
                'records': 'Records', 'chats_selected': 'Selected chats', 'withheld': 'Withheld by selection'}
SCOPE_LABELS = {'from_utc': 'From date (UTC)', 'to_utc': 'Until (UTC, exclusive)',
                'report_language': 'Report language', 'identity_mode': 'Names and user IDs',
                'text_mode': 'Message text', 'include_media': 'Include media files',
                'media_action': 'Selected media action', 'oversized_media': 'Oversized media',
                'own_messages_only': 'Only messages sent by this account',
                'sender_filter_count': 'Sender filters', 'text_filter_count': 'Text filters',
                'manual_redaction_count': 'Additional terms hidden',
                'disclosed_identity_count': 'Identities allowed to remain identifiable',
                'withheld_markers': 'Messages left out by the selection'}
VALUES = {'keep': 'Keep matching text', 'omit': 'Omit message text',
          'pseudonymize_all': 'Pseudonymize everyone', 'pseudonymize_third_parties': 'Pseudonymize third parties',
          'regular': 'Regular Telegram API', 'takeout': 'Telegram Takeout'}
VALUES.update(download='Download files', hashes_only='Save server hashes only', exclude='Exclude file bytes',
              collapsed='One marker for each run', each='One marker for each message')
REASONS = {'Stopped before acquisition completed.': 'Stopped before acquisition completed.',
           'media_type_not_selected': 'This type of file was not selected for the export.',
           'media_policy': 'File contents were left out by the export settings.',
           'duration_limit': 'Longer than the duration limit set for the export.',
           'per_file_limit': 'Larger than the size limit set for one file.',
           'total_budget': 'The size limit set for the whole export was reached.',
           'packaging_reserve': 'Not enough free disk space was left to save this file.',
           'hashes_only': 'File hashes saved; file bytes were not downloaded.',
           'hashes_unavailable': 'Telegram did not return hashes for this file.',
           'no_additional_data': 'Telegram returned no data for this file.'}
STOP_REASONS = {'user_finish': 'Not downloaded: stopped in the panel.',
                'deadline': 'Not downloaded: the session time ran out.',
                'packaging_reserve': 'Not downloaded: the remaining time was left for packaging.',
                'storage_limit': 'Not downloaded: the GitHub machine disk was nearly full.',
                'server_shutdown': 'Not downloaded: the GitHub machine stopped.'}
REASONS.update({sealed_index.REASONS[key][1]: label for key, label in STOP_REASONS.items()})
LIMIT_TEXTS = ("This session signed in less than 24 hours ago, so this export used the regular session instead of Takeout.",
               "With strict chosen chats the session list is not read, so when this session signed in is unknown; this "
               "export used the regular session instead of Takeout.",
               "Telegram asked to wait before a Takeout export; this export used the regular session.",
               "Regular API export cannot enumerate left channels and supergroups.",
               "Regular API contacts include Telegram users, not the complete saved phone contact list.")
ARCHIVE_FILES = {'export_results.html': 'Your chats, laid out the way Telegram shows them',
                 'index.html': 'The report: what was collected, how complete it is and how to check it',
                 'map.html': 'Activity map: when messages were written and which message numbers are missing',
                 'result.json': 'All chats in one file, in the Telegram Desktop JSON format',
                 'inventory.json': 'Chats and tasks fixed when the export started, signed',
                 'job.json': 'Export settings fixed when the export started',
                 'message-gaps.json': 'Message numbers missing from each chat',
                 'analytics.json': 'The figures behind the charts in the report',
                 'chats/': 'Chat pages for reading and for citing a record',
                 'data/': 'Authoritative records, one signed page per file',
                 'receipts/': 'A signed receipt for each page of records',
                 'hashes/': 'Hashes Telegram reported for files that were not downloaded',
                 'media/': 'Saved file, named by its SHA-256'}
ARCHIVE_START = ('export_results.html', 'index.html', 'map.html')
STATE_NOTES = {'missing': 'This chat was not exported. None of its messages are in this archive.',
               'partial': 'This chat was exported in part. Messages that acquisition did not reach are not in this archive.'}
CONTEXT_LABELS = {'archive_reference': 'Archive reference', 'created_at': 'Copy created',
                  'requested_at': 'Collection requested', 'captured_from': 'First recorded capture',
                  'captured_until': 'Last recorded capture'}
CSS = """
:root{color-scheme:light dark;--bg:#f3f5f8;--paper:#fff;--ink:#182438;--muted:#536174;--line:#dce2eb;--accent:#235dcc;--soft:#edf3ff;--warn:#fff5df}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.65 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:1060px;margin:auto;padding:40px 28px 64px}header{border-top:4px solid var(--accent);padding-top:22px;margin-bottom:28px}
.brand{font-size:12px;letter-spacing:.15em;font-weight:750;color:var(--accent)}h1{font-size:clamp(26px,5vw,42px);line-height:1.2;margin:12px 0}
h2{font-size:20px;line-height:1.4;margin:28px 0 12px}h3{font-size:16px;margin:0}p{margin:8px 0 14px}.muted,small{color:var(--muted)}
.lead{font-size:17px;max-width:80ch}.badge{display:inline-block;padding:3px 9px;background:var(--soft);border:1px solid var(--line);border-radius:5px;font-size:12px;font-weight:650}
.stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin:24px 0}.stat{padding:15px;background:var(--paper);border:1px solid var(--line);border-radius:10px;min-width:0}
.stat dt{font-size:12px;color:var(--muted)}.stat dd{font-size:26px;line-height:1.3;font-weight:700;font-variant-numeric:tabular-nums;margin:5px 0 0;overflow-wrap:anywhere}
.panel,.message{background:var(--paper);border:1px solid var(--line);border-radius:10px;padding:20px;margin:14px 0}.panel>h2:first-child{margin-top:0}.notice{background:var(--warn);border-inline-start:3px solid #d7a33e;padding:14px 18px;margin:18px 0}
.recipient-steps{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px 30px;padding-inline-start:22px;margin-bottom:0}.recipient-steps li{padding-inline-start:3px;margin:0}.recipient-steps p{font-size:13px;margin:4px 0 0}
.facts{display:grid;grid-template-columns:minmax(120px,1fr) minmax(0,3fr);gap:8px 18px;margin:0}.facts dt{color:var(--muted)}.facts dd{margin:0;min-width:0}
.chat-list{list-style:none;padding:0}.chat-list li[data-state]{border-inline-start:3px solid transparent;padding-inline-start:12px}.chat-list li[data-state=complete]{border-inline-start-color:#2f7d4f}.chat-list li[data-state=partial]{border-inline-start-color:#b7791f}.chat-list li[data-state=missing]{border-inline-start-color:#c0392b}.chat-title{display:grid;gap:2px;min-width:0}.chat-id{font:12px/1.4 ui-monospace,Cascadia Mono,Consolas,SF Mono,Menlo,DejaVu Sans Mono,Liberation Mono,monospace;color:var(--muted)}.chat-list li{display:flex;justify-content:space-between;gap:16px;padding:12px 0;border-bottom:1px solid var(--line)}
.message-head{display:flex;justify-content:space-between;align-items:baseline;gap:8px 20px;flex-wrap:wrap}.record-link{font-size:12px;white-space:nowrap}.message-meta,.record-citation{font-size:12px;color:var(--muted);margin:8px 0}.message-meta span{display:inline-block;margin-inline-end:16px}.record-citation{border-top:1px solid var(--line);padding-top:8px}.record-citation code{color:var(--ink)}.message:target{outline:2px solid var(--accent);outline-offset:3px}
.message-text{white-space:pre-wrap;overflow-wrap:anywhere;unicode-bidi:plaintext;margin:10px 0}.message-when{font-size:12px;color:var(--muted);white-space:nowrap}.record-citation details{border:0;margin:4px 0 0;padding:0}.record-citation>span{display:block}.attachment-preview{display:block;max-width:min(100%,420px);max-height:360px;border-radius:6px;margin:8px 0}.message.withheld{border-style:dashed;background:transparent}.reply-state{font-size:13px;color:var(--muted,#666);margin:8px 0 0}.user{unicode-bidi:plaintext;overflow-wrap:anywhere;min-width:0}
a{color:var(--accent);text-underline-offset:3px}a,code,pre,dd{overflow-wrap:anywhere}.message{overflow-wrap:anywhere;min-width:0}.message pre{max-width:100%}pre{white-space:pre-wrap;font:12px/1.6 ui-monospace,Cascadia Mono,Consolas,SF Mono,Menlo,DejaVu Sans Mono,Liberation Mono,monospace;margin:12px 0 0}
nav{display:flex;gap:8px 18px;flex-wrap:wrap;margin:18px 0;font-size:13px}nav a{padding:4px 0}
.transcript-pages{align-items:center}.transcript-page-numbers{display:inline-flex;align-items:center;flex-wrap:wrap;gap:6px;direction:ltr}.transcript-page-numbers a,.transcript-page-numbers [aria-current]{display:inline-grid;place-items:center;min-width:36px;min-height:36px;padding:4px 8px;border:1px solid var(--line);border-radius:5px;text-decoration:none;font-variant-numeric:tabular-nums}.transcript-page-numbers [aria-current]{background:var(--soft);color:var(--accent);font-weight:700;border-color:var(--accent)}
.account-dossier.transcript-index .account-cover{padding:24px 28px;margin-bottom:16px}.account-dossier.transcript-index .account-cover h1{font-size:clamp(25px,4vw,38px);margin:14px 0;max-width:none}.account-dossier.transcript-index .account-cover .lead{font-size:14px}.transcript-summary{display:flex;gap:24px 44px;flex-wrap:wrap;margin:20px 0}.transcript-summary dt{font-size:12px;color:var(--muted)}.transcript-summary dd{margin:4px 0 0;font:600 25px/1.3 ui-monospace,Cascadia Mono,Consolas,SF Mono,Menlo,DejaVu Sans Mono,Liberation Mono,monospace}
.transcript-calendar h3{font:600 20px/1.5 ui-monospace,Cascadia Mono,Consolas,SF Mono,Menlo,DejaVu Sans Mono,Liberation Mono,monospace;margin-top:24px}.transcript-months{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px;margin:10px 0 22px}.transcript-months>a,.transcript-months>span{display:flex;flex-direction:column;gap:4px;padding:10px 6px;text-align:center;border:1px solid var(--line);border-radius:6px;text-decoration:none;min-width:0;overflow-wrap:anywhere}.transcript-months>a{background:var(--paper);border-bottom:3px solid var(--accent)}.transcript-months>span{color:var(--muted)}.transcript-months small{font-variant-numeric:tabular-nums}
.transcript-page-list{list-style:none;padding:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:6px}.transcript-page-list li{margin:0;min-width:0}.transcript-page-list a{display:grid;gap:1px;padding:8px 12px;border:1px solid var(--line);border-radius:6px;text-decoration:none;background:var(--paper);font-size:13px}.transcript-page-list small{font-size:11.5px}.transcript-months a:focus-visible,.transcript-page-list a:focus-visible,.transcript-pages a:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
@media(max-width:600px){.transcript-months{grid-template-columns:repeat(3,minmax(0,1fr))}.transcript-page-list{grid-template-columns:repeat(2,minmax(0,1fr))}.account-dossier.transcript-index .account-cover{padding:20px}}
code{font:12px/1.6 ui-monospace,Cascadia Mono,Consolas,SF Mono,Menlo,DejaVu Sans Mono,Liberation Mono,monospace}.command{display:block;padding:12px;background:var(--bg);border:1px solid var(--line);border-radius:6px;white-space:pre-wrap;direction:ltr;unicode-bidi:plaintext}
details{border-top:1px solid var(--line);padding-top:10px;margin-top:16px}summary{cursor:pointer;color:var(--muted);font-size:12px}li{margin-bottom:7px}footer{border-top:1px solid var(--line);margin-top:32px;padding-top:16px;font-size:12px;color:var(--muted)}
@media(prefers-color-scheme:dark){:root{--bg:#101722;--paper:#182231;--ink:#e8eef8;--muted:#abb8cb;--line:#354258;--accent:#9cc0ff;--soft:#233553;--warn:#332c1f}}
@media(max-width:600px){main{padding:24px 16px 40px}.stats{grid-template-columns:repeat(2,minmax(0,1fr))}.recipient-steps{grid-template-columns:1fr}.panel,.message{padding:15px}.facts{grid-template-columns:1fr;gap:2px}.facts dd{margin-bottom:10px}.chat-list li{flex-wrap:wrap}}
@page{margin:14mm}
@media print{
:root{color-scheme:light;--bg:#fff;--paper:#fff;--ink:#111;--muted:#444;--line:#bbb;--accent:#111;--soft:#fff;--warn:#fff}main{max-width:none;padding:0}body{font-size:9pt;line-height:1.4}
header{border-top-width:2px;padding-top:8px;margin-bottom:10px}h1{font-size:22pt;margin:7px 0}.lead{font-size:10pt}h2{font-size:13pt;margin:16px 0 8px;break-after:avoid}h3{font-size:10pt}p{margin:5px 0 8px}nav,details{display:none}
.panel,.message{padding:10px;margin:9px 0;border-radius:0}.recipient-guide,.stat,.message{break-inside:avoid}.recipient-steps{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px 22px}.recipient-steps p,.message-meta,.record-citation,.record-link{font-size:8pt}
.stats{grid-template-columns:repeat(3,minmax(0,1fr));margin:12px 0;gap:8px}.stat{padding:8px;border-radius:0}.stat dd{font-size:17pt}.stat dt,.badge{font-size:8pt}.facts{grid-template-columns:minmax(120px,1fr) minmax(0,3fr);gap:4px 12px}.facts dd{margin-bottom:0}.notice{margin:10px 0;padding:8px 10px}
.message-head,.message-meta{break-after:avoid}.message-text{margin:9px 0;orphans:3;widows:3}.record-citation{break-before:avoid}a{color:inherit;text-decoration:none}.chat-list li{padding:6px 0}.command{font-size:8pt;padding:8px}footer{margin-top:16px;padding-top:8px;font-size:8pt}}
"""


def validate_language(value):
    if value not in i18n.LANGUAGES:
        raise ValueError('Unsupported report language')
    return value


def e(value):
    return html.escape('' if value is None else str(value), quote=True)


def text(value):
    return value if isinstance(value, str) else ''


def encoded(value):
    return value.encode('utf-8')


def technical(value, say):
    return '<details><summary>' + e(say('Technical details')) + '</summary><pre dir="ltr">' + e(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)) + '</pre></details>'


class Record(dict):
    __slots__ = ('source',)


def filled(value):
    if isinstance(value, dict):
        kept = {key: filled(item) for key, item in value.items()}
        return {key: item for key, item in kept.items() if item is not None and item is not False and item not in ('', [], {})}
    if isinstance(value, list):
        return [filled(item) for item in value]
    return value


def readable(value, depth=0):
    flat = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(', ', ': '))
    if not isinstance(value, (dict, list)) or not value or depth + len(flat) <= 96:
        return flat
    pad = ' ' * (depth + 1)
    if isinstance(value, dict):
        items = [pad + json.dumps(key, ensure_ascii=False) + ': ' + readable(value[key], depth + 1) for key in sorted(value)]
        return '{\n' + ',\n'.join(items) + '\n' + ' ' * depth + '}'
    return '[\n' + ',\n'.join(pad + readable(item, depth + 1) for item in value) + '\n' + ' ' * depth + ']'


def record_details(row, say):
    return ('<details><summary>' + e(say('Technical details')) + '</summary><pre dir="ltr">'
            + html.escape(readable(filled(row)), quote=False) + '</pre></details>')


def record_source(row, say, prefix):
    source = getattr(row, 'source', None)
    if not source:
        return ''
    file, line, digest = source
    return ('<span>' + e(say('Source')) + ': <a href="' + e(prefix + file) + '"><code dir="ltr">' + e(file)
            + '</code></a> · ' + e(say('line {line}', line=line)) + ' · SHA-256 <code dir="ltr">' + e(digest) + '</code></span>')


def timestamp(value, say):
    raw = text(value)
    if not raw:
        return e(say('Not recorded'))
    try:
        date = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    except ValueError:
        return '<span class="user" dir="auto">' + e(raw) + '</span> · ' + e(say('Date format not recognized'))
    if date.utcoffset() is None:
        zone = say('Timezone not recorded')
        shown = raw.replace('T', ' ')
    else:
        offset = date.strftime('%z')
        zone = 'UTC' if not date.utcoffset() else 'UTC' + offset[:3] + ':' + offset[3:5] + (':' + offset[5:] if len(offset) > 5 else '')
        shown = date.replace(tzinfo=None).isoformat(sep=' ', timespec='seconds')
    return '<time dir="ltr" datetime="' + e(raw) + '">' + e(shown) + '</time> · <bdi>' + e(zone) + '</bdi>'


def recipient_guide(say, sharing=False):
    steps = [
        (say('Open'), say('Keep the ZIP unchanged. Extract all files together, then open index.html in your browser. No internet connection is needed.')),
        (say('Read'), say('Check the scope below, then read the messages. Names or text may have been changed or omitted.') if sharing else
         say('Check the selected scope and coverage, then open a chat from the list.')),
        (say('Cite'), say('Cite the archive reference, the file path and the record reference beside a message. Record numbers apply only to this copy.')),
        (say('Check'), say("Before relying on this copy, ask for the ZIP verification result and confirm the signer's key through a separate trusted channel.")),
    ]
    return ('<section class="panel recipient-guide" id="start"><h2>' + e(say('Start here')) + '</h2><ol class="recipient-steps">' +
            ''.join('<li><h3>' + e(title) + '</h3><p>' + e(body) + '</p></li>' for title, body in steps) +
            '</ol><p><a href="#verification">' + e(say('How to check the ZIP')) + '</a></p></section>')


def copy_context(context, say, sharing=False):
    parts = ['<section class="panel" id="context"><h2>' + e(say('About this copy')) + '</h2><dl class="facts">']
    for key, label in CONTEXT_LABELS.items():
        if sharing and key not in ('archive_reference', 'created_at'):
            continue
        value = text(context.get(key))
        if value:
            shown = '<code dir="ltr">' + e(value) + '</code>' if key == 'archive_reference' else timestamp(value, say)
            parts.append('<dt>' + e(say(label)) + '</dt><dd>' + shown + '</dd>')
    if not sharing:
        method = context.get('options', {}).get('transport')
        if method in ('regular', 'takeout'):
            parts.append('<dt>' + e(say('Collection method')) + '</dt><dd>' + e(say(VALUES[method])) + '</dd>')
    parts.append('<dt>' + e(say('Report language')) + '</dt><dd><bdi>' + e(sealed_index.LANGUAGE_NAMES.get(say.language, say.language)) + '</bdi></dd></dl>')
    parts.append('<p class="muted">' + e(say('Times retain their recorded timezone. UTC is the common time reference; an offset shows the difference from UTC. Missing timezones are marked.')) + '</p>')
    if not sharing and (context.get('captured_from') or context.get('captured_until')):
        parts.append('<p class="muted">' + e(say("Capture times come from the collector's clock. Collection may pause or resume between the first and last recorded capture.")) + '</p>')
    return ''.join(parts) + '</section>'


def opening(context, title, sharing=False, compact=False):
    say = Words(context.get('report_language', 'en'))
    kind = say('Sharing copy') if sharing else say('Account export')
    lead = (say('A minimized, signed copy for review and sharing. The original account export is unchanged.') if sharing else
            say('A snapshot of history visible to this Telegram account during acquisition.'))
    design = Presentation.model_validate(context.get('presentation') or {}).design
    template = {'quire': 'editorial', 'atlas': 'analytical'}.get(design, 'dossier')
    layout_attribute = ' data-report-design="' + design + '"' if design in report_layouts.DESIGNS else ''
    script_policy = (' script-src ' + report_layouts.report_profile.SCRIPT_HASH + ';') if design == 'profile_overview' else ''
    yield encoded('<!doctype html><html data-template="' + template + '"' + layout_attribute + ' lang="' + say.language + '" dir="' + say.direction + '"><head><meta charset="utf-8">'
                  '<meta name="viewport" content="width=device-width,initial-scale=1">'
                  '<meta http-equiv="Content-Security-Policy" content="default-src &#39;none&#39;; style-src &#39;unsafe-inline&#39;; img-src &#39;self&#39; file:; media-src &#39;self&#39; file:; base-uri &#39;none&#39;; form-action &#39;none&#39;;' + e(script_policy) + '">'
                  '<title>' + e(title) + ' · TgWitness</title><style>' + CSS + case_assessment.CSS + DOSSIER_CSS + report_layouts.CSS + activity_maps.CSS + '</style></head><body class="dossier account-dossier' + (' transcript-index' if compact else '') + '"><main>'
                  '<header class="account-cover"><div class="cover-register"><span dir="ltr">TG / WITNESS</span><span>'
                  + e(say('Evidence dossier')) + '</span></div><p class="badge">' + e(kind) + '</p>'
                  '<h1 class="user" dir="auto">' + e(title) + '</h1><p class="lead">' + e(lead) + '</p></header>')


def stats(counts, say):
    parts = ['<dl class="stats">']
    unreached = counts.get('media_not_reached') if type(counts.get('media_not_reached')) is int else 0
    for key, label in COUNT_LABELS.items():
        value = counts.get(key)
        if key == 'media_skipped' and type(value) is int:
            value -= min(value, unreached)
        hidden = key in ('media_skipped', 'media_hashed') and value == 0 or key == 'records' and value == counts.get('messages')
        if not hidden and type(value) is int and value >= 0:
            parts.append('<div class="stat"><dt>' + e(say(label)) + '</dt><dd>' + str(activity_maps.thousands(say, value)) + '</dd></div>')
        if key == 'media_skipped' and unreached:
            parts.append('<div class="stat"><dt>' + e(say('Files not reached before collection stopped')) + '</dt><dd>'
                         + str(activity_maps.thousands(say, unreached)) + '</dd></div>')
    return ''.join(parts) + '</dl>'


def scope(policy, say, sharing=False):
    parts = ['<section class="panel"><h2>' + e(say('Selected scope')) + '</h2><dl class="facts">']
    for key, label in SCOPE_LABELS.items():
        value = policy.get(key)
        if not sharing and key in ('sender_filter_count', 'text_filter_count'):
            terms = policy.get('sender_ids' if key == 'sender_filter_count' else 'text_contains', ())
            value = len(terms) if isinstance(terms, (list, tuple)) else value
        if value is None or value == '' or key == 'report_language':
            continue
        if key.endswith('_count') and value == 0 or key == 'own_messages_only' and value is False:
            continue
        if type(value) is bool:
            shown = say('Yes') if value else say('No')
        elif key == 'identity_mode' and value == 'keep':
            shown = say('Keep identities')
        else:
            shown = say(VALUES.get(value, value)) if isinstance(value, str) else str(value)
        parts.append('<dt>' + e(say(label)) + '</dt><dd class="user" dir="auto">' + e(shown) + '</dd>')
    if not policy.get('from_utc') and not policy.get('to_utc'):
        parts.append('<dt>' + e(say('History dates')) + '</dt><dd>' +
                     e(say('No additional date restriction') if sharing else say('Full visible history')) + '</dd>')
    parts.append('</dl>')
    parts.append('<p class="muted">' + e(say('Inactive filters are not listed. Public settings are recorded in manifest.json.') if sharing else
                                        say('Inactive filters are not listed. The archive retains the full saved settings.')) + '</p>')
    if sharing:
        parts.append('<p>' + e(say('Account profile, contacts and other account metadata are not included. Some message fields are omitted; consult messages.jsonl for the retained fields.')) + '</p>')
    purpose = text(policy.get('purpose'))
    if purpose:
        parts.append('<h3>' + e(say('Disclosure purpose') if sharing else say('Collection purpose')) +
                     '</h3><p class="user" dir="auto">' + e(purpose) + '</p>')
    if not sharing:
        parts.append(technical(policy, say))
    parts.append('</section>')
    return ''.join(parts)


def command_html(text):
    return '<code class="command" dir="ltr">' + ' '.join('<span>' + e(token) + '</span>' for token in text.split()) + '</code>'


def hash_html(value):
    if isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value):
        return '<code class="hash" dir="ltr">' + ''.join('<span>' + value[i:i + 4] + '</span>' for i in range(0, 64, 4)) + '</code>'
    return '<code dir="ltr">' + e(value) + '</code>'


def verification(context, say, sharing=False):
    name = context['archive_name']
    parts = ['<section id="verification"><h2>' + e(say('Verification')) + '</h2><p>' +
             e(say('TgWitness signs this archive with the collector key; a change to any file breaks the signature.')) + '</p>',
             '<p>' + e(say('This HTML is protected by the archive manifest. Verify the ZIP; this page alone has no standalone signature.')) + '</p>',
             '<p>' + e(say("Get the signer's key fingerprint from a trusted channel, not from this archive.")) + '</p>',
             '<h3>' + e(say('Signing key fingerprint (SHA-256)')) + '</h3><p>' + hash_html(context.get('fingerprint')) + '</p>',
             '<p>' + e(say('Run the verifier from an independently trusted installation.')) + ' ' +
             e(say(RECEIVED_WHERE, name=name)) + ' ' + e(say(RECEIVED_RENAMED)) + '</p>' +
             command_html('python verify.py ../' + name + ' --fingerprint TRUSTED_SHA256')]
    if sharing:
        parts += ['<p>' + e(say('Optional source comparison checks the archive reference, not the correctness of filtering or redaction.')) + '</p>',
                  command_html('python verify.py ../' + name + ' --fingerprint TRUSTED_SHA256 --evidence ../' + context['source_archive_name']),
                  '<p>' + e(say('Source archive SHA-256')) + ': <code dir="ltr">' + e(context.get('source_archive_sha256')) + '</code></p>']
    parts.append('</section><section><h2>' + e(say('Reading this record')) + '</h2><ul>')
    for limitation in context.get('limitations', ()):
        if isinstance(limitation, str):
            parts.append('<li>' + e(say(limitation)) + '</li>')
    parts.append('</ul></section>')
    return ''.join(parts)


def ending(say):
    return encoded('<footer><p>' + e(say('Report labels may include English fallbacks. Original messages are not translated.')) +
                   '</p><p>' + e(say('Message text and dates can still identify people. Review the full copy and included files before sharing.')) +
                   '</p></footer></main></body></html>')


def account_index(context, chats):
    if (context.get('presentation') or {}).get('design') in report_layouts.DESIGNS:
        from .account_report_layouts import index
        yield from index(context, chats)
        return
    say = Words(context.get('report_language', 'en'))
    yield from opening(context, say('Account export'))
    yield encoded('<nav><a href="#chats">' + e(say('Chats')) + '</a>' + map_link(context, say)
                  + '<a href="#coverage">' + e(say('Coverage')) + '</a><a href="#case-assessment">' + e(say(case_assessment.TITLE))
                  + '</a><a href="#start">' + e(say('Start here')) + '</a><a href="#verification">' + e(say('Verification')) + '</a></nav>')
    yield encoded(archive_views(context, say))
    yield encoded(stats(context.get('counts', {}), say))
    yield from chats_section(chats, say)
    yield from coverage_section(context, say)
    yield from omissions_section(context, say)
    yield encoded(copy_context(context, say) + scope(context.get('options', {}), say))
    yield encoded(snapshot_analytics.html_section(context.get('analytics'), context.get('presentation', {}), say))
    yield encoded(case_assessment.html(case_assessment.snapshot(context), say))
    yield encoded('<p class="notice">' + e(say('Original account data may contain personal information. Prepare a separate minimized copy before sharing.')) + '</p>')
    yield encoded(recipient_guide(say))
    yield encoded(verification(context, say))
    yield ending(say)


def map_link(context, say):
    return ('<a href="' + e(context['activity_map']) + '">' + e(say('Activity map')) + '</a>') if context.get('activity_map') else ''


def archive_views(context, say):
    mode = context.get('options', {}).get('export_format')
    if mode not in ('telegram_html', 'telegram_json', 'telegram_both'):
        return ''
    links = []
    if mode in ('telegram_html', 'telegram_both'):
        links.append('<a href="export_results.html"><strong>' + e(say('Chats')) + '</strong> · HTML</a>')
    if mode in ('telegram_json', 'telegram_both'):
        links.append('<a href="result.json" download><strong>JSON</strong> · result.json</a>')
    links.extend((map_link(context, say), '<a href="#verification">' + e(say('Verification')) + '</a>'))
    return ('<section class="panel archive-views"><h2>' + e(say('Open your export')) + '</h2><p>'
            + e(say('Read your chats offline. Open the report for charts, collection details and signature checks.'))
            + '</p><nav>' + ''.join(links) + '</nav></section>')


def account_map_page(context, activity, gaps, chats):
    say = Words(context.get('report_language', 'en'))
    yield from opening(context, say('Activity map'))
    yield encoded('<p><a href="index.html">← ' + e(say('Account export')) + '</a></p>')
    yield encoded(activity_maps.account_map(activity, gaps, chats, say))
    yield encoded(verification(context, say))
    yield ending(say)


def chat_map(context, activity, gaps, chat):
    return activity_maps.chat_map(activity, gaps, chat, Words(context.get('report_language', 'en')))


def gap_marks(context, say, current=None, last=False):
    placer = context.get('gap_markers')
    if placer is None:
        return ''
    found = placer.rest() if last else placer.before(current)
    page = (context.get('pagination') or {}).get('file')
    if page:
        for marker in found:
            placer.locations[(marker[0], marker[1])] = page + '#' + activity_maps.marker_anchor(marker)
    return ''.join(activity_maps.marker_html(marker, say) for marker in found)


def coverage_section(context, say):
    coverage = context.get('coverage', {})
    complete = (context.get('complete_within_scope') is True and coverage.get('inventory_complete') is True
                and type(coverage.get('failures')) is int and coverage['failures'] == 0
                and type(coverage.get('tasks_total')) is int and coverage.get('tasks_done') == coverage['tasks_total'])
    limits, failures = context.get('known_limits'), coverage.get('failures')
    split = isinstance(limits, list) and type(failures) is int
    counts = context.get('counts') or {}
    files, steps = (counts.get(key) if type(counts.get(key)) is int else 0 for key in ('media_not_reached', 'steps_not_reached'))
    limited = (not complete and split and limits and failures == len(limits) and not files and not steps
               and coverage.get('inventory_complete') is True and not coverage.get('omitted')
               and type(coverage.get('tasks_total')) is int and coverage.get('tasks_done') == coverage['tasks_total'])
    yield encoded('<section id="coverage"><h2>' + e(say('Coverage')) + '</h2><p class="badge">' +
                  e(say('Completed within selected scope') if complete else say('Finished with known limits') if limited
                    else say('Partial acquisition')) + '</p><p>' +
                  e(say('Acquisition is not an atomic account snapshot. Deleted, inaccessible or previously edited data may be unavailable.')) + '</p><dl class="facts">')
    for label, value in (('Tasks completed', coverage.get('tasks_done')), ('Tasks planned', coverage.get('tasks_total')),
                         *((('Failed pages and files', max(0, failures - len(limits) - files - steps)), ('Known limits', len(limits)),
                            ('Files not reached before collection stopped', files or None), ('Export steps not reached before collection stopped', steps or None))
                           if split else (('Failures and gaps', failures),))):
        if type(value) is int:
            yield encoded('<dt>' + e(say(label)) + '</dt><dd>' + str(value) + '</dd>')
    yield encoded('</dl>' + technical(coverage, say) + '</section>')


def chats_section(chats, say):
    yield encoded('<section id="chats"><h2>' + e(say('Chats')) + '</h2><ul class="chat-list">')
    for chat in chats:
        if type(chat.get('id')) is not int:
            continue
        state = chat.get('export_state') if chat.get('export_state') in ('complete', 'partial', 'missing') else 'unknown'
        yield encoded('<li data-state="' + state + '"><span class="chat-title"><a class="user" dir="auto" href="chats/' + str(chat['id']) + '.html">' +
                      e(text(chat.get('title')) or str(chat['id'])) + '</a><small class="chat-id" dir="ltr">' + e(say('ID {id}', id=chat['id']))
                      + '</small></span><span>' + e(chat_note(chat, say)) + '</span></li>')
    yield encoded('</ul></section>')


def omissions_section(context, say):
    coverage = context.get('coverage', {})
    yield encoded('<section><h2>' + e(say('Omissions and unavailable data')) + '</h2><ul>')
    omissions = context.get('omissions', ())
    if not omissions:
        note = (say('See signed page receipts for recorded acquisition failures.') if coverage.get('failures') else
                say('No acquisition gaps recorded. User-selected exclusions still apply.'))
        yield encoded('<li>' + e(note) + '</li>')
    for omission in omissions:
        if isinstance(omission, str):
            shown = say(omission) if omission in LIMIT_TEXTS else omission
        elif isinstance(omission, dict):
            shown = ' · '.join(str(omission.get(key, '')) for key in ('section', 'reason') if omission.get(key))
        else:
            continue
        yield encoded('<li class="user" dir="auto">' + e(shown) + '</li>')
    yield encoded('</ul><p>' + e(say('Signed JSONL pages and capture receipts are authoritative. Other account data is retained in those pages.')) + '</p></section>')


WITHHELD_RULE_LABELS = {'sender': 'sender not selected', 'text': 'text filter not matched',
                        'period': 'outside the selected period'}
REPLY_STATE_LABELS = {'disclosed': 'This reply answers a message included in this copy.',
                      'withheld': 'This reply answers a message withheld by the selection.',
                      'not_in_source': 'This reply answers a message that is not in the source export.'}


def withheld_card(message, say, reference, marker, page_path):
    rules = ', '.join(say(WITHHELD_RULE_LABELS[rule]) for rule in message.get('rules') or [])
    return ('<article class="message withheld" id="' + reference + '"' + marker + '><p class="message-text"><strong>'
            + e(say('Withheld by selection')) + '</strong> \u2014 ' + e(say('Rule: {rules}', rules=rules)) + '</p><p class="muted">'
            + e(say('Messages left out here: {count}. A withheld message is not a deletion and not a gap in collection.',
                    count=message.get('count', 1)))
            + '</p><p class="record-citation">' + e(say('Record reference')) + ': <code dir="ltr">' + e(page_path) + '#'
            + reference + '</code></p></article>')


def shared_row(row):
    chat = row.get('chat') if isinstance(row.get('chat'), dict) else {}
    message = row.get('message') if isinstance(row.get('message'), dict) else {}
    safe_chat = {key: chat[key] for key in ('id', 'title', 'kind') if type(chat.get(key)) in (str, int)}
    safe_message = {key: message[key] for key in ('id', 'date', 'edited', 'from_id', 'sender', 'username', 'text')
                    if key in message and (type(message[key]) in (str, int) or message[key] is None)}
    if type(message.get('outgoing')) is bool:
        safe_message['outgoing'] = message['outgoing']
    if message.get('state') in ('disclosed', 'withheld'):
        safe_message['state'] = message['state']
    if message.get('state') == 'withheld':
        safe_message['rules'] = [rule for rule in WITHHELD_RULE_LABELS if rule in (message.get('rules') or [])]
        safe_message['count'] = message['count'] if type(message.get('count')) is int else 1
    reply = message.get('reply_to')
    if isinstance(reply, dict) and reply.get('state') in REPLY_STATE_LABELS and type(reply.get('id')) in (str, int):
        safe_message['reply_to'] = {'id': reply['id'], 'state': reply['state']}
    safe_message['attachments'] = []
    for attachment in message.get('attachments', ()):
        if isinstance(attachment, dict) and attachment.get('outcome') == 'saved' and MEDIA_PATH.fullmatch(text(attachment.get('file'))):
            safe = {'outcome': 'saved', 'file': attachment['file']}
            if isinstance(attachment.get('sha256'), str) and re.fullmatch('[0-9a-f]{64}', attachment['sha256']):
                safe['sha256'] = attachment['sha256']
            if type(attachment.get('bytes')) is int and attachment['bytes'] >= 0:
                safe['bytes'] = attachment['bytes']
            safe_message['attachments'].append(safe)
    return {'chat': safe_chat, 'message': safe_message}


SERVICE_LABELS = {'MessageActionChatAddUser': 'added a member', 'MessageActionChatDeleteUser': 'removed a member or left',
                  'MessageActionChatJoinedByLink': 'joined via invite link',
                  'MessageActionChatJoinedByRequest': 'joined after a join request', 'MessageActionPinMessage': 'pinned a message',
                  'MessageActionChatEditTitle': 'changed the chat name', 'MessageActionChatEditPhoto': 'changed the chat photo',
                  'MessageActionChatCreate': 'created the group', 'MessageActionChannelCreate': 'created the channel'}


def service_line(message, say, group=False):
    action = message.get('action')
    if message.get('_') != 'MessageService' or not isinstance(action, dict) or not isinstance(action.get('_'), str):
        return ''
    kind, title = action['_'], text(action.get('title'))
    reply = message.get('reply_to')
    pinned = reply.get('reply_to_msg_id') if isinstance(reply, dict) else None
    if kind == 'MessageActionChatEditTitle' and title:
        return say('changed the chat name to “{title}”', title=title)
    if kind == 'MessageActionTopicCreate' and title:
        return say('created the topic “{title}”', title=title)
    if kind == 'MessageActionPinMessage' and type(pinned) is int:
        return say('pinned a message, number {n}', n=pinned)
    if kind == 'MessageActionChannelCreate' and group:
        return say(SERVICE_LABELS['MessageActionChatCreate'])
    if kind in SERVICE_LABELS:
        return say(SERVICE_LABELS[kind])
    return say('Service message') + ': ' + re.sub(r'([a-z])([A-Z])', r'\1 \2', kind.removeprefix('MessageAction')).lower()


def link_lines(message, body, say):
    entities = message.get('entities')
    if not isinstance(entities, list) or not body:
        return []
    units, lines = body.encode('utf-16-le'), []
    for entity in entities[:50]:
        if not isinstance(entity, dict) or entity.get('_') != 'MessageEntityTextUrl' or not isinstance(entity.get('url'), str):
            continue
        offset, length = entity.get('offset'), entity.get('length')
        if type(offset) is not int or type(length) is not int or offset < 0 or length <= 0:
            continue
        shown = units[offset * 2:(offset + length) * 2].decode('utf-16-le', 'ignore')
        line = say('Link text “{shown}” opens {url}', shown=shown[:80], url=entity['url'][:300])
        if message_details.deceptive(shown, entity['url']):
            line += ' · ' + say('The visible web address is not where the link goes.')
        lines.append(line)
    return lines


def forward_line(message, say):
    origin = message.get('fwd_from')
    if not isinstance(origin, dict):
        return ''
    source = text(origin.get('from_name'))
    peer = origin.get('from_id')
    if not source and isinstance(peer, dict):
        for key in ('channel_id', 'user_id', 'chat_id'):
            if type(peer.get(key)) is int:
                source = say('ID {id}', id=peer[key])
                break
    source = source or say('Sender not available')
    if type(origin.get('channel_post')) is int:
        source += ' #' + str(origin['channel_post'])
    if text(origin.get('post_author')):
        source += ' · ' + text(origin['post_author'])
    if text(origin.get('date')):
        source += ' · ' + isolated(say, utc_text(origin['date']))
    return say('Forwarded from {name}', name=source)


def reaction_line(message, say):
    found = message_details.reactions(message.get('reactions'))
    return say('reactions: {list}', list=reactions_text(found)) if found else ''


def reply_line(message, say):
    if message.get('_') == 'MessageService':
        return ''
    reply = message.get('reply_to')
    if not isinstance(reply, dict) or reply.get('reply_to_peer_id') is not None or type(reply.get('reply_to_msg_id')) is not int:
        return ''
    number = reply['reply_to_msg_id']
    if reply.get('forum_topic') is True and number == (reply.get('reply_to_top_id') or number):
        return ''
    return say('Reply to message #{id}', id=number)


def message_card(row, say, prefix='', sharing=False, number=1, page_path='index.html', group=False):
    if sharing:
        row = shared_row(row)
        chat, message = row['chat'], row['message']
        sender = text(message.get('sender'))
    else:
        chat, message = {}, row
        person = message.get('sender')
        sender = ' '.join(text(person.get(key)) for key in ('first_name', 'last_name')).strip() if isinstance(person, dict) else ''
        sender = sender or (text(person.get('title')) if isinstance(person, dict) else text(person)) or text(message.get('from'))
    sender = sender or say('Service message' if message.get('_') == 'MessageService' else 'Sender not available')
    body = next((message[key] for key in ('text', 'message', 'caption') if isinstance(message.get(key), str) and message[key]), '')
    identifier = message.get('id')
    marker = ' data-message-id="' + e(identifier) + '"' if type(identifier) in (str, int) else ''
    reference = f'record-{number:06d}'
    if sharing and message.get('state') == 'withheld':
        return withheld_card(message, say, reference, marker, page_path)
    parts = ['<article class="message" id="' + reference + '"' + marker + '><div class="message-head"><h3 class="user" dir="auto">' + e(sender) +
             '</h3><span class="message-when">' + timestamp(message.get('date'), say) + ' · <a class="record-link" href="#' + reference + '">'
             + e(say('Record')) + ' <bdi>' + f'{number:06d}' + '</bdi></a></span></div>']
    edited = text(message.get('edited')) or text(message.get('edit_date'))
    if edited:
        parts.append('<p class="message-meta">' + e(say('Edited date')) + ': ' + timestamp(edited, say) + '</p>')
    if sharing:
        parts.append('<p class="muted user" dir="auto">' + e(text(chat.get('title'))) + '</p>')
    if text(message.get('username')):
        parts.append('<p class="muted user" dir="auto">@' + e(message['username']) + '</p>')
    parts.append('<p class="message-text" dir="auto">' + e(body or (not sharing and service_line(message, say, group)) or say('No message text in this record.')) + '</p>')
    if not sharing:
        info = message_details.media_info(message.get('media'))
        if info:
            shown = media_text(say, info)
            parts.append('<p class="muted" dir="auto">' + e(media_name(say, info)) + (': ' + e(shown) if shown else '') + '</p>')
        for line in [forward_line(message, say), reply_line(message, say), reaction_line(message, say), *link_lines(message, body, say)]:
            if line:
                parts.append('<p class="muted" dir="auto">' + e(line) + '</p>')
        reply = message.get('reply_to')
        topic = (reply.get('reply_to_top_id') or reply.get('reply_to_msg_id')) if isinstance(reply, dict) and reply.get('forum_topic') is True else None
        if type(topic) is int:
            parts.append('<p class="muted">' + e(say('Forum topic')) + ' #' + str(topic) + '</p>')
    if sharing and isinstance(message.get('reply_to'), dict):
        parts.append('<p class="reply-state">' + e(say(REPLY_STATE_LABELS[message['reply_to']['state']])) + '</p>')
    for attachment in message.get('attachments', ()):
        if not isinstance(attachment, dict):
            continue
        if attachment.get('outcome') == 'saved' and MEDIA_PATH.fullmatch(text(attachment.get('file'))):
            source, kind = prefix + attachment['file'], attachment.get('kind')
            if kind == 'photo':
                parts.append('<a href="' + source + '"><img class="attachment-preview" src="' + source + '" alt="' + e(say('Photo'))
                             + '" loading="lazy"></a>')
            elif kind in ('video', 'video_message', 'animation'):
                parts.append('<video class="attachment-preview" controls preload="none" src="' + source + '"></video>')
            elif kind in ('voice', 'audio'):
                parts.append('<audio controls preload="none" src="' + source + '"></audio>')
            parts.append('<p><a download href="' + source + '">' + e(say('Included original attachment')) + '</a></p>')
        elif not sharing and attachment.get('outcome') == 'hashed':
            hashes = attachment.get('server_hashes') or {}
            manifest = 'hashes/' + hashlib.sha256(canonical(hashes)).hexdigest() + '.json'
            parts.append('<p class="muted">' + e(say('File hashes saved; file bytes were not downloaded.'))
                         + ' ' + e(str(hashes.get('covered_bytes', 0))) + ' bytes · '
                         + e(str(len(hashes.get('ranges', [])))) + ' SHA-256 ranges · <a download href="'
                         + prefix + manifest + '">' + e(say('Download file hashes')) + '</a></p>')
        elif not sharing:
            parts.append('<p class="muted">' + e(say('Attachment not included')) + ': <span class="user" dir="auto">' + e(reason_text(attachment.get('reason'), say)) + '</span></p>')
    source = record_source(row, say, prefix)
    parts.append('<div class="record-citation">' + (source or e(say('Record reference')) + ': <code dir="ltr">' + e(page_path) + '#'
                                                    + reference + '</code>')
                 + (technical(row, say) if sharing else record_details(row, say)) + '</div>')
    parts.append('</article>')
    return ''.join(parts)


CHAT_PAGE_RECORDS = 250
CHAT_PAGE_DATA_BYTES = 512 * 1024


def chat_page_name(stem, page):
    return stem + ('' if page == 1 else '-' + str(page)) + '.html'


def account_chat_index(context, chat, counts, months):
    say = Words(context.get('report_language', 'en'))
    stem = str(chat['id'])
    yield from opening(context, (text(chat.get('title')) or stem) + ' · ' + say('Transcript pages'), compact=True)
    yield encoded('<nav><a href="../index.html">← ' + e(say('Account export')) + '</a><a href="../map.html">'
                  + e(say('Activity map')) + '</a><a href="' + chat_page_name(stem, 1) + '#messages">'
                  + e(say('Messages')) + '</a></nav><dl class="transcript-summary"><div><dt>' + e(say('Messages'))
                  + '</dt><dd>' + str(activity_maps.thousands(say, sum(row[0] for row in counts))) + '</dd></div><div><dt>' + e(say('Transcript pages'))
                  + '</dt><dd><a href="#transcript-pages">' + str(activity_maps.thousands(say, len(counts))) + '</a></dd></div></dl>')
    yield encoded('<p>' + e(say('Messages are shown oldest first. The signed JSONL files are authoritative.'))
                  + '</p>')
    if months:
        years = sorted({month[:4] for month in months}, reverse=True)
        yield encoded('<section class="transcript-calendar"><h2>' + e(say('Calendar')) + '</h2><nav>'
                      + ''.join('<a href="#year-' + year + '">' + year + '</a>' for year in years) + '</nav>')
        for year in years:
            yield encoded('<h3 id="year-' + year + '">' + year + '</h3><div class="transcript-months">')
            for number, label in enumerate(activity_maps.MONTH_NAMES, 1):
                month = year + '-' + f'{number:02d}'
                if month in months:
                    page, record, count = months[month]
                    yield encoded('<a data-month="' + month + '" href="' + chat_page_name(stem, page) + f'#record-{record:06d}'
                                  + '" aria-label="' + e(month + ' · ' + say('Messages') + ': ' + str(count)) + '">'
                                  + e(say(label)) + '<small>' + str(count) + '</small></a>')
                else:
                    yield encoded('<span>' + e(say(label)) + '<small>—</small></span>')
            yield encoded('</div>')
        yield encoded('</section>')
    yield encoded('<section id="transcript-pages"><h2>' + e(say('Transcript pages')) + ' · ' + str(len(counts))
                  + '</h2><ul class="transcript-page-list">')
    first = 1
    for page, (count, start, end) in enumerate(counts, 1):
        dates = ('—' if start is None else activity_maps.day_text(start) + ' — ' + activity_maps.day_text(end) + ' UTC')
        yield encoded('<li><a href="' + chat_page_name(stem, page) + '#messages"><strong>' + e(say('Page')) + ' ' + str(page)
                      + '</strong><small><span dir="ltr">' + e(dates) + '</span></small><small>' + e(say('Records'))
                      + ' <span dir="ltr">' + str(first) + '–' + str(first + count - 1) + '</span></small></a></li>')
        first += count
    yield encoded('</ul></section>')
    yield ending(say)


ORDER_RUN = 65536
ORDER_BLOCK = 4096
ORDER_ENTRY = struct.Struct('>qIIQ')


class Chronological:
    def __init__(self, directory, data_files, run=ORDER_RUN):
        self.directory, self.data_files, self.runs, self.spill, self.memory = directory, list(data_files), [], None, []
        try:
            chunk = []
            for index, data_file in enumerate(self.data_files):
                with (directory / data_file).open('rb') as stream:
                    offset = 0
                    for line, raw in enumerate(stream, 1):
                        identity = json.loads(raw).get('id')
                        chunk.append((min(max(identity, -2 ** 63), 2 ** 63 - 1) if type(identity) is int else -1,
                                      index, line, offset))
                        offset += len(raw)
                        if len(chunk) >= run:
                            self.save(chunk)
                            chunk = []
            if self.runs:
                self.save(chunk)
            else:
                chunk.sort()
                self.memory = chunk
        except BaseException:
            self.close()
            raise

    def save(self, chunk):
        if not chunk:
            return
        chunk.sort()
        if self.spill is None:
            self.spill = tempfile.TemporaryFile(prefix='.order-', dir=self.directory)
        start = self.spill.seek(0, 2)
        for at in range(0, len(chunk), ORDER_BLOCK):
            self.spill.write(b''.join(ORDER_ENTRY.pack(*entry) for entry in chunk[at:at + ORDER_BLOCK]))
        self.runs.append((start, len(chunk)))

    def run(self, start, count):
        while count:
            take = min(count, ORDER_BLOCK)
            self.spill.seek(start)
            block = self.spill.read(take * ORDER_ENTRY.size)
            if len(block) != take * ORDER_ENTRY.size:
                raise ValueError('The message order file was cut short while rendering chat pages')
            yield from ORDER_ENTRY.iter_unpack(block)
            start, count = start + len(block), count - take

    def entries(self):
        if self.spill is None:
            return iter(self.memory)
        return heapq.merge(*(self.run(start, count) for start, count in self.runs))

    def __call__(self):
        handles = {}
        try:
            for _, index, line, offset in self.entries():
                stream = handles.pop(index, None)
                if stream is None:
                    if len(handles) >= 8:
                        handles.pop(next(iter(handles))).close()
                    stream = (self.directory / self.data_files[index]).open('rb')
                handles[index] = stream
                stream.seek(offset)
                raw = stream.readline()
                row = Record(json.loads(raw))
                row.source = (self.data_files[index], line, hashlib.sha256(raw.removesuffix(b'\n')).hexdigest())
                yield row
        finally:
            for stream in handles.values():
                stream.close()

    def close(self):
        if self.spill is not None:
            self.spill.close()
        self.spill, self.runs, self.memory = None, [], []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def chronological(directory, data_files, run=ORDER_RUN):
    return Chronological(directory, data_files, run)


def account_chat_pages(context, chat, rows):
    counts, months, count, size, start, end = [], {}, 0, 0, None, None
    for record, row in enumerate(rows(), 1):
        length = len(canonical(filled(row)))
        if count and (count >= CHAT_PAGE_RECORDS or size + length > CHAT_PAGE_DATA_BYTES):
            counts.append((count, start, end))
            count, size, start, end = 0, 0, None, None
        at = activity_maps.seconds(row.get('date'))
        if at is not None and at >= 0:
            start = at if start is None else min(start, at)
            end = at if end is None else max(end, at)
            month = activity_maps.day_text(at)[:7]
            months.setdefault(month, [len(counts) + 1, record, 0])[2] += 1
        count, size = count + 1, size + length
    if count or not counts:
        counts.append((count, start, end))
    stem = str(chat['id'])
    if len(counts) > 1:
        yield 'chats/' + stem + '-pages.html', account_chat_index(context, chat, counts, months)
    incoming, first = iter(rows()), 1
    for page, (count, start, end) in enumerate(counts, 1):
        name = 'chats/' + chat_page_name(stem, page)
        pagination = {'page': page, 'pages': len(counts), 'first_record': first,
            'last_record': first + count - 1, 'file': name, 'stem': stem, 'index': stem + '-pages.html',
            'previous': chat_page_name(stem, page - 1) if page > 1 else None,
            'next': chat_page_name(stem, page + 1) if page < len(counts) else None}
        consumed = 0
        def page_rows():
            nonlocal consumed
            for row in islice(incoming, count):
                consumed += 1
                yield row
        yield name, account_chat({**context, 'pagination': pagination}, chat, page_rows())
        if consumed != count:
            raise ValueError('Message count changed while rendering chat pages')
        first += count
    if next(incoming, None) is not None:
        raise ValueError('Message count changed while rendering chat pages')


def page_navigation(context, say):
    page = context.get('pagination') or {}
    if page.get('pages', 1) <= 1:
        return ''
    parts = ['<nav class="transcript-pages" aria-label="' + e(say('Transcript pages')) + '">']
    if page.get('index'):
        parts.append('<a href="' + e(page['index']) + '">' + e(say('Transcript pages')) + '</a>')
    if page.get('previous'):
        parts.append('<a rel="prev" href="' + e(page['previous']) + '#messages">← ' + e(say('Previous page')) + '</a>')
    if page.get('stem'):
        numbers = sorted({1, page['pages'], *range(max(1, page['page'] - 2), min(page['pages'], page['page'] + 2) + 1)})
        parts.append('<span class="transcript-page-numbers">')
        previous = 0
        for number in numbers:
            if previous and number > previous + 1:
                parts.append('<span aria-hidden="true">…</span>')
            label = e(say('Page')) + ' ' + str(number)
            parts.append('<span aria-current="page" aria-label="' + label + '">' + str(number) + '</span>' if number == page['page'] else
                         '<a href="' + e(chat_page_name(page['stem'], number)) + '#messages" aria-label="' + label + '">' + str(number) + '</a>')
            previous = number
        parts.append('</span>')
    parts.append('<span>' + e(say('Page')) + ' ' + str(page['page']) + ' / ' + str(page['pages'])
                 + ' · ' + e(say('Records')) + ' <span dir="ltr">' + str(page['first_record']) + '–' + str(page['last_record']) + '</span></span>')
    if page.get('next'):
        parts.append('<a rel="next" href="' + e(page['next']) + '#messages">' + e(say('Next page')) + ' →</a>')
    return ''.join(parts) + '</nav>'


def account_chat(context, chat, rows):
    if (context.get('presentation') or {}).get('design') in report_layouts.DESIGNS:
        from .account_report_layouts import transcript
        yield from transcript(context, rows, chat=chat)
        return
    say = Words(context.get('report_language', 'en'))
    yield from opening(context, text(chat.get('title')) or str(chat.get('id', '')))
    yield encoded('<p><a href="../index.html">← ' + e(say('Account export')) + '</a></p><p>' +
                  e(say('Messages are shown oldest first. The signed JSONL files are authoritative.')) + '</p>')
    if state_note(chat, say):
        yield encoded('<p class="notice">' + e(state_note(chat, say)) + '</p>')
    pagination = context.get('pagination') or {}
    if pagination.get('page', 1) == 1:
        yield encoded(copy_context(context, say))
    # Charts and the assessment describe the whole chat: they open it once, and later pages go straight to messages.
    first = pagination.get('page', 1) == 1
    if first:
        yield encoded(snapshot_analytics.html_section(context.get('analytics'), context.get('presentation', {}), say))
        if context.get('chat_map'):
            yield encoded(context['chat_map'])
    yield encoded('<p>' + e(say('Cite the archive reference, the file path and the record reference beside a message. Record numbers apply only to this copy.'))
                  + '</p>')
    yield encoded('<nav><a href="#messages">' + e(say('Messages')) + '</a>'
                  + ('<a href="#case-assessment">' + e(say(case_assessment.TITLE)) + '</a>' if first else '')
                  + '<a href="#verification">' + e(say('Verification')) + '</a></nav><section id="messages">')
    yield encoded(page_navigation(context, say))
    page_path = pagination.get('file') or ('chats/' + str(chat['id']) + '.html' if type(chat.get('id')) is int else 'chat.html')
    seen = False
    for number, row in enumerate(rows, pagination.get('first_record', 1)):
        seen = True
        yield encoded(gap_marks(context, say, row.get('id')) + message_card(row, say, prefix='../', number=number, page_path=page_path,
                                                                                 group=chat.get('kind') in ('group', 'supergroup')))
    if not seen:
        yield encoded('<p>' + e(say('No message records are included in this view. Check the scope and omissions before drawing conclusions.')) + '</p>')
    if pagination.get('page', 1) == pagination.get('pages', 1):
        yield encoded(gap_marks(context, say, last=True))
    yield encoded(page_navigation(context, say) + '</section>')
    if first:
        yield encoded(case_assessment.html(case_assessment.snapshot(context, 'account_chat',
            {'message_count': chat.get('message_count')}), say))
    yield encoded(verification(context, say))
    yield ending(say)


def sharing_report(context, rows):
    if (context.get('presentation') or {}).get('design') in report_layouts.DESIGNS:
        from .account_report_layouts import transcript
        yield from transcript(context, rows, sharing=True)
        return
    say = Words(context.get('report_language', 'en'))
    yield from opening(context, say('Sharing copy'), sharing=True)
    yield encoded('<nav><a href="#start">' + e(say('Start here')) + '</a><a href="#messages">' + e(say('Messages')) + '</a><a href="#verification">' +
                  e(say('Verification')) + '</a></nav>')
    yield encoded(recipient_guide(say, sharing=True))
    yield encoded(snapshot_analytics.html_section(context.get('analytics'), context.get('presentation', {}), say))
    yield encoded(case_assessment.html(case_assessment.snapshot(context, "sharing"), say))
    public = {key: context.get('policy', {}).get(key) for key in (*SCOPE_LABELS, 'purpose')}
    yield encoded(stats(context.get('counts', {}), say) + copy_context(context, say, sharing=True) + scope(public, say, sharing=True))
    yield encoded('<p class="notice">' + e(say('This sharing copy is a separate derivative, not the complete original account export.')) + '</p>')
    yield encoded('<section id="messages"><h2>' + e(say('Messages')) + '</h2>')
    yield encoded('<p class="muted">' + e(say('Record numbers follow messages.jsonl line order. They identify records in this copy, not original Telegram message IDs.')) + '</p>')
    seen = False
    for number, row in enumerate(rows, 1):
        seen = True
        yield encoded(message_card(row, say, sharing=True, number=number))
    if not seen:
        yield encoded('<p>' + e(say('No message records are included in this view. Check the scope and omissions before drawing conclusions.')) + '</p>')
    yield encoded('</section>')
    yield encoded(verification(context, say, sharing=True))
    yield ending(say)


def reason_text(value, say):
    return say(REASONS[value]) if value in REASONS else text(value)


def group_number(say, value):
    from .report import group_number as grouped
    return grouped(say, value)


def chat_note(chat, say):
    state = chat.get('export_state')
    if state == 'missing':
        return say('Not exported')
    count = chat.get('message_count', '—')
    shown = say('Messages') + ': ' + str(group_number(say, count) if type(count) is int else count)
    if state == 'partial':
        return shown + ' · ' + say('Exported in part')
    return shown + ' · ' + say('Exported completely') if state == 'complete' else shown


def state_note(chat, say):
    note = STATE_NOTES.get(chat.get('export_state'))
    return say(note) if note else ''


def readme(context, files):
    say = Words(context.get('report_language', 'en'))
    counts, complete, rule = context.get('counts') or {}, context.get('complete_within_scope') is True, '-' * 64
    lines = ['TgWitness · ' + say('Account export'), '=' * 64,
             say('Archive reference') + ': ' + text(context.get('archive_reference')),
             say('Collection requested') + ': ' + isolated(say, utc_text(context.get('requested_at'))),
             say('Signing key fingerprint') + ': ' + isolated(say, text(context.get('fingerprint'))),
             say('Completed within selected scope') if complete else say('Partial acquisition')]
    if not complete and type(counts.get('chats_selected')) is int:
        lines.append(say('Chats exported in full: {done} of {total}. The report lists what is missing.',
                         done=counts.get('chats_done', 0), total=counts['chats_selected']))
    lines += ['', say('Start here'), rule,
              say('Extract the complete archive, then open a page in any browser. The pages work offline.')]
    lines += ['  ' + name + ' — ' + say(ARCHIVE_FILES[name]) for name in ARCHIVE_START if name in files]
    lines += [say('Keep the original ZIP unchanged. Save selections and working notes outside the extracted folder.'),
              '', say('How to verify'), rule, say('To check the archive, follow START_HERE.txt.'),
              say("Get the signer's key fingerprint from a trusted channel, not from this archive."),
              say('Use a verifier from a trusted checkout. The bundled copy is provided for convenience.'),
              say(RECEIVED_WHERE, name=context['archive_name']), say(RECEIVED_RENAMED),
              '  python verify.py ../' + context['archive_name'] + ' --fingerprint TRUSTED_SHA256',
              '', say('What is in this archive'), rule]
    folders = [name for name in ARCHIVE_FILES if name.endswith('/')]
    shown = sorted(name for name in files if '/' not in name)
    width = max(len(name) for name in shown + folders) + 3
    for name in shown:
        purpose = say(ARCHIVE_FILES[name]) if name in ARCHIVE_FILES else file_purpose(say, name)
        lines.append(('  ' + name.ljust(width) + purpose).rstrip())
    for prefix in folders:
        count = sum(1 for name in files if name.startswith(prefix))
        if count:
            lines.append('  ' + prefix.ljust(width) + say(ARCHIVE_FILES[prefix]) + ' (' + str(count) + ')')
    lines += ['', say('Reading this record'), rule] + ['- ' + say(item) for item in context.get('limitations', ())]
    result = '\n'.join(lines) + '\n'
    if say.language != 'en':
        result += '\n' + '=' * 64 + '\nEnglish\n' + '=' * 64 + '\n' + readme({**context, 'report_language': 'en'}, files).decode('utf-8')
    return result.encode('utf-8')


def sharing_readme(context):
    """README.txt text of a sharing copy after the verifier quickstart: in its report language and, for another
    language, again in English."""
    say = Words(context.get('report_language', 'en'))
    name, source = context['archive_name'], context['source_archive_name']
    lines = [say('Sharing copy'), '', *(say(item) for item in context.get('limitations', ())), '',
             say('The original source, identity map and private selection criteria are NOT included.'),
             say('Run the verifier from an independently trusted installation.'),
             say(RECEIVED_WHERE, name=name), say(RECEIVED_RENAMED),
             'python verify.py ../' + name + ' --fingerprint TRUSTED_SHA256',
             say('Optional source comparison checks the archive reference, not the correctness of filtering or redaction.'),
             'python verify.py ../' + name + ' --fingerprint TRUSTED_SHA256 --evidence ../' + source,
             say('For large packages add --max-gib with the expanded size. index.html is protected by the manifest.')]
    result = '\n'.join(lines) + '\n'
    if say.language != 'en':
        result += '\n' + '=' * 64 + '\nEnglish\n' + '=' * 64 + '\n' + sharing_readme({**context, 'report_language': 'en'})
    return result


def text_keys():
    import ast
    from pathlib import Path
    tree = ast.parse(Path(__file__).read_text(encoding='utf-8'))
    keys = [node.args[0].value for node in ast.walk(tree) if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name) and node.func.id == 'say' and node.args
            and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)]
    return list(dict.fromkeys(keys + case_assessment.text_keys() + activity_maps.text_keys() + list(COUNT_LABELS.values()) + list(SCOPE_LABELS.values()) +
                              list(VALUES.values()) + list(CONTEXT_LABELS.values()) + list(WITHHELD_RULE_LABELS.values())
                              + list(REPLY_STATE_LABELS.values()) + ['Tasks completed', 'Tasks planned', 'Failures and gaps',
                                                                     'Failed pages and files', 'Known limits',
                                                                     'Files not reached before collection stopped',
                                                                     'Export steps not reached before collection stopped',
                                                                     *LIMIT_TEXTS,
                                                                     *REASONS.values(), *STATE_NOTES.values(),
                                                                     *ARCHIVE_FILES.values()]))
