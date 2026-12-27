[TgWitness](../README.md) / [Documentation](README.md) · [Collection](COLLECTION-MODES.md)

**English** · [Русский](ru/PUBLIC-CHANNELS.md)

![Collection](assets/presentation/chapter-collect.svg)

# Public channels without an account

Paste a channel link and TgWitness saves its posts from the page Telegram publishes
at `t.me/s/<channel>`. No Telegram account, API key or phone number is involved. The
records go into the same signed journal as account collection, so exports, reports,
the Case Board and `verify.py` work with them.

## Start

Start TgWitness with `--watch` to open this page directly:

```sh
python -m tgwitness --watch
```

In a running panel, choose **Public channels** in the menu, or open `/watch`.
Paste a link such as `t.me/durov` or an `@name`, choose how much history to load and
press **Start watching**. A list of links, one per line or separated by spaces, is added
in one go; links that were refused stay in the field with the reason. Channels are kept in the
main workspace, also when the page is opened from another one.

A new workspace sends nothing outside Telegram's own protocol until you allow it. The
page asks once whether `t.me` may be opened directly from this computer. Telegram then
sees its IP address. **Stop opening t.me directly** takes this permission back, and a change of
the connection settings ends it too: the page then asks again, and nothing is checked until
you answer. A proxy set under **Connection settings** for requests outside
Telegram is used instead when there is one, and **Hide IP** mode never opens the page
without a proxy.

<a id="find-channels"></a>
### Find channels by a word

**Find channels by a word** looks for public channels in the catalogue of
[qusou.app](https://qusou.app/), which belongs neither to Telegram nor to TgWitness. The
search is off until you allow it, because the catalogue receives your words and the address
the requests come from, and can see what you are looking into. Requests take the same route
as those to `t.me`. **Turn off this search** ends the permission, and so does a change of the
connection settings. A topic typed in the field for links starts the same search. A single
word may be a topic or the name of a channel, so the channel of that name is offered first.

**Latest posts** shows the three newest posts of a found channel. TgWitness reads them from
`t.me` and does not save them. **Add** puts a channel on the list, with the amount of history
chosen above; several can be pressed one after another. An added channel is read from
`t.me` like one added by its link. The catalogue's own data, such as the number of
subscribers, is only shown in the results and never recorded. The journal notes that the
search was turned on or off, not the words. The catalogue limits free searches per day, and
some of its channels no longer exist. Groups are left out: they have no public page to read.

## What is saved

| Observation | Record |
| --- | --- |
| A post seen for the first time | `message.new`, or `message.snapshot` for history loaded from the page |
| A changed post | `message.edited` with a link to the previous version |
| A post that is no longer shown | `message.missing_on_recheck` with a link to its last saved version |
| A photo or a file the page offers | `media.saved`, or the reason it was not saved |
| A new title, `@name` or description of the channel | `public_channel.changed` with both versions |
| A page that could not be read | `coverage.gap`; its posts are not marked missing. `public_channel.available` when it is back |
| Completed checks | An hourly `public_channel.checked` summary |

A post counts as removed only when the channel page skips it and its own link answers
that the post was not found. A failed request, a changed page layout or a page without any
posts, which cannot confirm that it is still the same channel, is recorded as a gap.

An active channel is checked about once a minute. The interval grows to 3, 10 and 30
minutes for channels that post less often. Each check reads the newest posts and up to
two older stretches of saved posts, so an edit or removal deep in a long history is noticed
later than one among the latest posts. After a lost connection every channel is checked
as soon as one of them answers again. When a check is more than half an hour late because many
channels are waiting, that is recorded as a gap too.

The page names a photo only when it is posted alone. For an album, a video or a voice
message in a post labelled "edited", TgWitness downloads the file again and compares it
with the saved copy. A different file is recorded as `message.edited`, and both copies
are kept.

## Search and findings

The search box looks through every saved version of a post, so it also finds words that
were edited out or removed. It understands other forms of a word and combines with the
**Disappeared** and **Rewritten** filters.

**Wallets and links** lists the wallets, domains, links, accounts, phone numbers and
e-mail addresses named in the saved posts, the ones seen in most channels first. Click a
value to read its posts. **No longer shown** counts the posts that were removed or edited
so that they no longer name it. Values are written and copied so that they do not open by
accident (`hxxps[://]example[.]com`), and **Download .csv** saves them with the numbers of
their records. A value is something a post named, not a verdict about it.

QR codes in saved pictures are read too, each picture once, and what they hold joins the
same list with a **QR code** mark. This needs the optional part `tgwitness[qr]`; without
it the page says so. Text recognized in pictures by [media analysis](MEDIA-ANALYSIS.md)
joins the list as well, with a **Recognized text** mark.

When the workspace also holds other chats, **All chats** adds what was found in them.

<a id="analysis"></a>
### Analysis

The **Analysis** tab compares the saved posts of all channels. It lists facts, not conclusions.

| Group | What is listed |
| --- | --- |
| **Same text** | A text of at least 24 letters found in more than one channel, with the channel that posted it first and how much later the others followed. Links, `@names`, wallets, numbers, punctuation and emoji are left out of the comparison, so a copy with another wallet is found too and marked **Links, names or numbers differ**. So are the lines a channel puts under its posts. A copy with small changes is listed when at least 60% of all three-word runs of the two texts match, and marked **A few words differ** |
| **Swapped** | An edit that turned a text of up to 8 characters into one of at least 24, or put another wallet, contact or domain in place of the old one, with both versions |
| **Wiped** | At least 10 posts of one channel found gone within an hour |
| **Same contact** | Wallets, Telegram names and links, phone numbers and e-mail addresses that more than one channel names. Forwarded posts are not counted |

**Show messages** opens the posts behind an entry. With a channel selected, only what it
takes part in is listed. The times in **Same text** are the posting times Telegram gives;
a text that was edited before the first check stands at the time of its post. The time of
a wipe is when the checks noticed it: the page does not say when the posts were deleted.

With **All chats**, deletions received by an account count as a wipe when at least 20 arrive
within 10 seconds, as in the reports. The report sections on repeated texts and shared
contacts use stricter rules, so their lists can be shorter. Posts wiped from a public page are
listed there one by one, not as a bulk deletion.

<a id="seen-again"></a>
### Know when a value appears again

Press **Notify me** next to a value. To wait for something that was not posted yet, search
for it and press **Notify me if it appears**. Only posts and QR codes saved after that
count. A match is shown at the top of the page and in the **Watched values** group.
Recognized text does not raise a match.

The browser asks once whether this page may show notifications. If you agree and leave
the page open, a match also appears as a notification of your computer. Nothing is sent
anywhere for this.

To get matches by Telegram, e-mail or another service, turn on
[notifications](WEBHOOKS.md) in the full panel. The values are kept there as the
**Public channels** [watchlist](INVESTIGATION-MODE.md). Such a message names the value,
the channel and a link to the post, and the words around the value if you allow message
text in notifications. Addresses in it are written so that a messenger does not open them.

<a id="witnesses"></a>
## Witnesses

![One public channel is watched by its web page and two accounts, each with its own journal and key. The agreement report compares them.](assets/presentation/readme-channel-witnesses.svg)

Several witnesses can watch one channel at the same time: the web page and one or more
Telegram accounts. Each account works in its own [workspace](ACCOUNTS.md) with its own
journal and signing key, so no witness writes into the journal of another.

Select a channel, press **Witnesses** and then **Add as witness** next to a signed-in
account. The account reads a public channel without joining it, starting with up to 100 of
the latest posts. **Remove** takes it off the channel and keeps what it recorded.

- **×2** next to a post, an edit or a disappearance is the number of witnesses that recorded
  it. Click it to see who they are and how much later each one noticed it. **Download signed
  comparison** saves the numbers and hashes of their records of the post side by side, signed
  with the key of this workspace.
- **Not seen by everyone** lists what a witness missed although it was watching.
- The list of witnesses shows the interruptions of each one in the last 7 days, who was
  watching meanwhile and how many records they made. When one witness drops out, the others
  go on. Breaks of up to 3 minutes, such as a restart, are not listed, as in the reports.
  Time in which the computer slept is an interruption too.

Deletion or concealment takes more evidence than a missing record. Only an account that joined the
channel receives each change at once. The page, and an account that has not joined, read it
at intervals and see only the result, so they miss a post published and removed between two
checks. Telegram sets the interval for the account, up to 2 minutes; such an account is
counted as having missed something only after 5 minutes. Edits that leave the text
as it was, posts loaded from history and captions of albums are not counted as missed, nor is
the disappearance of a post the witness never had.

The times are those at which each witness noticed something. The witnesses run on the same
computer and use its clock, so the comparison shows that several sessions received the same
thing, not that independent parties confirm it. For that, let other people run their own
TgWitness on their own computers and export their own signed archives.

### Agreement report

**Agreement report** in the list of witnesses saves a signed ZIP on one channel for the chosen
time: how many posts, edits and disappearances several witnesses recorded, what one of them
missed, how much later each one noticed the same thing, and who was watching during the
interruptions of another. It begins when the second witness joined. Posts that only one
witness loaded from history are left out.

| File | Contents |
| --- | --- |
| `report.html` | The report to read or print, in the language of the page |
| `facts.csv` | One row for each record, for a spreadsheet |
| `facts.jsonl` | The same facts with the number and hash of every record |
| `agreement.json` | The signed statement with the hashes of the files above |
| `verify.py` | The offline check |

The key of each witness signs the list of its own records, and the key of this workspace signs
the whole. Check it without a network connection:

```
python verify.py witnesses REPORT.zip --fingerprint FINGERPRINT
```

To also find the named records in the journals, press **Export signed ZIP** next to each
witness and give both archives:

```
python verify.py witnesses REPORT.zip --archive WITNESS-1.zip --archive WITNESS-2.zip
```

The check fails when a file, a record or a count was changed, also when the report was signed
again without the keys of the other witnesses.

## Limits

- Only public channels with the web preview on. Groups, private chats and channels
  whose owner turned the preview off need a connected account.
- Changes between two checks are seen only as their result. A post published and
  removed between them is not seen at all.
- Telegram refreshes the page about once a minute, so an edit or a removal can be noticed
  that much later than it happened.
- The page does not say when a post was removed or by whom. The record holds the time
  it was noticed.
- View, reaction and subscriber counts are rounded by the page.
- Photos are the copies Telegram re-encodes for the page, so their hashes differ from
  the originals. Large videos and some files are not offered there; the record says so.
- One workspace follows up to 200 channels.

A connected account sees more. Within one workspace a channel has one source: when its
account observes the channel, this page stops reading it. To have both, add an account of
another workspace as a [witness](#witnesses). See
[Choose a collection method](COLLECTION-MODES.md).

## Export and removal

Select a channel and press **Export signed ZIP**. The archive holds the saved posts,
their versions, files, a report and `verify.py`; [Verification](VERIFICATION.md)
explains how to check it.

**Export several channels** puts the channels you select into one archive with one report.

If the report is not in English, tick **English copy of the report** to add the English
original for a [certified translation](TRANSLATION.md). Without it the archive is ready
sooner, and its `README.txt` says that there is no English copy.

**Remove** stops the checks and keeps everything already
saved in the journal.
