#!/usr/bin/env bash
# Runs the suites in throwaway containers, one per system, against the files of this checkout: as a user, then those of
# the service of root as root with the capabilities the service has.
# Usage: tests/run.sh [SYSTEM...] [-- SUITE ARGUMENTS]   SYSTEM: 22.04 24.04 26.04 debian-12 debian-13 (default all)
#        tests/run.sh --image SYSTEM   builds the image of a system where there is none, and prints its name
# A suite argument picks tests, as unittest takes them: tests/run.sh 24.04 -- test_switch.Rotation
set -u
TESTS=$(dirname "$(readlink -f "$0")")
ROOT=$(dirname "$TESTS")
declare -A BASES=([22.04]=ubuntu:22.04 [24.04]=ubuntu:24.04 [26.04]=ubuntu:26.04 [debian-12]=debian:12
                  [debian-13]=debian:13)

# A Dockerfile that changed has images of its own.
image_of() {
    local image
    image=agy-switch-tests:$1-$(sha256sum "$TESTS/docker/Dockerfile" | cut -c1-8)
    docker image inspect "$image" >/dev/null 2>&1 \
        || docker build -q --build-arg "BASE=${BASES[$1]}" -t "$image" "$TESTS/docker" >/dev/null || return 1
    printf '%s\n' "$image"
}

if [ "${1:-}" = "--image" ]; then
    [ -n "${BASES[${2:-}]:-}" ] || { printf 'No system %s\n' "${2:-}" >&2; exit 2; }
    image_of "$2"
    exit
fi
systems=()
while [ $# -gt 0 ] && [ "$1" != "--" ]; do
    systems+=("$1")
    shift
done
[ "${1:-}" = "--" ] && shift
[ ${#systems[@]} -gt 0 ] || systems=(22.04 24.04 26.04 debian-12 debian-13)
failed=()
for system in "${systems[@]}"; do
    if [ -z "${BASES[$system]:-}" ]; then
        printf 'No system %s\n' "$system" >&2
        exit 2
    fi
    image=$(image_of "$system") || { failed+=("$system"); continue; }
    printf '== %s\n' "$system"
    real=()
    [ -n "${AGY_REAL:-}" ] && real=(-v "$(readlink -f "$AGY_REAL"):/usr/local/bin/agy-real:ro")
    if ! docker run --rm -v "$ROOT:/src:ro" -e PYTHONDONTWRITEBYTECODE=1 "${real[@]}" \
        -e "AGY_SWITCH_NETWORK_TESTS=${AGY_SWITCH_NETWORK_TESTS:-}" "$image" \
        bash -c 'cp -r /src /home/tester/agy-switch && cd /home/tester/agy-switch/tests && python3 -m unittest "$@"' \
        run "${@:-discover}"; then
        failed+=("$system")
    fi
    roots=()
    for suite in "${@:-test_remote_keys}"; do
        case $suite in test_remote_keys*) roots+=("$suite") ;; esac
    done
    [ ${#roots[@]} -gt 0 ] || continue
    printf '== %s, as root\n' "$system"
    if ! docker run --rm --user root --cap-add SYS_ADMIN --cap-add SYS_PTRACE -v "$ROOT:/src:ro" \
        -e PYTHONDONTWRITEBYTECODE=1 "$image" \
        bash -c 'cp -r /src /tmp/agy-switch && cd /tmp/agy-switch/tests && python3 -m unittest "$@"' \
        run "${roots[@]}"; then
        failed+=("$system as root")
    fi
done
if [ ${#failed[@]} -gt 0 ]; then
    printf 'FAILED on %s\n' "${failed[*]}"
    exit 1
fi
printf 'PASSED on %s\n' "${systems[*]}"
