# Security policy

## Reporting a vulnerability

Please report security problems privately, not in a public issue.

Use GitHub's private reporting: open the
[Security tab](https://github.com/tortu-community/sane/security) of this repo and
choose **Report a vulnerability**. Include what you found, how to reproduce
it, and which version or commit you tested.

You should hear back within a week. Once a fix is out, the advisory is
published with credit to you unless you'd rather stay anonymous.

## Supported versions

Sane is in alpha. Only the latest `core/v*` release and `main` get security
fixes.

## How Sane checks itself

CI runs secret scanning (gitleaks), Semgrep, pip-audit, pnpm audit, Trivy
image scans, a ZAP baseline scan and tenant-isolation tests. High or
critical findings block a release. Where sane-core stands against OWASP ASVS
Level 1 is in [`core/docs/ASVS_L1.md`](core/docs/ASVS_L1.md), and the
threat model is in [`core/docs/SECURITY.md`](core/docs/SECURITY.md).

OpenSSF Scorecard rates the repo's supply-chain hygiene every week and
publishes the score. zizmor audits the GitHub Actions workflows themselves
whenever `.github/` changes. Dependabot opens a pull request when a security
advisory affects a dependency. Routine version bumps stay off, and every
upgrade gets a manual review.
