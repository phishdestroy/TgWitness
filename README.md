<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/casework-hero-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/casework-hero-static.svg">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/casework-hero-mobile.svg">
  <img src="docs/assets/presentation/casework-hero.svg" width="1200" alt="TgWitness — Messages change. Keep the evidence. Capture conversations, preserve observed edits and deletions, and share a record others can verify.">
</picture>

<h1 align="center">TgWitness — Telegram Chat Exporter &amp; Evidence Preservation Tool</h1>

<p align="center"><strong>Capture Telegram history. Follow the changes. Build a report others can verify.</strong></p>

<p align="center">
  <a href="#quick-start"><img src="docs/assets/presentation/readme-action-install.svg" width="228" height="58" alt="Install TgWitness: Linux, macOS and Windows"></a>
  <a href="https://phishdestroy.github.io/TgWitness/demo/"><img src="docs/assets/presentation/readme-action-demo.svg" width="228" height="58" alt="Try the workspace: explore a fictional case"></a>
  <a href="https://github.com/phishdestroy/TgWitness/wiki"><img src="docs/assets/presentation/readme-action-handbook.svg" width="228" height="58" alt="Open the handbook: tasks, guides and answers"></a>
</p>

<p align="center"><a href="https://tgwitness-demo.destroy.tools/">Watch live capture</a> · <a href="#what-tgwitness-does">What you can do</a> · <a href="docs/CHANGELOG.md">Release notes</a></p>

<p align="center">
  <a href="docs/CHANGELOG.md"><img src="docs/assets/presentation/identity-meta-version.svg" width="72" height="30" alt="v1.2.2"></a>
  <a href="docs/VERIFICATION.md"><img src="docs/assets/presentation/identity-meta-verification.svg" width="158" height="30" alt="Tested environments"></a>
  <img src="docs/assets/presentation/identity-meta-languages.svg" width="281" height="30" alt="25 interface languages · 26 guide languages">
  <a href="LICENSE"><img src="docs/assets/presentation/identity-meta-license.svg" width="60" height="30" alt="MIT"></a>
</p>

<a name="screenshots"></a>
<a name="see-it-in-action"></a>

<a href="https://phishdestroy.github.io/TgWitness/demo/">
<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-workspace-mobile-dark-still.webp">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-workspace-dark-still.webp">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/readme-workspace-mobile-dark.webp">
  <img src="docs/assets/presentation/readme-workspace-dark.webp" width="1440" alt="The TgWitness demo in motion: captured messages, saved versions and content retained after deletion. Fictional demonstration records.">
</picture>
</a>

<p align="center"><sub>The actual workspace with fictional records. Click to explore — no Telegram login needed.</sub></p>

<a name="highlights"></a>

## What it does that a chat export doesn't

| | Telegram Desktop export | TgWitness |
| --- | :---: | :---: |
| Chats and media in HTML and JSON | ✓ | ✓ |
| Keeps watching for new messages | — | ✓ |
| Every captured version of an edit | — | ✓ |
| Records when a message is deleted | — | ✓ |
| Public channels without an account | — | ✓ |
| Several witnesses on one channel | — | ✓ |
| Wallets and contacts across chats | — | ✓ |
| PDF report with charts | — | ✓ |
| Signed, verifiable archive | — | ✓ |

TgWitness can only keep what it saw: an edit or deletion from before it started watching cannot be recovered.

## Proof anyone can check

<a href="docs/EVIDENCE.md">
<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-proof-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-proof-static.svg">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/readme-proof-mobile.svg">
  <img src="docs/assets/presentation/readme-proof.svg" width="1200" alt="Three animated checks: a changed record fails verification, the web page and two accounts record the same channel, and the verifier from the archive checks everything offline. Fictional values.">
</picture>
</a>

**3,598,381 records · 48 verified archives.** Documented public-history runs from 6 November 2026. [Measurements and verification →](docs/EXPORT-BENCHMARK-2026-11-06.md)

[How the proof works →](#how-it-works) · [Witnesses for a channel](docs/PUBLIC-CHANNELS.md#witnesses) · [Evidence guide](docs/EVIDENCE.md)

## See it in action

<table>
<tr>
<td width="50%" valign="top">
<a href="docs/PUBLIC-CHANNELS.md"><img src="docs/assets/presentation/readme-shot-channels.webp" width="100%" alt="The public channels page: Watch any public channel. No account needed."></a>
<br><strong>Public channels, no account</strong><br>
Paste a link. Posts, edits and removals are saved without a Telegram login or API key. <a href="docs/PUBLIC-CHANNELS.md">Public channels →</a>
</td>
<td width="50%" valign="top">
<a href="docs/COLLECTION.md"><img src="docs/assets/presentation/readme-shot-changes.webp" width="100%" alt="A report section showing the original and edited text of a fictional message side by side, with the time and signed record of each version."></a>
<br><strong>Before and after, side by side</strong><br>
Every captured version stays, with its time and signed record number. <a href="docs/COLLECTION.md">Collection →</a>
</td>
</tr>
<tr>
<td width="50%" valign="top">
<a href="docs/CASE_REPORTS.md"><img src="docs/assets/presentation/readme-shot-report.webp" width="100%" alt="The cover of a signed evidence dossier with fictional case details and record counts."></a>
<br><strong>A report people can read</strong><br>
Cover, charts, timeline and transcript in PDF, HTML or JSON, with a verifier in the archive. <a href="docs/CASE_REPORTS.md">Reports →</a>
</td>
<td width="50%" valign="top">
<a href="docs/SYSTEM-MAP.md"><img src="docs/assets/presentation/readme-shot-network.webp" width="100%" alt="The network map of a fictional workspace: accounts, proxies and Telegram data centers."></a>
<br><strong>Where every connection goes</strong><br>
Accounts, proxies, WARP and Telegram data centers on one live map. <a href="docs/SYSTEM-MAP.md">System map →</a>
</td>
</tr>
</table>

<sub>Real screens with fictional records.</sub>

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
<a name="run-it-on-your-machine"></a>

## Install

Python is included. Run the same command again to update, then `tgwitness restart` to switch a running panel to the new version.

**Linux / macOS**

```sh
curl -fsSL https://get.destroy.tools/install.sh | bash
```

**Windows · PowerShell or CMD**

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "irm https://get.destroy.tools/install.ps1 | iex"
```

<sub>Ubuntu server: run as root. Desktop: run as your normal user. The PowerShell policy applies to this process only.</sub>

The installer checks package hashes and release signatures against its embedded key. Each signed build identifies its source revision.
[Verify before running](docs/INSTALLATION.md#verify-before-running) · [Releases](https://github.com/phishdestroy/TgWitness/releases) · [Docker](docs/DEPLOYMENT.md) · [Install from source](docs/QUICKSTART.md)

<a name="start-simple"></a>

**First run:** choose **Just download**, **Follow chats** or **Evidence for a case** → connect an account → choose chats. The panel shows the controls for that task. [Setup guide →](docs/SETTINGS.md)

<a name="what-tgwitness-does"></a>

## Why TgWitness

<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-features-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/readme-features-static.svg">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/readme-features-mobile.svg">
  <img src="docs/assets/presentation/readme-features.svg" width="1200" alt="Three animated workflows: export a chat to HTML and JSON, find a shared link across recorded chats, and retain captured versions after a deletion notice.">
</picture>

Choose a task when you open the panel:

| Task | Result |
| --- | --- |
| **Just download** | Read chats offline in a Telegram-style HTML view, keep Telegram Desktop-compatible JSON and save the selected media. |
| **Follow chats** | Collect accessible history and keep observing new messages, captured edits and deletion notices. |
| **Evidence for a case** | Select records, add a cover and charts, then share PDF, HTML or JSON reports with verification data. |

**When an ordinary export is not enough**

| Mode | What it adds |
| --- | --- |
| [Self-destructing media](docs/EPHEMERAL-MEDIA.md) | Timed photos, videos and voice messages go to a dedicated top-priority worker, even when that file type is otherwise excluded. |
| [Secret Chats](docs/PSEUDO-SECRET.md) | Records end-to-end encrypted chats that TgWitness starts or accepts. The protocol module installs from the panel with one button and is checked file by file. |
| [Scam investigation](docs/INVESTIGATION.md) | Opens a bot's mini app in an isolated browser, walks similar channels, runs local OCR and transcription, and connects findings on a Case Board. |
| [GitHub capture](docs/SEALED-ACTIONS.md) *(preview)* | A GitHub-hosted runner exports with pinned code and a fresh session. GitHub attests the archive; only you can decrypt it. |
| [Intel TDX](docs/PHALA.md) | Collects in a confidential VM: the host cannot read its memory, and the processor signs what runs inside. |
| [Official-client capture](docs/OPTIONAL-CAPTURE.md) *(preview)* | Records Telegram Web or Telegram Desktop itself: screenshots, rendered pages and video. |

Also included: profiles, avatars and gifts with a [history of changes](docs/PANEL.md), and [separate workspaces and keys](docs/COLLECTION-MODES.md) for each account.

<details>
<summary><strong>Timestamps and evidence defaults</strong></summary>

RFC 3161 and OpenTimestamps timestamps are on by default whenever requests outside Telegram have a route, and every evidence export timestamps its last record before it is built; the `.tsr` and `.ots` files in `anchors/` let anyone check an archive. When the server's IP is hidden and no separate proxy is set for outside requests, archives carry no external time and say so. **Evidence for a case** also records drand rounds, saves all files, hides the server's IP address from Telegram and turns off Telegram actions from the panel.

</details>

<details>
<summary><strong>Inside a download · readable chats, JSON, media and reports</strong></summary>

For an account export, extract the ZIP and open `index.html`. It links to the selected chat views, report, coverage information and verification steps. Choose HTML and JSON together to include both the Telegram-style reader and `result.json` for other tools. Downloaded media stays with the archive.

A one-chat export includes `chat.html` for offline reading and `chat.json` for analysis. Reports have their own controls for the cover, selected messages, charts and output format. Keep the original signed ZIP when sharing or making a working copy.

[Account downloads](docs/ACCOUNT-EXPORT.md) · [Export one chat](docs/wiki/Chat-Export.md) · [Report studio](docs/CASE_REPORTS.md)

</details>

Self-hosted. Encrypted session storage. Localhost panel by default. No telemetry.
Source visibility, unavailable data and collection gaps remain visible in the saved record.

**Why zero trust.** [A live case study](https://phishdestroy.github.io/TgWitness/docs/signed-export/): a GDPR answer signed by two Taylor Wessing partners, checked against its own file, and how a checkable export leaves no room for deception or doubt.

<a name="from-a-conversation-to-a-case"></a>

<details>
<summary><strong>From a conversation to a case · collect, investigate, share</strong></summary>

1. **Collect.** Choose chats, history and file limits. Progress, pauses and retries stay visible.
2. **Investigate.** Search saved material, compare versions and connect findings on a Case Board.
3. **Share.** Select relevant records, preview the report and deliver it with its verification data.

[Search](docs/SEARCH.md) · [Investigation tools](docs/INVESTIGATION-MODE.md) · [Chat exports](docs/wiki/Chat-Export.md) · [Case packages](docs/CASE_REPORTS.md)

</details>

<a name="how-it-works"></a>

## A record someone else can check

Captured observations form a signed, hash-linked journal. Exports include preserved files and a verifier; recipients can check them against a signing-key fingerprint received separately. RFC 3161, OpenTimestamps and drand add outside time, and an [independent witness](docs/WITNESS.md) can keep checkpoints on another server. [Evidence →](docs/EVIDENCE.md)

<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/casework-chain-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/presentation/casework-chain-static.svg">
  <source media="(max-width: 640px)" srcset="docs/assets/presentation/casework-chain-mobile.svg">
  <img src="docs/assets/presentation/casework-chain.svg" width="1200" alt="New messages, saved edits and deletion observations form a linked, signed journal. Verify it against an independently trusted key.">
</picture>

<details>
<summary><strong>Try the verifier on a sample archive</strong></summary>

The fictional sample includes `verify.py`. Use Python 3.11+ with `cryptography` installed:

```sh
curl -LO https://phishdestroy.github.io/TgWitness/demo/downloads/tgwitness-demo.zip
unzip -o tgwitness-demo.zip verify.py
python verify.py tgwitness-demo.zip
```

The verifier reports the records, journal head and signing-key fingerprint. A valid signature shows that the bytes have not changed since they were signed. The operator gives the key fingerprint to the recipient through a separate channel; without `--fingerprint` the final line starts with `EVIDENCE: minimum not met · missing: confirmed signer key`. To check an evidence package against a separately trusted key and timestamp authority:

```sh
python -m tgwitness.verify evidence.zip --fingerprint TRUSTED_SHA256 --tsa-ca TSA-ROOT.pem --require evidence
```

[Verification steps](docs/wiki/Exports-and-Verification.md) · [Timestamps](docs/TIMESTAMP.md) · [Independent witness](docs/WITNESS.md)

</details>

<!-- authors-manifesto:start -->

<a name="manifesto"></a>

<details>
<summary><strong>What each check covers</strong></summary>

| Check | What it checks |
| --- | --- |
| Journal signatures and manifest | Recorded bytes, ordering and delivered files against the expected signing key. |
| Retained checkpoint or independent witness | The journal against a separately retained length and head hash. |
| External timestamp | The covered hash, authority's signature and timestamp validation evidence. |
| GitHub Actions capture | The archive against its acquisition attestation, approved workflow and collector revision. |
| Intel TDX | The attested environment, expected measurements, fresh challenge and bound collector key. |

TgWitness takes no side: the same checks apply to the operator and the project.
[Questions and checks](docs/QUESTIONS-AND-CHECKS.md) · [GitHub capture](docs/SEALED-ACTIONS.md) · [Intel TDX](docs/PHALA.md) · [Export Clinic](https://phishdestroy.github.io/TgWitness/docs/export-clinic/)

</details>

<!-- authors-manifesto:end -->

<a name="review-notes"></a>

<details>
<summary><strong>Review notes · development history, tests, verifier and defaults</strong></summary>

- **History.** TgWitness was developed and tested for about six months before publication. This repository starts with a squashed import (`8fb40fe0e`, 658 files). [Development history](docs/QUESTIONS-AND-CHECKS.md#development-history)
- **Tests.** The regression suite of 126 test modules (about 950 test functions) runs in a private validation environment with synthetic accounts and a fake Telegram transport; test files are excluded from Git and source archives. Public CI runs lint, dependency audits, wheel installs, installer signature checks, CodeQL, Trivy and verifier fuzzing. [Tests and CI](docs/QUESTIONS-AND-CHECKS.md#tests-and-continuous-integration)
- **Verifier.** `tgwitness/verify.py` is assembled from 21 modules in `tgwitness/verifier/`. The journal and signature checks (`common`, `chain`, `journal`) total 22 KB; a third of the file is compressed translation data. [Verifier sources](tgwitness/verifier/README.md)
- **Telegram client.** Sign-in uses built-in public API pairs unless you enter your own, and each observation records which pair was used. The built-in pairs are published in the open source code of Telegram clients and libraries; they name the application and give no access to account data. Sign-in uses the account's own authorization. You can enter your own pair from my.telegram.org instead; for material intended for court, do so before collection starts. Use a dedicated account for collection and for creating the pair, not a personal one. [API pairs](docs/QUESTIONS-AND-CHECKS.md#built-in-api-pairs-identify-a-client-not-an-account)
- **Defaults.** A new workspace asks for its connection route at sign-in: Cloudflare WARP is recommended; public MTProxy lists and a direct connection are the alternatives. The vault key stays in the data directory unless a new installation uses an external master key. [Connection security](docs/CONNECTION-SECURITY.md#external-master-key)

</details>

## Explore more

<details>
<summary><strong>Investigation tools and integrations</strong></summary>

| Area | Guides |
| --- | --- |
| People, communities and cases | [Subject cards, watchlists, conversations and court documents](docs/INVESTIGATION-MODE.md) |
| Accounts and routes | [Account groups and session imports](docs/ACCOUNTS.md) · [Proxies and IP modes](docs/CONNECTION-SECURITY.md) |
| Saved content | [Full-text search](docs/SEARCH.md) · [Local OCR and transcription](docs/MEDIA-ANALYSIS.md) · [Analysis and optional AI](docs/ANALYSIS.md) |
| Automation | [CLI](docs/CLI.md) · [Scoped MCP access](docs/MCP.md) · [Signed webhooks](docs/WEBHOOKS.md) |
| Official-client capture | [Optional recorders](docs/OPTIONAL-CAPTURE.md) · [Trusted Live](docs/TRUSTED-LIVE.md) · [Sealed official Web](docs/OFFICIAL-WITNESS.md) |
| Shared review | [Access tokens and chat scopes](docs/ACCESS.md) · [Archive verification](docs/VERIFICATION.md) |

The [capability record](docs/STATUS.md) lists each acquisition mode and its qualification. The interactive demo uses fictional records.

</details>

<a name="operations"></a>
<a name="layout-review"></a>

<details>
<summary><strong>Deployment, updates and recovery</strong></summary>

Run on your computer or server, in Docker, on a GitHub-hosted capture runner or in a Phala Intel TDX environment. Each account keeps its own workspace, session and signing key.

The installer uses signed builds from the [Installer workflow](.github/workflows/installer.yml). Rerunning it updates an installation; tagged packages are also available under [Releases](https://github.com/phishdestroy/TgWitness/releases).

Sessions and credentials stay in the encrypted vault. The [System map](docs/SYSTEM-MAP.md) shows configured connections to Telegram, proxies, storage, witnesses and optional services.

[Install and update](docs/INSTALLATION.md) · [Deployment](docs/DEPLOYMENT.md) · [Operations](docs/OPERATIONS.md) · [Security model](docs/SECURITY-MODEL.md) · [Dedicated account](https://phishdestroy.github.io/TgWitness/docs/dedicated-account/)

</details>

<a name="repository-map"></a>

<details>
<summary><strong>For developers</strong></summary>

| Directory | Purpose |
| --- | --- |
| [tgwitness/](tgwitness/README.md) | Collector, signed journal, API, panel, reports and verification |
| [website/](website/README.md) | Public site, translated guides and fictional interactive demo |
| [docs/](docs/README.md) | Product guides, formats, qualification and architecture |
| [tools/](tools/README.md) | Builds, packaging and publication checks |
| [.github/](.github/AUTOMATION.md) | CI, releases and delivery |
| [integrations/](integrations/README.md) | Webhook schema and n8n example |

[Repository guide](docs/CODE-MAP.md) · [Contributing](.github/CONTRIBUTING.md) · [Project guide](docs/PROJECT-GUIDE.md)

</details>

<details>
<summary><strong>Read the project overview in your language</strong></summary>

**English** · [Українська](docs/uk/README.md) · [Español](docs/es/README.md) · [Português (Brasil)](docs/pt/README.md) · [Türkçe](docs/tr/README.md) · [العربية](docs/ar/README.md) · [فارسی](docs/fa/README.md) · [اردو](docs/ur/README.md) · [हिन्दी](docs/hi/README.md) · [Bahasa Indonesia](docs/id/README.md) · [Tiếng Việt](docs/vi/README.md) · [简体中文](docs/zh/README.md) · [繁體中文](docs/zh-Hant/README.md) · [Français](docs/fr/README.md) · [Deutsch](docs/de/README.md) · [Italiano](docs/it/README.md) · [Polski](docs/pl/README.md) · [O‘zbekcha](docs/uz/README.md) · [한국어](docs/ko/README.md) · [日本語](docs/ja/README.md) · [Bahasa Melayu](docs/ms/README.md) · [ไทย](docs/th/README.md) · [עברית](docs/he/README.md) · [বাংলা](docs/bn/README.md) · [አማርኛ](docs/am/README.md) · [Русский](docs/ru/README.md)

</details>

<p align="center">
  <a href="docs/README.md">Documentation</a> ·
  <a href="https://github.com/phishdestroy/TgWitness/wiki">Handbook</a> ·
  <a href=".github/SUPPORT.md">Get help</a> ·
  <a href=".github/SECURITY.md">Report a vulnerability</a> ·
  <a href="LICENSE">MIT license</a>
</p>

[Machine-readable index](llms.txt) · [Complete text handbook](https://phishdestroy.github.io/TgWitness/llms-full.txt)
