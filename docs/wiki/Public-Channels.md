<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="../assets/presentation/readme-channel-witnesses-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="../assets/presentation/readme-channel-witnesses-static.svg">
  <source media="(max-width: 640px)" srcset="../assets/presentation/readme-channel-witnesses-mobile.svg">
  <img src="../assets/presentation/readme-channel-witnesses.svg" width="1200" alt="One public channel is watched by its web page and two accounts. Each keeps a signed journal with its own key. The agreement report compares them, and verify.py checks it offline. Fictional channel.">
</picture>

# Public channels

**01 · CONNECT AND CAPTURE** · [All guides](Home.md) · [Get help](../../.github/SUPPORT.md)

Follow public Telegram channels without an account, API key or phone number. TgWitness reads
the page Telegram publishes at `t.me/s/<channel>` and signs what it sees into the journal.

<details>
<summary>On this page</summary>

- [Watch your first channel](#watch-your-first-channel)
- [What stays in the record](#what-stays-in-the-record)
- [Find connections between channels](#find-connections-between-channels)
- [Add witnesses](#add-witnesses)
- [Hand it over](#hand-it-over)
- [When you need an account](#when-you-need-an-account)

</details>

## Watch your first channel

1. Choose **Public channels** in the panel menu. To open only this page, start TgWitness with
   `python -m tgwitness --watch`.
2. Paste a link such as `t.me/durov`, an `@name`, or a whole list.
3. Choose how much history to load and press **Start watching**.
4. The page asks once whether it may open `t.me` from this computer. Telegram then sees your IP
   address. Set a proxy under **Connection settings** first if it should not.

No link yet? **Find channels by a word** searches the catalogue of qusou.app. It is off until
you allow it, because that service receives your words.

<p align="center"><img src="../assets/presentation/readme-shot-channels.webp" width="900" alt="The Public channels page: a field for channel links and the Start watching button."></p>

## What stays in the record

| What happens in the channel | What you keep |
| --- | --- |
| A new post | Its text, and the pictures and files the page offers |
| A post is rewritten | Both versions, side by side |
| A post disappears | The last saved version and the time it was noticed |
| The channel changes its name or description | The old and the new one |
| The page cannot be read | A gap, so missing posts are not taken for removed ones |

A busy channel is checked about once a minute, a quiet one less often, up to every 30 minutes.

## Find connections between channels

- **Search** looks through every saved version, including words that were edited out later.
- **Wallets and links** lists wallets, domains, phone numbers and accounts, and the channels that name them.
- **Analysis** shows channels that repeat the same text and which one posted it first, a wallet
  swapped in an old post, posts wiped in one go, and contacts that several channels share.
- **Notify me** tells you when a wallet or a name appears in a new post.

These are facts to follow up, not verdicts about a channel.

## Add witnesses

One observer can miss something. Let two or three accounts watch the same channel next to the
web page:

1. Sign in to each account in its own [workspace](Accounts.md).
2. Select the channel, press **Witnesses**, then **Add as witness** next to an account.
3. **×2** or **×3** next to a post, an edit or a disappearance shows how many of them recorded
   it. Click it to see who noticed it and how much later.

Each witness writes its own journal with its own key. When one stops, the others go on, and
**Not seen by everyone** lists what a witness missed.

These witnesses run on your computer and share its clock. They show that several sessions
received the same thing. For independent confirmation, ask other people to run their own
TgWitness, or set up an [independent witness](Independent-Witness.md) on another server.

## Hand it over

- **Export signed ZIP** saves a channel with its versions, files, a report and `verify.py`.
- **Agreement report** saves where the witnesses agree, how much later each one noticed the same
  thing and what one of them missed. Check it without a network connection:

```sh
python verify.py witnesses REPORT.zip --fingerprint FINGERPRINT
```

Send the key fingerprint through another channel than the archive.
[Export and verify](Exports-and-Verification.md)

## When you need an account

- Groups, private chats and channels whose owner turned the web preview off have no public page.
- A post published and removed between two checks is not seen.
- The page does not say who removed a post or exactly when.
- One workspace follows up to 200 channels.

[Connect an account](Accounts.md) for these, or [compare the collection methods](../COLLECTION-MODES.md).

**Next:** [Investigations](Investigations.md) · [Exports](Exports-and-Verification.md) · [Public channels reference](../PUBLIC-CHANNELS.md)
