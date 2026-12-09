#!/usr/bin/env bash
# Installs agy-switch for this user, or updates it in place: the command in ~/.local/bin, its files in
# ~/.local/share/agy-switch, the bash completion, and two systemd user timers. It copies only what differs, and
# never touches the accounts kept in ~/.agy-accounts nor agy's own files.
#
# Usage: ./install.sh [--no-packages] [--check] [--remove]
#   --no-packages  install no system package (agy-switch needs python3 only, which it never installs)
#   --check        say what differs from this checkout, change nothing
#   --remove       remove what the install put in place; the accounts stay in ~/.agy-accounts
set -eu
ROOT=$(dirname "$(readlink -f "$0")")
SHARE=$HOME/.local/share/agy-switch
BIN=$HOME/.local/bin
COMPLETION=$HOME/.local/share/bash-completion/completions
UNITS=$HOME/.config/systemd/user
check=0
remove=0
for option in "$@"; do
    case $option in
        --no-packages) ;;
        --check) check=1 ;;
        --remove) remove=1 ;;
        -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) printf 'install.sh: no option %s\n' "$option" >&2; exit 2 ;;
    esac
done

if ! command -v python3 >/dev/null 2>&1; then
    printf 'install.sh: agy-switch needs python3 (3.8 or newer).\n' >&2
    exit 1
fi

systemd_user() {
    command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1
}

# The commit this checkout is at, -dirty when it has changes; an archive without .git keeps it in version.
version_of() {
    local commit
    if [ -d "$ROOT/.git" ] && commit=$(git -C "$ROOT" rev-parse --verify --quiet HEAD 2>/dev/null); then
        if [ -n "$(git -C "$ROOT" status --porcelain --untracked-files=no 2>/dev/null)" ]; then
            commit+=-dirty
        fi
        printf '%s\n' "$commit"
    elif [ -f "$ROOT/version" ]; then
        head -n 1 "$ROOT/version"
    else
        printf 'unknown\n'
    fi
}

# What goes where: source, destination, mode.
manifest() {
    local file
    for file in "$ROOT"/agy_switch/*.py; do
        printf '%s\t%s\t644\n' "$file" "$SHARE/agy_switch/$(basename "$file")"
    done
    printf '%s\t%s\t755\n' "$ROOT/bin/agy-switch" "$SHARE/bin/agy-switch"
    printf '%s\t%s\t644\n' "$ROOT/share/completion.bash" "$COMPLETION/agy-switch"
    for file in "$ROOT"/share/systemd/*; do
        printf '%s\t%s\t644\n' "$file" "$UNITS/$(basename "$file")"
    done
}

VERSION_FILE=$(mktemp)
trap 'rm -f "$VERSION_FILE"' EXIT
version_of > "$VERSION_FILE"

if [ "$remove" = 1 ]; then
    if systemd_user; then
        systemctl --user disable --now agy-switch-watch.timer agy-switch-refresh.timer >/dev/null 2>&1 || true
    fi
    manifest | while IFS=$'\t' read -r _source destination _mode; do
        [ -e "$destination" ] && rm -f -- "$destination"
    done
    [ -L "$BIN/agy-switch" ] && rm -f -- "$BIN/agy-switch"
    rm -f -- "$SHARE/version"
    rmdir "$SHARE/agy_switch" "$SHARE/bin" "$SHARE" 2>/dev/null || true
    systemd_user && systemctl --user daemon-reload >/dev/null 2>&1 || true
    printf 'agy-switch is removed. The accounts stay in %s.\n' "${AGY_SWITCH_HOME:-$HOME/.agy-accounts}"
    exit 0
fi

differs=0
changed_units=0
while IFS=$'\t' read -r source destination mode; do
    if [ -f "$destination" ] && cmp -s "$source" "$destination"; then
        continue
    fi
    differs=1
    if [ "$check" = 1 ]; then
        printf 'differs: %s\n' "$destination"
        continue
    fi
    mkdir -p "$(dirname "$destination")"
    install -m "$mode" "$source" "$destination.new"
    mv -f "$destination.new" "$destination"
    case $destination in "$UNITS"/*) changed_units=1 ;; esac
done < <(manifest)
if ! { [ -f "$SHARE/version" ] && cmp -s "$VERSION_FILE" "$SHARE/version"; }; then
    differs=1
    if [ "$check" = 1 ]; then
        printf 'differs: %s\n' "$SHARE/version"
    else
        install -m 644 "$VERSION_FILE" "$SHARE/version"
    fi
fi
if [ "$(readlink "$BIN/agy-switch" 2>/dev/null)" != "$SHARE/bin/agy-switch" ]; then
    differs=1
    if [ "$check" = 1 ]; then
        printf 'differs: %s\n' "$BIN/agy-switch"
    else
        mkdir -p "$BIN"
        ln -sfn "$SHARE/bin/agy-switch" "$BIN/agy-switch"
    fi
fi
if [ "$check" = 1 ]; then
    [ "$differs" = 0 ] && printf 'agy-switch is installed as this checkout has it.\n'
    exit "$differs"
fi
if systemd_user; then
    [ "$changed_units" = 1 ] && systemctl --user daemon-reload
    systemctl --user is-enabled --quiet agy-switch-refresh.timer 2>/dev/null \
        || systemctl --user enable --now agy-switch-refresh.timer >/dev/null 2>&1 || true
fi
if [ "$differs" = 1 ]; then
    printf 'agy-switch %s is installed. Run agy-switch to see the accounts.\n' "$(cat "$VERSION_FILE")"
    case ":$PATH:" in *":$BIN:"*) ;; *) printf 'Add %s to your PATH to run it by its name.\n' "$BIN" ;; esac
fi
