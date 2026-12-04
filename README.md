# Andrew Pryde's dotfiles

Personal dotfiles managed with [`rcm`](https://github.com/thoughtbot/rcm).

## Scope

This repo contains shell/editor/tmux/git config and optional host bootstrap hooks.

- Safe default: `make up` only links dotfiles.
- Opt-in setup: choose a `PROFILE` to install packages/plugins/tools.

## Requirements

- Linux (Debian/Ubuntu recommended for bootstrap scripts)
- `git`, `make`, `rcm` (`install.sh` bootstraps these on Debian/Ubuntu)
- `uv` (installed automatically during package setup)

## Quick start

One-line bootstrap (fresh Ubuntu):

```bash
sudo apt-get update && sudo apt-get install -y git make && git clone https://github.com/prydie/dotfiles.git ~/.dotfiles && cd ~/.dotfiles && make bootstrap PROFILE=full
```

If you prefer SSH auth (recommended when you will push changes):

```bash
sudo apt-get update && sudo apt-get install -y git make && git clone git@github.com:prydie/dotfiles.git ~/.dotfiles && cd ~/.dotfiles && make bootstrap PROFILE=full
```

If the repo is already cloned:

```bash
./install.sh
```

Or manually:

```bash
make up
```

## Common commands

```bash
make help
make up
make bootstrap
make setup
make codex-sandbox-fix
make codex-superpowers
make ai-skills
make skills
make tmux-plugins
make agent-session-hooks
make tla-tools
make verify-tla-tools
make ghostty
make ghostty-terminfo
make bruno
make refresh-dev
make gnome-prefs-save
make gnome-prefs-apply
make restic-backup-now
make restic-systemd-enable
make patching
make patching-full
```

## Codex instructions

This repo manages only the public-safe global Codex guidance file:

- `codex/AGENTS.md` links to `~/.codex/AGENTS.md`

The rest of `~/.codex` is intentionally local and untracked because it can
contain auth state, logs, history, caches, memories, per-repo trust settings, and
other private or machine-specific data. Keep private host-specific guidance in
`~/.codex/AGENTS.override.md`.

The repo-root `AGENTS.md` is project guidance for this dotfiles repo only and is
excluded from `rcm` linking so it is not installed as `~/.AGENTS.md`.

`make setup PROFILE=dev|full` installs Codex CLI and attempts to enable the
curated `superpowers@openai-curated` plugin in local `~/.codex` state. Plugin
setup is optional during bootstrap so a Codex/plugin issue does not block the
rest of the machine setup. To refresh or install only that plugin, run:

```bash
make codex-superpowers
```

Generated Codex plugin cache/config remains local to `~/.codex` and is not
tracked by this public repo. Superpowers scratch state under `.superpowers/` is
also ignored; deliberate specs/plans under `docs/superpowers/` remain visible to
Git review.

## Agent skills authored here

Skills written in this repo live in `skills/<name>/SKILL.md` and are installed
for **both** Claude Code and Codex by `tools::install_local_skills`:

```bash
make skills
```

`make skills` is the no-network half of the skill setup: it links the skills
below *and* mirrors the shared third-party store into Codex (see
[One store, both agents](#one-store-both-agents)).

The install is a pair of symlinks per skill:

```
~/.claude/skills/<name> -> ~/.dotfiles/skills/<name>
~/.codex/skills/<name>  -> ~/.dotfiles/skills/<name>
```

Both agents therefore read one source of truth, and editing a `SKILL.md` is
live immediately — there is nothing to re-install after a change. `make up`
runs the installer on every profile (it needs no network or Node), so a
`git pull && make up` is enough to get a new skill onto the other machine.

Adding a skill is `mkdir skills/<name>` plus a `SKILL.md`: discovery is a
directory listing, so there is no manifest to keep in sync. A directory without
a `SKILL.md` is skipped with a warning, and a name already provided by the
third-party `~/.agents/skills` store is refused rather than silently overridden
— the store wins a name collision in both directions. `skills` is excluded from
rcm in `rcrc` so this installer owns it — rcm would otherwise link the directory
to `~/.skills`, which neither agent reads.

Agents load skills at startup, so restart Claude Code / Codex to pick up a
newly added one (an edit to an existing skill's body needs no restart).

Current skills: `ci-remote` (see [Remote CI execution](#remote-ci-execution)).

## Agent skills (third party)

Third-party skills are installed globally for both Claude Code and Codex via the
[skills.sh](https://skills.sh/) installer:

```bash
make ai-skills
```

The `AI_SKILL_SOURCES` array in [hooks/os](hooks/os) is the single source of
truth for which skills a machine gets. Each entry is one upstream repo and the
skills to take from it, so adding a source is a one-line change:

```bash
AI_SKILL_SOURCES=(
  "mattpocock/skills:grill-me grilling grill-with-docs …"
  "AminBlg/SimpleEnglish:simple-english"
)
```

From [`mattpocock/skills`](https://github.com/mattpocock/skills), a conservative
pilot subset:

- `grill-me`, `grilling`, `grill-with-docs` — relentless alignment interviews;
  `grill-with-docs` also uses `domain-modeling` to build ADRs and a glossary.
- `domain-modeling` — maintain a project's `CONTEXT.md` and ADRs.
- `diagnosing-bugs` — structured reproduce → minimise → hypothesise → fix loop.
- `resolving-merge-conflicts` — resolve in-progress conflicts by intent.
- `codebase-design` — deep-module design vocabulary (advisory).
- `writing-great-skills` — reference for authoring skills.
- `prototype`, `handoff`, `tdd`, `research` — design spikes, conversation
  handoff, red-green-refactor, and cited investigation.

The pilot deliberately excludes the skills that require Matt's
`/setup-matt-pocock-skills` workflow (issue tracker, triage labels, doc layout) —
`ask-matt`, `code-review`, `to-spec`, `to-tickets`, `triage`, `wayfinder`,
`implement`, and `improve-codebase-architecture`. Every skill in the pilot is
self-contained and low blast radius.

From [`AminBlg/SimpleEnglish`](https://github.com/AminBlg/SimpleEnglish):

- `simple-english` — write or rewrite technical prose under
  [ASD-STE100](https://asd-ste100.org/) Simplified Technical English: sentence
  length limits, one word one meaning, active voice, condition before command.
  Triggers on documentation, READMEs, runbooks, error messages, and release
  notes, or on asking to "de-slop" text. The upstream repo also ships a
  Claude Code [output style](https://code.claude.com/docs/en/output-styles) that
  applies STE to *every* reply; that is deliberately not installed here, because
  the skill only fires on writing tasks. Enable it by hand via `/config` →
  **Output style** if you want it always on.

### One store, both agents

`skills.sh` installs into the shared `~/.agents/skills` store and symlinks each
skill into `~/.claude/skills` for Claude Code. It marks Codex a "universal"
agent and does not populate `~/.codex/skills`, but `codex-cli` discovers global
skills under `${CODEX_HOME:-~/.codex}/skills`, so
`tools::link_shared_skills_into_codex` mirrors the store there:

```
~/.claude/skills/<name> -> ~/.agents/skills/<name>   (skills.sh)
~/.codex/skills/<name>  -> ~/.agents/skills/<name>   (hooks/os)
```

Both agents therefore read one copy of every skill, exactly as they do for the
skills authored here. The mirror lists the store rather than replaying
`AI_SKILL_SOURCES`, so a skill added by hand with `npx skills add <repo>` reaches
Codex too, and a skill removed from the store has its Codex link pruned. Only
links into the store are pruned: a link into this repo's `skills/` and a
Codex-native skill directory are both left alone. The mirror needs no network and
no Node, so it runs on every profile — a `make up` or `make skills` re-syncs Codex
on a box that has never run `make ai-skills`.

The installed skills live outside this repo and are not tracked; the install is
not version-pinned by design — refresh with `skills update -g`, and remove with
`skills remove -g -a claude-code codex -s <name>` (then `make skills` to drop the
Codex link).

## Tmux agent checkpoints

`agent-sessions` combines tmux-resurrect's terminal layout with the native
Codex and Claude session IDs. It does not capture pane contents or copy agent
transcripts. It stores private checkpoint manifests under
`${XDG_STATE_HOME:-~/.local/state}/agent-sessions` with mode `0600`.
The Resurrect post-save hook restricts its state directory to `0700` and its
snapshots to `0600`.
Codex panes attached to an app-server retain their `--remote` endpoint instead
of reopening the thread through a standalone local process. Confirmed restore
starts the managed Codex daemon before launching any panes that use its control
socket; a daemon startup failure prevents every agent launch.

Install the plugin and additive user-level lifecycle hooks:

```bash
make tmux-plugins
make agent-session-hooks
```

`PROFILE=dev|full` installs the hooks automatically. The installer preserves
other settings and backs up a settings file before changing it. Restart Codex,
open `/hooks`, and trust the new user hook; an organization policy may disable
user hooks.

Before rebooting:

```bash
agent-sessions status
agent-sessions checkpoint
```

Checkpointing refuses to stop anything until every active Codex or Claude pane
has a validated UUID. If a remote client cannot be identified, register the ID
reported by the agent and retry:

```bash
agent-sessions register --pane %21 --agent codex --session-id <UUID>
```

The checkpoint saves tmux while every pane still exists, interrupts active
turns, rechecks which agents remain before sending `/exit`, and retries one slow
cancellation within a 30-second bound. It never force-kills an agent. When a
pane uses the managed Codex app-server, checkpoint stops its daemon after every
recorded pane exits; restore starts it before reattaching. Use `--keep-running`
to save without exiting anything.

After rebooting, start tmux and press `C-a C-r` to restore its structure. Review
the proposed native resume commands before launching them:

```bash
agent-sessions restore
agent-sessions restore --run
```

`C-a S` opens the checkpoint command in a popup. `C-a R` opens the confirmed
agent restore command after the tmux structure exists. Automatic agent relaunch
is deliberately disabled. Restore records the new pane identities so subsequent
checkpoints do not require another manual remote-session registration.

## Agent resource headroom

Interactive `codex`, `claude`, and `gemini` commands run through `agent-run`.
Their processes and ordinary local children share `agents.slice`, which caps
them in CPU and memory, and gives them less CPU and I/O weight than
interactive desktop applications. The managed Codex app-server and
restored tmux sessions use the same launcher.

Run agent-initiated tests and compile-heavy validation through `agent-test-run`.
It places work in `nks-agent-tests.slice`, a sibling of `agents.slice` with its
own CPU and memory caps. The base slice files size both for `andrew-desktop`;
each other host overrides them under `host-<hostname>/config/systemd/user/`,
and the two slices on one host must fit in its RAM together with the desktop
and the local kind clusters. Agent shells route Go
build, generate, test and vet
commands; validation-oriented `make` targets; Ginkgo; `golangci-lint`;
`govulncheck`; and TLC through that runner automatically. A focused
single-package unit or envtest may run concurrently inside the bounded slice.
Full envtest, multi-package, race, full-suite, lint, vulnerability, build, and
generation commands use three bounded heavy-work slots; `--heavy` remains an
explicit override. Each process stays at `GOMAXPROCS=4` and `-p=4`. Test scratch
space uses disk-backed `~/.cache/nks-agent-tests`, not the RAM-backed `/tmp`.
Integration, chaos, and TLA+ tests fail locally with a prompt to run them on
`cloud-dev`. Run envtest and integration work directly and concurrently there;
their resources are unique and the host has capacity, so the workstation's
global lock does not apply. Coordinate only genuinely huge concurrent TLC runs.
Each local test runs as a transient service which imports the caller's
environment and arguments without recording their values in transient-unit
metadata, binds to the invoking agent scope, and uses
`KillMode=control-group`. Completion, cancellation, or agent exit therefore
cannot leave its kube-apiserver, etcd, or other child processes behind.

Docker containers do not inherit the user slice and remain outside this initial
limit.

## Remote CI execution

`bin/ci-remote` runs a repository's GitHub Actions jobs on a remote Linux box
instead of pushing to GitHub for a verdict. It is repository-agnostic — the job
list comes from the workflow file — and it writes nothing into the repository
under test, so it works against any checkout or worktree.

```bash
cd <repo>                                   # any checkout or worktree
ci-remote hosts                             # configured boxes
ci-remote jobs                              # jobs parsed from the workflow
ci-remote run                               # all of them, in parallel
ci-remote run --job <Job>                   # one job, streaming
ci-remote run --detach                      # returns a run id immediately
ci-remote status <run-id>
ci-remote logs <run-id> --job <Job> --tail 0
```

`run` exits non-zero if any blocking job failed, so it gates other work.

The **working tree is rsynced, uncommitted changes included**, into a persistent
per-checkout workspace, so a run needs no commit and a re-sync of an unchanged
tree moves a few hundred KB rather than the whole checkout. `.git` is included,
so targets that diff against the index (`verify-generate`, copyright checks)
behave.

Which paths to skip is answered by `git ls-files --ignored`, not by rsync's
`.gitignore` filter. They are not equivalent: rsync does not implement git's
negation patterns, so a repo that ignores a directory and re-includes part of
it (`/.claude/*` then `!/.claude/skills/`) would lose the re-included files —
and when those are tracked, they land on the box as deletions and every
tree-is-clean gate fails there for a reason that does not exist locally.

**Parallel agents.** A workspace is keyed by the absolute path of the local
checkout, so agents working in different worktrees never share one. Two runs
from the *same* checkout would collide, and the second is refused with the
blocking run's id rather than allowed to rsync over a tree still being built
in. A new worktree's first sync is seeded from a sibling workspace of the same
repo with `--copy-dest`, so the box copies the shared history locally instead
of pulling it over the network again.

**It cleans up after itself.** Before touching the disk floor, each run
prunes run directories beyond
the host's `keep_runs` — finished ones; ones whose dispatcher died without
a `finished` marker once nothing on the host still answers for it (a live
unit or pid is never pruned, whatever its age); and ones with no dispatch
evidence at all — they predate the markers, or their dispatcher never
wrote them, so nothing on the host can be asked about them — once their
newest file is older than `stale_run_hours` (default 24). That setting
must stay longer than any run's timeout budget: a run inside its budget
is still writing files, and one that hit it was killed and given its
`finished` marker, so an evidence-less run quiet past that age cannot
still be running. GitHub caps one job at 1440 minutes, so the default sits
on that ceiling rather than clear of it: raise it if a workflow here gives
a job anywhere near the cap. The stale age and the crashed-run proof both
compete inside `keep_runs`, so `keep_runs 0` holds every run directory and
disables them. Workspaces untouched for `workspace_ttl_days` go too.
A box that filled with dead runs is reclaimed by the next run rather
than refused by it. An in-flight run and an unstamped workspace are never
touched, and every removal prints its reason. `ci-remote gc` applies the
same policy on demand and reports usage; `ci-remote gc --dry-run` names
what it would prune and why. Set any of them to `0` to disable.

Jobs run under GitHub's shell semantics (`bash --noprofile --norc -eo pipefail`)
with workflow and job `env`, `working-directory` and `continue-on-error`
honoured, plus `CI=true`. Dependency order from `needs:` is preserved.

**Fidelity is bounded, deliberately.** Every `uses:` step — checkout, `setup-go`,
cache restore — is skipped and listed before the run starts. The toolchain is
therefore the box's rather than `ubuntu-latest`'s, so a green run here is not
proof of a green run on GitHub for anything version-sensitive. A `strategy:
matrix` cannot be expanded, and is reported as a warning. A step `if:` is
decided before the run when it uses only literals, `secrets.*`, `vars.*` and
workflow or job `env.*` with `==`, `!=`, `!`, `&&`, `||` and parentheses; a
local run has no secrets or variables, so both read as empty and a step gated
on them is listed as skipped, as is a job left with no run step. A step that
runs only because a secret or variable is empty says so. Any other step `if:`
-- including one reading an `env.*` that workflow or job `env:` does not set
as a string -- and a job `if:` outside `--changed`, is not evaluated: the step
or job runs, with a warning.

`config/ci-remote/hosts.conf` is a template only — this repo is public, so real
hosts, mount points and cache paths go in the untracked
`~/.config/ci-remote/hosts.local.conf`, which is read afterwards and wins.
Each entry carries the PATH prelude that non-interactive SSH will not supply
(it may reference `$RUN_DIR`/`$JOB_DIR`), the job concurrency, a scheduling
prefix for behaving on a shared box, and any cache variables. Pointing
`GOCACHE`/`GOMODCACHE` at a persistent per-host cache is what makes repeat runs
fast. Because the override is untracked it does not sync between machines.

Runs refuse to start when the target host is still low on disk after
retention has run, before the rsync.

The remote account must have a systemd user manager with lingering enabled.
`ci-remote` checks this requirement before it claims or syncs a workspace. It
does not enable lingering or use `sudo`.

Each run uses a transient service with `KillMode=control-group`. When a run
ends, systemd sends `SIGTERM` to its processes and sends `SIGKILL` after one
second. This cleanup also reaches processes that changed their session or
process group. The service writes the completion marker after cleanup finishes.
Run-level status cannot report success before this marker exists.

## Neovim Go workflow

Go formatting is handled by Conform (`goimports`, then `gofumpt`). Live Go
diagnostics come from `gopls`, including Staticcheck and vulnerability import
analysis. Go linting and full validation are explicit terminal commands rather
than save-time lint hooks:

- `:GoLint` runs `golangci-lint run ./...`, respecting project-local config and
  custom local `bin/golangci-lint` builds.
- `:GoVet` runs `go vet ./...`.
- `:GoVulnCheck` runs `govulncheck ./...`.
- `:GoVerify` runs `go test ./...`, `go vet ./...`, `govulncheck ./...`, and
  `golangci-lint run ./...`.

Those commands are the same command-line tools made available to agents by the
dev setup: `go`, `gopls`, `golangci-lint`, and `govulncheck` are installed on
PATH, with `~/go/bin` included for Go tools installed via `go install`.

## Home Assistant

`bin/ha` is the general Home Assistant CLI for reading entity state, searching
entities, calling services, and fetching dashboard config.

`bin/ha-dashboard` updates Lovelace dashboards through the Home Assistant websocket
API instead of editing `.storage` files and restarting Home Assistant.

It expects:

- `HOME_ASSISTANT_TOKEN` to contain a long-lived access token
- `HOME_ASSISTANT_URL` to point at your instance

Examples:

```bash
uv run bin/ha state sensor.battery_soc
uv run bin/ha attrs media_player.downstairs
uv run bin/ha search predbat
uv run bin/ha dashboard get-config --pretty
```

```bash
uv run bin/ha-dashboard get-config --pretty
```

```bash
uv run bin/ha-dashboard upsert-card \
  --view-title Home \
  --title "Home NAS" \
  --after-title "Predbat" \
  --card-file /tmp/home-nas-card.json
```

### Lawn timelapse

`bin/lawn-timelapse` manages the rear lawn growth timelapse snapshots and
rendering.

```bash
bin/lawn-timelapse snapshot
bin/lawn-timelapse status
bin/lawn-timelapse install-renderer
bin/lawn-timelapse mount-command
bin/lawn-timelapse render-local
bin/lawn-timelapse render-local-smooth
bin/lawn-timelapse render-nas
bin/lawn-timelapse render-nas-smooth
```

The Home Assistant automation stores 4K snapshots under
`/config/www/lawn-timelapse`, which maps to
`/mnt/home-nas/docker/homeassistant/www/lawn-timelapse` when the NAS
`/volume1` export is mounted locally at `/mnt/home-nas`. Local rendering uses
the workstation ffmpeg and produces MP4 when `libx264` is available. The
Synology ffmpeg build can render an MJPEG AVI fallback.

The smoothed render uses the same timestamp across days, defaulting to
`14:00:00`, and writes `lawn-timelapse-smooth-latest.mp4`.

### Monitor colour

`bin/monitor-colour` inspects GNOME/colord display profiles and can reapply
the standard sRGB profile to the desk monitors.

```bash
bin/monitor-colour list
bin/monitor-colour apply-srgb
```

Run `apply-srgb` after the Dell S2725QS and BenQ EL2870U are connected and
visible in GNOME Displays. The monitors themselves should also be set to sRGB
mode in their OSD menus.

## Setup profiles

`hooks/post-up` is profile-driven. By default, `PROFILE=link`, which does not install host packages.

### Controls

- `PROFILE=link|core|dev|full`
- `SHELL_DEFAULT=1|0` (default `1`; set `0` to skip login shell update)
- `NODE_VERSION=<version>` (default `lts/*`)
- `GO_MIN_VERSION=<version>` (optional; default `1.23.0`)
- `GO_VERSION=<version>` (optional; pin the exact Go release to install locally, e.g. `1.23.12`)
- `GOLANGCI_LINT_VERSION=<tag>` (optional; default `v2.8.0`)
- `GOVULNCHECK_VERSION=<version>` (optional; default `latest`)
- `GPLS_VERSION=<version>` (optional; default `latest`)

### What gets configured

- On every profile (including `link`), installs Ghostty's `xterm-ghostty` terminfo into `~/.terminfo` from [config/ghostty/xterm-ghostty.terminfo](config/ghostty/xterm-ghostty.terminfo), so SSHing into the host from a Ghostty terminal does not break `tmux`/`vim` with "missing or unsuitable terminal: xterm-ghostty". Run standalone with `make ghostty-terminfo`.
- `PROFILE=core|dev|full` installs Ghostty from apt when available, falling back to Snap only when apt has no candidate. Run standalone with `make ghostty`.
- `PROFILE=core|dev|full` installs the Bruno desktop app from its official apt repository and the `bru` CLI through mise. Run standalone with `make bruno`.
- Python tooling via `uv`.
- Node tooling via `nvm`.
- `PROFILE=core|dev|full` bootstraps antidote-managed zsh plugins and installs missing TPM plugins. Run standalone with `make tmux-plugins`.
- `PROFILE=dev|full` installs additive Codex and Claude session checkpoint hooks. Run standalone with `make agent-session-hooks`.
- `PROFILE=dev|full` runs a headless lazy.nvim sync for the mise-managed Neovim (pinned in [config/mise/config.toml](config/mise/config.toml)).

### Profiles

- `link`: no host package/tool installs; dotfiles only.
- `core`: infra/network baseline (`tailscale`, `cloudflared`, `openconnect`, `wireguard-tools`, `nmap`, `tcpdump`, `dnsutils`, `jq`, `yq`, `traceroute`, `ufw`, `rsync`, `restic`, `rclone`) and Docker Compose v2 (`docker compose`).
- `core` also installs `mise` and all mise-managed CLIs from [config/mise/config.toml](config/mise/config.toml), bootstraps `FiraCode Nerd Font` into `~/.local/share/fonts/NerdFonts/FiraCode` (override with `NERD_FONT_NAME` / `NERD_FONT_VERSION`), and configures GNOME Terminal default font to `FiraCode Nerd Font Mono 11` (override with `TERMINAL_FONT_SPEC`).
- `core` installs the repo-managed AppArmor profile at [config/apparmor/bwrap](config/apparmor/bwrap) so Ubuntu 24.04's unprivileged user namespace restriction permits Bubblewrap-based sandboxes used by Codex CLI.
- Vale uses the repo-managed global config at [config/vale/vale.ini](config/vale/vale.ini), with the `general` profile: `Vale + write-good + alex`.
- `core` writes Zsh completions for `kubectl` to `${XDG_DATA_HOME:-$HOME/.local/share}/zsh/site-functions/_kubectl`.
- `PROFILE=dev|full` installs Go developer tools (`gopls`, `golangci-lint`, `govulncheck`, `modvendor`) via `go install`, installs TLA+ validation/proof tooling (`tlc`, `sany`, `pcal`, `tla2tex`, `apalache-mc`, `tlapm`, `tla`, `tla-mcp`), and writes Zsh completions for `kubebuilder`, Helm, and `kind`. (All mise-managed CLIs, including the dev tooling, come from `config.toml` at the `core` step above.)
- `dev`: `core` + developer tools such as `1password-cli`, `ansible`, `go`, `tofu` (OpenTofu), `doctl`, `gh`, `aws`, `openstack`, `hugo`, `picocom`, Claude Code (native installer), Codex CLI (`@openai/codex`), Gemini CLI (`@google/gemini-cli`), and ESP tooling (`esptool` + `idf.py` bootstrap), plus Neovim bootstrap.
- Go is installed from the official tarball into `~/.local/opt/go` with `~/.local/bin/go` symlinked ahead of system Go, so the repo can enforce a minimum version.
- `full`: `dev` + heavier extras such as `nerdctl`, `regctl`, `vegeta`, `oci-cli`, `autopep8`, and YubiKey tooling from [hooks/os](hooks/os).

Use OpenTofu (`tofu`) instead of Terraform.

### Bruno

Bruno stores API collections as files, so agents can inspect, edit, and run
them without desktop automation. From a collection directory:

```bash
bru run
bru run --env local --reporter-json /tmp/bruno-results.json
```

New shells expose `bru` directly. An agent process that predates installation
can bypass its stale `PATH` with `mise exec -- bru run`.

The CLI defaults to its safe script sandbox. Pass `--sandbox=developer` only
when a trusted collection needs filesystem access or external npm packages.

### Examples

```bash
# dotfiles + selected setup profile
make setup PROFILE=link
make setup PROFILE=core
make setup PROFILE=dev
make setup PROFILE=full

# bootstrap host dependencies, then run selected setup profile
make bootstrap PROFILE=dev
make bootstrap PROFILE=full

# override Node channel and shell default behavior
NODE_VERSION=lts/* SHELL_DEFAULT=0 make setup PROFILE=dev
```

## GNOME extension preferences

Clipboard Indicator and Caffeine preferences can be versioned in this repo:

```bash
make gnome-prefs-save
make gnome-prefs-apply
```

This stores/loads:

- `config/gnome/clipboard-indicator.dconf`
- `config/gnome/caffeine.dconf`

## Bluetooth headsets (A2DP only)

[config/wireplumber/wireplumber.conf.d/51-bluetooth-no-headset-autoswitch.conf](config/wireplumber/wireplumber.conf.d/51-bluetooth-no-headset-autoswitch.conf)
keeps Bluetooth audio devices on A2DP and off the HSP/HFP headset profile.

The headset profile carries audio over a SCO link at a fraction of A2DP's
bandwidth, so playback over it is narrowband and stutters. Renegotiating the
link while audio is streaming drops the transport, which freezes a call in
progress and logs:

```
spa.bluez5: Failure in Bluetooth audio transport /org/bluez/hci1/dev_.../fd0
```

The file sets two things, because either one alone still leaves a device on
HSP/HFP:

| Setting | Effect |
| --- | --- |
| `bluetooth.autoswitch-to-headset-profile = false` | WirePlumber does not move a device to the headset profile when an application opens its microphone. |
| `device.profile.priority.rules` | A Bluetooth card starts in A2DP, on the SBC XQ codec. |

The profile priority matters because a stored profile outlives the
auto-switch setting. Selecting the earbuds as the microphone — in GNOME
Settings, or in a call application — is an explicit profile change, so
WirePlumber writes it to `~/.local/state/wireplumber/default-profile`:

```
[default-profile]
bluez_card.10_D9_A2_45_35_C5=headset-head-unit
```

WirePlumber restores a stored profile ahead of any preference, because the
`device/find-stored-profile` hook runs before `device/find-preferred-profile`
and the first hook to select a profile wins. With the auto-switch off, nothing
moves the card back to A2DP, so every later connection starts on the headset
profile. Disabling the auto-switch on its own is therefore worse than leaving
it on: the default at least returns the device to A2DP when the microphone
closes.

The trade-off is that Bluetooth microphones are unavailable. Select a built-in
or USB microphone for calls. A device on A2DP publishes no source, so the
earbuds do not appear in an application's input list and cannot be selected by
accident.

### Recovering a device stuck in the headset profile

A stored profile must be cleared while WirePlumber is stopped. A running
WirePlumber holds the state in memory and writes it back over any edit.

```bash
systemctl --user stop wireplumber
sed -i '/<card-name>/d' ~/.local/state/wireplumber/default-profile
systemctl --user start wireplumber
bluetoothctl disconnect <mac> && bluetoothctl connect <mac>
```

Confirm the result rather than assuming it. `wpctl status` names the device but
not its profile; read the profile off the sink:

```bash
wpctl inspect @DEFAULT_AUDIO_SINK@ | grep -E 'bluez5.profile|factory.name'
```

A recovered device reports `api.bluez5.profile = "a2dp-sink"`. A device still
on the headset profile reports `headset-head-unit`, and its factory is
`api.bluez5.sco.sink`.

Restarting WirePlumber replaces every node, so an application that holds a
node ID goes silent while the graph looks correct. Slack does this: its streams
stay linked and `running`, but "Test speaker" plays nothing. Select the output
device again in the application to make it re-open the node.

### Two faults these settings do not fix

**The `opus_g` codec plays nothing.** The generic `a2dp-sink` profile
negotiates the best codec a device offers, and Pixel Buds Pro 2 offer `opus_g`,
Google's vendor Opus. PipeWire negotiates it and every signal looks correct --
the sink node is `running`, `pw-top` shows frames moving with no errors, the
journal is clean -- and the earbuds play silence. A healthy graph is not
evidence of audible sound. PipeWire has no property for excluding a single
codec, so the priority list names the `a2dp-sink-sbc_xq` profile ahead of the
generic one to pin the codec.

**A device can offer no A2DP profile at all.** Pixel Buds Pro 2 support
multipoint, and when a phone holds the A2DP link the earbuds sometimes present
only `off` and the three `headset-head-unit` profiles to this laptop. A profile
priority can only choose from what BlueZ advertises, so WirePlumber lands on
HSP/HFP and playback buzzes. Check what is on offer before blaming the
configuration:

```bash
pw-dump | jq -r '.[] | select(.info.props."device.api" == "bluez5")
  | .info.params.EnumProfile[]? | "\(.index)\t\(.name)\t\(.available)"'
```

Reconnecting the device restores A2DP. Disconnecting the phone, or turning
multipoint off in the Pixel Buds app, stops it recurring.

## Kubernetes installers (no `curl | bash`)

Fast-moving CLI tools are managed centrally in [config/mise/config.toml](config/mise/config.toml)
— the single source of truth. Add or pin a tool there and it installs on the next
`make setup` (or `mise install`); there is no parallel list in `hooks/os` to keep in
sync. Update a version, then run:

```bash
mise install
```

Personal, machine-local tools (e.g. tools you only want on a personal laptop) go in
an untracked `~/.config/mise/config.local.toml`, which mise loads automatically.

`kind` is the default local Kubernetes cluster tool for controller-manager
development. It is installed by the `dev` and `full` profiles through mise.

`tuicr` is installed by the `dev` and `full` profiles through mise for local
PR-style review of worktree changes before folding them into the main checkout.

Manual Kubernetes installers remain available for `k3d` only:

```bash
source hooks/kubernetes
kube::install_k3d
```

`kubectl` and `vale` are installed automatically by `make setup PROFILE=core|dev|full`.
Helm, `kubebuilder`, `kind`, `gh`, `tuicr`, `kubectx`, `kubens`, `promtool`, `awscli`, `python-openstackclient` with the Octavia plugin, `esptool`, `black`, `isort`, `mypy`, and `ruff` are installed automatically by `make setup PROFILE=dev|full`.
`oci-cli` and `autopep8` are installed automatically by the `full` profile extras from the same mise config.
The repo-managed [config/mise/config.toml](config/mise/config.toml) is linked to `~/.config/mise/config.toml`, and the hooks pass `MISE_GLOBAL_CONFIG_FILE` so tools install even before the config is linked.
Vale's global config lives at `~/.config/vale/vale.ini` and setup runs `vale sync` to install the configured style packages.

### opencode

[opencode](https://opencode.ai) is pinned in the mise config like any other CLI,
but its npm package installs in two stages: the tarball ships a launcher whose
postinstall script downloads the real platform binary, and mise's npm backend
installs with `--ignore-scripts`. A plain `mise install` therefore leaves an
`opencode` on `PATH` that refuses to start. `tools::finish_opencode_install` in
[hooks/os](hooks/os) runs the missing step. It is idempotent and keys off the
binary rather than a marker file, so bumping the pin repairs itself on the next
`make setup`.

Provider and model selection live in `~/.config/opencode/opencode.jsonc`, which
is deliberately machine-local and not tracked here — those endpoints are work
infrastructure and this repo is public. That config reads its credential from
the environment, so the key belongs in `~/.zshenv.local` (untracked, sourced by
[zshenv](zshenv)) and never in a file under this repo. Confirm a working setup
with:

```bash
opencode run "say hello"
```


### Claude Code on GLM 5.3

[`bin/claude-glm`](bin/claude-glm) runs the Claude Code harness with GLM 5.3 as
the model. The subscription `claude` is untouched — every override is scoped to
the wrapper's process, so both run side by side:

```bash
claude-glm              # interactive session on GLM 5.3
claude-glm -p "<task>"  # print mode, for dispatching work from another session
```

Claude Code speaks the Anthropic API and the GLM endpoint speaks OpenAI, so a
local [LiteLLM](https://litellm.ai) proxy translates between them:
`claude → 127.0.0.1:4000 → GLM endpoint`. The proxy runs as the
[config/systemd/user/litellm.service](config/systemd/user/litellm.service) user
unit, and the wrapper starts it on demand. `litellm` itself is pinned in the
mise config like any other CLI.

The proxy's config and env are machine-local in `~/.config/litellm/` — the
config names the internal GLM endpoint, and this repo is public — so only the
example shapes are tracked ([config/litellm/](config/litellm)). Setup:

1. Copy `config/litellm/config.yaml.example` to `~/.config/litellm/config.yaml`
   and fill in the real endpoint and model.
2. Copy `config/litellm/env.example` to `~/.config/litellm/env` (mode 600) and
   fill in the provider key — the same value `~/.zshenv.local` exports for
   opencode — plus a generated master key:
   `printf 'sk-%s\n' "$(openssl rand -hex 24)"`.
3. `make up` to link the unit, then
   `systemctl --user daemon-reload && systemctl --user enable --now litellm`.

Verify with `claude-glm -p "say hello"`. One Claude Code process talks to one
provider, so a subscription session cannot host GLM subagents in-process; an
Opus or Sonnet session dispatches GLM work with `claude-glm -p` instead — see
the `glm-dispatch` skill.

Auto mode's server-side safety checks are an Anthropic-API feature the GLM
endpoint cannot perform, so `claude-glm` sets `CLAUDE_CODE_AUTO_MODE_SERVER=0`:
Claude Code runs its own classifier requests — ordinary GLM calls through the
proxy — and never holds a checked action behind the gateway "not eligible"
notice.


## Private Nscale tooling

Nscale-specific helpers (the `nsc` CLI wrapper and its shell function,
`nscale-build`, agent skills) live in a private repository. When it is checked
out at `$NKS_OPS_DIR` (default `~/Projects/nks-ops`), `make up` and
`make skills` run its `install.sh`, and `zshrc` sources its
`shell/init.zsh`. Without the checkout both steps are skipped.

On another machine, after pulling, remove the rcm links left dangling in
`~/bin`: `find ~/bin -maxdepth 1 -xtype l -lname "$HOME/.dotfiles/*" -delete`.

[`config/starship.toml`](config/starship.toml) still shows an active `nsc`
profile (`$NSC_PROFILE`) in the prompt.


## TLA+ tooling

`PROFILE=dev|full` installs command-line tooling for validating and proving TLA+ models:

- `tlc`, `sany`, `pcal`, `tla2tex`, `tlatex`, `tlarepl`, and `tla2tools` wrappers around `tla2tools.jar`
- `apalache-mc` for symbolic model checking
- `tlapm` from TLAPS for proof checking
- `tla` and `tla-mcp` from the experimental `tla-rs` project for interactive/model-checking workflows and MCP-enabled agent clients

Install or verify just this toolchain with:

```bash
make tla-tools
make verify-tla-tools
```

The installers place artifacts under `~/.local/opt` and symlink commands into `~/.local/bin`.

### LLM-assisted TLA+ workflow

Use the LLM as a drafting and repair assistant, not as the verifier:

1. Write a modeling brief first: system boundary, state variables, actions, invariants, expected liveness, and explicit non-goals.
2. Ask the LLM to produce a small TLA+ module and `.cfg`, then immediately run `sany`, `tlc`, and, when useful, `apalache-mc`.
3. Keep model constants tiny until the spec converges. Increase bounds only after SANY/TLC failures stop being modeling mistakes.
4. Treat counterexamples as design evidence. Classify each as an invalid invariant, a spec/modeling gap, or a real implementation bug.
5. For implementation conformance, add trace validation: instrument code to emit NDJSON events, replay those traces against a TLA+ trace spec, then model check.
6. For proof obligations, use `tlapm` after the finite model stabilizes. Do not ask the LLM to assert a proof succeeded; run TLAPS.

`tla-mcp` is registered as the global Codex MCP server `tla` on this machine. It gives agent clients quick model-checking tools through the experimental `tla-rs` checker. Use official TLC/TLAPS results as the source of truth when behavior differs.

Installed local Codex skills from Specula support the agent workflow after restarting Codex:

- `$spec-generation`
- `$harness-generation`
- `$tla-checking-workflow`
- `$tla-trace-workflow`
- `$tla-verification-workflow`

## Desk light helper (Home Assistant + tray icon)

`$HOME/bin/desk-light-helper` can auto-toggle your desk LED strip when all are true:

- your laptop appears docked (via configurable `lsusb` regex)
- Home Assistant is reachable

Repo-managed config lives at `config/desk-light-helper/config.toml` and defaults to:

- HA URL: `https://hass.prydie.co.uk/`
- light entity: `light.office_player_sk6812_light`
- HA token from env var `HOME_ASSISTANT_TOKEN`

Setup:

```bash
make up
export HOME_ASSISTANT_TOKEN='your-long-lived-access-token'
$HOME/bin/desk-light-helper
```

Use `$HOME/bin/desk-light-helper` for manual runs if `~/bin` is not on `PATH`.
Use tray menu options to switch between automatic mode and manual force on/off.
Logs are emitted to stderr/stdout so they are visible in terminal runs and in
`journalctl` when run via systemd.

Recommended startup via user service:

1. Ensure `HOME_ASSISTANT_TOKEN` is exported in `~/.zshrc.local`
   (or set it in `~/.config/desk-light-helper/env`).
2. Enable and start:
   `systemctl --user daemon-reload`
   `systemctl --user enable --now desk-light-helper.service`
3. Follow logs:
   `journalctl --user -u desk-light-helper.service -f`

## LAN device discovery (router API)

`$HOME/bin/lan-discover` reads device inventory directly from a Sagemcom router API instead of probing the LAN.

The current implementation is router-first and uses:

- `POST /api/v1/login`
- `GET /api/v1/hosts`
- `GET /api/v1/dhcp/clients`
- optional `GET /api/v1/hosts/arp_table`

Keep credentials out of this repo. Store them in a local config file or environment variables instead:

```toml
# ~/.config/lan-discover/config.toml
[router]
url = "https://192.168.1.1"
username = "admin"
password_env = "LAN_DISCOVER_ROUTER_PASSWORD"
```

Then export the password outside the repo, for example in `~/.zshrc.local`:

```bash
export LAN_DISCOVER_ROUTER_PASSWORD='your-router-password'
```

Usage:

```bash
$HOME/bin/lan-discover
$HOME/bin/lan-discover --active-only
$HOME/bin/lan-discover --include-arp
$HOME/bin/lan-discover --json
```

Notes:

- TLS verification is off by default because local router certs are commonly self-signed.
- The script keeps the router session cookie in memory only.
- `hosts` is treated as the primary inventory; `dhcp/clients` is merged in for reservation and naming data.
- DHCP reservations are preserved separately from current live IPs.

## Router Prometheus exporter

`$HOME/bin/router-metrics-exporter` exposes a small Prometheus endpoint for the Sagemcom/YouFibre router.

It currently exports:

- WAN up/down state
- WAN RX/TX packets, bytes, errors, discards
- Per-interface counters and link state from `lan/stats`
- Session count
- Network info labels (public IPv4/IPv6, gateways, MAC)
- Host inventory counts
- Host inventory grouped by link/type/device type
- DHCP reservation counts

It uses the same local-only credentials pattern as `lan-discover`; do not commit secrets.

Authentication notes:

- The exporter mirrors the router web UI login flow rather than posting the raw password directly.
- It first calls `/api/v1/login-params`, then derives the challenge response expected by `/api/v1/login`.
- Login attempts back off exponentially on HTTP `429` so a rate-limited router is not hammered every scrape.

One-shot test:

```bash
ROUTER_EXPORTER_USERNAME=admin \
ROUTER_EXPORTER_PASSWORD='your-router-password' \
$HOME/bin/router-metrics-exporter --once
```

Server mode:

```bash
ROUTER_EXPORTER_USERNAME=admin \
ROUTER_EXPORTER_PASSWORD='your-router-password' \
$HOME/bin/router-metrics-exporter
```

The default listener is `0.0.0.0:9787` and the default path is `/metrics`.

The default metric set is intentionally low-cardinality for long-term Prometheus use; it exports host counts and grouped summaries rather than one time series per device.

The script is also structured to be imported if needed:

- Shared API logic lives in the local `tools/router/router_api/` package and is used by both `lan-discover` and the exporter.
- The import surface is re-exported from `tools/router/router_api/__init__.py`, with the implementation in `tools/router/router_api/client.py`.
- `RouterClient` can be reused by other local tools that need authenticated API access
- `render_metrics()` can be called directly if you want to expose the same metric set from another entrypoint
- The module has no side effects on import; network access only starts when the client is used

Logging:

- The exporter now uses Python's standard logging module instead of ad-hoc `print()` calls.
- Set `ROUTER_EXPORTER_LOG_LEVEL` (or pass `--log-level`) to control verbosity. The default is `INFO`.

A minimal container build is included at `tools/router/container/` with:

- `tools/router/container/Dockerfile`
- `tools/router/container/docker-compose.example.yml`

Prometheus scrape example:

```yaml
- job_name: 'router'
  metrics_path: /metrics
  static_configs:
    - targets: ['router-metrics-exporter:9787']
```

## Backups to Synology NAS (Restic)

This repo now includes a repo-managed `restic` wrapper + user `systemd` timers so both desktop and laptop can use the same backup workflow while keeping NAS credentials local.

### What is versioned vs local

- Versioned in dotfiles:
  - backup command wrapper: `bin/restic-backup`
  - verification wrapper: `bin/restic-verify`
  - workstation bootstrap helper: `bin/restic-workstation-setup`
  - timer/service units: `config/systemd/user/restic-*.{service,timer}`
- default include/exclude lists: `config/restic-backup/paths.txt`, `config/restic-backup/excludes.txt`
- Local per machine (not in git):
  - `~/.config/restic-backup/env`
  - `~/.config/restic-backup/password`
  - optional host/local overrides (`paths.local.txt`, `paths.<hostname>.txt`, etc.)

### Setup (each machine)

1. Link dotfiles and ensure `restic` is installed (included in `PROFILE=core|dev|full`).
2. Bootstrap local workstation config (recommended):

```bash
./bin/restic-workstation-setup --write-ssh-config
```

This generates a dedicated SSH key (`~/.ssh/id_ed25519_home_nas_backup`), creates local `restic` config/password files, and adds a local `home-nas-backup` SSH alias block.

If you prefer to avoid modifying `~/.ssh/config`, omit `--write-ssh-config` and use the printed SSH snippet/manual setup.

3. (Manual alternative) Create local config files:

```bash
mkdir -p ~/.config/restic-backup
cp ~/.config/restic-backup/env.example ~/.config/restic-backup/env
chmod 600 ~/.config/restic-backup/env
printf 'choose-a-strong-restic-password\n' > ~/.config/restic-backup/password
chmod 600 ~/.config/restic-backup/password
```

4. Edit `~/.config/restic-backup/env` and set `RESTIC_REPOSITORY`.
   Examples:
   - `sftp:backup@nas.lan:/volume1/restic/workstations` (Synology SSH/SFTP)
   - `sftp:backup@home-nas-backup:/volume1/Backups/restic/workstations` (recommended with local SSH alias)
   - `/mnt/nas-backups/restic/workstations` (mounted SMB/NFS share)
5. Review backup scope in `config/restic-backup/paths.txt` and `config/restic-backup/excludes.txt`.
   Default is now `~` (whole home) with broad cache/build/VCS excludes.
6. Initialize the repo once (from one machine):

```bash
~/bin/restic-backup init
```

7. Test and enable timers:

```bash
make restic-backup-dry-run
make restic-backup-now
make restic-verify-now
make restic-systemd-enable
```

### Operations

```bash
make restic-snapshots
make restic-maintenance-now
make restic-verify-now
journalctl --user -u restic-verify.service -f
journalctl --user -u restic-backup.service -f
```

### Notes

- The wrapper auto-loads shared + host-specific include/exclude files:
  - `paths.txt`, `paths.<hostname>.txt`, `paths.local.txt`
  - `excludes.txt`, `excludes.<hostname>.txt`, `excludes.local.txt`
- Missing paths are skipped with a warning (useful when desktop/laptop differ).
- Defaults back up `~` and exclude `.git` plus common cache/build directories to keep backups focused on durable data/state.
- Use `excludes.<hostname>.txt` or `excludes.local.txt` for machine-specific heavy paths you do not care about (for example VM images, game libraries, media scratch dirs).
- Verification is intentionally laptop-friendly by default: snapshot freshness warns at 7 days and goes critical at 30 days (`bin/restic-verify`).

### Optional Verification + Home Assistant Webhook

Add these to `~/.config/restic-backup/env` if you want freshness status pushed to Home Assistant (or any webhook-compatible receiver):

```bash
RESTIC_VERIFY_WARN_AGE_HOURS=168   # 7 days
RESTIC_VERIFY_CRIT_AGE_HOURS=720   # 30 days
RESTIC_HA_WEBHOOK_URL="https://homeassistant.example.com/api/webhook/your-webhook-id"
```

The weekly `restic-verify.timer` posts JSON status after each freshness check when `RESTIC_HA_WEBHOOK_URL` is set.

## Safety notes

- Destructive cleanup is guarded and requires `ALLOW_DESTRUCTIVE=1`.
- Host package/tool installation is opt-in, never implicit.
- `hooks/os` no longer auto-runs installers when sourced.

## Inspiration

- https://github.com/nicksp/dotfiles
- https://github.com/thoughtbot/dotfiles
