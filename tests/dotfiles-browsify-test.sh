#!/usr/bin/env bash

set -u

repo=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
cli="$repo/macos/browsify-setup.sh"
passed=0
failed=0
roots=''

cleanup() {
  local root
  for root in $roots; do rm -rf "$root"; done
}
trap cleanup EXIT

fail() { printf '    %s\n' "$*" >&2; return 1; }
contains() { grep -F -- "$2" "$1" >/dev/null 2>&1 || fail "missing '$2' in $1"; }

fixture() {
  root=$(mktemp -d "${TMPDIR:-/tmp}/dotfiles-browsify-test.XXXXXXXX") || return 1
  roots="$roots $root"
  mkdir -p "$root/home" "$root/bin"
  cat >"$root/bin/swift" <<'MOCK'
#!/usr/bin/env bash
[ -f "$1" ] && grep -Fq 'to.yumi.Browsify' "$1" || exit 98
printf '%s\n' "$2" >>"$MOCK_SWIFT_LOG"
case "$2" in
  status)
    case "$MOCK_STATUS" in
      0) printf 'Browsify is already the default browser for HTTP and HTTPS.\n' ;;
      3) printf 'Browsify is not installed.\n' ;;
      4) printf 'Browsify is installed but not default.\n' ;;
      *) printf 'Swift status failed.\n' >&2 ;;
    esac
    exit "$MOCK_STATUS"
    ;;
  set)
    if [ "$MOCK_SET_STATUS" -eq 0 ]; then
      printf 'Browsify is now the default browser for HTTP and HTTPS.\n'
    else
      printf 'Consent denied or timed out.\n' >&2
    fi
    exit "$MOCK_SET_STATUS"
    ;;
  *) exit 99 ;;
esac
MOCK
  cat >"$root/bin/tty" <<'MOCK'
#!/usr/bin/env bash
[ "$MOCK_TTY" = yes ]
MOCK
  cat >"$root/bin/open" <<'MOCK'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$MOCK_OPEN_LOG"
exit "$MOCK_OPEN_STATUS"
MOCK
  chmod +x "$root/bin/swift" "$root/bin/tty" "$root/bin/open"
  : >"$root/swift.log"
  : >"$root/open.log"
}

run_cli() {
  HOME="$root/home" PATH="$root/bin:$PATH" \
    MOCK_SWIFT_LOG="$root/swift.log" MOCK_OPEN_LOG="$root/open.log" \
    MOCK_STATUS="${MOCK_STATUS:-0}" MOCK_SET_STATUS="${MOCK_SET_STATUS:-0}" \
    MOCK_TTY="${MOCK_TTY:-no}" MOCK_OPEN_STATUS="${MOCK_OPEN_STATUS:-0}" \
    "$cli"
}

test_already_default_is_idempotent() {
  fixture || return 1
  run_cli >"$root/output" 2>&1 || return 1
  contains "$root/output" 'already the default browser' || return 1
  [ "$(cat "$root/swift.log")" = status ] || fail 'setter ran despite current default' || return 1
  [ ! -s "$root/open.log" ] || fail 'App Store opened despite current default'
}

test_missing_app_opens_store_only_interactively() {
  fixture || return 1
  MOCK_STATUS=3 run_cli >"$root/noninteractive" 2>&1 || return 1
  [ ! -s "$root/open.log" ] || fail 'noninteractive run opened App Store' || return 1
  contains "$root/noninteractive" '6754360715' || return 1
  MOCK_STATUS=3 MOCK_TTY=yes run_cli >"$root/interactive" 2>&1 || return 1
  contains "$root/open.log" '-b com.apple.AppStore https://apps.apple.com/app/browsify/id6754360715?mt=12' || return 1
  contains "$root/interactive" 'install it there'
}

test_installed_app_sets_default_interactively() {
  fixture || return 1
  MOCK_STATUS=4 MOCK_TTY=yes run_cli >"$root/output" 2>&1 || return 1
  [ "$(cat "$root/swift.log")" = "$(printf 'status\nset')" ] || fail 'expected status then set' || return 1
  contains "$root/output" 'approve the macOS prompt' || return 1
  contains "$root/output" 'now the default browser'
}

test_noninteractive_run_does_not_set_default() {
  fixture || return 1
  MOCK_STATUS=4 run_cli >"$root/output" 2>&1 || return 1
  [ "$(cat "$root/swift.log")" = status ] || fail 'noninteractive run called setter' || return 1
  contains "$root/output" 'System Settings > Desktop & Dock > Default web browser'
}

test_consent_failure_reports_manual_fallback() {
  fixture || return 1
  MOCK_STATUS=4 MOCK_SET_STATUS=5 MOCK_TTY=yes run_cli >"$root/output" 2>&1 || return 1
  contains "$root/output" 'Consent denied or timed out' || return 1
  contains "$root/output" 'System Settings > Desktop & Dock > Default web browser'
}

test_status_and_store_errors_are_graceful() {
  fixture || return 1
  MOCK_STATUS=9 run_cli >"$root/status-error" 2>&1 || return 1
  contains "$root/status-error" 'Could not check Browsify' || return 1
  MOCK_STATUS=3 MOCK_TTY=yes MOCK_OPEN_STATUS=1 run_cli >"$root/store-error" 2>&1 || return 1
  contains "$root/store-error" 'Could not open the App Store page'
}

test_symlink_finds_swift_source() {
  fixture || return 1
  mkdir -p "$root/home/.local/bin"
  ln -s "$cli" "$root/home/.local/bin/browsify-setup.sh"
  HOME="$root/home" PATH="$root/bin:$PATH" MOCK_SWIFT_LOG="$root/swift.log" \
    MOCK_OPEN_LOG="$root/open.log" MOCK_STATUS=0 MOCK_SET_STATUS=0 \
    MOCK_TTY=no MOCK_OPEN_STATUS=0 \
    "$root/home/.local/bin/browsify-setup.sh" >"$root/output" 2>&1 || return 1
  [ "$(cat "$root/swift.log")" = status ] || fail 'symlink invocation did not run status'
}

run_test() {
  local label=$1
  shift
  printf 'test: %s ... ' "$label"
  if "$@"; then passed=$((passed + 1)); printf 'ok\n';
  else failed=$((failed + 1)); printf 'FAIL\n'; fi
}

run_test 'current default is idempotent' test_already_default_is_idempotent
run_test 'missing app opens Store only interactively' test_missing_app_opens_store_only_interactively
run_test 'installed app requests default interactively' test_installed_app_sets_default_interactively
run_test 'noninteractive run leaves default alone' test_noninteractive_run_does_not_set_default
run_test 'consent failure reports manual fallback' test_consent_failure_reports_manual_fallback
run_test 'status and Store failures are graceful' test_status_and_store_errors_are_graceful
run_test 'symlink finds Swift source' test_symlink_finds_swift_source

printf '\n%d passed, %d failed\n' "$passed" "$failed"
[ "$failed" -eq 0 ]
