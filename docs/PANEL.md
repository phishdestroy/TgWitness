[TgWitness](../README.md) / [Documentation](README.md) · [Getting started](QUICKSTART.md)

**English** · [Русский](ru/PANEL.md)

![Getting started](assets/presentation/chapter-start.svg)

# Panel guide

[First setup and settings](SETTINGS.md) · [Accounts](ACCOUNTS.md) · [Export and verify](EVIDENCE.md) · [Case reports](CASE_REPORTS.md)

What each screen does, what it writes to the signed journal and where the detailed
guide is. The panel shows one workspace at a time: one Telegram account with its own
sources, journal and signing key. The account selector in the top bar switches
workspaces. The address carries the workspace (`?ws=…`); while the address, the
selector and the loaded account disagree, actions stay blocked.

Use [Compare collection methods](COLLECTION-MODES.md) to choose between live
observation, full history, fresh account/chat exports and saved-record handover.
The Exports page includes the same comparison above its download controls.

<details>
<summary>On this page</summary>

- [Find your way](#find-your-way)
- [Home](#home)
- [Chats](#chats)
- [Journal](#journal)
- [Sources](#sources)
- [Exports](#exports)
- [Settings, accounts and connection](#settings-accounts-and-connection)
- [Extras](#extras)
- [Protection level](#protection-level)
- [More tools](#more-tools)

</details>

## Find your way

The sidebar keeps six daily sections together: **Home**, **Chats**, **Journal**,
**Exports**, **Accounts** and **Settings**. Sections that your access does not permit
are omitted. **More tools** contains investigation and administration tools.
Open **Appearance** at the bottom of the sidebar to change the language, theme,
time zone or interface level:

| Level | Sections in the sidebar |
| --- | --- |
| Simple | The daily sections |
| Standard | Also Case Board, Sources, Access and Documentation under More tools |
| Expert | Also System map, Network topology, Extras, Ask the archive, Parameters, Account, System log and Integrations under More tools |

Section names stay the same at every level. A level only hides sections. A hidden feature keeps working, and the server checks
every permission on its own. Level, language, theme and time zone are saved per
operator and workspace; see [settings](SETTINGS.md).

Use **Go to a section** at the top of the sidebar (Ctrl+K, or ⌘K on a Mac) to find
a chat, a parameter or a journal record by `#number`. Before you type, it offers the six
latest chats. Arrow keys move, Enter opens, Esc closes. On a wide screen the top bar has
a button for it too.

The top bar has:

- **Notifications**: problems and chat changes worked out from the journal.
  **Mark all as read** clears the counter and **Notification rules** opens the rules.
  Delivery to Telegram, Discord or email is set up in
  [Extras → Notifications](#notifications).
- A collection-status menu with the start/pause control, connection settings and
  health diagnostics for Telegram, event intake, sources and the attachment queue.
  On a narrow screen, open it with the activity icon.
- **Running work**, shown while something runs or waits for you: account, chat and
  multi-account exports, history acquisition and forwarding, attachment downloads,
  AI answers and journal checks of every workspace your access opens in full. Each
  entry shows its progress, the next retry after a Telegram wait and whether it
  continues after a panel restart. It offers only the controls its subsystem
  supports: **Resume** only for work that continues from saved state, **Cancel**
  with a confirmation where the work cannot be continued later. The list stays in
  the top bar while you switch sections. `GET /api/operations` returns the same
  list, with each control as a call to the subsystem's own route.
- **Lock**: closes the panel in this browser. Collection keeps running on the server.

The version is under **Appearance**.
An installation opens **Home** after sign-in; an explicit link opens its requested
screen. A chat-scoped reviewer opens **Chats**. The addresses `/home`, `/case-board`,
`/pseudo-secret` and `/network-topology` also open their corresponding screens.
Unknown page addresses return HTTP 404 with nearby page suggestions.

The address keeps what you are looking at: the workspace, the chat with its search
and filters, the journal filters and open record, the Case Board card and the
section tab. `/chats/CHAT?message=ID&revision=RECORD` opens a message and the
journal record of one of its saved versions (**Copy link to this version** under
the versions); `/board?card=CARD` opens a card; `/journal/event/RECORD` opens a
record. **Back** returns to the previous place with its filters and reading
position. Addresses hold only workspace, chat, message, record and card numbers
and the filters you chose, never message text or access keys. Lists that update
on their own keep the rows that did not change, so focus and an open group stay
where they are. On a narrow screen, earlier saved versions of a message fold into
one line each and open one at a time.

The demo workspace contains fictional messages and never connects to Telegram.
Actions that would change a real workspace are refused there.

[System map](SYSTEM-MAP.md) shows this installation's account routes, proxy state,
socket endpoints, encrypted vaults, evidence services and observed network requests.
Select an account to inspect its path. Available but disabled services stay visible.

## Home

The overview clears its account-specific chart and summary when you switch accounts
or sign in again. Loading, failed reads and a period with no saved records have
separate states. **Retry** repeats the failed read; if the server requests a wait,
the next attempt time appears. A failed refresh keeps the last successful data for
the same workspace and labels it with its last update time.

**Data sources** lists two separate stores: the **Observation journal** (events, edits
and deletions recorded while observation runs) and **Account archives** (history obtained
by separate account export jobs, with the number of completed jobs and their message
totals from the job records). Their counts are never added together, and opening either
starts no collection.

An account with a session and observation off reads **Connected · observation off**;
**Observing** means observation is running.

Each connected account shows **Collector heartbeat** and **Last event received**
separately. The first is collector activity; the second is the latest Telegram
update received. A quiet source can leave the second time unchanged while the
collector keeps running. Open the collection-status menu for connection, intake,
source and attachment diagnostics.

**Recent changes** shows the latest deleted and edited messages: the chat, the author, the
saved text and, for an edit, the text before and after. Each message has one line, with at
most three lines for one chat. Press a line to open the message in its chat. Next to them
are the chats with something new since you last opened them; **Mark all as read** clears
the counters. The card appears once there is something to show.

Choose a task. **Export my account** downloads what the account can read now.
**Follow an investigation** records new messages, observed edits and deletion notices
from the chats you choose. While observation is paused, Chats, Journal and Sources
show the setup card: connect the account, choose sources, start observation.
With the goal **Evidence for a case**, or when no goal was chosen, starting observation
first reads Telegram's session list (not while **Strict: read only the chosen chats** is on).
If other sessions are signed in, the panel names
their number and offers **Start anyway** or **Open Sessions of this account**. Other
goals start without that question.
With one account that needs no attention, the simple view shows only what is recorded,
the chats and the tasks; **Show more** adds the account, sources, time witnesses and
charts. A new workspace opens the [first setup](SETTINGS.md) instead.

## Chats

Saved conversations, read-only by default.

Chat rows show collection state, pending and failed file downloads, initial history
loading and restrictions returned in Telegram's dialog metadata. A lost or unconfirmed
access state does not identify a content ban. Open **Filters** to select these states
or sort by the file queue; the selection stays in the URL when the page is reloaded.
The **Retry** filter finds initial chat loads waiting after an error. Their badge shows
the error type and, while collecting, the next attempt time. Home summarizes how many
loads need another attempt. Paused collection retains the jobs until it resumes.

In **Simple** mode Home also shows **Can be handed to a court: yes** or **no · missing: …**. Yes means timestamps
are on with an RFC 3161 authority and that authority recently returned a timestamp that validated against its root
certificate; each export asks for a new one for its last record. The line names the missing item otherwise. It does
not check the signing key: the recipient confirms its fingerprint, received separately, and runs `verify.py` with `--tsa-ca` and the authority's root certificate. A
Bitcoin proof, a witness post or an attested collection run can also meet the minimum there but are not counted here.

Preserved-attachment journal entries show the observed type, name and byte size.
New download outcomes also retain the media kind and duration when Telegram provides
them. Older signed records stay unchanged; absent metadata is not reconstructed.

- Search the list by name or ID. Several words match in any order, including a
  name and part of an ID together. The **+** button opens **Add a chat or channel** (adds or removes
  watched chats), **Open Telegram link** and **Pseudo-secret · Start chat**. **Open Telegram link** takes a
  username or invite link and saves a preview to the journal; a search for an @username or t.me link with no
  match offers the same. **Join / open and observe** then joins the chat and adds it to your sources;
  opening a bot sends it `/start`.
- Pseudo-secret chats appear in the same list, green with a lock, and open in Pseudo-secret.
  When observation is off the list shows one **Observation off** line with **Start observation**.
- Each row counts new messages and new deletions since you last opened the chat, and **Chats** in the
  menu shows how many chats have something new. Opening a chat clears its counters; the chat opens at
  the line **New messages**. Counts are kept for each panel user and start from zero at the first visit.
  Loaded history, reactions and deletions by a message's own timer are not counted.
- In the results of a search in Telegram, a read-only account can follow a public channel without joining it.
- The quick filters are tabs in one row: **All**, **Unseen** (new messages or deletions since your last
  visit, with **Mark all as read**), **Pseudo-secret**, **Priority**, **Changes** (saved edits
  or deletion notices), and **Needs attention** (lost or unconfirmed access, messages not found on recheck,
  failed media, history retries or Telegram restrictions). Tabs with nothing in them are hidden. Counts respect the
  search and type filter; a quick filter replaces the state filter. These choices
  stay in the URL for reloads and Back/Forward navigation.
  **Needs attention** does not label a message as deleted. Type, state and custom
  sorting remain visible as removable chips when **Filters** is collapsed.
- Large lists show 80 matches at a time; **Show more** adds the next 80. The open
  chat and a focused row stay available when they match, even outside that batch.
  The counter shows displayed chats out of all matches. Search covers the entire
  list, including chats that have not been displayed yet.
- From search, **↓** moves to the first result, **↑** to the last displayed result,
  and **Enter** opens the first match. Within the list, **↑/↓** and **Home/End**
  move focus; **Enter** opens the focused chat. **Escape** returns to search, where
  pressing it again clears the query. **Clear filters** resets the list without
  changing collection or the open conversation.
- The chat header counts messages **deleted, text kept**, **deleted before saving**
  and **not found on recheck**. Each count is a button that shows only those messages;
  press it again to show all. **Deleted** and **Not found at recheck** on a message open
  a note with the time and what was observed. The chat list and notifications use the same
  definitions. A deleted message is red and keeps its saved text; an edited message
  keeps every saved version.
- The **Media** tab of the chat panel lists the files the collector saved from this chat, newest
  first, with a preview for images, the file name and size, the message number and a button that
  opens the message. A message whose attachment was not downloaded is not listed there; the chat
  itself marks it as not saved. New route `GET /api/chats/{chat_id}/media-list`.
- **Search saved messages** searches the complete retained chat, including earlier
  text versions. Deleted, edited, media and author filters also cover the complete
  retained chat. **Not found at recheck** is separate from received deletion notices.
  Search does not request messages from Telegram; use **Load history** to acquire more.
  A match in an earlier version opens the saved versions with their journal links.
  **Displayed version** identifies the record used for the message and its bookmark;
  a late history response cannot replace a newer live edit on screen.
  While you search, the counter beside the box reads **Messages found: N** (with a plus sign, **N+**,
  when more matches can be loaded) and the words you typed are highlighted in the message text, ignoring
  case, wherever they appear inside a word.
  Typing `#` and a message number (for example `#4812`) and pressing Enter jumps to that
  saved message and clears any filter; a number with no saved record shows a notice and
  changes nothing.
- **Pinned messages** appears under the chat status when the chat-state snapshot recorded
  a pinned list. It shows the list as Telegram returned it at the time of the last check,
  with the saved text, author and time of each message and a **Show in chat** button.
  A pinned number with no saved record is listed as not saved. The list does not say when a
  message was pinned or by whom; it notes when Telegram reported more pinned messages than
  it listed or when the last check could not refresh the list. Nothing is shown for chats
  without a snapshot.
- Between messages the chat shows two kinds of gap markers. **Message numbers not
  observed** lists numbers the journal has no record for, in channels and supergroups
  only: other chats share one account-wide numbering, so a jump there says nothing
  about the chat. **Coverage gap** marks a period between a recorded interruption and
  the next recorded resumption, with the reason when the journal has one. The markers
  appear with all messages shown and hide while a message filter is on.
- **Build report** above the messages opens the report studio with this chat selected.
  **Report on this person** in an author's person card, and in a message's **Author details**, selects the chat and that author when the session may read evidence.
  Both change only the draft; save it before exporting.
- Pressing an author's name opens a person card beside the messages: saved profile,
  bio, profile photos, gifts, links, message counts and the activity timeline with its
  journal records, plus **Refresh profile** and **Report on this person**. **Close**, Esc or
  another chat closes the card; the chat keeps its position. **Rhythm** in the card
  counts the author's saved messages in this chat in UTC: active days, starts after
  6 hours of silence, median time to reply to someone else within 24 hours, the
  longest run of consecutive messages, the share sent between 00:00 and 06:00 and a
  weekday × hour heatmap.
- **Select** above the messages turns on message selection: press messages to mark
  them, Shift-press to mark a range, or use **Select shown**, then **Build report**.
  The report studio opens with **Selected messages** filled in. The report covers the
  message records of those messages (observations, edits, deletion notices) that pass
  the other filters; an author filter leaves out deletion notices, which carry no
  sender. Up to 1,000 messages can be selected; a chip in the studio removes one
  message, and whole chats can be added next to them. Missing message numbers are
  reported only for chats selected in full.
- **Load history** brings the last 100, 250 or 500 messages into this view and the
  journal. Find it in **Chat actions**, alongside recording settings, read-only and
  secret-masking controls. The menu closes with Escape or a click outside it.
  Loading earlier messages keeps the current reading position. If the query or page
  changes while Telegram responds, the completed load updates the saved journal without
  replacing the newer view. A failed automatic load offers **Retry**.
  To load every enabled source, use [Sources → Full history](#sources).
- **Export chat** downloads the whole visible history as a signed `chat.json` and
  `chat.html`. Several connected accounts can share the work: each downloads its own
  range of message numbers and signs its part, and the account that starts the
  export signs the archive. See [export one chat](wiki/Chat-Export.md).
- **People** lists everyone with saved messages in this chat. People profiles are off
  by default because they are personal data about third parties. When they are on for
  a chat, a profile shows name and username history, Telegram flags, avatar hashes, activity,
  who replies to whom, other observed chats, and mentioned wallets, phones, usernames
  and links. Every fact points to its record. **Export profiles** saves a signed file,
  optionally in a password ZIP; turning profiles off deletes the profile file. See
  [people profiles](EVIDENCE.md#people-profiles).
- **Collect all authors** on the same tab asks Telegram for the profile, bio, profile
  photos, gifts and bio links of everyone with saved messages in the chat. In a channel
  or supergroup other connected accounts can share the work. Each chosen account is
  reserved for the collection, takes whole people and reaches an author through one of
  that author's saved messages. An account busy with another task is not touched and
  joins once it is free. An author it cannot reach goes back to the chat's own account.
  Progress shows the percentage, the time left and each account's share; **Pause**
  releases the accounts. Every saved record names the account that read it, and the
  journal records when each account joined and left.
- **Save profile now** records a snapshot of the chat or bot profile: description,
  members, invite link, bot commands.

### Reading a conversation

Messages are laid out like a Telegram chat, but every mark states what the journal holds:

- A date chip starts each day. Messages from the same sender on the same day, less than five
  minutes apart, form a run: the name is shown on the first message and the avatar on the last.
  Channel posts have no avatar. A service message such as "pinned a message" is a centred
  line. Pressing a sender's name opens the person card; **Author details** show the username
  and ID the journal has for them.
- A reply shows a quote with the sender and the start of the original. Pressing it jumps to
  the original; if the original is not loaded, **Reply to #N · show the original** loads the
  messages around it. A reply to a message in another chat is shown as text only.
- A message sent from a schedule is marked **Sent as a scheduled message**. **from history**
  means the message was loaded from history and not seen live. **By observation time** means
  Telegram's send time was not recorded, and the message is dated by when TgWitness saw it.
- Marks under a message: **Edited · N versions** opens every saved version; **Edited** alone
  means Telegram flagged an edit but the earlier text was not saved. **Deleted** and **Not found
  at recheck** open a note with the time and what was observed.
- An attachment has **Preview** and **↓ Download preserved attachment**. Images up to 8 MiB
  load a preview when they scroll into view, and pressing one zooms it; audio and video play
  in place. A mark shows **File saved**, **Queued**, or the reason the file was not saved.
  A message with an attachment whose file was never recorded shows a paperclip only.
- A forwarded message starts with **Forwarded from NAME**; when only an ID was saved it shows
  **ID N**, and **Forwarded message** when the source is hidden. Hovering shows when the
  original was sent, if Telegram gave that time.
- Under the text, reaction chips show the emoji and its count (a custom emoji is shown as a
  star), and **N views** shows the view counter. These are the counts at the moment the message
  was saved; Telegram changes them later, and the hint on the chips says so. A message with
  no saved reactions or views has no such line. Later changes to the counts appear in the
  [Journal](#journal) as **Reactions observed** records. A pin is also shown as a service
  line when Telegram sent one.

### Read-only, sending and secrets

Two switches above the messages protect the account and the reader:

- **Read-only** is on when a chat opens. Turn it off to send messages or press bot
  buttons. Each action asks **Send as @account?** or **Press this bot button as
  @account?**, tells you that chat members see it and that it goes into the signed
  journal. **Do not ask again for 10 minutes in this chat** skips the question for a
  while. Sending is off for the **Evidence for a case** goal, in the panel and in the API.
- **Mask secrets** hides what looks like a password, a login code, an API key or
  hash, a bot token, a session string, a private key, a JWT or a payment card number
  (card numbers are checked with the Luhn sum). **Show** reveals one value; the reveal is
  recorded in the journal. Turning masking off for this browser is recorded too.
  Only the display changes: the original records and every export keep the full text.

### Save selected messages as images

In a cloud chat, choose **Select**, mark the messages, then choose **Save as image**.
To capture a whole chat, choose **Save chat as images** in the chat tools menu; it
loads up to the latest 2,000 saved messages and says when older ones are left out.
The preview offers **Light**, **Dark** and **Classic** styles; use Previous and Next
for longer captures. **Download signed ZIP** saves every page as PNG together with
`pages.sig.json` and `README.txt` ([signed chat images](EVIDENCE.md#signed-chat-images)).
Up to 50 messages may be selected, and all of them must still be in the loaded chat
window. The panel asks you to reduce an oversized selection instead of silently
dropping messages.

Every page ends with an authenticity block: the journal record numbers it shows, the
chat, the render time, the workspace key fingerprint, the `verify.py` command for that
page and a QR code with the chat, key and render time. Signing requires the export
permission and adds an `export.image_attested` record to the journal.

The image includes the saved text, author, message number, UTC time, reply number,
attachment labels and saved edit/deletion status. It uses the latest saved text
with the number of retained versions; attachment contents, inline buttons,
reactions and earlier text versions are not rendered. A long message continues on
the next page with its message number and part count. Each page identifies itself
as rendered from saved messages. The PNG is a visual excerpt; use the archive and
its verifier when handing over the signed records and attachments.

Rendering happens in the browser without making a Telegram request; for signing,
only each page's SHA-256 and record numbers are sent to the panel. The existing secret masker protects text, author names and
attachment labels. The preview holds a snapshot until closed and clears on panel
lock or a workspace/chat change. The signed journal and report selection remain
unchanged. See [case reports](CASE_REPORTS.md) for complete report exports.

### Forward messages

Turn off **Read-only** for the chat, then choose **Forward** under a message, or
**Select**, mark up to 100 messages and choose **Forward**. Pick the destination by
name: the list holds saved chats and the account's Telegram chats where it can post
(groups, private chats, bots and channels it administers). The panel asks for
confirmation, then forwards natively through Telegram with the account's message
pace. The request and its result are signed journal records naming the source chat,
message numbers and destination. Copies are saved in the destination only when that
chat is observed. A chat that forbids forwarding returns a refusal and nothing is sent.

### Forward a chat to a channel or group

The main administrator can open a saved cloud chat and choose **Forward chat**
from its tools menu. Choose **New channel**, **New group**, or **Existing channel
or group**. New destinations are private. For an existing destination, **Choose a
chat** lists the account's groups and the channels it administers; search by name.
The destination must allow this account to post. Forum destinations are not supported.

Pause observation or another active account job and enable Telegram actions before
previewing. Read-only accounts and the **Evidence for a case** goal block transfers.
**Preview** reads the accessible Telegram history boundary and checks the destination.
It does not create a destination or send messages. **Start** starts the transfer;
the preview expires after ten minutes. One transfer can be active per workspace.

The transfer reads Telegram history from oldest to newest, through the last message
seen in the preview. It is not limited to the messages already saved in TgWitness.
Messages arriving above that boundary are excluded. Native forwarding preserves
Telegram's available author attribution and media without downloading and uploading
copies. Albums within the boundary stay together. Notifications are silent. Replies,
topic structure, reactions, edits and deleted or inaccessible messages are not
reconstructed. Secret Chats are outside this workflow. Telegram's content protection
and posting restrictions remain in force.

The panel shows confirmed sends, skips, state and the next allowed attempt time.
Service messages and individually protected messages are skipped with a recorded
reason. Account message spacing and hourly limits apply to every message; an album
waits until its reserved slots are due. FloodWait and slow-mode pauses update the
account's shared RPC backoff. The account's existing pacing defaults remain unchanged.

**Pause** stops between requests; **Cancel** stops remaining work without removing
messages already sent or deleting a created destination. An in-flight request may
finish before either action takes effect. Closing the dialog does not cancel a job.
After a process restart, unfinished jobs require an explicit **Resume**. A lost or
incomplete send response pauses the job for review: inspect the destination before
resuming. A retry retains the stored Telegram random IDs and confirmed counts;
this is not a guarantee of indefinite deduplication by Telegram. An unknown creation
result cannot be resumed automatically: check Telegram and cancel the old job before
starting a new transfer to the destination that was created, if any.

If saving a job or its journal entry fails, the worker restores the last saved
state and releases the account. A send or creation that may already have reached
Telegram remains marked for review. Retry a failed start or resume after storage
is available again; confirmed progress advances only with its journal entry.

Signed `interaction.forward.*` journal entries record the boundary, destination,
confirmed source/destination message IDs and skips. They document the transfer;
they do not replace the original signed observations and exports.


## Journal

Every record the workspace has signed, newest first.

- **Overview** counts observed messages, recorded edits, deletion notices and
  selected sources.
- **Event timeline** filters by event type (all, messages, edits, deletions, reactions,
  membership and more; several types can be selected together, and each type shows its
  record count while no search or period is set), by text and by source. The search finds
  the exact text anywhere in a record, ignoring letter case, and each result shows the
  matched text and the field it was found in. The newest 50 records load first and more
  load as you scroll; **Older records** and **Newer records** page through the journal.
- Open a record to see its details, hash and payload. **Link to this record** is an
  address that opens the same record. Possible secrets are masked in this preview;
  exports keep the original.
- The journal is append-only: nothing in the panel edits or deletes a record. Check it
  with **Exports → Journal archive → Verify journal** or `python -m tgwitness.verify`; see
  [export and verify](EVIDENCE.md). The panel checks new records in the background against
  the last checked one; a full check runs ten minutes after start, every six hours and on
  **Check now**. Until a check covers the last record, the overview and Exports show
  **Checked X of Y** instead of a pass.

## Sources

Which conversations this workspace records, and what it keeps from them. Changes
apply to future activity; saved records stay.

**Refresh chat list** reads the account's chats and folders. It does not download messages.

### Scope

- **What this account records**: **Chosen chats** (only the chats you add),
  **Telegram folder** (one of the account's folders, including chats added to it
  later) or **Whole account** (every chat, and every new chat, group, private chat or
  bot as it appears). **Investigation mode** is for a dedicated account: it records
  everything the account sees, its own messages and button presses, and saves each new
  chat's profile and earlier visible messages straight away. The
  [dedicated account guide](https://phishdestroy.github.io/TgWitness/docs/dedicated-account/)
  explains why never to use your main account.
- **Strict: read only the chosen chats** (Chosen chats only, off by default) stops reads
  of Telegram's service notifications, the session list and earlier messages of a chat
  being turned on, leaves the sensitive content setting alone and skips phone call
  updates. See [strict chosen chats](COLLECTION.md#strict-chosen-chats).
- **Source types** limit folder and whole-account modes to channels, groups, private
  chats and bots. **Own actions** adds the account's own messages, edits and
  reply-keyboard presses.
- **When a new chat or bot appears**: save its profile and up to the chosen number of
  its latest visible messages.
- **Chosen chats** is marked as recommended. **Discard changes** returns the form to the
  saved scope until you press **Save scope**.

[Pseudo-secret](PSEUDO-SECRET.md) is the included Secret Chat interface, enabled
per account after installing its protocol module with one button. Cloud observation
and history use their own settings. Nothing is recorded while TgWitness is
not running; after a restart it catches up only what Telegram still returns, and the
report shows the gap. Chats beyond the chat list limit (1,000 dialogs unless changed in
Parameters) are added when they next become active. Inline bot buttons pressed in
another app are invisible; the bot's reply is recorded.

### Chats in scope

Filter by status (**Enabled**, **Paused**, **Priority**, **Excluded**, **Unconfirmed
access**, **Ignored**) and type, then act on a selection: enable, pause, mark or remove
priority, exclude from scope or remove. The status badge only shows the state; actions
are in each row's menu with a line on what they do. Pausing and excluding ask for
confirmation, also in bulk. Removing a source asks for its name and deletes its people
profiles; its saved records stay in the journal.

A source the account's chat list does not show is **receiving updates, not in the chat
list** while records keep arriving, otherwise **access unconfirmed**. **Available
chats** adds chats with **Add selected** or **Add all matching**.

### Full history

Loads the available history of every enabled source into Chats and the journal.
Progress survives a restart; attachments follow your media settings. See
[source history](HISTORY.md).

### Recording

- **Choose which changes to preserve**: new messages, edits, deletion notices,
  visible reactions, joins and leaves. A preset changes the form;
  **Save recording settings** applies it. Turning a category back on does not recover
  missed events.
- **Preserve media when available**: download attachments up to a size per file, set
  per type from 1 to 2,000 MiB, and limit video length in seconds (0 means no limit).
  Every download attempt gets a recorded outcome.
- **Recheck**: priority chats every few minutes, other chats rarely, so the account
  stays clear of Telegram's FloodWait limits. 0 turns a group off. Mark priority chats
  with the star in the list; chats per pass and the pause between chats are in
  Parameters. See [collection](COLLECTION.md).
- The save bar says whether these settings match the recommended ones. **Return to
  recommended** fills in the recommended values; **Save recording settings** applies them
  and **Discard changes** restores the saved ones.

## Exports

Choose one of three tasks; the page then shows only that task's settings, results and actions, and the address keeps the choice
(`/exports?tab=downloads`, `settings` or `account`), so reload and Back return to it.
**Journal archive** prepares the signed ZIP and other journal files; its **Journal check** line checks the journal of this
workspace, not a downloaded file, and **How strong is this record** expands the full list of conditions.
**Report from selected records** opens the report studio. **Account history from Telegram** lists account export jobs first.

| What | Use it for | Guide |
| --- | --- | --- |
| Account export | A fresh snapshot of what the account can read now | [Account export](ACCOUNT-EXPORT.md) |
| Sharing copy | A minimized derivative of a finished account export | [Disclosure](ACCOUNT-EXPORT.md#prepare-a-disclosure-for-a-lawyer-or-another-recipient) |
| Signed ZIP | Journal, report, attachments and verification tools at a fixed journal boundary | [Export and verify](EVIDENCE.md) |
| HTML, PDF, JSON report | A sealed readable report | [Case reports](CASE_REPORTS.md) |
| JSONL, CSV | Original records with signatures; a formula-safe spreadsheet | [Export and verify](EVIDENCE.md) |
| Handover extract | Only the chats, period and people a recipient needs | [Evidence](EVIDENCE.md#investigation-handoff) |
| Chat export | One chat as signed `chat.json` and `chat.html` | [Export one chat](wiki/Chat-Export.md) |

- **Encrypt the downloads above with a password** (12 characters or more) saves an
  AES-256 ZIP that 7-Zip or WinRAR opens. The signed file inside is unchanged. The
  password is not stored.
- When the session key of this workspace was imported, the account export and chat
  export dialogs say so in one line: copies of that key can exist outside Telegram's
  session list. The same line offers **Create an independent authorization**, which
  opens the sign-in page with that option selected. See
  [accounts](ACCOUNTS.md#create-an-independent-authorization).
- A chat export that fails or is cancelled keeps the range it saved. **Capture or export
  one chat** then offers **Resume export** and **Start over**; see
  [export one chat](wiki/Chat-Export.md).
- While a chat export reads, **Download messages read so far** saves a ZIP whose pages are
  signed as they are written; the line under it counts the signed messages.
- **Prepared exports** keeps up to 20 files within 2 GiB, plus the latest one, for
  repeat downloads, each with its SHA-256 for the recipient to compare. Each card names what the file holds:
  **Signed archive** (complete journal and its record count), **Report**, **Journal records** or **Handover
  extract**, the case title and ID, and the report selection it was built with (chats, chosen messages, dates).
  Each task lists only its own files: archives, journal records and handover extracts under **Journal archive**, reports
  under **Report from selected records**. **Show** narrows the list to one kind when it holds more than one.
- **Evidence catalog** keeps a row for every package this workspace made, beyond the 20 saved
  copies: its time, workspace, case, scope, the SHA-256 of the file and of its signed manifest, its
  format, the number of journal records inside, where the file is, its last check and the package
  it repeats. **Check again** runs the standalone verifier on the saved copy and records the result in
  the catalog; the signed package is not changed, and a saved copy that changed or was removed is
  reported as such. The catalog shows 50 packages per page, newest first; **Older packages** and
  **Newer packages** move through the whole history, and only packages the access may see are counted
  and paged. Search by the first 8 or more hexadecimal characters of a package or manifest SHA-256, or
  narrow by format and date. **Choose for comparison** marks one package; find the other on any page
  or by its SHA-256 and choose **Compare with the chosen package**. The comparison lists the records
  only in the earlier package, only in the later one and any record with the same number but another
  hash, from the record lists kept for unencrypted ZIP and ASiC-E packages, without unpacking either.
  It states whether both manifest digests are equal, differ, or are not recorded for one of the
  packages; a missing digest is never shown as a match. **Make a new package of the same
  scope** builds a new package with the saved options and names the earlier one; it is a new file,
  so its SHA-256 differs even when it holds the same records. Encrypted packages keep their
  digests but no record list, and are made again from Exports with a password.
- When the browser refuses its save dialog, the panel falls back to an ordinary download.
- **Your signing identity** shows the key fingerprint. **Save checkpoint** and
  **Download signed run receipt** give you records to keep outside the collector.
  **Prepare timestamp request** builds an RFC 3161 request without contacting any service.

## Settings, accounts and connection

- **Settings**: goal, connection, what to record and the interface. See
  [first setup and settings](SETTINGS.md).
- **Accounts**: every workspace with its state, sources, events and attachment queue.
  Filter by **Needs attention**, **Collecting**, **Offline or paused** or **Not
  connected**, pause or resume a selection, import account files in bulk and manage
  groups. See [accounts](ACCOUNTS.md).
- **Account**: sign-in and the connection route of this account. Direct, a WireGuard
  profile, your own proxy, the public MTProto pool or WARP; prepare and check a route,
  then apply it to this account, a group or all accounts. See
  [connection and proxies](CONNECTION-SECURITY.md) and [proxies](wiki/Proxies.md).
  **Account security → Sessions of this account** lists Telegram's sessions, ends one
  or all of them, and — for a key created in this workspace — offers **Make this the
  only session when Telegram allows it**, which repeats that action after the 24 hours
  Telegram requires and shows the two-step password it sets once. See
  [account security](ACCOUNTS.md#create-an-independent-authorization).
  **Account security → Witness probe** uses a second workspace to check that this
  session receives updates live; see [witness probe](ACCOUNTS.md#witness-probe).

Bulk pause and resume keep the confirmed selection within the session where it
was opened. Controls stay disabled while confirmation or execution is pending;
changing workspaces or locking the panel cancels the remaining commands.
After execution, the panel refreshes account states. A failed request is reported
as a request failure, because the server may already have applied the command.
Commands are not automatically repeated.

## Extras

Optional: an account and sources are enough to start collecting. Only the option you
choose opens its settings, and nothing is connected automatically. The
**Protection level** card at the top shows [what your goal still needs](#protection-level).

| Card | What it adds | Guide |
| --- | --- | --- |
| Storage & disk space | Backups, moving older files to your cloud or your own Telegram channel, an evidence copy that cannot be deleted | [Storage](STORAGE.md) |
| Copies of linked pages | A copy of each linked page, made when the link arrives | [below](#copies-of-linked-pages) |
| Details of linked domains | When a linked domain was registered, by whom, and where to complain | [below](#details-of-linked-domains) |
| Notifications | Problems, changed messages and a daily summary; your own control bot | [below](#notifications) |
| Evidence & backups | Timestamps, more witnesses and an encrypted off-site copy | [below](#evidence-and-backups) |
| Server 24/7 | A cloud server without SSH, created and deleted from the panel | [High assurance](HIGH-ASSURANCE.md#from-the-panel) |
| Independent witness | Signed checks posted to your Telegram channel or Discord | [Witness](WITNESS.md) |
| Code check | Compares the running program with a public GitHub commit | [below](#code-check) |

### Copies of linked pages

Scam sites disappear within hours. With this on, urlscan.io or the Internet Archive opens
each new link as soon as it arrives and keeps a copy of the page. The journal gets a
`link.copied` record with the address of the copy, tied to the message, and the chat shows
**Copy of the page** under it. TgWitness itself never opens the page.

Off by default. To turn it on, add a free key of [urlscan.io](https://urlscan.io/user/signup),
the [Internet Archive](https://archive.org/account/s3.php) or both, choose starred chats or all
chats, and save. The key is checked when you save it and is kept in the encrypted vault.
Saving also turns on requests outside Telegram if they were off.

- **Links leave this machine.** The service sees every link it is given, and a link can
  contain a personal code. Copies on urlscan.io open for anyone who has the address unless
  you choose otherwise; copies in the Internet Archive are visible to everyone.
- Not sent: Telegram links, addresses of a local network, `.onion` sites, links with a
  password in them and the well-known sites listed under **Limits**.
- The same link is copied once a day at most, and up to 100 links a day go to each service
  unless you change it.
- A failure is recorded too, as `link.copy_failed`, with the reason.

The record proves that this workspace received that address of a copy at that time. What the
copy shows is the word of the service that made it.

### Details of linked domains

A complaint about a scam site goes to its registrar, and a domain registered last week says a
lot about the shop behind it. Both facts are easy to get only while the domain exists. With
this on, TgWitness asks the domain registry about each new domain in a message and writes the
answer to the journal as a `domain.facts` record tied to that message: registration, change
and expiry dates, the registrar, its address for complaints, the name servers and the status.
The chat shows the main facts under the message and marks a domain registered less than 30
days before it as **New domain**.

Off by default and needs no key. Choose starred chats or all chats, turn on **Look up new
domains** and save. Saving also turns on requests outside Telegram if they were off.

- **The registry sees the domain and your address.** It gets only the name of the domain,
  never the full link, and sees the address of this machine or its proxy. The linked site is
  not contacted. The lists of domain endings and registries come from IANA once a day.
- Registries are asked over RDAP. Where a country has no such service, and where it refuses,
  WHOIS is used, which has no encryption. Some registries publish few details or none.
- What the registry says about the owner is not kept.
- Not looked up: Telegram links, local addresses, `.onion` sites and the well-known sites
  listed under **Limits**.
- The same domain is asked about once a week at most, and up to 100 domains a day.
- A failure is recorded too, as `domain.facts_failed`, with the reason. A domain the registry
  does not know is recorded as not registered.

The record proves what this workspace was told at that time, with a hash of the full answer.
The details themselves are the registry's word.

### Notifications

Notifications go through Apprise to Telegram, Discord, Slack, ntfy, email, Matrix and
100+ other services. Pick a service, fill in one or two fields and send a test, or
paste Apprise addresses directly.

- **Problems**: disk almost full, account signed out, collection, copy or timestamp
  errors, a new session signed in to the account with the device, application and
  country Telegram lists, a login code or new sign-in that Telegram reports during
  observation, and another session after **Make this the only session**. On a sealed
  server, an opened SSH port or a login is a problem too.
- **Changes**: deleted, edited and missing messages in observed chats, grouped into
  one notification per check (every minute unless changed in Parameters).
- **Completed tasks**: history, exports and storage copies.
- **Watchlist hits**: matches from watchlists set to send an alert.
- **Daily summary** at the chosen hour, server time.

Notifications carry chat names and counts. Message excerpts are off by default; with
them on, message text leaves this machine.

**Your operator bot** is a bot of your own from @BotFather. Paste its token, press
**Connect**, then **Start** in the bot. It answers only you: buttons show the state and the
last 24 hours, pause recording, follow a channel, add a tracked word and prepare evidence.
It can also write about problems, tracked words and deletions in starred chats; message
text is left out unless you allow it. For a group or several people, set the chat and user
IDs under **More options**. See
[notifications](wiki/Notifications.md) and [operator bot](STORAGE.md#operator-bot-and-completion-notices).

### Evidence and backups

- **Independent timestamps** send only the SHA-256 of each signed checkpoint to RFC 3161
  authorities and OpenTimestamps calendars, every 5 to 1,440 minutes. A recipient needs
  such third-party time for the minimum for evidence. **Anchor now**
  runs a pass. See [timestamps](TIMESTAMP.md).
- **More witnesses**, each off until chosen: the newest drand round, Telegram's list of
  signed-in devices without IP addresses, and Cloudflare Gateway's log of the server's
  DNS queries. See [optional records](EVIDENCE.md#optional-records-in-evidence-mode-drand-and-telegram-devices).
- **Encrypted backup** copies the journal, files, checkpoints and chat exports to
  S3-compatible storage (Wasabi, Amazon S3, Backblaze B2, Cloudflare R2, MinIO).
  Everything is encrypted on this machine first. **Download encryption key** and keep it
  apart: without it the copy cannot be read. Object Lock in Governance or Compliance mode
  keeps objects from deletion for a set number of days. See [off-site copy](wiki/Off-site-Copy.md).

### Code check

Checks whether the installed program matches a published version.

1. Enter a GitHub repository (the official one is filled in) and a tag, branch or commit.
2. **Check now** asks GitHub's API, through this workspace's route for outside requests,
   for that commit's file list. It compares the git blob ID of every measured program
   file with the commit. A Windows checkout with converted line endings still matches.
3. The result lists changed, extra and missing files (up to 50 of each) and is saved as
   a `source.checked` journal record.

The result counts as current only while the running program files are unchanged:
check again after an update. No token is needed and only public repositories work;
chats and credentials are not uploaded. A match identifies the code on disk. It is not
hardware attestation; for that, see [Phala Cloud](PHALA.md#confidential-vm-on-phala-cloud-intel-tdx).

## Protection level

A workspace has one goal, chosen in the first setup or under **Settings → Goal**: **Just
download**, **Follow chats** or **Evidence for a case**. **Extras → Protection level** compares
the workspace with that goal. It counts only the layers the goal needs and lists the missing
ones first, each with **Set up**.

| Goal | Layers it needs |
| --- | --- |
| Just download | Every record signed and chained; a signed run receipt; signed checkpoints; attachments saved with SHA-256; RFC 3161 timestamps; OpenTimestamps proofs; a verified latest timestamp |
| Follow chats | The same, plus rechecks for missed edits and deletions, and problem alerts |
| Evidence for a case | The same, plus case details in reports, and Telegram never seeing this machine's IP address |

Seven more layers make any goal stronger and are optional: an encrypted off-site copy, Object
Lock on it, read-only witness access, a witness checking on schedule, a matching code check,
outside requests through a proxy, and a sealed server with provider records.

A layer that is turned on but cannot work is not counted. For example, timestamps, alerts and
the off-site copy count only when requests outside Telegram have a route. Every record is signed
with any goal, and files, timestamps and notifications can still be changed one by one.

## More tools

<p><strong>Extras → Independent capture</strong>: connect a
separate browser or AyuGram recorder, pin its signing key, select capture options,
start/pause, take snapshots and download verified signed archives. Each recorder has
its own manual login, route, journal and key. Both connections start disabled.
See the English <a href="OPTIONAL-CAPTURE.md">Independent capture guide</a>.</p>

- **Ask the archive**: search saved observations, review the sources, then decide
  whether to send them to an AI model. See [archive analysis](ANALYSIS.md) and
  [local OCR and transcription](MEDIA-ANALYSIS.md).
- **Parameters**: limits and pace of collection, rechecks, downloads, profiles,
  notifications and exports. Search by name, show **Only changed** values and prepare
  defaults as a draft with **Restore defaults…**. **Save parameters** applies the values
  from their next use, and each change is a journal record.
- **Access**: separate tokens for reviewers, analysts and operators, limited to chosen
  workspaces, chats and rights. See [access](ACCESS.md).
- **System log**: what this process did since it started (connections, proxy changes,
  sign-ins, refusals, settings changes) with IP addresses hidden. **Follow new lines**
  keeps the newest line in view. Messages stay in the journal only.
- **Integrations**: the AI provider, [read-only MCP](MCP.md) connections and
  [signed webhooks](WEBHOOKS.md).
- **Case Board**: private team notes, bookmarks and slices next to the evidence. See
  [Case Board](CASE-BOARD.md).
- **Documentation**: the [investigation mode](INVESTIGATION-MODE.md) drawer. While a
  documented session is recording, it moves to the main sidebar.
- **GitHub Actions capture** in Exports: one chat captured from your fork. See
  [sealed capture](SEALED-ACTIONS.md).
