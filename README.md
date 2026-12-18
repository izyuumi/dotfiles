# dotfiles

## New Mac setup

```sh
git clone https://github.com/izyuumi/dotfiles.git ~/dotfiles
cd ~/dotfiles
./install.sh
```

`install.sh` runs three idempotent stages:

1. `setup.sh` installs package managers and packages, applies public-safe
   macOS/app defaults, and links managed files.
2. `chezmoi init/apply` renders per-machine identity and managed templates.
3. `post-setup.sh` installs runtimes/plugins, merges curated application
   settings, and checks manual follow-ups.

Re-run `./install.sh` if a stage stops, for example while waiting on Xcode CLT
or Karabiner permission approval. Pass `--with-trust-store` to also install the
mkcert local CA.

### chezmoi (incremental migration in progress)

`.gitconfig`, Jujutsu identity, and Homebrew packages are managed by
[chezmoi](https://www.chezmoi.io); source state lives in [`home/`](home/) (see
`.chezmoiroot`). Per-machine role, name, email, and GitHub username are
prompted once at init and remain in the local chezmoi data file:

```sh
chezmoi init --source ~/dotfiles
chezmoi apply
```

Day-to-day: edit files under `home/`, then `chezmoi apply`. Tokens and other
machine-local overrides stay in `~/.gitconfig.local` (never committed).

### Commit signing

`install.sh` preserves an existing configured signing key before chezmoi
replaces `.gitconfig`. `post-setup.sh` leaves any configured key alone. If no
key is configured, it asks in an interactive terminal before creating a
dedicated SSH signing key at `~/.ssh/id_ed25519_git_signing`. It configures
`user.signingkey`, `gpg.format = ssh`, and automatic commit and tag signing in
`~/.gitconfig.local`, then prints **only the public key**. Add that key to
GitHub under **SSH and GPG keys → New SSH key → Signing Key**. The helper does
not upload or register it. SSH key generation also asks for a passphrase.

Declining or running without a terminal creates nothing. Run
`bin/dotfiles-git-signing setup` later to retry. An existing key pair at the
dedicated path is reused only after confirmation, which also supports retries
after a Git config write fails. Private keys stay under `~/.ssh` and must never
be copied into or staged from this repository.

Git config sets local defaults; it cannot guarantee that every commit is
signed. Repository or worktree config, command-line `-c` options, and
environment overrides can change the effective settings. Signing can also
fail if the private key or signing program is unavailable. GitHub verification
requires registering the **public signing key** with the relevant account and
meeting GitHub's identity requirements. Local SSH signature verification also
needs a trusted `gpg.ssh.allowedSignersFile`; this setup does not create one.
Check the effective values with
`git config --show-origin --get user.signingkey` and
`git config --show-origin --get gpg.format` in the repository you use. See
[Git config precedence](https://git-scm.com/docs/git-config#FILES) and
[GitHub's SSH signature guide](https://docs.github.com/en/authentication/managing-commit-signature-verification/about-commit-signature-verification).

### Browsify

`post-setup.sh` checks for Browsify by bundle ID `to.yumi.Browsify`. If it is
missing, an interactive run opens its [App Store listing](https://apps.apple.com/app/browsify/id6754360715?mt=12)
(ID `6754360715`) for manual installation. This setup does not add an App
Store CLI or attempt an unattended App Store purchase. Install it in the App
Store, then re-run `post-setup.sh`.
Browsify requires macOS 14 or later.

When installed, the setup uses Apple's
[`NSWorkspace` default-app API](https://developer.apple.com/documentation/appkit/nsworkspace/setdefaultapplication%28at%3Atoopenurlswithscheme%3Acompletion%3A%29)
to request Browsify for HTTP and HTTPS. macOS may ask for approval; the script
checks the resulting handlers and reports a denial or timeout. Noninteractive
runs only report what to do. If the app is not registered yet, open it once and
re-run `post-setup.sh`. You can also choose Browsify in **System Settings →
Desktop & Dock → Default web browser**. This configures URL handling; Browsify's
own browser-routing choices still need to be set in the app.

## Managed configuration

The repository tracks reproducible, public-safe preferences for shells, Git,
JJ, tmux, Neovim, Zed, Karabiner, Ghostty, Docker, NuGet, mise, macOS, and
selected applications. Raw preference stores are not copied: native apps use
allowlisted `defaults write` commands, while Aqua Voice and Screen Studio get
small curated JSON fragments merged into their existing settings without
replacing credentials, history, projects, or account state.

The package manifests install Rectangle Pro, RustDesk, Alcove, Aqua Voice,
Antinote, Screen Studio, and Charmstone. Rex and TinkerTool do not have suitable
Homebrew casks, so install them from their official sources:

- [Rex installation](https://www.superlogical.com/rex/docs/installation)
- [TinkerTool download](https://www.bresink.com/osx/0TinkerTool/download.php)

RustDesk is installed but its configuration is intentionally not migrated: its
files mix UI settings with keys, passwords, peer identities, and network data.
See [Public configuration safety](docs/public-config-safety.md) for the complete
boundary and the pre-push check.

Manual follow-ups after install:

- Add any token-bearing Git overrides to `~/.gitconfig.local`
- Add the printed public SSH signing key to GitHub, or import your existing GPG
  private key if you already use GPG signing
- Install Browsify from the App Store if prompted, then re-run `post-setup.sh`
- `gh auth login --hostname github.com --git-protocol https`
- `atuin login`
- Configure RustDesk identity, trust, and peers privately
- Launch Aqua Voice and Screen Studio once, quit them, then re-run
  `./post-setup.sh` to merge their curated settings
- After installing Rex or TinkerTool manually, re-run `./setup.sh` to apply
  the reviewed macOS and application defaults
- Sign in to applications whose account state is not tracked
- Optionally `bin/dotfiles-sync-install` on Macs that should pull hourly

Before publishing changes, run `bin/dotfiles-public-check`. `dotfiles-push`
runs it automatically before staging.

## Agent skills

The Git-tracked `.agents/skills` directory is the source of truth for personal
[Agent Skills](https://agentskills.io/specification). `~/.agents/skills` points
to that directory, so Codex and other compatible harnesses see the same skills.
Claude Code receives per-skill links under `~/.claude/skills` because it uses a
client-specific discovery directory.

Run `./post-setup.sh` once to expose the helper as `dotfiles-skills`, or invoke
`bin/dotfiles-skills` directly:

```sh
dotfiles-skills status
dotfiles-skills sync
dotfiles-skills add OWNER/REPO SKILL
dotfiles-skills check
dotfiles-skills update
dotfiles-skills list
```

`add` renders `gh skill preview` before installing into the repository. `sync`
imports skills found only in the live `~/.agents/skills` directory, refuses
differing same-name skills, replaces that directory with the canonical symlink,
and preserves real Claude-owned skill directories when names collide. It does
not create migration backups or modify `~/.codex/skills`.

Upstream provenance for older vendored skills is recorded in
[`.agents/SOURCES.md`](.agents/SOURCES.md). New skills installed with GitHub CLI
carry update metadata in their `SKILL.md` frontmatter and remain reviewable in
Git like any other dotfile change.

## Finder sidebar

`macos/defaults.sh` invokes the native `macos/finder-sidebar.applescript`
to set selected Finder Settings > Sidebar checkboxes. It requires an English
macOS UI and Accessibility and Automation access for the terminal running
setup. If it fails, setup continues; some checkboxes may already have changed.
Verify the pane manually. UI controls can differ between macOS versions.

The script leaves account-specific favorites, the mixed Hard disks control,
and ordering alone. After signing in, arrange Favorites as Home, Proton Drive,
iCloud Drive, Applications, Downloads; arrange Locations as Macintosh HD,
AirDrop, Network, Trash. Set missing items manually in Finder.

`osascript macos/finder-sidebar.applescript --check-open` opens the pane and
checks only the scripted checkboxes without changing them.
