# History

This repository starts with one large import commit. This page explains
where the code came from and why its earlier history is not here.

## Where the code came from

Sane was built from April to December 2026 in separate private
repositories: `sane-core` (the runtime), `sane-base` and `sane-boot` (the
scaffold and boot commands), `sane-cli`, and `sane-plugins`. In October
2026 they were merged into one private monorepo, keeping each one's
history. In December 2026 that monorepo was renamed `tortu-ai/sane-alpha`.

The import commit copies the tree of `sane-alpha` at commit `8bd6464`
(2 December 2026), after its CI went green. Everything in this repository
before cleanup is that tree, file for file.

Some milestones from that history:

| When | What |
|------|------|
| April 2026 | First sane-core commits: sign-in, sessions, themes, the console |
| July 2026 | sane-core 1.0.0; persistence standard; plugin sockets; render gate |
| October 2026 | The five repositories merged into one monorepo |
| December 2026 | `sane-base` renamed `sane-cli` with one `sane` command; CI fixed |

## Why the history was left behind

The old history holds things that should not go public: screenshots and
test recordings of a real mailbox from a retired plugin, personal email
addresses, links to private repositories, and internal working notes.
Rewriting 227 commits to strip all of it was tried as a dry run. A fresh
start was chosen instead, so that nothing private can surface from an old
commit later.

The full history is kept, unchanged, in the private `tortu-ai/sane-alpha`
repository. Design history (decision records and plans) lives in a
separate private repository, not here.

## What changed after the import

Changes after the import commit are ordinary commits and pull requests,
reviewed like any other change. See the git log and
[the changelog](../core/CHANGELOG.md).

## Commit numbers that break the pattern

Each squash commit's title starts with the next `YY.RN.CN` number (see
[CONTRIBUTING](../CONTRIBUTING.md#pull-requests)). A number is taken when a
pull request is opened, so pull requests can merge out of number order;
that is expected and not listed here. Three slips are already in `main`, and
history is not rewritten to fix them, so they stay as they are:

| Number | What happened |
|--------|---------------|
| `26.00.222` | Never used. `main` goes from `26.00.221` to `26.00.223`. |
| `26.00.287` | Used twice: `d8f6f9c` "docs: point Bugout and Stax links at tortu-ai" (#76, 7 December) and `acd566d` "chore: name tortu-community/sane, Sane's new home" (#77, 8 December). Name either one by its commit hash or pull request number. |
| `26.00.306` | Used twice: `25ce87a` "feat: make AI opt-in, with a local model server as a choice" (#96, 18 December) and `61f591a` "feat(auth): every account has a username, shown in place of the email" (#97, 18 December). Both pull requests took the number while open; #98 (`26.00.307`) merged between them. Name either one by its commit hash or pull request number. |

The sequence carries on from the highest number used, so no later commit
reuses any of these.
