#!/usr/bin/env bash
# Runs the suites in throwaway containers, one per system, against the files of this checkout.
# Usage: tests/run.sh [SYSTEM...] [-- SUITE ARGUMENTS]   SYSTEM: 22.04 24.04 26.04 debian-12 debian-13 (default all)
# A suite argument picks tests, as unittest takes them: tests/run.sh 24.04 -- test_switch.Rotation
set -u
TESTS=$(dirname "$(readlink -f "$0")")
ROOT=$(dirname "$TESTS")
declare -A BASES=([22.04]=ubuntu:22.04 [24.04]=ubuntu:24.04 [26.04]=ubuntu:26.04 [debian-12]=debian:12
                  [debian-13]=debian:13)
systems=()
while [ $# -gt 0 ] && [ "$1" != "--" ]; do
    systems+=("$1")
    shift
done
[ "${1:-}" = "--" ] && shift
[ ${#systems[@]} -gt 0 ] || systems=(22.04 24.04 26.04 debian-12 debian-13)
failed=()
for system in "${systems[@]}"; do
    base=${BASES[$system]:-}
    if [ -z "$base" ]; then
        printf 'No system %s\n' "$system" >&2
        exit 2
    fi
    image=agy-switch-tests:$system
    if ! docker image inspect "$image" >/dev/null 2>&1; then
        docker build -q --build-arg "BASE=$base" -t "$image" "$TESTS/docker" >/dev/null || { failed+=("$system"); continue; }
    fi
    printf '== %s\n' "$system"
    real=()
    [ -n "${AGY_REAL:-}" ] && real=(-v "$(readlink -f "$AGY_REAL"):/usr/local/bin/agy-real:ro")
    if ! docker run --rm -v "$ROOT:/src:ro" -e PYTHONDONTWRITEBYTECODE=1 "${real[@]}" \
        -e "AGY_SWITCH_NETWORK_TESTS=${AGY_SWITCH_NETWORK_TESTS:-}" "$image" \
        bash -c 'cp -r /src /home/tester/agy-switch && cd /home/tester/agy-switch/tests && python3 -m unittest "$@"' \
        run "${@:-discover}"; then
        failed+=("$system")
    fi
done
if [ ${#failed[@]} -gt 0 ]; then
    printf 'FAILED on %s\n' "${failed[*]}"
    exit 1
fi
printf 'PASSED on %s\n' "${systems[*]}"
