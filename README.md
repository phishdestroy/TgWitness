<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-cover-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-cover-static.svg">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/story-cover-mobile.svg">
  <img src="docs/assets/presentation/story-cover.svg" width="1200" alt="Messages change. Keep the evidence. A fictional message is written, edited and deleted in a chat; the signed TgWitness journal keeps all three records.">
</picture>

<h3 align="center">Self-hosted Telegram exporter that keeps edits, logs deletions and signs the record.</h3>

<p align="center">
  <a href="#quick-start"><img src="docs/assets/presentation/readme-action-install.svg" width="228" height="58" alt="Install TgWitness: Linux, macOS and Windows"></a>
  <a href="https://phishdestroy.github.io/TgWitness/demo/"><img src="docs/assets/presentation/readme-action-demo.svg" width="228" height="58" alt="Try the workspace: explore a fictional case"></a>
  <a href="https://github.com/phishdestroy/TgWitness/wiki"><img src="docs/assets/presentation/readme-action-handbook.svg" width="228" height="58" alt="Open the handbook: tasks, guides and answers"></a>
</p>

<p align="center">
  <a href="docs/CHANGELOG.md"><img src="docs/assets/presentation/identity-meta-version.svg" width="72" height="30" alt="v1.2.2"></a>
  <a href="docs/VERIFICATION.md"><img src="docs/assets/presentation/identity-meta-verification.svg" width="158" height="30" alt="Tested environments"></a>
  <img src="docs/assets/presentation/identity-meta-languages.svg" width="281" height="30" alt="25 interface languages · 26 guide languages">
  <a href="LICENSE"><img src="docs/assets/presentation/identity-meta-license.svg" width="60" height="30" alt="MIT"></a>
</p>

<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-numbers-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-numbers-static.svg">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/story-numbers-mobile.svg">
  <img src="docs/assets/presentation/story-numbers.svg" width="1200" alt="3,598,381 records in published runs. 48 archives, all verified. 25 interface languages. 0 accounts needed for public channels.">
</picture>

<a name="highlights"></a>
<a name="what-tgwitness-does"></a>

## Features

<p align="center">
<a href="docs/COLLECTION.md"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-edits-static.svg"><img src="docs/assets/presentation/story-edits.svg" width="415" alt="Every edit, side by side"></picture></a>
<a href="docs/PUBLIC-CHANNELS.md"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-channels-static.svg"><img src="docs/assets/presentation/story-channels.svg" width="415" alt="Public channels, no account"></picture></a>
<a href="docs/INVESTIGATION-MODE.md"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-links-static.svg"><img src="docs/assets/presentation/story-links.svg" width="415" alt="One wallet, every chat"></picture></a>
<a href="docs/CASE_REPORTS.md"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-report-static.svg"><img src="docs/assets/presentation/story-report.svg" width="415" alt="A report people can read"></picture></a>
<a href="docs/EPHEMERAL-MEDIA.md"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-timed-static.svg"><img src="docs/assets/presentation/story-timed.svg" width="415" alt="Timed media, kept"></picture></a>
<a href="docs/SECURITY-MODEL.md"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-private-static.svg"><img src="docs/assets/presentation/story-private.svg" width="415" alt="Runs on your machine"></picture></a>
</p>

Chats export to a Telegram-style HTML view and Desktop-compatible JSON. TgWitness keeps only what it saw: it cannot recover an edit or deletion from before it started watching.
[Search](docs/SEARCH.md) · [OCR and transcription](docs/MEDIA-ANALYSIS.md) · [Secret Chats](docs/PSEUDO-SECRET.md) · [Whole-account export](docs/ACCOUNT-EXPORT.md) · [System map](docs/SYSTEM-MAP.md)

<a name="why-zero-trust"></a>

## Why zero trust

<a href="https://phishdestroy.github.io/TgWitness/docs/signed-export/">
<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-trust-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-trust-static.svg">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/story-trust-mobile.svg">
  <img src="docs/assets/presentation/story-trust.svg" width="1200" alt="Zero trust case study. Dr. Tobias Schelinski and Dr. Patrick Zurheide of Taylor Wessing signed an answer to a GDPR request. The black boxes in its file come off with one keystroke.">
</picture>
</a>

One of [The Best Lawyers in Germany 2026](https://web.archive.org/web/20261120110833/https://www.taylorwessing.com/en/people/germany/hamburg/dr-tobias-schelinski) for IT law and a partner from a firm with [five JUVE stars for data law](https://web.archive.org/web/20261120110938/https://www.taylorwessing.com/de/insights-and-events/news/media-centre/press-releases/2025/07/juve-ranking-2025-im-it-recht-und-datenschutz) answered one GDPR request. If their signed file cannot be taken on trust, no file can.

| Taken on trust | What the file shows |
| --- | --- |
| A qualified signature | [905,672 characters](https://phishdestroy.github.io/TgWitness/docs/signed-export/#signature) still readable under the black boxes |
| Data "cleaned by hand" for a full month | [36 seconds](https://phishdestroy.github.io/TgWitness/docs/signed-export/#refuted) from creation to last change, for 830 pages |
| Third-party rights protected | Logins of [more than 1,800 other people](https://phishdestroy.github.io/TgWitness/docs/signed-export/#under) in the same file |
| 1,938 complaints, "regardless of the details" | [50 of 1,995](https://phishdestroy.github.io/TgWitness/docs/signed-export/#convenient) left readable, 1,944 covered over |

A signature says who sent a file. It does not say that the file is complete or true. TgWitness exports carry their own proof, so nobody has to believe the sender, including us.
[Read the case study](https://phishdestroy.github.io/TgWitness/docs/signed-export/) · [The 106-day file](docs/TAYLOR-WESSING-GDPR-FILE.md)

<a name="screenshots"></a>
<a name="see-it-in-action"></a>

## The real workspace

<a href="https://phishdestroy.github.io/TgWitness/demo/">
<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-workspace-mobile-dark-still.webp">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-workspace-dark-still.webp">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/readme-workspace-mobile-dark.webp">
  <img src="docs/assets/presentation/readme-workspace-dark.webp" width="1440" alt="The TgWitness demo in motion: captured messages, saved versions and content retained after deletion. Fictional demonstration records.">
</picture>
</a>

<p align="center"><sub>Recorded in the program with fictional records. Click to try it, no Telegram login needed.</sub></p>

<details>
<summary><strong>More screens</strong></summary>

<table>
<tr>
<td width="50%" valign="top">
<a href="docs/PUBLIC-CHANNELS.md"><img src="docs/assets/presentation/readme-shot-channels.webp" width="100%" alt="The public channels page: Watch any public channel. No account needed."></a>
<br><a href="docs/PUBLIC-CHANNELS.md"><strong>Public channels</strong></a> · paste a link, no login
</td>
<td width="50%" valign="top">
<a href="docs/COLLECTION.md"><img src="docs/assets/presentation/readme-shot-changes.webp" width="100%" alt="A report section showing the original and edited text of a fictional message side by side, with the time and signed record of each version."></a>
<br><a href="docs/COLLECTION.md"><strong>Edits</strong></a> · before and after, side by side
</td>
</tr>
<tr>
<td width="50%" valign="top">
<a href="docs/CASE_REPORTS.md"><img src="docs/assets/presentation/readme-shot-report.webp" width="100%" alt="The cover of a signed evidence dossier with fictional case details and record counts."></a>
<br><a href="docs/CASE_REPORTS.md"><strong>Reports</strong></a> · a dossier people can read
</td>
<td width="50%" valign="top">
<a href="docs/SYSTEM-MAP.md"><img src="docs/assets/presentation/readme-shot-network.webp" width="100%" alt="The network map of a fictional workspace: accounts, proxies and Telegram data centers."></a>
<br><a href="docs/SYSTEM-MAP.md"><strong>System map</strong></a> · where every connection goes
</td>
</tr>
</table>

</details>

<!-- operator-notice:start -->

<a href="docs/OPERATOR-INCOMPATIBILITY.md">
<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-gdpr-impunity-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-gdpr-impunity-static.svg">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/readme-gdpr-impunity-mobile.svg">
  <img src="docs/assets/presentation/readme-gdpr-impunity.svg" width="1200" alt="GDPR, violated. Doctors, unpunished. Read the operator notice.">
</picture>
</a>

[Read the operator notice →](docs/OPERATOR-INCOMPATIBILITY.md) · [Source record](https://phishdestroy.io/steam_dossier/taylor_wessing)

<!-- operator-notice:end -->

<a name="quick-start"></a>

## Install

<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-install-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-install-static.svg">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/story-install-mobile.svg">
  <img src="docs/assets/presentation/story-install.svg" width="1200" alt="One command downloads, verifies and installs TgWitness, then the panel opens on your computer.">
</picture>

**Linux / macOS**

```sh
curl -fsSL https://get.destroy.tools/install.sh | bash
```

**Windows**

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "irm https://get.destroy.tools/install.ps1 | iex"
```

Python is included and signatures are checked. On an Ubuntu server run it as root, on a desktop as your normal user. Run it again to update, then `tgwitness restart`.
[Verify before running](docs/INSTALLATION.md#verify-before-running) · [Docker](docs/DEPLOYMENT.md) · [From source](docs/QUICKSTART.md) · [Releases](https://github.com/phishdestroy/TgWitness/releases)

<a name="how-it-works"></a>

## Proof anyone can check

<a href="docs/EVIDENCE.md">
<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-tamper-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/story-tamper-static.svg">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/story-tamper-mobile.svg">
  <img src="docs/assets/presentation/story-tamper.svg" width="1200" alt="Change one word and the check fails. A chain of five fictional records breaks at the changed one, and the verifier names it: Changed content at event 3.">
</picture>
</a>

The counters above come from [documented runs](docs/EXPORT-BENCHMARK-2026-11-06.md). [How the evidence works](docs/EVIDENCE.md) · [Questions and checks](docs/QUESTIONS-AND-CHECKS.md) · [A signed GDPR answer, examined](https://phishdestroy.github.io/TgWitness/docs/signed-export/)

<details>
<summary><strong>Check a sample archive yourself</strong></summary>

Python 3.11+ with `cryptography`:

```sh
curl -LO https://phishdestroy.github.io/TgWitness/demo/downloads/tgwitness-demo.zip
python -m zipfile -e tgwitness-demo.zip demo
python demo/verify.py tgwitness-demo.zip
```

The output ends with `Integrity verified`: the bytes have not changed since they were signed. It also says that the signer is unpinned until you pass `--fingerprint` with a key fingerprint received through a separate channel. [Verification steps](docs/wiki/Exports-and-Verification.md)

</details>

<a name="repository-map"></a>

## Documentation

<table>
<tr><td><strong>Start</strong></td><td><a href="docs/QUICKSTART.md">First steps</a> · <a href="docs/SETTINGS.md">Settings</a> · <a href="docs/ACCOUNTS.md">Accounts</a> · <a href="https://github.com/phishdestroy/TgWitness/wiki">Handbook</a></td></tr>
<tr><td><strong>Collect</strong></td><td><a href="docs/COLLECTION.md">Chats</a> · <a href="docs/ACCOUNT-EXPORT.md">Whole account</a> · <a href="docs/OPTIONAL-CAPTURE.md">Official clients</a> <em>(preview)</em></td></tr>
<tr><td><strong>Investigate</strong></td><td><a href="docs/SEARCH.md">Search</a> · <a href="docs/INVESTIGATION.md">Scam bots and channels</a> · <a href="docs/MEDIA-ANALYSIS.md">OCR and transcription</a> · <a href="docs/ANALYSIS.md">AI analysis</a></td></tr>
<tr><td><strong>Prove</strong></td><td><a href="docs/TIMESTAMP.md">Timestamps</a> · <a href="docs/WITNESS.md">Independent witness</a> · <a href="docs/SEALED-ACTIONS.md">GitHub capture</a> <em>(preview)</em> · <a href="docs/PHALA.md">Intel TDX</a></td></tr>
<tr><td><strong>Run</strong></td><td><a href="docs/OPERATIONS.md">Operations</a> · <a href="docs/SECURITY-MODEL.md">Security model</a> · <a href="docs/CONNECTION-SECURITY.md">Proxies and WARP</a> · <a href="docs/ACCESS.md">Shared access</a></td></tr>
<tr><td><strong>Build</strong></td><td><a href="docs/CLI.md">CLI</a> · <a href="docs/MCP.md">MCP</a> · <a href="docs/WEBHOOKS.md">Webhooks</a> · <a href="docs/CODE-MAP.md">Code map</a> · <a href=".github/CONTRIBUTING.md">Contributing</a></td></tr>
</table>

<details>
<summary><strong>Other languages</strong></summary>

**English** · [Українська](docs/uk/README.md) · [Español](docs/es/README.md) · [Português (Brasil)](docs/pt/README.md) · [Türkçe](docs/tr/README.md) · [العربية](docs/ar/README.md) · [فارسی](docs/fa/README.md) · [اردو](docs/ur/README.md) · [हिन्दी](docs/hi/README.md) · [Bahasa Indonesia](docs/id/README.md) · [Tiếng Việt](docs/vi/README.md) · [简体中文](docs/zh/README.md) · [繁體中文](docs/zh-Hant/README.md) · [Français](docs/fr/README.md) · [Deutsch](docs/de/README.md) · [Italiano](docs/it/README.md) · [Polski](docs/pl/README.md) · [O‘zbekcha](docs/uz/README.md) · [한국어](docs/ko/README.md) · [日本語](docs/ja/README.md) · [Bahasa Melayu](docs/ms/README.md) · [ไทย](docs/th/README.md) · [עברית](docs/he/README.md) · [বাংলা](docs/bn/README.md) · [አማርኛ](docs/am/README.md) · [Русский](docs/ru/README.md)

</details>

<p align="center">
  <a href="docs/README.md">All documentation</a> ·
  <a href="https://tgwitness-demo.destroy.tools/">Live capture</a> ·
  <a href="docs/STATUS.md">Status</a> ·
  <a href=".github/SUPPORT.md">Get help</a> ·
  <a href=".github/SECURITY.md">Report a vulnerability</a> ·
  <a href="llms.txt">llms.txt</a>
</p>
