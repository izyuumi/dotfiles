#!/usr/bin/env bash

set -u

app_store_url='https://apps.apple.com/app/browsify/id6754360715?mt=12'

script_path=${BASH_SOURCE[0]}
while [ -L "$script_path" ]; do
  link_target=$(readlink "$script_path") || exit 1
  case "$link_target" in
    /*) script_path=$link_target ;;
    *) script_path="$(dirname "$script_path")/$link_target" ;;
  esac
done
repo=$(CDPATH='' cd -- "$(dirname -- "$script_path")/.." && pwd) || exit 1
swift_source="$repo/macos/browsify-default.swift"

warn() { printf '  ! %s\n' "$*" >&2; }
ok() { printf '  ok: %s\n' "$*"; }

manual_default() {
  warn 'Set Browsify in System Settings > Desktop & Dock > Default web browser, then re-run post-setup.sh.'
}

if [ "${1:-}" = --help ] || [ "${1:-}" = -h ]; then
  printf 'Usage: %s\nCheck Browsify and request default-browser setup when interactive.\n' "$0"
  exit 0
fi
if [ "$#" -ne 0 ]; then
  printf 'Usage: %s\n' "$0" >&2
  exit 2
fi

if ! command -v swift >/dev/null 2>&1; then
  warn 'Swift is unavailable; install Xcode Command Line Tools and re-run post-setup.sh.'
  warn "Install Browsify from $app_store_url if needed."
  manual_default
  exit 0
fi

status_output=$(swift "$swift_source" status 2>&1)
status=$?
case "$status" in
  0)
    ok "$status_output"
    exit 0
    ;;
  3)
    warn 'Browsify is not installed or not registered with Launch Services.'
    warn "Install it from the App Store: $app_store_url"
    if tty -s && command -v open >/dev/null 2>&1; then
      if open -b com.apple.AppStore "$app_store_url"; then
        ok 'Opened the Browsify App Store page; install it there, then re-run post-setup.sh.'
      else
        warn 'Could not open the App Store page; use the URL above.'
      fi
    fi
    exit 0
    ;;
  4)
    if ! tty -s; then
      warn 'Browsify is installed but is not the default browser; run post-setup.sh in a logged-in terminal.'
      manual_default
      exit 0
    fi
    printf 'Requesting Browsify as the default browser; approve the macOS prompt if shown.\n'
    if set_output=$(swift "$swift_source" set 2>&1); then
      ok "$set_output"
    else
      warn "Could not set Browsify as the default browser: $set_output"
      manual_default
    fi
    exit 0
    ;;
  *)
    warn "Could not check Browsify's default-browser status: $status_output"
    warn "Install Browsify from $app_store_url if needed."
    manual_default
    exit 0
    ;;
esac
