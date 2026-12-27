<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/casework-hero-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/casework-hero-static.svg">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/casework-hero-mobile.svg">
  <img src="docs/assets/presentation/casework-hero.svg" width="1200" alt="TgWitness — Messages change. Keep the evidence. Capture conversations, preserve observed edits and deletions, and share a record others can verify.">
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

<a name="screenshots"></a>

<a href="https://phishdestroy.github.io/TgWitness/demo/">
<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-workspace-mobile-dark-still.webp">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-workspace-dark-still.webp">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/readme-workspace-mobile-dark.webp">
  <img src="docs/assets/presentation/readme-workspace-dark.webp" width="1440" alt="The TgWitness demo in motion: captured messages, saved versions and content retained after deletion. Fictional demonstration records.">
</picture>
</a>

<a name="highlights"></a>
<a name="what-tgwitness-does"></a>

## Features

- **Export** chats and media to a Telegram-style HTML view and Desktop-compatible JSON.
- **Follow** a chat: new messages, captured versions of every edit, deletion notices.
- **[Watch public channels](docs/PUBLIC-CHANNELS.md)** without an account or API key, with several witnesses on one channel.
- **[Investigate](docs/INVESTIGATION-MODE.md)**: full-text search, local OCR and transcription, wallets and contacts matched across chats.
- **[Report](docs/CASE_REPORTS.md)** in PDF, HTML or JSON with a cover, charts and a timeline.
- **[Prove it](docs/EVIDENCE.md)**: a signed, hash-linked journal, outside timestamps and a verifier inside every evidence archive.
- **Catch what exports skip**: [self-destructing media](docs/EPHEMERAL-MEDIA.md) and [Secret Chats](docs/PSEUDO-SECRET.md).

Runs on your machine with encrypted sessions, a localhost panel by default and no telemetry. TgWitness keeps only what it saw: it cannot recover an edit or deletion from before it started watching.

<a name="quick-start"></a>

## Install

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

<a name="see-it-in-action"></a>

## Screens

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

<a name="how-it-works"></a>

## Proof anyone can check

<a href="docs/EVIDENCE.md">
<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-proof-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-proof-static.svg">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/readme-proof-mobile.svg">
  <img src="docs/assets/presentation/readme-proof.svg" width="1200" alt="Three animated checks: a changed record fails verification, the web page and two accounts record the same channel, and the verifier from the archive checks everything offline. Fictional values.">
</picture>
</a>

Tested on 3,598,381 public records in 48 verified archives. [Measurements](docs/EXPORT-BENCHMARK-2026-11-06.md) · [How the evidence works](docs/EVIDENCE.md) · [Questions and checks](docs/QUESTIONS-AND-CHECKS.md) · [A signed GDPR answer, examined](https://phishdestroy.github.io/TgWitness/docs/signed-export/)

<details>
<summary><strong>Check a sample archive yourself</strong></summary>

Python 3.11+ with `cryptography`:

```sh
curl -LO https://phishdestroy.github.io/TgWitness/demo/downloads/tgwitness-demo.zip
unzip -o tgwitness-demo.zip verify.py
python verify.py tgwitness-demo.zip
```

A valid signature shows that the bytes have not changed since they were signed. The last line starts with `EVIDENCE: minimum not met` until you pass `--fingerprint` with a key fingerprint received through a separate channel. [Verification steps](docs/wiki/Exports-and-Verification.md)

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
