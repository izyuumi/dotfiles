#!/usr/bin/env bash

set -u

repo=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
cli="$repo/bin/dotfiles-git-signing"
passed=0
failed=0
roots=''

cleanup() {
  local root
  for root in $roots; do rm -rf "$root"; done
}
trap cleanup EXIT

fail() { printf '    %s\n' "$*" >&2; return 1; }
contains() { grep -F "$2" "$1" >/dev/null 2>&1 || fail "missing '$2' in $1"; }

fixture() {
  root=$(mktemp -d "${TMPDIR:-/tmp}/dotfiles-git-signing-test.XXXXXXXX") || return 1
  roots="$roots $root"
  test_home="$root/home"
  test_bin="$root/bin"
  mkdir -p "$test_home" "$test_bin" "$root/xdg"
  printf '[include]\n\tpath = %s/.gitconfig.local\n' "$test_home" >"$test_home/.gitconfig"
  cat >"$test_bin/tty" <<'MOCK'
#!/usr/bin/env bash
[ "${FAKE_TTY:-no}" = yes ]
MOCK
  cat >"$test_bin/ssh-keygen" <<'MOCK'
#!/usr/bin/env bash
printf 'called\n' >>"$KEYGEN_LOG"
[ "${KEYGEN_FAIL:-no}" = no ] || exit 1
while [ "$#" -gt 0 ]; do
  if [ "$1" = -f ]; then key=$2; break; fi
  shift
done
printf 'FAKE PRIVATE KEY\n' >"$key"
printf 'ssh-ed25519 FAKE_PUBLIC_KEY git-signing\n' >"$key.pub"
MOCK
  chmod +x "$test_bin/tty" "$test_bin/ssh-keygen"
  : >"$root/keygen.log"
}

run_cli() {
  HOME="$test_home" XDG_CONFIG_HOME="$root/xdg" GIT_CONFIG_NOSYSTEM=1 \
    PATH="$test_bin:$PATH" FAKE_TTY="${FAKE_TTY:-no}" \
    KEYGEN_FAIL="${KEYGEN_FAIL:-no}" KEYGEN_LOG="$root/keygen.log" \
    "$cli" "$@"
}

global_value() {
  HOME="$test_home" XDG_CONFIG_HOME="$root/xdg" GIT_CONFIG_NOSYSTEM=1 \
    git config --global --includes --get "$1"
}

local_value() { git config --file "$test_home/.gitconfig.local" --get "$1"; }

test_preserves_existing_key() {
  fixture || return 1
  printf '[user]\n\tsigningkey = LEGACY-GPG-KEY\n' >"$test_home/.gitconfig"
  run_cli preserve >"$root/output" 2>&1 || return 1
  [ "$(local_value user.signingkey)" = LEGACY-GPG-KEY ] || fail 'legacy key was not preserved' || return 1
  cp "$test_home/.gitconfig.local" "$root/first-local"
  run_cli preserve >"$root/output" 2>&1 || return 1
  cmp -s "$root/first-local" "$test_home/.gitconfig.local" || fail 'second preserve changed local config' || return 1
  run_cli setup >"$root/output" 2>&1 || return 1
  [ ! -s "$root/keygen.log" ] || fail 'existing key triggered key generation'
}

test_existing_included_key_is_untouched() {
  fixture || return 1
  printf '[user]\n\tsigningkey = EXISTING-SSH-KEY\n[gpg]\n\tformat = ssh\n' >"$test_home/.gitconfig.local"
  cp "$test_home/.gitconfig.local" "$root/first-local"
  run_cli preserve >"$root/preserve-output" 2>&1 || return 1
  run_cli setup >"$root/setup-output" 2>&1 || return 1
  cmp -s "$root/first-local" "$test_home/.gitconfig.local" || fail 'included signing key changed' || return 1
  [ ! -s "$root/keygen.log" ] || fail 'included signing key triggered key generation'
}

test_noninteractive_and_decline_do_nothing() {
  fixture || return 1
  printf 'yes\n' | run_cli setup >"$root/output" 2>&1 || return 1
  [ ! -e "$test_home/.ssh" ] || fail 'noninteractive run created .ssh' || return 1
  [ ! -e "$test_home/.gitconfig.local" ] || fail 'noninteractive run changed config' || return 1
  contains "$root/output" 'Run bin/dotfiles-git-signing setup in a terminal' || return 1
  printf 'n\n' | FAKE_TTY=yes run_cli setup >"$root/output" 2>&1 || return 1
  [ ! -e "$test_home/.ssh" ] || fail 'declined run created .ssh'
}

test_creates_configures_and_repeats() {
  fixture || return 1
  printf 'y\n' | FAKE_TTY=yes run_cli setup >"$root/output" 2>&1 || return 1
  [ -f "$test_home/.ssh/id_ed25519_git_signing" ] || fail 'missing private key' || return 1
  [ -f "$test_home/.ssh/id_ed25519_git_signing.pub" ] || fail 'missing public key' || return 1
  [ "$(local_value user.signingkey)" = "$test_home/.ssh/id_ed25519_git_signing" ] || fail 'wrong signing key' || return 1
  [ "$(local_value gpg.format)" = ssh ] || fail 'SSH signing format missing' || return 1
  [ "$(local_value commit.gpgsign)" = true ] || fail 'commit signing missing' || return 1
  [ "$(local_value tag.gpgsign)" = true ] || fail 'tag signing missing' || return 1
  [ "$(global_value user.signingkey)" = "$test_home/.ssh/id_ed25519_git_signing" ] || fail 'local config is not effective' || return 1
  contains "$root/output" 'ssh-ed25519 FAKE_PUBLIC_KEY' || return 1
  if grep -F 'FAKE PRIVATE KEY' "$root/output" >/dev/null; then fail 'private key was printed' || return 1; fi
  cp "$test_home/.gitconfig.local" "$root/first-local"
  run_cli setup >"$root/second-output" 2>&1 || return 1
  [ "$(wc -l <"$root/keygen.log" | tr -d ' ')" = 1 ] || fail 'second run generated a key' || return 1
  cmp -s "$root/first-local" "$test_home/.gitconfig.local" || fail 'second run changed config'
}

test_keygen_failure_leaves_config_clean() {
  fixture || return 1
  if printf 'y\n' | FAKE_TTY=yes KEYGEN_FAIL=yes run_cli setup >"$root/output" 2>&1; then
    fail 'failed keygen was reported as success' || return 1
  fi
  [ ! -e "$test_home/.gitconfig.local" ] || fail 'keygen failure changed config' || return 1
  [ ! -e "$test_home/.ssh/id_ed25519_git_signing" ] || fail 'failed key remains' || return 1
  [ -z "$(find "$test_home/.ssh" -name '.git-signing.*' -print)" ] || fail 'temporary key remains'
}

test_config_failure_keeps_key_for_retry() {
  fixture || return 1
  printf '# external\n' >"$root/external-config"
  ln -s "$root/external-config" "$test_home/.gitconfig.local"
  if printf 'y\n' | FAKE_TTY=yes run_cli setup >"$root/output" 2>&1; then
    fail 'invalid config was reported as success' || return 1
  fi
  [ -f "$test_home/.ssh/id_ed25519_git_signing" ] || fail 'retry key was lost' || return 1
  contains "$root/external-config" '# external' || return 1
  rm "$test_home/.gitconfig.local"
  printf '# repaired\n' >"$test_home/.gitconfig.local"
  printf 'y\n' | FAKE_TTY=yes run_cli setup >"$root/retry-output" 2>&1 || return 1
  [ "$(wc -l <"$root/keygen.log" | tr -d ' ')" = 1 ] || fail 'retry generated a second key' || return 1
  [ "$(local_value gpg.format)" = ssh ] || fail 'retry did not configure signing'
}

test_refuses_unsafe_paths() {
  fixture || return 1
  ln -s "$root" "$test_home/.ssh"
  if printf 'y\n' | FAKE_TTY=yes run_cli setup >"$root/output" 2>&1; then
    fail 'symlinked .ssh was accepted' || return 1
  fi
  [ ! -s "$root/keygen.log" ] || fail 'unsafe path triggered keygen'
}

test_refuses_key_inside_worktree() {
  fixture || return 1
  git init -q "$test_home" || return 1
  if printf 'y\n' | FAKE_TTY=yes run_cli setup >"$root/output" 2>&1; then
    fail 'HOME inside a worktree was accepted' || return 1
  fi
  [ ! -s "$root/keygen.log" ] || fail 'worktree HOME triggered keygen'
}

run_test() {
  local label=$1
  shift
  printf 'test: %s ... ' "$label"
  if "$@"; then passed=$((passed + 1)); printf 'ok\n';
  else failed=$((failed + 1)); printf 'FAIL\n'; fi
}

run_test 'preserves an existing signing key' test_preserves_existing_key
run_test 'existing included key is untouched' test_existing_included_key_is_untouched
run_test 'noninteractive and declined runs do nothing' test_noninteractive_and_decline_do_nothing
run_test 'creates, configures, and repeats safely' test_creates_configures_and_repeats
run_test 'keygen failure leaves config clean' test_keygen_failure_leaves_config_clean
run_test 'config failure can be retried' test_config_failure_keeps_key_for_retry
run_test 'unsafe paths are refused' test_refuses_unsafe_paths
run_test 'key inside a worktree is refused' test_refuses_key_inside_worktree

printf '\n%d passed, %d failed\n' "$passed" "$failed"
[ "$failed" -eq 0 ]
