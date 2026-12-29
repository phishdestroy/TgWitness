[TgWitness](../README.md) / [Documentation](README.md) · [Deployment and recovery](DEPLOYMENT.md)

**English** · [Русский](ru/STORAGE.md)

![Deployment & recovery](assets/presentation/chapter-operate.svg)

# Storage and recovery

The panel separates three tasks:

| Task | What it does |
| --- | --- |
| Keep a backup | Copy the signed journal, checkpoints, preserved files and queued exports to the configured S3 destination. |
| Free local space | Copy selected older attachments to a private Telegram channel of your own, S3 or an rclone cloud remote, read them back in full, verify the encrypted bytes, then remove the verified local copy. |
| Keep an evidence copy | Configure S3 Object Lock and check the returned retention status. The service must confirm the requested mode and date. |

Freeing space never deletes or rewrites the signed journal. Each attachment keeps
its original SHA-256 and a recovery receipt. Optional gzip compression takes place
before authenticated encryption. Cloud filenames do not contain Telegram names,
chat IDs or original attachment names. One attachment may be up to 32 GiB; in a
Telegram channel, up to 2 GB.

A moved file comes back by itself when you open it in the panel: files up to 20 MiB
are downloaded, decrypted and checked against their SHA-256 on the spot. For larger
files, choose **Restore all files**.

An upload response alone is not permission to delete a file. TgWitness downloads
the complete encrypted object and verifies its size and SHA-256, saves the receipt,
then checks the local bytes again immediately before removal. An upload failure,
different readback or cancelled transfer leaves the local file in place. If an
enabled evidence backup has not yet copied that file, removal also waits for it.

<details>
<summary>On this page</summary>

- [When the disk is filling up](#when-the-disk-is-filling-up)
- [Connect a destination](#connect-a-destination)
- [Your own Telegram channel](#your-own-telegram-channel)
- [Keep the recovery file](#keep-the-recovery-file)
- [Recover after losing the installation](#recover-after-losing-the-installation)
- [Operator bot and completion notices](#operator-bot-and-completion-notices)

</details>

## When the disk is filling up

Attachment downloads already pause below **More tools → Parameters → Photos & files →
Pause downloads below this free disk space** (1 GiB by default), keeping their queue. Text observations continue. This
does not depend on notification settings. Disabling notifications does not disable
the download reserve or storage safeguards.

For earlier intervention, enable **Run automatically**, choose **Remove the local
file to free space**, and enable **Start an extra offload pass when disk space is
low**. The optional rule starts below 5120 MiB free and continues in batches until
10240 MiB is free by default. Both thresholds are configurable. It uses the same
destination, minimum file age, batch limit, full readback verification and evidence
backup prerequisites as a manual pass. It never enables a destination on its own.
Checks run every 30 seconds; an error or no progress delays another pressure pass
for five minutes. The pressure state and retry time survive a restart. Scheduled
passes still use their normal interval when the pressure rule is inactive.

The panel shows free space, the packing reserve, whether the pressure rule is
armed, and files skipped for lack of temporary space. Packing and restoration
check their peak temporary-space requirement before starting and check available
space while writing. The reserve is the configured download reserve, with a
64 MiB minimum for storage operations. These checks are not a filesystem quota;
another process can still consume space between checks.

Gzip compression is lossless and applies to remote objects; it does not shrink the
active journal or create local archives. JPEG/video/ZIP files may barely shrink or
grow slightly. The current packing pipeline may temporarily need approximately
twice the attachment size plus the reserve when compression is enabled. Choose a
start threshold early enough for your largest files. A file too large to prepare
is kept and reported; smaller files and previously verified remote copies can
still free space. A verified copy can be offloaded without another local packing
file. Restoration also needs temporary space and can be refused until space is
available.

If nothing eligible can be moved, or no destination is configured, TgWitness
cannot reclaim space automatically. The signed journal is never pruned or
rewritten by storage management. It still needs space for new text observations.

Workspaces on one server share identical attachments. A saved file is named by its
SHA-256; when another workspace of the server already holds the same file in
`cas/` of the data directory, the new copy is replaced by a hard link to it after
both files are hashed again, so three workspaces that save the same channel use the
disk space of one copy. Every workspace still has its own file under
`media/` and reads, exports and offloads it as before. A file that cannot be linked,
for example on a filesystem without hard links, stays a separate copy. At each start
TgWitness removes from `cas/` only files that no workspace links any more; a workspace
file is never removed by this step.

## Connect a destination

In **More tools → Extras → Storage & disk space → Manage storage**, choose the task and destination,
save it, then select **Test upload & download**. The test uploads a small random probe and reads it
back. It does not use Telegram content.

For S3, use the provider's actual endpoint, region and bucket. Wasabi, Backblaze,
Cloudflare R2 and other compatible services use the same S3 settings. A compatible
API alone does not imply support for Object Lock. Governance mode may allow an
authorized administrator to bypass retention; Compliance mode has different
constraints. Read the returned Object Lock status before relying on retention.

For an rclone destination, create one remote using rclone's provider setup and
paste that remote's `[name]` section into the panel. The installed helper supports
MEGA, Google Drive, OneDrive, Dropbox, Box, pCloud and the other providers shown in
the selector. Credentials are saved in this workspace's encrypted vault. OAuth
refreshes are saved back into the vault. Credentials are not added to journal
events or included in recovery downloads.

The helper is installed within the workspace, with a pinned version and SHA-256.
It is not added to the system PATH. Configuration files and working files are
temporary files within that workspace. Command-based and local-file remotes are
refused. rclone currently requires an explicitly selected **Direct** route for
external requests. Use native S3 storage for a workspace SOCKS5 or HTTP route;
rclone does not silently bypass an unavailable route.

### Your own Telegram channel

Choose **My private Telegram channel** as the destination and save. After you confirm,
TgWitness creates a private channel named "TgWitness storage" in the connected account
and sends the files there. No cloud account and no key are needed. This is off until you
choose it.

- Files are encrypted on this machine first. File names in the channel do not contain
  the chat or the original name.
- Every file is downloaded again and compared before the local copy is removed, as with
  any other destination.
- The channel itself is never recorded, exported or listed among your chats. TgWitness
  refuses to use a channel that has a public address or that belongs to another account.
- Files go one at a time with a pause of three seconds, about a thousand small files an
  hour, and TgWitness waits as long as Telegram asks. **Files per pass** under **Advanced
  settings** sets how many leave at once.
- One file can be up to 2 GB. Larger files stay on this disk and are counted in the panel.

**The copies live as long as the account and the channel do.** If the account is banned
or deleted, or the channel is removed, they are lost, and the journal still proves only
which files existed. Keep the files of an important case on this disk or in S3 as well.

Telegram does not let some restricted accounts create channels. TgWitness then offers to
keep the same encrypted files in **Saved Messages** of the account. That chat is still
recorded as before; only the workspace's own encrypted files are not saved a second time.
Do not delete them there. An account that only reads, or that Telegram has frozen, cannot
be used.

The `recover` command does not read a Telegram channel. Connect the same account in the
panel, import the recovery file there and choose **Restore all files**.

## Keep the recovery file

Choose **Save recovery file** after copying files and keep it somewhere
separate from the installation. It contains the decryption key and signed object
receipts, so treat it as a private key backup. Keep the original remote configuration
and destination credentials separately as well. A recovery file taken before a
later copy does not contain that later file's receipt.

Record the signing-key fingerprint independently: checking the signature against
that fingerprint identifies whose recovery file it is.

To repair missing storage receipts in an existing workspace, open **Recover files
from a saved recovery file** and select the file. The panel checks the signature and requires the same workspace
signing key. It refuses to replace a different storage key. Then choose **Restore
all files**. Restoration pauses the automatic storage rule so the next scheduled
pass cannot immediately remove the restored files again. Re-enable the rule when
finished with the local copies.

Restoration verifies the ciphertext, authenticates decryption, decompresses if
needed and checks the original plaintext SHA-256 before placing a file in `media/`.
A corrupt remote object never replaces a local file. Importing a recovery file counts
a local file as present only when its size and SHA-256 match the receipt, so **Restore
all files** also restores a local file whose bytes differ. Those bytes are not
overwritten: once the verified copy is ready they are moved unchanged to
`storage-conflicts/EXPECTED_SHA256.LOCAL_SHA256`, the journal records
`storage.local_conflict`, and the restore result lists each conflict. The Storage
panel shows how many files `storage-conflicts/` holds and lists the first 20 with
their size; the `recover` command prints each conflict with both hashes and its
path. Until such a file is restored, a full evidence export asks you to restore all
files first.

## Recover after losing the installation

Install TgWitness on another machine. Use the private recovery file, the separately
recorded fingerprint and the original destination credentials:

```sh
python -m tgwitness.storage recover \
  --recovery storage-recovery.json \
  --fingerprint TRUSTED_WORKSPACE_SHA256 \
  --credentials original-rclone.conf \
  --output recovered-attachments
```

For S3, `--credentials` points to a private JSON file with `access_key` and
`secret_key`; the signed recovery file supplies the destination settings.
The command uses a direct external connection and downloads the pinned helper
when an rclone remote needs it. It refuses an existing output directory unless
that directory holds an interrupted recovery from the same signed recovery file;
running the command again keeps the verified files and continues with the rest.

Recovered original bytes are written to `recovered-attachments/media/`, named by
their SHA-256. `recovery-log.jsonl` is an unsigned record of recovery operations.
The command does not recreate a lost signed journal or its signing key. Keep a
full workspace backup for those. A storage recovery file is not a full workspace
backup.

## Operator bot and completion notices

The Telegram bot belongs to the operator. Create it through BotFather and paste its
token in **Extras → Notifications**. The panel then shows a link that works for 15 minutes:
the first person who opens it and presses **Start** becomes the only one the bot answers.
A bot that already serves another program is refused. Connecting turns on external
requests if they were off, because the bot talks to `api.telegram.org`.

For a group or several people, set the destination chat and the allowed Telegram user IDs
under **More options** instead. Both the sender and the chat must match. Forwarded messages
and commands from other bots are ignored.

The buttons show the state and the changes of the last 24 hours, pause and resume
recording, follow a public channel, add a tracked word and prepare an evidence package
of a chat. The package stays in the panel under **Exports**; the bot sends its size and
SHA-256. Words sent to the bot are kept in the watchlist **Telegram bot**. `/status`,
`/stats`, `/pause`, `/resume` and `/copy` still work. `/copy` requests the configured
storage task; it does not mean that a remote upload already finished. With status-only
commands the bot shows the state and the last 24 hours and changes nothing. Commands
cannot supply files or shell programs.

The bot can write by itself about problems and tracked words, and about messages deleted
in starred chats. It names the chat and the number of messages. The text is added only if
you turn it on; it then passes through Telegram's servers.

Use the separate notification settings for alerts and task completion. Completion
notices distinguish an account export with gaps from a complete export, and show
history and storage counts. Message excerpts are not included unless separately
enabled in notification settings. The service picker is generated from the actual
installed Apprise catalog rather than a fixed set of provider examples.
