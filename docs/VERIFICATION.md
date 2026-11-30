[TgWitness](../README.md) / [Documentation](README.md) · [Evidence and verification](EVIDENCE.md)

**English** · [Русский](ru/VERIFICATION.md)

![Evidence & verification](assets/presentation/chapter-evidence.svg)

# TgWitness verification

**Updated 30 November 2026.** Results are tied to the revision, environment and
workload recorded for each run. [Current capabilities](STATUS.md) describes the
available workflows; this page records what has actually been checked.

These are selected validation results from the
[development history](OVERVIEW.md#testing-history-and-duration). Engineering tests,
live acquisition, fault injection, recovery checks and artifact verification each
have their stated scope.

On 8 November, the published installer at `b35f8e18f3d1` was inspected without
executing or installing it: wheel and dependency-lock SHA-256 and RSA signatures
passed, and the wheel contained the Secret Chat backend, interface, API routes,
collector hooks and optional dependency declaration. See the
[package check](PSEUDO-SECRET.md#package-availability).
[CI for that revision](https://github.com/phishdestroy/TgWitness/actions/runs/42446658989)
and the [installer run](https://github.com/phishdestroy/TgWitness/actions/runs/42446659252)
completed successfully. Older audit reports retain the findings for their original
snapshots; current implementation and qualification are recorded separately.

[Performance graphs](https://phishdestroy.github.io/TgWitness/docs/validation/) ·
[Signed English audit](../website/validation/audit/REPORT.md) ·
[Downloadable measurements](../website/validation/audit/MEASUREMENTS.csv)

| Latest evidence | Result | Scope |
| --- | --- | --- |
| [Verification scope, timelines, reports and exports](#verification-scope-timelines-reports-and-exports--30-november-2026) · 30 Nov | 130 new checks: with 1.1.1, 109 fail and 10 are not reached; one page of a signed image set is now verified in part, a recognition job stops when its access is revoked, every export catalog row can be paged, and a large export holds the journal read snapshot for 0.23 s instead of 9.8 s | Linux CPU server, synthetic workspaces; `tools/fault_injection.py` 275 checks, `tools/panel_checks.py` 24 checks |
| [Journal write errors and account export periods](#journal-write-errors-and-account-export-periods--30-november-2026) · 30 Nov | One failed journal write stopped observation as a storage error, signed the gap and resumed on its own; a 6-hour account export finished in 190 s instead of reading the whole history; work not reached after an operator's stop is no longer reported as failed | Linux CPU server, live workspace; `tools/fault_injection.py` 144 checks |
| [1.1.0 features on live workspaces](#110-features-on-live-workspaces--30-november-2026) · 30 Nov | Evidence 23 of 23, investigation and operations 10 of 10, panel 7 of 7 checks on three live workspaces; renewed PDF and ASiC-E files accepted by the standalone verifier; Case Board feed 9–26 ms per page at 10,000 cards | Linux CPU server, 1.0.2 installation with the changes of #897; `tools/fault_injection.py` 136 checks |
| [External timestamps against the key holder](#external-timestamps-against-the-key-holder--30-november-2026) · 30 Nov | 95 altered and re-signed copies of RFC 3161, OpenTimestamps and checkpoint members, 6 of a handover package: a stored request for another hash is now refused; no altered signed content accepted | Linux CPU server, synthetic workspace, three RFC 3161 authorities and four OpenTimestamps calendars |
| [Chat search, panel state and the OS keyring](#chat-search-on-a-million-records-panel-state-and-the-os-keyring--30-november-2026) · 30 Nov | Search inside a chat of a million-record journal 3,430 → 10 ms per page with the same results; a chat search and a message filter survive a jump and a reload; keyring mode without a backend stops cleanly | Linux CPU server, synthetic journals of 100,000 and 1,000,200 records; Chromium at 1366 and 390 px |
| [Distributed export with one, four and eight accounts](EXPORT-BENCHMARK-2026-11-29.md) · 29 Nov | 85.3, 336.2 and 679.0 messages/s for the same 231,990 messages; every archive verified; 805,465 exported messages identical to an independent traversal | Linux CPU server, eight test accounts; text and metadata through WARP |
| [Storage, session and route faults](#storage-session-and-route-faults--29-november-2026) · 29 Nov | Failed journal writes (full disk, quota, read-only, I/O error), a Stop during them, short panel sessions across restarts, a frozen route and a vault opened with the wrong key each end with a signed record or a clear refusal; paused, cancelled and killed distributed exports finish with the same messages | Linux CPU server, eight test accounts; `a0583269` and the changes listed in that section |
| [1.0.2 after the 28 November audit](#102-after-the-28-november-audit--28-november-2026) · 28 Nov | Live end-to-end path, tamper, kill, full-disk and backup checks passed; release and nightly audit green again | Linux CPU server, two live accounts; PRs #862–#866 |
| Large public-group scale run · 20 Nov | 15,000 real public-group messages collected by two accounts into signed journals; three TSAs each; standalone verifier integrity confirmed | Two large public megagroups; evidence export + offline verify |
| Court-grade live acceptance · 20 Nov | RFC 3161, checkpoint/truncation, witness channel with external time, court package against three TSAs, OTS/Bitcoin anchors, FloodWait, secret-chat self-destruct and media; where an artifact can be altered, a tampered or truncated copy was rejected | Live accounts and a real channel; public TSAs and Telegram Bot API |
| Account security and exports · 10 Nov | Witness probe caught a second client on the same key; killed chat exports resumed; TDX quote checked offline | Linux CPU server, three test accounts; revisions `6c7171228` to `196a5bcd1` |
| Phala / Intel TDX with live account · 9 Nov | All 6 TDX checks passed; live Telegram collection; export verified | Phala CVM; commit `427621d4`; session imported; self-attested tier |
| drand checkpoint + verify · 9 Nov | drand round 33818717 in a signed checkpoint, confirmed via Cloudflare relay | Collector on a Linux CPU server; `--check-drand`; lower time bound for the checkpoint |
| session.fingerprint in journal · 9 Nov | `auth_key_id` logged at `session.fingerprint` on observation start | Verifier can match session file after revocation |
| Release audit · 6 Nov | 1,461 core tests passed; 37 platform skips | Source `92e539af40d8`; open findings retained |
| Fresh exports · 6 Nov | 127.713 and 141.781 records/s, complete cycle | Two accounts per server; text and metadata through WARP |
| Retained archives · 6 Nov | 48 archives; 3,598,381 records verified | Existing archives checked against pinned workspace keys |
| Trusted Live · 5 Nov | Guarded CPU recording and WARP checks | Desktop welcome screen and guarded recording |
| Phala / Intel TDX · 4 Nov | All 16 verifier checks passed on later runs | Infrastructure run. The 9 November run used a live Telegram account. |

<details>
<summary>On this page</summary>

- [Verification scope, timelines, reports and exports · 30 November 2026](#verification-scope-timelines-reports-and-exports--30-november-2026)
- [Journal write errors and account export periods · 30 November 2026](#journal-write-errors-and-account-export-periods--30-november-2026)
- [1.1.0 features on live workspaces · 30 November 2026](#110-features-on-live-workspaces--30-november-2026)
- [External timestamps against the key holder · 30 November 2026](#external-timestamps-against-the-key-holder--30-november-2026)
- [Chat search on a million records, panel state and the OS keyring · 30 November 2026](#chat-search-on-a-million-records-panel-state-and-the-os-keyring--30-november-2026)
- [Storage, session and route faults · 29 November 2026](#storage-session-and-route-faults--29-november-2026)
- [1.0.2 after the 28 November audit · 28 November 2026](#102-after-the-28-november-audit--28-november-2026)
- [Release audit and fresh exports · 6 November 2026](#release-audit-and-fresh-exports--6-november-2026)
- [Trusted Live CPU Ubuntu and WARP · 5 November 2026](#trusted-live-cpu-ubuntu-and-warp--5-november-2026)
- [Live Phala Cloud deployment · 4 November 2026](#live-phala-cloud-deployment--4-november-2026)
- [Live server journal inventory · 1 November 2026](#live-server-journal-inventory--1-november-2026)
- [Recent offline and fault-injection checks · 1 November 2026](#recent-offline-and-fault-injection-checks--1-november-2026)
- [Live Telegram test, whole account · 29 October 2026](#live-telegram-test-whole-account--29-october-2026)
- [Password-protected export opened with libarchive · 29 October 2026](#password-protected-export-opened-with-libarchive--29-october-2026)
- [Live Telegram test · 27 to 29 October 2026](#live-telegram-test--27-to-29-october-2026)
- [Synthetic local capacity measurement](#synthetic-local-capacity-measurement)
- [Full-text search on one million messages · 5 November 2026](#full-text-search-on-one-million-messages--5-november-2026)
- [Phala Cloud with live Telegram account · 9 November 2026](#phala-cloud-with-live-telegram-account--9-november-2026)
- [drand checkpoint anchoring and verify · 9 November 2026](#drand-checkpoint-anchoring-and-verify--9-november-2026)
- [Parallel session and session integrity tests · 9 November 2026](#parallel-session-and-session-integrity-tests--9-november-2026)
- [Session key created inside the TDX VM · 9 November 2026](#session-key-created-inside-the-tdx-vm--9-november-2026)
- [Account security and interrupted exports · 10 November 2026](#account-security-and-interrupted-exports--10-november-2026)
- [Qualification status](#qualification-status)

</details>

## Verification scope, timelines, reports and exports · 30 November 2026

Revision: `main` at `6ee613de` (1.1.1) and the changes of this section, in a separate environment on the Linux CPU
server; the live installation on the same server was not changed. All workspaces were synthetic.

`tools/fault_injection.py` passed 275 checks, 130 of them new in sections 35 to 43. The new `tools/panel_checks.py`
holds the checks that drive the panel in Chromium or need Linux; it passed 24 checks, including a 390-pixel screen,
keyboard-only use, a connection loss and a workspace switch while a request runs. `tools/evidence_roundtrip.py` passed.

The same test files were then run with the 1.1.1 modules. Of the 130 new checks in `tools/fault_injection.py`, 109 fail
and 10 are not reached because the module or route they check is missing from 1.1.1. The 11 that pass are controls: an
unchanged archive, images signed by the earlier renderer, a backup made before restore checks, left-to-right PDF lines
and CSV formula neutralisation are read as before. In `tools/panel_checks.py`, 19 of the 22 panel checks fail with
1.1.1 and 3 are not reached; the other 2 open a timeline package and an AI analysis written by 1.1.1, and both verify
with the change.

| Check | 1.1.1 | With the change |
| --- | --- | --- |
| One page of a three-page signed image set, checked without its source journal | No overall verdict; the readable answer listed “1 of 3 pages” | `verified_in_part`: image set completeness `partial`, journal `unchecked`, and the missing pages and journal are named |
| Evidence image of a message sent at `08:00+03:00` | “2026-11-30 08:00:00 UTC” | “Sent: 2026-11-30 05:00:00 UTC (Telegram date)”; the record time is labelled as collector clock |
| A queued recognition job whose access is revoked, or loses the export permission | Processed | Not processed; a running job delivers no result |
| A new recognition job after 150 finished jobs | Refused with 422 | Accepted; stored results have their own limit and a full store says which results to delete |
| Export catalog of 300 packages | 200 rows; an access whose 40 packages were all older than the newest 200 saw none | All 300 rows in 6 pages of 50; that access sees its 40 rows; search by package or manifest SHA-256 |
| HTML export of 40,000 records while records keep arriving | Read snapshot held for 9.8 s; write-ahead log grew to 300–766 MB | Snapshot held for 0.23 s; write-ahead log at most 29.4 MiB; 276 records appended during the export stay outside it |
| Backup copy whose journal changes sit only in a write-ahead log | `verify-backup` reported no problem | Copy intact but unfit for a restore, naming the write-ahead log |
| Telegram Desktop JSON with nested and overlapping formatting | `text_link`, `bold` and `strikethrough` lost | No entity lost; UTF-16 offsets, custom emoji, service parameters, polls and forward headers kept |
| One wallet address seen on Polygon and BNB Chain | One `EVM` indicator without a chain | Separate `evm:137` and `evm:56` indicators in STIX, MISP and CSV, each citing a `tgwitness-ref` |

The 1.1.1 numbers of the HTML export row were measured with the 1.1.1 export code on the same server while this change
was developed; the export module of this change is missing from 1.1.1, so that check stops there. A Case Board report
selection of 3,000 cards was fixed on the server and read in 200 pages in 0.11 s without repeats or gaps; 1.1.1 has no
such route. Research context packaging peaked at 0.4 MiB instead of 109 MiB for the same selection.

Not covered by these checks: MISP objects were checked for structure, not imported into a MISP instance; the exports
view was checked on a test page with the panel's markup and stubbed answers; chat exports and handover packages still
hold the read snapshot while they are built; right-to-left paragraphs in PDF reports are laid out in visual order but
remain left-aligned.

## Journal write errors and account export periods · 30 November 2026

Revision: `main` at `7a27ea7d` (1.1.0) and the changes of this section, installed on the Linux CPU server over the
live 1.1.0 code; the default workspace kept observing its six chats with the test account.

During the 1.1.0 checks the server disk filled. Journal writes of new messages failed with `sqlite3.OperationalError`
while small records still fitted, and the connection monitor's error stopped observation as a collector error: no
gap was signed and observation did not resume until the panel was restarted. The ten messages whose writes had failed
reached the journal after the restart, because the update sequence had not been advanced past them.

A preloaded library then made exactly one write to the journal files fail with `EIO` while live messages arrived.

| Check | 1.1.0 | With the change |
| --- | --- | --- |
| One journal write of a live message fails | `collector.error` with `observation_stopped: false`; observation went on and the message was not in the journal afterwards | Observation stopped as `storage_error`; 30 s later a signed `coverage.gap` `storage_error` with `from` and `to` was written and observation resumed on its own; the message was journaled afterwards (2 rounds) |
| Account export of the last 6 hours of two busy groups | Earlier window of 6 hours: 73,700 messages read in 6 minutes for 549 kept, about 2 million still to read | Finished in 190 s: 11,000 read for 10,652 kept, complete within the selected scope, verified |
| The account export the operator stopped on 30 November, checked again | “Failed pages: 2; failed attachments: 190” | “Not reached before collection stopped: 2 export step(s), 190 file(s)”; verified |

`tools/fault_injection.py` passed 144 checks. Six of the eight new checks in sections 5f (journal errors other than a
full disk while small records still fit) and 33 (account export periods and work not reached) fail with the 1.1.0
modules; the other two confirm that imported history and exports without a period are still read in full.

With Telethon 1.46.0 (layer 233) and the regenerated hash locks installed in a new environment on the same server,
`tools/fault_injection.py` passed 145 checks and `tools/evidence_roundtrip.py` passed. Telethon 1.46 gave channels a new
constructor (`0x7ad15240` instead of `0xd49f34c6`) and only added flag-guarded fields. Section 34 writes a user and a
channel in the current layout and reads them under the constructors of layers 222 and 229: with the change all three
are read and serialize to the same bytes; with the 1.1.0 `tgwitness/telegram_client.py` both older channel layouts fail
with `TypeNotFoundError`, the error with which Telethon dropped batches of live updates.

## 1.1.0 features on live workspaces · 30 November 2026

Revision: the changes merged in #897 (`1347af6b`), installed over the 1.0.2 installation on the Linux CPU server. The
panel kept observing with three account workspaces of 65,440, 11,482 and 3,174 journal records, and every check used
their live records. Case Board cards and links made by the checks were removed afterwards; their annotations stay in the
signed Case Board chain.

| Area | Checks | Result |
| --- | --- | --- |
| Evidence | 23 of 23 | The four journal WAL files stayed below 7 MB during observation. Server-drawn chat pages downloaded with `pages.sig.json` at `server_rendered`, verified offline by `verify.py`, and a changed page image was refused. The storage scrub found no damaged object among 55 (6.8 MB). The pseudo-secret module loaded from the pinned archive with a matching SHA-256 in a watch and an evidence workspace. The panel and `verify.py` gave `tgwitness-evidence-verdict-v1` for the live journal and a live export. A live PDF report and a 92 MB ASiC-E container were renewed twice with freetsa.org time stamps; the PDF kept its earlier revision, and the standalone verifier accepted each renewed and twice-renewed file. |
| Investigation and operations | 10 of 10 | The Case Board feed came from the projection in 5 ms, and the projection was rebuilt from the chain. A signed investigation link showed in the graph next to observed relations. The webhook overview and failure list answered. The operations list showed a running journal check and saved exports. One message was compared across 12 workspaces: one held records, eleven did not. The catalog compared two packages (65,448 records the same, 70 added) and verified one. An evidence reference resolved in the panel and offline in the exported package. A timeline of 51,133 rows with four kinds of time was made for one chat. |
| Panel in Chromium | 7 of 7 | Running work showed in the top bar during a journal check. A Case Board card and a message version opened from their address. Back returned to the chat list at the same position. The catalog and the timeline form showed in Exports, and the topology showed investigation links with their grounds. Exports fit a 390 px phone screen without sideways scrolling. |

The Case Board feed of 10,000 synthetic cards took 9–26 ms per page from the projection, against 0.86 s for a replay of
the signed chain. `tools/fault_injection.py` passed 136 checks, with a section for each new feature, and
`tools/evidence_roundtrip.py` passed.

## External timestamps against the key holder · 30 November 2026

Revision: `main` at `e26a56ef` (#894) and the change to the timestamp checks in the verifier modules, assembled into
`verify.py`, and in `evidence_record.py`, run from source on the Linux CPU server. A synthetic workspace received real
answers from three RFC 3161 authorities and four OpenTimestamps calendars for two checkpoints; only the checkpoint hashes
were sent. Its evidence ZIP was then altered in 95 ways in the timestamp, request, proof and checkpoint members, and each
copy was re-signed with the workspace key, as its owner could. `verify.py` ran with the authorities' roots in `--tsa-ca`.

| What was altered | `e26a56ef` | With the change |
| --- | --- | --- |
| The hash a stored RFC 3161 request asks for (12 copies) | Accepted: only the request's nonce was compared | Refused: the whole request is read and must ask for the hash the timestamp covers |
| A stored request: its nonce, half of it, the other checkpoint's request (15 copies) | Refused | Refused |
| An RFC 3161 answer: a byte, half of it, the other checkpoint's answer, another authority's answer (28 copies) | 26 refused | 26 refused; the two accepted copies changed the root certificate an authority sends along as a spare; the root comes from `--tsa-ca` |
| The checkpoint statement: its event count or time, proofs kept (4 copies) | Refused | Refused |
| An OpenTimestamps proof: half of it, the other checkpoint's proof (12 copies) | Refused | Refused |
| A byte in the operations of a pending OpenTimestamps proof (24 copies) | Reported as pending, structure only | Unchanged: a pending proof can be checked only after a Bitcoin block confirms it (`--check-bitcoin`, `ots verify`) |

A handover package of the same workspace verified as exported and after re-signing without changes; a changed shown
text or record number, a replaced Merkle path node, a shortened path, a changed head proof and a record removed with its
proof were each refused, re-signed or not (“Changed content at record 47”, “Event is not included in committed tree”,
“Record counts differ from the signed manifest”). No copy produced a traceback. `tools/evidence_roundtrip.py` gained a
check, failing on `e26a56ef`, that a stored request for another hash and a damaged request are refused by both the
assembled `verify.py` and the verifier modules.

## Chat search on a million records, panel state and the OS keyring · 30 November 2026

Revision: `main` at `105fd890` (#893) and the changes to chat search in `store.py`, the panel script, its router and
translations, and `tools/fault_injection.py` described below, run from source on the Linux CPU server (4 vCPU, 8 GB)
of 28 November. Synthetic signed journals of 100,000 and 1,000,200 records in 50 chats were written with a fixed seed;
no Telegram account was used.

**Search inside one chat.** In the busiest chat of the million-record journal (254,162 records), a page of 60 messages
for a word found in about a fifth of the messages took 3,430 ms on `105fd890` (3,367 ms in the 28 November run). The
search collected the matches of every chat from the text index, read each of their records and tested its text, and
did so three times for every page (the page, then whether older and newer matches exist). It now checks the newest
2,000 messages of the chat one by one first, where a common word fills the page; otherwise it collects the hits of
this chat once per page, with the index looked up first so that other chats' records are not read.

| Search in the busiest chat, page of 60 | `105fd890` | With the change |
| --- | --- | --- |
| A word in about 20% of messages, first and next pages | 3,184–3,430 ms | 4.1–10.4 ms |
| A domain in about 1.5% of messages | 3,105–3,161 ms | 59–63 ms |
| A handle in 28 messages | 2,992 ms | 18 ms |
| A word that is not there | 1,018 ms | 12 ms |

The pages are the same. 651 page requests on the 100,000-record journal (seven chats from the largest to the smallest;
eleven searches including two-letter words, a NUL character, Cyrillic case and a phrase; no filter, the deleted, edited
and media filters and one author; pages towards older and newer messages) and ten on the million-record journal
returned the same messages and cursors as `105fd890`, also with the one-by-one check cut to 7 and to 1 message so that
every request took the other path. The other 14 API timings of the scale benchmark stayed within noise, for example the
newest 60 messages of a chat 7.6 and 7.7 ms, a journal page with its count 487.7 and 488.5 ms, full-text search 121.7
and 123.5 ms. `tools/fault_injection.py` gained a check that search pages of a chat list every matching message once,
in order and with the right cursors, for both paths and for words the text index cannot narrow.

**Panel state.** Chromium, light and dark theme, 1366 and 390 px wide, on the 100,000-record workspace:

| Check | `105fd890` | With the changes |
| --- | --- | --- |
| Search inside a chat, then open the original of a reply that is outside the results | The search was cleared; the only way back, “Back to reply”, led to the unfiltered chat | “Back to search results” restores the search, its count and the focus on the result the jump started from |
| A message filter of a chat (edited), then reload the page | The chat opened with all messages | The filter is kept in the address (`show=`, and `author=` for an author filter) and applied again |

Unchanged and passing: loading, empty and error states with Retry in the chat and the journal; the scroll position of a
chat after another section or another chat; the journal search after “Open in chat” and Back; a message filter after
leaving the section; no page errors.

**OS keyring on a Linux server without a keyring backend.** A new workspace asked to keep its master key in the OS
keyring stopped with “No OS keyring backend is available” and left its folder empty; opened later without that request,
it used a key file. `tgwitness --check` failed `keyring_key` with the same explanation. `migrate-to-keyring` on a
workspace with a key file stopped with that message and left `vault.key` byte for byte unchanged; the workspace still
opened.

**Two checks without a Telegram account.** They were added to `tools/fault_injection.py`. A panel access and an MCP
connection limited to one chat received no content of another chat from 43 GET routes (search, the journal and a
JSON export among them), the 14 archive tools and the archive export; another workspace was refused and a revoked
connection stopped. With either scope check removed from the code, the check fails. Two evidence exports taken at
once while records were being written both verified, and each held exactly the journal's first records up to the
count in its manifest. `tools/fault_injection.py`: 81 checks.

**Website.** The nine page blocks left in English on 29 November are translated; links are unchanged.

Not checked in this round: the full panel on a million records in a browser, upgrade from a release to these changes,
a live call to a language model.

## Storage, session and route faults · 29 November 2026

Revision: `main` at `a0583269` (#892) and the changes to the collector, panel start-up and health, access, `cli.py`,
`telegram_client.py`, the vault and `doctor`, Swarm export, automatic route recovery, the panel script and its
translations, `tools/fault_injection.py` and `tools/evidence_roundtrip.py` described below, applied over the installed
1.0.2 package on the Linux CPU server of 28 November. Seven Telegram accounts dedicated to the test: two wrote, edited and deleted messages in
a test group and channel, five observed them in separate workspaces (goals personal, investigation and evidence among
them). Failed journal writes were injected into one workspace with a preloaded library that returns `ENOSPC` or `EIO` for
writes into its data directory, alone or together with near-zero free space reported by `statvfs`; the other workspaces observed
the same chats as a control. Distributed and Swarm exports used eight accounts, each in its own workspace.

| Check | `a0583269` | With the changes |
| --- | --- | --- |
| Journal writes fail while free space is reported (quota, inodes) | Observation stopped, the automatic resume failed after 30 s and stayed `resume_failed` until a manual Start; no record of the interval | The collector retries every 30 s while writes fail, then writes `coverage.gap` `disk_full` with `from` and `to` and resumes observation by itself |
| The operator presses Stop while the journal cannot be written | HTTP 500; observation resumed by itself once space returned | The stop succeeds and observation stays stopped; the interval is signed at the next Start, before `observation.started` |
| Health after a manual Start following a write failure | The panel showed the collector as stopped while it observed | The panel shows the collector as observing |
| Panel session with a 5-minute timeout, used for 6 minutes, then `kill -9` or a normal restart | The session ended in both cases | The session continued in both cases; a revoked session stays revoked |
| Network route stopped responding for 40 s | One gap, then a `transport_disconnected` gap every 60 s until the panel restarted | One gap; no further gap was recorded in the next 5 minutes |
| `verify-backup` on 22 corrupted copies of the manifest of a backup taken while the panel ran | A duplicate entry and a size given as `true` were accepted | All 22 copies were refused, without a traceback |
| `EIO` while messages arrive | Not tested | `coverage.gap` `storage_error` with `from` and `to`; observation resumed by itself |
| The operator presses Start while the journal cannot be written | Not tested | HTTP 503 with the reason; observation started by itself once writing worked |
| Chat export when the disk fills, and `kill -9` during a chat export | The export failed with `OperationalError` as its only reason; the journal kept `chat_export.started` without an end | The export names the full disk; `chat_export.interrupted` is written once writing works again, or at the next start after `kill -9` |
| Panel restart of a workspace whose session Telegram had ended | Each restart reconnected with the ended session and wrote `authorization_required` and `resume_failed` gaps | No connection and no new record; the panel shows the account as signed out |
| Swarm export after such a restart, 14 sources and 8 free accounts | The signed-out workspace took a chat, connected with the ended session and failed the task with a bare `ValueError`; the chat was not given to a free account | The workspace starts as signed out and gets no task; a sign-out found while connecting moves the chat to another account. The source finished with 448 messages and no new connection was made with the ended session over three restarts |
| Journal writes fail with `EDQUOT` or `EROFS` for 60 s while messages arrive, with automatic route recovery on | The route check could not be written, was taken for a broken route, and the route change stopped observation: it stayed paused with no record of the interval until a manual Start | The route check and route changes wait while the journal cannot be written; `coverage.gap` `storage_error` with `from` and `to`; observation resumed within 5 s after writes returned |
| `kill -9` while the journal cannot be written | Not tested | At the next start `process.started` names the last saved record and the interval; observation resumed and update recovery fetched the messages still available; no attachment job was left unfinished |
| Data directory opened with a different master key or another directory's `vault.key` | Start failed with a bare `InvalidToken` traceback; `tgwitness --check` reported PASS | Start stops with the file name, the key source and “Nothing was changed”; the check fails and names the key; the right key passes |
| Distributed export paused, resumed, cancelled, and the panel killed with `kill -9` during it | Not tested | Paused at 1,700 messages and resumed: done with the same 8,292 message IDs as an uninterrupted run. Cancelled: shown as cancelled, no archive offered. Killed at 3,300 messages: paused after restart with the reason, resumed to the same IDs; every archive verified |

Unchanged and passing: the standalone `verify.py` and `tgwitness verify` gave the same verdict for an export of a workspace
on the test server and 13 altered copies (changed, swapped and removed records, changed signature, malformed line, duplicate ZIP member,
missing `coverage.json`, unknown format, corrupted checkpoint, replaced attachment, 100,000 extra members). An access
limited to one chat of one workspace received no data of another chat from 44 GET routes, the event stream and five POST
actions; an MCP connection limited to one chat refused other chats, workspaces and records after a message instructing
it to read them. Three observers saved 22 of 22 writer actions, every edit as its own version and no record in the wrong
chat. No session or access token, panel token or authorization key appeared in the panel log; no data file was readable
by other users. `tools/fault_injection.py`: 77 checks passed, including a handler failure that cannot be journaled, a Stop during a
write failure, a record lost while observation continued, a chat export cut off by a crash, `verify-backup` on altered
manifests, panel sessions across restarts with a shifted clock, a model that quotes outside its preview or returns
too much, moving the vault key out of the data directory with the process killed at six points, Swarm export with a
signed-out workspace and a route check while the journal cannot be written; 20 of them fail on revision `a0583269`.
`tools/evidence_roundtrip.py`: 24 checks passed; the new ones re-sign altered archives with a valid key so that only
the journal checks can refuse them (swapped and removed records, a malformed line, an unknown format version, a
duplicate ZIP member, a journal signed throughout by another key) and run each case through both the assembled
`verify.py` and the verifier modules, which reached the same verdict every time. A journal cut back or rewritten and
re-signed by its own key verifies on its own and is refused against the retained checkpoint; a journal signed by an
unpinned key verifies with `signer_pinned: false` and `--strict` refuses it.

Standalone `verify.py` on 2,878 altered copies of live artifacts (evidence ZIP, ASiC-E, PDF, JSON and HTML reports,
handover package, chat exports of one and four accounts, Case Board): each member changed, removed, joined by an extra
file or a duplicate manifest. All were refused without a traceback except two that do not change signed content: a
byte inside the RSA signature of the TSA certificate in `META-INF/signature.p7s`, which the verifier lists as an
unchecked ASiC-E member, and the final line feed of `report.json`.

The panel in Chromium, light and dark theme, 1366 and 390 px wide: the health panel names the interval of a failed
write, the journal names `storage_error` and `disk_full` gaps, a failed chat export shows its reason; no console error
and no horizontal overflow. In a second pass over 21 views, no control lacked an accessible name in Chromium's
accessibility tree; the System Map kept keyboard focus across 12 s of refreshes; a journal filter survived leaving the
page and coming back; 20 Tab stops on Start each showed a focus indicator; a wrong panel token showed “Unknown access
token” and kept the form.

At 100,000 synthetic records the changes left append, full verification, ZIP export and 15 API timings within 2% of
`a0583269` (for example 1,449 and 1,472 records/s appended, 8.46 and 8.49 s to verify, 97.2 and 96.8 s to export).

Not checked in this round: history of a million records on these changes, upgrade and installers, Windows, a live
call to a language model.

## 1.0.2 after the 28 November audit · 28 November 2026

Revision: `main` after [#866](https://github.com/phishdestroy/TgWitness/pull/866), which includes the fixes from
[#862](https://github.com/phishdestroy/TgWitness/pull/862) to #866. Live checks ran on a Linux CPU server (Ubuntu,
WARP route) with the installed 1.0.2 package and these fixes applied, two Telegram accounts dedicated to the
test, and the panel in quick mode. Each pull request passed the repository checks, including the installer and installed
panel on Ubuntu and Windows.

| Check | Result |
| --- | --- |
| End-to-end path, run twice | Account A posted, edited, deleted, replied and sent photos in a group and a channel; the observing workspace saved every action in 0.08–0.54 s; the panel showed the edit and the deletion; a 40 s route freeze produced a signed `connection.stalled` that appears in the exported `coverage.json`; the exported ZIP verified with the fingerprint received separately; a different fingerprint and one changed byte were both refused |
| Journal changed on disk | With the append-only triggers removed: a changed text, a deleted record, a cut tail and a changed time were each refused by Verify and by export. A journal replaced by an older copy while the panel ran is recorded as `journal.rolled_back` at the next checkpoint |
| Background journal check | A full check runs ten minutes after start and every six hours; a changed record produced one signed `journal.verification_failed` and the warning on the overview |
| Process killed with SIGKILL during 30 messages | Journal verified; 30 of 30 messages saved, 9 of them fetched after restart through update recovery |
| Disk filled to zero during collection | Observation stopped, resumed by itself when space returned, recorded the lost interval as `coverage.gap` `disk_full`; messages from the interval were fetched by update recovery or recheck; journal verified |
| Backup while the panel runs, restore into a clean folder | `verify-backup` matched 5,438 files; all nine workspaces verified after restore and their heads matched the live journals |
| Synthetic round trip | `tools/evidence_roundtrip.py` exports a synthetic journal, verifies it with its fingerprint and refuses a changed record, an added file, a removed file, another fingerprint and a record changed in the journal file |
| Synthetic faults | `tools/fault_injection.py` drives the collector and journal without Telegram: attachment downloads that fail, Telegram FloodWait, cancelled downloads, an update handler that fails, a full disk, and a process killed between writes and inside a transaction. Each fault leaves a signed record (`media.retry`, `media.failed`, `media.skipped`, `coverage.gap` `handler_failed` or `disk_full`), nothing is shown as saved that was not, the journal verifies after each crash and the archive carries the gaps; 28 checks on Linux and Windows |
| OCR advisories | Tesseract 5.5.5; [nightly security audit](https://github.com/phishdestroy/TgWitness/actions/runs/46119519224) and [checks with the media worker build](https://github.com/phishdestroy/TgWitness/actions/runs/46119517031) passed |

Not checked in this round: Sealed collector, storage on S3 Object Lock, upgrade from 1.0.1, Swarm and replica, domain and
local panel modes, clock changes, history of several hundred thousand messages, the security checks planned for the
panel's request handling, and verification on a clean Windows machine outside CI.

## Phala Cloud with live Telegram account · 9 November 2026

A fresh Phala Cloud deployment (`phala-live-6`) ran commit `427621d4` with a live
Telegram account. The collector imported an existing session (`key_origin: imported`)
and observed three channels for approximately three minutes. The panel exported a
password-protected ZIP archive; `tgwitness verify` confirmed its integrity.

| Setup | Recorded value |
| --- | --- |
| Provider | Phala Cloud · `tdx.small` · US-WEST-1 |
| CVM | app `408d07581ad77680b4285b041f5924e52464437a` |
| Commit | `427621d4740f267e834c5cf754bc1007d6d01750` · v0.9.1 |
| Collector fingerprint | `fcdbda2d3d69b43937a4883102e579bbd51a5915a1c85baa4ce154417ec7dd0f` |
| Intel collateral issued | 2026-11-09T20:40:09Z |
| TCB level | 2025-08-13T00:00:00Z · status UpToDate |
| dstack OS image | `dstack-0.5.12` · hash `8db40cb23008d6213668b5816702d100b37b859a8a5bfd18d938ae3a1b3715bd` |
| Account | dedicated test account · key_origin `imported` |
| Targets | three channels |
| Journal events | 389 |
| Export | Password-protected ZIP · 2.9 MB |
| Report formats | HTML + JSON + PDF (certificate `TgWitness workspace fcdbda2d3d69b439`) |
| source_tree_sha256 | `8c228874c7cfdd57ffac0184e5f0c12245ecaa0571e65ec84dee5ce08d0cbc6c` |

**Intel TDX attestation — all 6 checks passed:**

| Check | Result |
| --- | --- |
| Quote covers signed statement and challenge | PASS |
| Intel vouches: genuine TDX, TCB UpToDate, v4 quote, not debug, not migratable | PASS |
| RTMR3 measures the app-compose the collector reports | PASS |
| Measured compose equals the deployed commit's compose byte for byte | PASS |
| Quote comes from the deployed CVM with KMS keys and encrypted disk | PASS |
| MRTD and RTMR0-2 equal values computed from the published dstack-0.5.12 image | PASS |

**Verify output (excerpt):**

```
events: 389  files_checked: 35  sha256sums: 34
Report seal verified: report.html, language en.
JSON report seal verified: report.json.
PDF signature and Ed25519 seal verified: report.pdf
  certificate: TgWitness workspace fcdbda2d3d69b439
SHA256SUMS matches the signed manifest.
Chat channel-A: IDs 1-32, 8 not observed in 7 ranges
Chat channel-B: IDs 1-210, 69 not observed in 35 ranges
Chat channel-C: IDs 1-122, 2 not observed in 2 ranges
```

Assurance tier is `self_attested`: the session was imported and the archive carried no
external timestamp. Signing in by QR code or phone code through the panel creates the
Telegram session key inside the TDX VM (`key_origin: created`).

**Gap analysis summary:**

| Chat | ID range | Observed | Missing | Ranges |
| --- | --- | --- | --- | --- |
| channel-B | 1–210 | 141 | 69 | 35 |
| channel-A | 1–32 | 24 | 8 | 7 |
| channel-C | 1–122 | 120 | 2 | 2 |

Gaps are message IDs Telegram assigned that were never visible to this account.
A gap records what the collector could not observe; attribution and cause are outside what the collector can determine.


## drand checkpoint anchoring and verify · 9 November 2026

A collector on a Linux CPU server connected a dedicated test account.
The checkpoint API returned a checkpoint signed with the collector key that embeds a
live drand round from Cloudflare's relay; `--check-drand` confirmed the round against
the network. A drand round is a lower time bound: the checkpoint was signed no earlier
than that round. Existence by a time comes from RFC 3161, Bitcoin or a witness, so the
tier stays as those checks set it.

| Item | Value |
| --- | --- |
| Collector | Linux CPU server · session imported · key_origin `imported` |
| Journal events | 387 |
| drand chain | `52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971` |
| drand rounds in checkpoints | 33818717 (not before 2026-11-09T21:25:15Z) and 33819014 (not before 21:40:06Z) |
| session.fingerprint logged | `auth_key_id` logged at seq 18 |
| coverage.gap logged | seq 28 · reason `updates delivered while observation was paused` |
| Archive fingerprint | `f304aa2afd49a5f0b7a064bfb01167151387797b4723ceeb90357458a8f35673` |

**Code changes verified in this run:**

| File | Change | Verified |
| --- | --- | --- |
| `tgwitness/evidence.py` | `checkpoint()` embeds `drand_anchor` from live Cloudflare relay | ✓ round 33818717 in checkpoint |
| `tgwitness/verifier/journal.py` | `verify_checkpoint(check_drand=True)` confirms the round against relays | ✓ raises error on mismatch |
| `tgwitness/collector.py` | `session.fingerprint` event logs `auth_key_id` on observation start | ✓ seq 18 in journal |
| `tgwitness/store.py` | `session.*` added to `coverage` kind group | ✓ fingerprint visible in coverage |


## Release audit and fresh exports · 6 November 2026

The audit used v0.9.1 at source
`92e539af40d8368d198ff5e040f1d876f2c1310e`, release
`92e539af40d8-83e41104669e`. Installed-package smoke checks passed on three
servers. The signed report retains the state observed at that time.

[![Acquisition and complete export rates for two fresh workloads](../website/validation/performance.svg)](https://phishdestroy.github.io/TgWitness/docs/validation/)

| Workload | Records | Acquisition | Complete cycle | Complete-cycle rate |
| --- | ---: | ---: | ---: | ---: |
| Server A · two accounts | 27,030 | 189.043 s | 211.647 s | 127.713 records/s |
| Server B · two accounts | 29,299 | 182.513 s | 206.650 s | 141.781 records/s |

Both exports began without resume, excluded attachments and avatars, and ended
with zero duplicate or reused records. The complete cycle includes preparation,
acquisition, selection, packaging and archive verification. Server A also ran a
protected-chat read check. Four FloodWait events on A and three on B were
respected.

| Check | Result | Qualification |
| --- | --- | --- |
| Core pytest | 1,461 passed | 37 platform skips |
| Browser / browser UX / evidence / site | 102 / 66 / 15 / 9 passed | These programs overlap other tests; counts are not additive |
| Capture addon | 124 passed | Three Official Web checks blocked by the required Chromium sandbox |
| API authorization | 269 routes; 538 requests passed | Missing credentials and revoked access |
| Retained archives | 48 of 48 verified | 3,598,381 records; pinned workspace keys |
| Live fleet read checks | 24 of 40 profiles passed | 16 WARP routes failed qualification; those profiles were not connected |

The [signed report](../website/validation/audit/REPORT.md) records all open
findings, including three defects in an unpublished secret-chat snapshot absent
from the audited main build. The earlier
[public-history qualification](EXPORT-BENCHMARK-2026-11-06.md) used a different
revision and workload; its rates must not be combined with this comparison.

Verify the original report using the
[pinned key and verifier](../website/validation/audit/README.md#verify-the-original-files).
Its signature protects the retained report from alteration. The report identifies
the tested revision, workload, environment and verification results for that run.

## Trusted Live CPU Ubuntu and WARP · 5 November 2026

The retained integration run used a CPU-only Ubuntu 24.04.5 guest (4 vCPU, 8 GiB)
under QEMU inside a Linux CPU host. The collector used `14e642a5`; verification used
`02072461`. The final fixes merged in [PR #114](https://github.com/phishdestroy/TgWitness/pull/114)
as `755f78f6`, whose tree matched the tested PR head. This was not a TEE.

- A real WARP Connector reported healthy; proxied HTTPS reported WARP and Gateway
  enabled. Three probes saw the same egress address.
- Disconnecting WARP made the proxied request fail. Direct gateway-service HTTPS
  was rejected. In the recorder namespace, direct IPv4/IPv6, external DNS and
  Docker's embedded UDP resolver were blocked.
- A scoped read-only provider token could read health/connections and could not
  read the connector enrollment token. Signed provider observations included
  explicit unavailable samples. The witness ran on the operator's host; the test
  covers recording and retention.
- Official Desktop reached its unauthenticated welcome screen. Guarded keyboard
  input was rejected during capture. Three H.264 display segments decoded and
  their clock overlay was inspected. The 18-event preflight archive verified
  against the pinned recorder key and retained checkpoint.
- The final capture tests passed 114 cases on Windows and Linux CI, with real
  Chromium/FFmpeg. Five anchor tests and dependency advisory checks passed.

An initial 2 vCPU/4 GiB startup timed out under concurrent image-build load and
stopped through the guard; it is not counted as success. Manual test-account
login, native chat export, real hybrid comparison and Telegram-side logout remain
pending. No supplied Telethon session was imported. Attachments, automatic OCR,
local drand BLS verification and Trusted Live TDX attestation were not qualified.

## Live Phala Cloud deployment · 4 November 2026

**Historical result:** later deployments passed all 16 verifier checks,
including Intel TDX and the quick tunnel. Restart evidence, signed address
discovery and report timestamps were checked separately. Each test CVM was
removed after its run.

| Setup | Recorded value |
| --- | --- |
| Provider | Phala Cloud · `tdx.small` · US-WEST-1 |
| Deployment | `--provider phala --quick-tunnel`; initially empty workspace |
| Initial collector | `df7d860c` · v0.8.1 |
| Collector with all fixes | `53a0f7e9` |
| Production guest | `dstack-0.5.12`; SSH access disabled |
| External services | ntfy.sh, GitHub and Intel PCS |
| Observed cost | Seven CVMs, about 1.9 US cents together; historical test pricing |

The sequence below separates initial failures, fixes and completed checks.
No Telegram account was connected to these CVMs.

<details>
<summary>Deployments 1–2 · provider differences and regression checks</summary>

The first two deployments found five differences from the simulated Phala Cloud.
Private Phala regressions reproduce each difference and fail without its fix:

| On Phala Cloud | Before the fix | Fix |
| --- | --- | --- |
| `compose_file.name` is required | HTTP 422, nothing created | The compose carries the CVM name |
| Unless given an empty one, Phala adds its own pre-launch script to the measured app-compose (v0.0.20: Docker login, `docker compose pull`, root password, SSH keys from `user_config`) | `tdx_compose` fails: code outside the published compose | The app-compose sets `pre_launch_script` to `""`; Phala then leaves it out |
| Without `image` Phala picks `dstack-dev-0.5.12`, the development build, with SSH access enabled | `server_state` fails. The quote alone passed on this image; only the provider record and `tdx_os` show it | The deployment asks for the production build of Phala's current release, `dstack-0.5.12` |
| With the dstack gateway off, the CVM details never get an `instance_id` | Deploy waits 30 minutes and fails | The instance ID is read from the CVM state |
| Restarts, stops and starts are CVM operations, not application revisions | `provider_actions` did not list restarts | The operations are read as well |

</details>

<details>
<summary>Deployment 3 · attestation, access checks and restart evidence</summary>

- The CVM ran `dstack-0.5.12` with SSH access off. The collector posted its signed address about
  1.5 minutes after creation. Deploy then passed `tdx_binding`, `tdx_quote` (Intel TCB
  UpToDate, quote v4, FMSPC `20a06f000000`, not in debug mode, not migratable, collateral
  fetched from Intel), `tdx_compose_hash`, `tdx_compose` (byte for byte) and `tdx_identity` (KMS keys).
- The panel at its trycloudflare.com address answered 401 without a token or with a wrong one,
  and 200 with the panel token.
- `verify` with `--source` set to GitHub's archive of the commit and the fingerprint passed
  separately: server, `server_state`, firewall (no gateway, no public endpoint), provider log,
  statement, fingerprint, source hash, boot and the five `tdx_*` checks passed. Cloudflare and
  `tdx_os` were unavailable, so the result was INCOMPLETE.
- Two restarts through Phala's API: each time the CVM was back in under two minutes with the
  same collector key, a new signed address, and the old one answering 530. `verify` reported
  the new boot and both restarts as REVIEW. With `--evidence` it confirmed the journal
  signatures and three starts, each with its own Intel TDX quote from the same CVM.
- `destroy` removed only that CVM. The workspace was then empty, and the panel address stopped
  answering.
- The panel wizard's price check read `tdx.small` at $0.058 an hour. A wrong key got a plain
  "did not accept the API key" message.

</details>

<details>
<summary>Follow-up fixes · signed address discovery and OS measurements</summary>

- Without the address key, `verify` followed the newest well-formed post on the address topic,
  which is printed in the published compose. One forged post sent it to a host that does not
  exist, and `statement` failed: a forger could not pass as the collector, but could block
  third-party verification, for up to 12 hours with a forged future timestamp. The collector now
  also posts its address signed with its own key, `verify` accepts only such posts when the
  collector makes them, and posts are ordered by ntfy.sh's receive time.
  A private cloud-wizard regression replays the forged posts. A CVM
  runs this only from a commit that contains it, so this run's collector did not sign its address
  yet and `verify` said so.
- `tdx_os` could not run without `dstack-mr`, whose current version has `measure-os` rather than
  the `measure --json` the documentation named. The verifier now computes MRTD and RTMR0-2 itself
  from the published image and the VM's shape, ACPI tables included.

</details>

<details>
<summary>Deployment 4 · all 16 checks, report seals and restart verification</summary>

- Deploy downloaded the published `dstack-0.5.12` once, matched it to the OS image hash the CVM
  reported, and `tdx_os` passed: MRTD, RTMR0, RTMR1 and RTMR2 equal the values computed for QEMU
  8.2.2, 1 vCPU and 2 GiB. The same computation gave a different RTMR0 for a claimed 4 GiB, 2 vCPUs,
  QEMU 9.2.1 or a second network card, and failed for a changed kernel, firmware or command line
  and for the development image.
- `verify` passed every one of its 16 checks, the quick tunnel's connector included, so the result
  was PASS. It wrote the HTML and PDF certificate, sealed with a qualified eIDAS time stamp from
  the Belgian government's time-stamping unit TSU 202301 (status granted on Belgium's trusted
  list), a FreeTSA time stamp and the verifier's signature; `check-report` confirmed all of them
  and the PDF's signature.
- After a restart, `verify --evidence` confirmed two starts, each quoted inside the CVM and each
  booted from the published `dstack-0.5.12`; the restart and the new boot were REVIEW.
- `destroy` left the workspace empty.

</details>

<details>
<summary>Deployment 5 · collector-signed discovery and forged-post rejection</summary>

The collector ran from commit `53a0f7e9`, which includes the fixes above.

- The collector posted its address signed with its own key, next to the operator's HMAC post.
  Two forged posts were then added to the topic, one with a zeroed HMAC and one signed by another
  Ed25519 key, both claiming a time in the year 2096. `verify` took the address signed by the
  collector key and passed all 16 checks; the seal again carried the qualified Belgian time stamp,
  FreeTSA's and the verifier's signature, and `check-report` confirmed them.
- After a restart the collector posted the new address signed: `verify` found it at once, the
  operator's **Find the current address** 27 seconds later from the HMAC post, and both ignored
  the forged posts. `verify --evidence` confirmed two starts booted from `dstack-0.5.12`.
- Deploy printed what Phala bills the CVM, disk included: $0.06078 an hour.

</details>

### Panel wizard and remaining scope

The panel wizard ran against Phala Cloud twice, once through its job API and once through the
browser with a real Chromium: the price check, creation with the commit under **Advanced**, all six
attestation checks passed, the server list showing the billed price (44.37 USD a month), **Find
the current address**, the measured compose download, and deletion. The browser saw no page errors.
Each time the workspace was empty afterwards.

The 4 November deployments used Quick Tunnels. On 9 November a CVM running
`dstack-0.5.12` collected three channels with a live Telegram account. The wizard's price before creation is Phala's compute price only, as its API names the disk
price only for an existing CVM; the server list shows the billed price after creation.
All prices in this section were observed on 4 November 2026.

## Live server journal inventory · 1 November 2026

At approximately 19:15 UTC, sequential read-only SQLite `query_only` queries counted
events in ten workspace databases on a running server. Collection continued during
the queries, so this is not an atomic snapshot across workspaces.

| Observed across the ten workspace databases | Count |
| --- | ---: |
| Workspaces with at least one `message.new` event | 8 |
| Journal records, including operational events | 1,610,818 |
| `message.new` events | 900,232 |
| `message.edited` events | 80,683 |
| `message.deleted` events | 400,536 |
| `message.recovered` events | 53,403 |
| `message.snapshot` events | 2,183 |
| `media.saved` events | 50,418 |
| `media.failed` events | 5,575 |
| `coverage.gap` events | 11 |
| Database bytes, excluding WAL files and media | 7,909,003,264 |

These are **event counts**, not unique messages, people or media files. The same
message can appear in more than one workspace, and an edit or deletion can produce
another journal event. `media.failed` counts historical failure events, not the
current media queue. The queries did **not** newly verify signatures and the full
hash chain of all 1,610,818 records, measure delivery or throughput, or establish
that every Telegram event was captured. No message content, account or chat IDs,
workspace labels, credentials or private files are published here.

At this review, the separately configured public monitor covered three sources:
one capture response was OK and two reported `no_response`. That monitor is
not a ten-workspace health summary. `no_response` means the observer obtained no
response at that check; message delivery is assessed from the journal. The smaller
29 October test below has its own explicit signature and hash-chain verification.

## Recent offline and fault-injection checks · 1 November 2026

These checks use fictional data and local files; they add regression evidence for
the current source, not another live Telegram delivery measurement:

| Check | What it exercised |
| --- | --- |
| Source archive | Two builds with identical source bytes but changed file times produced the same ZIP and checksum. Exact archived bytes and file hashes matched; private test files stayed out. A simulated write failure left the previous archive and checksum intact. |
| Account export recovery | A simulated disk error on the second ZIP member left no published or partial ZIP. Resume kept every signed receipt byte-identical, produced an independently verifiable archive using the expected signing fingerprint, and retained the synthetic coverage gap as a partial result. Scale assertions guard against repeated task and receipt scans as histories grow. |
| Minimized disclosure privacy | Synthetic Unicode names and aliases, nested metadata, unknown senders and media fields were checked in all three identity modes and with text omission. A masking-limit failure did not silently weaken redaction; the original signed account export stayed unchanged. |
| Linux media decoder and OCR | A [Linux Docker CI check](https://github.com/phishdestroy/TgWitness/actions/runs/41341200341/job/124951395192) at commit `5a9e0814` passed generated Ogg/Opus, MP3, M4A, MP4 with video, WAV and FLAC inputs; forged-duration and secondary-file-reference controls; and 48 mutated parser fixtures (34 rejected, 14 decoded within bounds). Real Tesseract OCR ran with original bytes unchanged. The decoder and OCR ran in network-isolated containers without a Whisper model. |

The checks run in the [pull-request](../.github/workflows/pr-check.yml) and
[full Checks](../.github/workflows/checks.yml) workflows.
They test these failure boundaries, not every possible storage failure or whether
a disclosure is automatically safe to publish. The media check does not measure
speech recognition accuracy or Telegram delivery. Review each derivative before sharing.

## Live Telegram test, whole account · 29 October 2026

The same account kept running after the test below. On 29 October at 12:10 UTC its scope
was switched to the whole account (channels, groups, private chats and bots); the panel asked
for confirmation and the signed journal recorded it. By 17:59 UTC the journal held:

| Recorded, 27 October 21:36 to 29 October 17:59 UTC | Count |
| --- | ---: |
| Journal records | 9,968 |
| New messages | 5,308 |
| of them after the switch to the whole account | 3,878 |
| Deletions | 784 |
| of them deleted after TgWitness had saved the message | 596 |
| Edits | 41 |
| Messages added by rechecks | 2,273 |
| Messages a recheck could no longer find | 18 |
| Messages saved by history snapshots | 242 |
| Saved attachments | 247 |
| Collector starts | 19 |
| Telegram FloodWait pauses | 26 |

- The panel's **Verify** check confirmed the signatures and hash chain of all 9,968 records.
- Messages came from 2 groups or channels and 3 private chats and bots. One message button was
  pressed from **Chats**; the request and Telegram's answer are in the journal.
- New chats were added when the collector rescanned the account at a restart. Saving the
  earlier messages of new chats was off (`history = 0`), so it is not covered here.

Public files contain only aggregate counts.

## Password-protected export opened with libarchive · 29 October 2026

An archive written by the export encryption code (WinZip AES-256, the format 7-Zip and WinRAR
read) was opened with Windows `tar` (bsdtar 3.6.2, libarchive). With the right password the
extracted file matched the original SHA-256; a wrong password was refused with "Incorrect
passphrase".

## Live Telegram test · 27 to 29 October 2026

One real Telegram account, signed in through the built-in API pair pool, recorded one
supergroup from **27 October 21:36 UTC to 29 October 05:15 UTC**. The collector was
started 12 times in that period.

| Recorded | Count |
| --- | ---: |
| Journal records, including heartbeats and service records | 2,385 |
| New messages | 1,291 |
| Deletions | 472 |
| of them deleted after TgWitness had saved the text | 347 |
| Edits | 12 |
| Messages missed while stopped, added by the recheck | 12 |
| Saved attachments | 17 |
| Attachments not downloaded (downloads off, or no file to download) | 14 |
| Telegram FloodWait pauses, 3 seconds each, during rechecks | 8 |

- The signatures and the hash chain of all 2,385 records verify against the journal's
  public key.
- After a restart the collector resumes from the saved update state (`pts`) and Telethon
  catches up; the recheck then adds messages that are still missing.
- On every FloodWait the collector waited the requested time and continued.
- The account stayed signed in, and the same session reconnected on 29 October.

Public files contain only these counts: no account or chat identifiers, messages or
credentials.

## Synthetic local capacity measurement

Private synthetic capacity run: 10,000 events across 100 chats.

| Metric | Observed |
| --- | --- |
| Input | 10,000 synthetic message events across 100 synthetic selected sources |
| Message text | 400 characters; no media or network |
| Ingestion | 53.273 seconds; 187.7 events/second |
| Handler latency | p50 4.162 ms; p95 7.784 ms; maximum 129.118 ms |
| ZIP export | 19.868 seconds with tracemalloc enabled |
| Peak traced Python export allocations | 0.51 MiB; not process RSS |
| ZIP size | 4,610,962 bytes |
| Independent verification | All 10,000 events verified |

This measures the local serial recording/export path on this Windows host; live
delivery, concurrent accounts, Telegram throttling and media are measured in the live
runs above. The measurement predates the final offline timestamp tooling, which leaves
the measured message path unchanged.

## Full-text search on one million messages · 5 November 2026

Command: `python tools/bench_fulltext.py --messages 1000000 --work <empty directory>`

A deterministic signed journal of 1,000,000 synthetic messages in 200 chats (Russian
word forms, Ukrainian, English, Chinese, Japanese, links and handles) was indexed in
71 seconds; the index took 58 MiB beside a 1.50 GiB journal. Best-match
searches took 9 to 190 ms (median), against 2.4 to 3.2 seconds for the previous substring
search. Full results, hardware and limits: [Full-text search](SEARCH.md#benchmark).
Private compatibility tests also verify a frozen signed archive made before full-text
search with the current verifier, and a current archive with the frozen archive's
own `verify.py`.

## Parallel session and session integrity tests · 9 November 2026

Telethon clients on a Linux server, dedicated test accounts, several clients
sharing one session.

| Test | Result |
| --- | --- |
| History reads with two and three clients on one session | Every client read all messages: 10/10 and 15/15 |
| `auth.resetAuthorizations` while an observer is connected | Session left Telegram's list in 0.23 s; the observer's open connection kept working for over 60 s and completed 36 history requests |
| Enable, change and disable 2FA while an observer is connected | Observer kept working through the 10 s observed; Telegram 777000 posted each change |
| `auth.resetAuthorizations` from a session under 24 hours old | Rejected with `FreshResetAuthorisationForbiddenError` |
| Message to own Saved Messages as a push probe | 0 of 22 delivered as push; the probe was dropped |
| Two clients on one `auth_key` for 90 s, a request every 2 s | Both kept working; no `AUTH_KEY_DUPLICATED` |
| Import of Telethon SQLite, Pyrogram SQLite, TData ZIP and Account JSON | All four connected; Pyrogram files are converted by TgWitness |
| Requests after `auth.logOut` | `get_me()` returned `None`; reconnect reported not authorized; `GetDialogs` raised `AuthKeyUnregisteredError`. The collector takes the refusal cause from a real request |
| Telegram 777000 during login and 2FA changes | Posted new logins with client and IP, login codes, logins through external services and each 2FA change; no push update reached a parallel session |
| Telegram's session list for an imported session | Shows the client the session was created with, for example Telegram Widgets |
| Leaving a basic group | History stayed readable after leaving |

## Session key created inside the TDX VM · 9 November 2026

A separate run deployed commit `206fef76` to Phala Cloud `tdx.small`; all six
attestation checks passed. The panel signed in by phone code inside the VM. A second
session read the code from Telegram 777000 and passed it straight to the VM.

| Item | Result |
| --- | --- |
| Journal record 6 `account.authorized` | `key_origin: created` |
| Telegram's date for the new session | 5 min 9 s after the attested collector start, no restart in between |
| History of five sources | 131 messages, 25 attachment jobs |
| External time on two evidence passes | FreeTSA and Sectigo RFC 3161 replies; four OTS calendars pending at the end of the run |
| Second session on the same account | Worked at the same time as the VM session |
| Secret Chats in the VM | Unavailable: the Phala installer installs the hash lock without the `secret-chats` extra |

## Account security and interrupted exports · 10 November 2026

A Linux server (8 vCPU, 16 GB) ran the panel on loopback with three workspaces and
dedicated test accounts: one imported as an auth key and DC line, one from an Account JSON
and one signed in from its own workspace. Revisions `6c7171228`, `4d6206a52` and
`196a5bcd1`; the chat exports below were read with observation paused, as the panel requires.

| Check | Result |
| --- | --- |
| Auth key and DC line import | Recognised as **Auth key HEX and DC**; signed in within 4 s |
| Independent sign-in from a workspace | `key_origin: created` after 19 s |
| **Make this the only session** on a key minutes old | Telegram refused (`FRESH_RESET_AUTHORISATION_FORBIDDEN`); the panel named the 24-hour limit and the automatic option stayed on |
| Donor logged out 1–9 minutes after an independent sign-in (two accounts, November 2026) | The approved workspace session ended 0.1 s and under 60 s later with `AUTH_KEY_UNREGISTERED`; TgWitness now never ends the approving session |
| Witness probe | Answers arrived as live updates after 0.9–5.0 s. Workspaces with an imported key start in Read-only and record `probe.skipped` until it is turned off |
| A second client on the same session key for 5.5 min | 3 of 4 probe answers did not reach the collector live and were found in history (`coverage.gap`, `probe_ack_missed_live`); intake stayed marked as failed until the next live answer (`connection.restored`) |
| New sign-in with a login code | `account.sessions` listed it under `added` 65 s after Telegram's creation time; ended from **Sessions of this account** |
| Chat export stopped with `kill -9` after 80,000 messages | The signed partial copy survived; the next export resumed it with two sessions in `acquisition.sessions`; **Start over** discarded it |
| Crash in the files stage of a 106-message chat | Resumed from the signed checkpoint added in #193: 106 messages carried over, 19 files reused, 23 downloaded; `verify.py` exit 0 |
| Attachment reuse | 42 of 42 files reused from observation media and earlier exports |
| Set-aside cleanup | A copy set aside nine days earlier was removed at startup; newer copies stayed |
| TSA revocation data | OCSP for the Belgian and Sectigo signing certificates and the FreeTSA CRL stored next to the replies |
| Phala TDX deployment from the panel | Commit `6c7171228`, 2.5 min, all six checks passed, TCB UpToDate; `verify.py` checked the journal's TDX quote offline with Intel's collateral; CVM deleted afterwards |

The verifier summarised the probing workspace as "Witness probes: sent 32, answered live
28, answer missed live 4; slowest live answer 5.0 s", and the witness workspace as "seen 50,
seen live 49, answered 50". Not checked in this run: alert delivery to an outside
destination, which was not configured, and the automatic only-session run, which Telegram
allows 24 hours after the key was created.

<a name="remaining-qualification"></a>

## Court-grade live acceptance · 20 November 2026

These runs exercised the evidentiary chain end to end against real external
services and live Telegram accounts. Where an artifact can be altered, a tampered or
truncated copy was rejected. Operational receipts and account
material remain private; the commands, external services and verdicts are recorded here.

- **RFC 3161 timestamp and tamper (V4).** A live export was timestamped by a public
  Time Stamping Authority. `verify` with the TSA CA chain confirmed the token binds the
  journal head; a single flipped byte in the export was rejected.
- **Checkpoint and truncation (V3/V5).** A signed checkpoint over a live journal was
  verified; truncating the journal after the checkpoint, and editing a checkpoint, were
  both rejected by the verifier.
- **Witness tier, live channel and external time (V6).** The witness process posted
  signed journal heads to a real Telegram channel through the Bot API. `verify
  --require-witness` confirmed the pinned checkpoint against the channel and read the
  external post time from the public t.me/s view; a wrong witness fingerprint was
  rejected, and a journal not yet witnessed was reported as such.
- **OpenTimestamps / Bitcoin anchors (V7).** Live exports carried OpenTimestamps proofs
  next to the RFC 3161 token.
- **Court package (V10/E6).** A BagIt court package was built from live data and verified
  against three independent TSAs, including the AES-protected variant; byte tampering of a
  package member was rejected.
- **FloodWait self-throttling (C20).** On a live session a persisted 30-second wait was
  seeded: the collector raised its own FloodWaitError without contacting Telegram, recorded a
  backoff, and resumed from a past window; the journal chain stayed intact across ten events
  with no data loss. The wait was injected, not provoked on the account.
- **Large public-group scale run.** Two accounts collected 10,000 and 5,000 messages of real
  public-group history from two large public megagroups into signed, hash-chained journals; each
  export was timestamped by three independent Time Stamping Authorities and passed the standalone
  verifier (`Integrity verified. SHA256SUMS matches the signed manifest`).
- **Secret chats, self-destruct and media (C13).** A real end-to-end secret chat was
  established with a controlled account. The collector decrypted and recorded incoming
  messages into the append-only journal, including self-destruct messages with their timer,
  and downloaded and stored their media content-addressed by SHA-256 — captured before the
  messages expired on the sender side. The secret-chat key survived a process restart from
  the encrypted vault.

## Qualification status

The 9 November run added Phala Intel TDX deployment with a live Telegram account,
drand checkpoint anchoring, session fingerprint logging, ID gap analysis, and
verified export with HTML, JSON and PDF report seals.

The retained live journal establishes real collection, edits, deletion notices, attachments,
rechecks and rate-limit handling. Docker/Compose and installation checks are recorded in
CI; the real Phala deployment and external timestamp verification are described above.
Saved MTProto state and catch-up are implemented. The newer backfill commits messages and
cursors atomically and preserves available Recent Actions, with synthetic coverage today.

The 20 November court-grade acceptance above closed the witness tier in a live channel, FloodWait
self-throttling from a persisted deadline, and Secret Chats, including self-destruct messages and
their media, on live accounts. The OpenTimestamps proofs were present in live exports; their
Bitcoin confirmation remains open.

The [live acceptance matrix](internal/LIVE_ACCEPTANCE.md) tracks checks beyond these runs,
including phone-confirmed QR login, the full send/edit/delete, reaction and membership
sequence across roles, explicit proxy routes, external-key backup restore and verification
of a CVM export at the `sealed` tier.

The [public audit directory](../website/validation/audit/README.md) contains only
the signed report and aggregate measurements. Detailed operational receipts,
raw captures and account material remain private. Application screenshots in
`docs/assets/` use fictional demonstration data.
