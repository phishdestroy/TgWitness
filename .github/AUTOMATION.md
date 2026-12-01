[TgWitness](../README.md)

<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="../docs/assets/presentation/section-github-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="../docs/assets/presentation/section-github-static.svg">
  <source media="(max-width: 640px)" srcset="../docs/assets/presentation/section-github-mobile.svg">
  <img src="../docs/assets/presentation/section-github.svg" width="1200" alt="TgWitness / Project workflow">
</picture>

# Repository workflows

GitHub configuration for TgWitness: automation, issue forms and contribution prompts.

Keep this guide named `AUTOMATION.md`: GitHub gives a `.github/README.md` priority
over the project README at the repository root.

| Directory or file | Purpose |
| --- | --- |
| [`OVERVIEW.md`](OVERVIEW.md) | Where to start contributing, reporting and publishing |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Contribution guide |
| [`SECURITY.md`](SECURITY.md) | Private vulnerability reporting and supported versions |
| [`SUPPORT.md`](SUPPORT.md) | Where to ask for help with setup and exports |
| [`workflows/`](workflows/README.md) | Checks, website, release, installer and sealed capture workflows |
| [`ISSUE_TEMPLATE/`](ISSUE_TEMPLATE/README.md) | Bug, feature and documentation forms |
| [`dependabot.yml`](dependabot.yml) | Weekly dependency update pull requests |
| [`pull_request_template.md`](pull_request_template.md) | Contributor review checklist |

Workflow definitions describe configured jobs. Their existence is not a passing
status or evidence that a release has been published.
For current qualification, consult the [verification record](../docs/VERIFICATION.md).

Pull requests run lint, packaging, installed-package smoke and dependency audits on
the project's own runners. Browser suites run in the private validation environment
with synthetic accounts. Pull-request jobs receive no operator credentials and cannot
publish a release.

Dependabot opens grouped update pull requests on Mondays after a seven-day cooldown:
at most three for Python packages and two for GitHub Actions. The sealed collector
pin is excluded and moves only to an approved release listed in
`tgwitness/sealed_policy.json`.

## Where jobs run

Linux jobs run on runners operated by the project (labels `self-hosted, Linux, X64,
tgwitness-ci`). GitHub-hosted runners are used where a clean or GitHub-attested machine
is the purpose of the job, or where the project has no machine of that platform.

| Event | Project runners | GitHub-hosted runners |
| --- | --- | --- |
| Pull request from a branch of this repository, merge queue, Dependabot | Lint and smoke, fault injection, dependency audit, CodeQL, fuzzing, container and capture images, website build, workflow audit | Installer acceptance when installer files change; arm64 container locks |
| Pull request from a fork | None | All jobs, without repository secrets |
| Push to `main`, schedules | Package, container and media builds, security audits, fuzzing, website, wiki, installer qualification and publication | Installer acceptance on clean Linux and Windows; weekly OpenSSF Scorecard |
| Release | Linux checks, security audits, sealed image checks, container image | Tag validation, Windows and macOS builds, portable verifiers, release acceptance, package publication, provenance |
| Manual sealed capture | None | The whole run, in the account that starts it |

A pull request that changes only Markdown files or `docs/` runs the website build and the
documentation, allowlist and source-archive checks; code checks, fault injection, audits and
CodeQL are skipped. Merging it does not rebuild packages, containers or the installer: those
workflows ignore documentation-only pushes to `main`.

A job meant for the project runners waits in the queue when none of them is online.
It does not fall back to GitHub-hosted runners, and GitHub cancels a job that has
waited 24 hours.

Jobs on project runners do not write to the GitHub Actions cache: packages, tools and image
layers are cached on the runners. Each job uses its own virtual environment and per-run
image tags, and every job has a time limit.

## GitHub resources

In December 2026 we reviewed this repository's Actions usage: about 63,600 minutes over
90 days, mostly security audits, pull-request checks and container builds on hosted runners.
Every job that does not need a GitHub machine has since moved to the project runners, the
OpenSSF Scorecard runs weekly instead of on every push, and project-runner jobs no longer
write to the Actions cache. Artifacts and logs are kept for 14 days.

### Sealed capture

Sealed capture ([`sealed-witness.yml`](workflows/sealed-witness.yml)) uses GitHub-hosted
runners by design: its purpose is evidence certification. GitHub's attestation of the exact
workflow and commit lets a recipient verify that the archive came from reviewed code and
was not altered afterwards.

It is not a substitute for hosting or compute:

- a reduced collector with no administration panel, no persistent storage and no
  long-running service;
- one export per launch from a fresh Telegram session;
- started only by hand, with no schedule or automatic trigger;
- a session of 30 to 300 minutes, chosen at launch, with a hard job limit of 358 minutes;
- a launch from a fork runs in that fork's account.

In the 90 days before the review it ran 11 times in this repository. Ongoing collection
belongs in a [persistent workspace](../docs/SEALED-ACTIONS.md#choose-this-mode-or-a-persistent-workspace)
on the operator's own server.

The [capture guide](https://phishdestroy.io/tgwitness/docs/capture/) states the limits of
acceptable use. The mode is not intended for:

- repeated, scheduled or continuous runs;
- bulk harvesting of channels or groups;
- collecting accounts that are not the user's own;
- offering capture to others as a service.

Every run executes in the user's own GitHub account under the GitHub Terms for Actions.
Continuous or large-scale collection belongs on Phala Cloud (Intel TDX) or a self-hosted
panel. The capture wizard shows the link that starts the workflow only after the user
confirms that the run is a one-off export of their own data. The maintainer guide adds
that a fork does not lift GitHub's terms and that the mode must not be presented as free
production hosting ([scope and validation](../docs/SEALED-ACTIONS.md#scope-and-validation)).

[`sealed-dev-capture.yml`](workflows/sealed-dev-capture.yml) runs the same path with a
collector built from the current branch, for testing changes before a release is pinned.
It follows the same limits, its archives fail sealed verification by design, and it did
not run in the 90 days before the review.

## Release security gates

The release workflow also calls the dependency, CodeQL and actual-container audits
from the same revision. Source, wheel, portable and container publication all depend
on that audit succeeding. The HIGH/CRITICAL image gate includes unfixed findings;
a successful functional test cannot override it. A manual Security audit can check
a candidate branch before tagging it.
