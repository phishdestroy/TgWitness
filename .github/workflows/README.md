[TgWitness](../../README.md) / [.github](../AUTOMATION.md)

<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="../../docs/assets/presentation/section-github-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="../../docs/assets/presentation/section-github-static.svg">
  <source media="(max-width: 640px)" srcset="../../docs/assets/presentation/section-github-mobile.svg">
  <img src="../../docs/assets/presentation/section-github.svg" width="1200" alt="TgWitness / Project workflow">
</picture>

# GitHub Actions

Public CI builds packages, checks installed command interfaces and runs dependency
and source-security audits. Regression tests and browser/evidence fixtures are
maintained privately; these workflows do not run or attest that private suite.

| Workflow | Purpose |
| --- | --- |
| [`checks.yml`](checks.yml) | Lint, publication allowlist, source/wheel/container builds, installed CLI readiness and optional Windows/macOS packaging |
| [`evidence-checks.yml`](evidence-checks.yml) | Standalone verifier source agreement and command-interface smoke |
| [`pr-check.yml`](pr-check.yml) | PR/merge-queue lint, source packaging, installed-package smoke, fault injection and dependency audits |
| [`security-audit.yml`](security-audit.yml) | CodeQL, dependency advisories, OCR upstream advisories and built-image Trivy scans |
| [`pages.yml`](pages.yml) | Public website build and configured Pages deployment |
| [`release.yml`](release.yml) | Runs for a `v*` tag: checks, packages, a complete draft, the container and, last, the public release |
| [`installer.yml`](installer.yml) | Signed installer artifacts and configured immutable-download publication |
| [`installer-acceptance.yml`](installer-acceptance.yml) | Signed artifact authentication and installed-wheel smoke on Linux/Windows; on installer pull requests, two runs of `install.sh` and `install.ps1` against a local test site |
| [`sealed-checks.yml`](sealed-checks.yml) | Sealed image build, imports and release caller/collector pin guard |
| [`optional-capture.yml`](optional-capture.yml) | Capture image builds, installed recorder smoke and image vulnerability audits |
| [`fuzz.yml`](fuzz.yml) | ClusterFuzzLite fuzzing of the verifier's archive, manifest and JSON parsing on verifier pull requests and weekly |
| [`provenance.yml`](provenance.yml) | Public source archive, dependency SBOM and hosted build attestations; called by `release.yml` |
| [`wiki.yml`](wiki.yml) | Downloadable Wiki bundle; does not publish the separate GitHub Wiki |
| [`container-locks.yml`](container-locks.yml) | Container package lock resolution on x86 and arm64 when package lists change |
| [`workflow-audit.yml`](workflow-audit.yml) | zizmor audit of the workflow definitions |
| [`scorecard.yml`](scorecard.yml) | Weekly OpenSSF Scorecard |
| [`sealed-witness.yml`](sealed-witness.yml) | Manual sealed capture through the approved collector release |
| [`sealed-collector.yml`](sealed-collector.yml) | Approved sealed collector called by `sealed-witness.yml` |
| [`sealed-dev-capture.yml`](sealed-dev-capture.yml) | Manual sealed capture with a collector built from the current branch, for testing only |

Linux jobs run on the project runners (`tgwitness-ci`), including pull requests from
branches of this repository. Pull requests from forks run on GitHub-hosted runners, so
outside code never runs on project machines. Pull-request jobs get no repository secrets
or persisted checkout credentials. The [runner table](../AUTOMATION.md#where-jobs-run)
lists which jobs stay on GitHub-hosted runners and why. Action references remain pinned
to full commit hashes; publication jobs retain their individual permissions and
environment gates.

Installer publication requires package and security workflows for the exact main
revision. Signature checks use the pinned release key; ephemeral keys are accepted
only for explicitly requested `.invalid` builds. Installed-wheel smoke does not
qualify service setup, temporary tunnels or PowerShell bootstrap behavior.
See the [installer publication guide](../../deploy/installer/README.md#automatic-publication-from-github).

Dependency changes must regenerate the reviewed hash locks. CI checks lock inputs,
installs locked dependencies and installs the local wheel without dependency
resolution. CodeQL, pip-audit and Trivy report supported code patterns and known
advisories. Image audits fail
on high/critical findings, including findings without an available fix.

The pip-audit steps in `checks.yml`, `pr-check.yml` and `security-audit.yml` ignore one
advisory, [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)
(CVE-2026-137940): Pillow up to 13.0.0 can crash in `ImageMath` integer division. No fixed
Pillow release existed on 22 December 2026, and TgWitness does not use `ImageMath`. Remove
the exception when the locks move to a fixed Pillow, or before any code uses `ImageMath`.

Inspect each run and its artifacts before claiming a build or deployment succeeded.
Private regression results require their own recorded revision and scope. Required
branch-check names must match the actual check runs; workflow edits do not update
repository branch rules automatically.

The PR contexts `Lint and synthetic smoke` and `Locked dependency audit` retain
their existing names. Installer local-job names are also retained for compatibility;
their current steps cover signed artifacts and installed wheels only.
