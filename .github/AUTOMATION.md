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
| [`workflows/`](workflows/README.md) | Checks, website, release and wiki workflows |
| [`ISSUE_TEMPLATE/`](ISSUE_TEMPLATE/README.md) | Bug, feature and documentation forms |
| [`dependabot.yml`](dependabot.yml) | Dependency update configuration |
| [`pull_request_template.md`](pull_request_template.md) | Contributor review checklist |

Workflow definitions describe configured jobs. Their existence is not a passing
status or evidence that a release has been published.
For current qualification, consult the [verification record](../docs/VERIFICATION.md).

Pull requests run lint, packaging, installed-package smoke and dependency audits on
the project's own runners. Browser suites run in the private validation environment
with synthetic accounts. Pull-request jobs receive no operator credentials and cannot
publish a release.

## Runners and GitHub resources

Linux jobs run on self-hosted runners operated by the project (label `tgwitness-ci`):
pull-request checks, fault injection, security and dependency audits, CodeQL, fuzzing,
container builds, and the website and wiki builds. Pull requests from forks stay on
GitHub-hosted runners, so code from outside the repository never runs on project machines.

GitHub-hosted runners are used only where a fresh or GitHub-attested machine is the purpose
of the check: installer acceptance on clean Linux and Windows, arm64 lock resolution,
Windows and macOS release builds, release provenance and the weekly OpenSSF Scorecard.

Jobs on project runners do not write to the GitHub Actions cache: packages, tools and image
layers are cached on the runners. Each job uses its own virtual environment and per-run
image tags, and every job has a time limit.

In December 2026 we reviewed this repository's Actions usage: about 63,600 minutes over
90 days, mostly security audits, pull-request checks and container builds on hosted runners.
Every job that does not need a GitHub machine has since moved to the project runners, the
OpenSSF Scorecard runs weekly instead of on every push, and project-runner jobs no longer
write to the Actions cache.

Sealed capture ([`sealed-witness.yml`](workflows/sealed-witness.yml)) is the one feature that
uses GitHub-hosted runners by design, and its purpose is evidence certification. It is not a
substitute for hosting or compute: it is a reduced collector with no administration panel, no
persistent storage and no long-running service, making one export per launch from a fresh
Telegram session. GitHub's attestation of the exact workflow and commit is what lets a
recipient verify that the archive came from reviewed code and was not altered afterwards.
It starts only by hand, with no schedule or automatic trigger, and limits a session to
10–300 minutes with a hard job limit of 358 minutes.
In the 90 days before the review it ran 11 times in this repository. Ongoing collection belongs
in a [persistent workspace](../docs/SEALED-ACTIONS.md#choose-this-mode-or-a-persistent-workspace)
on the operator's own server; the sealed mode is for short, one-off sessions. A launch from a
fork runs in that fork's account.
The [capture guide](https://phishdestroy.io/tgwitness/docs/capture/) tells users that the mode
is not intended for repeated, scheduled or continuous runs, bulk harvesting of channels or
groups, collecting accounts that are not theirs, or offering capture to others as a service, and
that every run executes in their own GitHub account under the GitHub Terms for Actions. It
directs continuous or large-scale collection to Phala Cloud (Intel TDX) or a self-hosted panel.
The capture wizard shows the link that starts the workflow only after the user confirms that the
run is a one-off export of their own data. The maintainer guide adds that a fork does not lift
GitHub's terms and that the mode must not be presented as free production hosting
([scope and validation](../docs/SEALED-ACTIONS.md#scope-and-validation)).

The release workflow also calls the dependency, CodeQL and actual-container audits
from the same revision. Source, wheel, portable and container publication all depend
on that audit succeeding. The HIGH/CRITICAL image gate includes unfixed findings;
a successful functional test cannot override it. A manual Security audit can check
a candidate branch before tagging it.
