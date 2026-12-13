<!-- HEADER:START -->
<table><tbody><tr>
<td width="68" align="center" valign="middle">
<img src="https://github.com/Tortu-Sane.png?size=52" width="52" height="52" alt="sane-plugins">
</td>
<td valign="middle"><h1>sane-plugins</h1></td>
</tr></tbody></table>

---
<!-- HEADER:END -->
# sane-plugins

**The Sane plugin monorepo.** Each subdirectory holds a self-contained plugin that any Sane-based app can load and mount at runtime via [sane-core](https://github.com/Tortu-Sane/sane-core)'s socket-and-plugin discovery contract.

> ***A Sane Build.***

## Structure

Plugins live in one flat folder, one directory per plugin:

```
plugins/
├── <plugin-id>/     # e.g. publish/, quarry/
└── ...
```

What a plugin does is recorded on the plugin itself, not in its folder: each
plugin's README carries a **Socket** line that names the sane-core socket it
fills, or says none. Once a plugin has code, the same fact lives in its entry
point's `fulfills` list, which is what the plugin host reads. A plugin that
fills a socket is that socket's default; one that fills none is opt-in. Moving a
plugin between those roles changes one line, not its path.

(Until December 2026 plugins were split into `core/` and `companion/` folders.
The split was flattened because only `publish` and `aggregate` fill a socket
that sane-core defines today, and `sane init` installs no plugins by default.)

Socket names keep their `core/` prefix (`core/publish`, `core/aggregate`,
`core/page-view`): there `core` names sane-core, which defines those sockets, not
a plugin folder. A socket name is a contract, so it stays as it is.

## Status

`maps` and `costs` have code, and `oauth-connect`'s code ships inside
sane-core as a built-in so sign-in is on by default (see its README). The
other 13 plugins exist as documented stubs: README and Spec-Kit scaffolds
with no source yet.

| Plugin | Socket | What it does |
|---|---|---|
| [`publish/`](./publish/) | `core/publish` (defined) | Hub-side fan-out engine (hub-install-only) |
| [`aggregate/`](./aggregate/) | `core/aggregate` (defined) | Hub-side analytics roll-up (hub-install-only) |
| [`app-registry/`](./app-registry/) | `app-registry` (planned) | Hub-side satellite registry (hub-install-only) |
| [`theming/`](./theming/) | `theming` (planned) | Default theming plugin; ships Design Agent as an LLM-driven target adapter (D11) |
| [`lumen/`](./lumen/) | `llm-provider` (planned) | Default LLM provider. Local-first (oMLX, Ollama, LM Studio, Goose); cloud opt-in |
| [`oauth-connect/`](./oauth-connect/) | none (on by default, ships in sane-core) | Google, Microsoft and magic-link sign-in, and connecting Google accounts, on Authlib |
| [`api-key-connect/`](./api-key-connect/) | `api-key-connect` (planned) | Default API-key provider (GitHub PAT, WordPress, Stripe, generic) |
| [`quarry/`](./quarry/) | `datamine.acquire` (planned) | Pulls raw resources from sources (file, mail, web, code, RSS, APIs) |
| [`foundry/`](./foundry/) | `datamine.refine` (planned) | Transforms raw → structured (classify, enrich, normalize, dedupe) |
| [`factory/`](./factory/) | `datamine.produce` (planned) | Turns structured → outputs (search, summarize, report, export) |
| [`blog-publish/`](./blog-publish/) | none (opt-in) | Blog destinations (Ghost real, Substack/Medium stubbed, WordPress planned) |
| [`cloud-storage-connect/`](./cloud-storage-connect/) | none (opt-in) | Cloud storage targets (S3, Google Drive, Dropbox, R2) |
| [`maps/`](./maps/) | none (opt-in) | Map layers, legend, cached GeoJSON/ArcGIS feeds, point-in-zone and route checks. **Has code** (`sane-plugin-maps` 0.1.0) |
| [`costs/`](./costs/) | none (opt-in) | The app's declared fixed costs and monthly totals per currency, read with a service key (`costs.read`). **Has code** (`sane-plugin-costs` 0.1.0) |
| [`ledger/`](./ledger/) | none (opt-in) | Personal financial accounting (eventual QuickBooks alternative) |
| [`socials/`](./socials/) | none (opt-in) | Social media lifecycle management. Incubation |

"Planned" sockets are named in the plugin's design but not yet defined in
sane-core.

### Secrets providers

These aren't app plugins: the secrets runner (`scripts/with-secrets.sh`) loads
them through the `sane.secrets` entry point group, before the app starts, and
only when the app pins them in `[tool.sane.secrets]`. See
[docs/SECRETS_PROVIDERS.md](../docs/SECRETS_PROVIDERS.md).

| Folder | Provider | What it does |
|---|---|---|
| [`secrets-kit/`](./secrets-kit/) | none (test helper) | The conformance kit every provider runs: fails a provider whose canary value leaks |
| [`secrets-sops/`](./secrets-sops/) | `sops` | An encrypted file opened with SOPS and age; no account needed. **Has code** (`sane-secrets-sops` 0.1.0) |
| [`secrets-fnox/`](./secrets-fnox/) | `fnox` | A bridge to about 25 managers through fnox, with its daemon and sync cache kept off. **Has code** (`sane-secrets-fnox` 0.1.0) |
| [`secrets-bitwarden/`](./secrets-bitwarden/) | `bitwarden` | Bitwarden Secrets Manager through `bws`; read-only. **Has code** (`sane-secrets-bitwarden` 0.1.0) |
| [`secrets-google/`](./secrets-google/) | `google` | Google Cloud Secret Manager through `gcloud`. **Has code** (`sane-secrets-google` 0.1.0) |
| [`secrets-keychain/`](./secrets-keychain/) | `keychain` | The OS keychain through Python `keyring`; laptops only. **Has code** (`sane-secrets-keychain` 0.1.0) |
| [`secrets-infisical/`](./secrets-infisical/) | `infisical` | Infisical through its CLI; read-only for now. **Has code** (`sane-secrets-infisical` 0.1.0) |
| [`secrets-keeper/`](./secrets-keeper/) | `keeper` | Keeper Secrets Manager through `ksm`; read-only. **Has code** (`sane-secrets-keeper` 0.1.0); not live-tested |

`socials` moved in as a snapshot (its `.git` folder dropped). The old `harvester` plugin was retired; what Quarry and the other Datamine plugins take from it is in [`quarry/docs/Harvester_Carryover.md`](./quarry/docs/Harvester_Carryover.md).

## Capability plugins with target adapters

Where multiple specific implementations share a common interface (e.g., several blog platforms, several OAuth providers, several LLM providers), the canonical pattern is **one capability plugin with multiple target adapters** — NOT one plugin per implementation. User installs the plugin once, picks which targets to enable.

Pattern:

```
plugins/<capability>/
├── adapters/
│   ├── <target-1>.py
│   ├── <target-2>.py
│   └── ...
├── sane-plugin.json        # manifest declaring socket(s) fulfilled + available targets
├── ui/                     # UI components shipped with the plugin
└── README.md
```

Pattern guarantee for capability plugins: **every binary choice in the user setup flow gets a value-prop one-liner.** Example for llm-connect's setup flow:

```
Where do you want your model to live?

  ▸ Local (recommended for privacy + security)
    Your data stays on your machine. No third-party services involved.

  ▸ Cloud (recommended for scale + frontier model access)
    Higher quality models, faster responses. Requires you to trust a provider with your prompts.
```

This pattern reflects Sane's **local-first principle**: defaults steer the operator toward keeping data on their own hardware; cloud is opt-in with a clear trade-off statement.

## Sockets, plugins, and the substrate→distribution doctrine

sane-core defines named **sockets** (extension points with Protocol/ABC contracts) at `sane-core/services/sockets/<socket-name>/`. Each socket has a default plugin in `plugins/<plugin-id>/` that fulfills it. Alternative plugins can replace the default — same socket, different implementation.

This is the Linux+GNOME pattern: substrate defines the interface, opinionated default plugin ships in the canonical position, alternatives are always swap-in compatible.

Sockets identified so far (formalized in the forthcoming **S0003 ADR**):

- Network topology (default: `HubSpokeTopology` — already locked in sane-core)
- Theming + theme generation (default: `plugins/theming/` with Design Agent as a target)
- LLM provider abstraction (default: `plugins/lumen/`)
- Datamine pipeline: acquire / refine / produce sub-sockets (defaults: `plugins/quarry/`, `plugins/foundry/`, `plugins/factory/`)
- Dashboard / workspace / content frame widgets (substrate-provided slot + plugin-provided widgets)
- Hub-side services: publish / aggregate / app-registry (only loaded when hub-enabled)

## ADR-prefix convention (S-series)

Substrate-level decisions get the **`S-`** prefix in [`sane-dev/adr/`](https://github.com/Tortu-Sane/sane-dev/tree/main/adr). The forthcoming sequence for this monorepo:

- **S0001** — Substrate Versioning + App Upgrade Procedure
- **S0002** — sane-cli CLI Surface
- **S0003** — Socket Pattern for sane-core Extension Points
- **S0004** — Capability Plugins with Target Adapters
- **S0005** — Core vs Companion Plugin Organization

## Local-only

`_archive/` holds reference materials kept locally during the early planning phase. Gitignored.

## License

Apache License 2.0 — see `LICENSE` and `NOTICE`.

---

*Last updated: 2026-06-12 — all 15 plugins from the locked Sane architecture now exist as documented stubs. Each stub ships a README that maps to source material from `Sane_Core_Triage_v1_Response_260611.md`, the 2026-06-10 MVP Readiness Assessment, and ADR_H0005 (Quarry). No code, no dependencies — Spec-Kit `/specify` resolves design specifics per plugin.*
<!-- FOOTER:START -->
<!--
  repo-footer HTML template
  This file is the reference source. The generator (src/generate.ts) uses
  this structure — edit here to change the layout for all repos.

  Tokens replaced at generation time:
    sane-plugins       — repository name
    Plugin monorepo for Sane-based apps. Each plugin lives at sp-<id>/ at the top level.     — one-line description from registry
    https://github.com/Tortu-Sane.png?size=52        — resolved image URL (static.tortu.ai or custom)
    sane-plugins        — alt text for logo image
              — rendered <kbd> string, e.g. <kbd>MIT</kbd> &nbsp; <kbd>TypeScript</kbd>
           — " &nbsp;·&nbsp; ✅ CI passing" or "" if ci_badge: false
             — " &nbsp;·&nbsp; v1.2.3" or "" if version_badge: false
    Tortu Sane        — display name of owning org
    https://github.com/Tortu-Sane         — GitHub URL of owning org
-->
<br>

<table width="100%"><tbody><tr>
<td rowspan="3" width="68" align="center" valign="middle">
<img src="https://github.com/Tortu-Sane.png?size=52" width="52" height="52" alt="sane-plugins">
</td>
<td><strong>sane-plugins</strong> &nbsp;·&nbsp; Plugin monorepo for Sane-based apps. Each plugin lives at sp-<id>/ at the top level.</td>
</tr><tr>
<td></td>
</tr><tr>
<td><sub>Part of <a href="https://github.com/Tortu-Sane">Tortu Sane</a> &nbsp;·&nbsp; <a href="https://tortu.ai">tortu.ai</a></sub></td>
</tr></tbody></table>
<!-- FOOTER:END -->
