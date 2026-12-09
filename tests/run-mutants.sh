#!/usr/bin/env bash
# Runs tests/mutants.py in a throwaway container. Usage: tests/run-mutants.sh [SYSTEM] [-- MUTANTS ARGUMENTS]
set -u
TESTS=$(dirname "$(readlink -f "$0")")
ROOT=$(dirname "$TESTS")
system=24.04
if [ $# -gt 0 ] && [ "$1" != "--" ]; then
    system=$1
    shift
fi
[ "${1:-}" = "--" ] && shift
image=agy-switch-tests:$system
docker image inspect "$image" >/dev/null 2>&1 || "$TESTS/run.sh" "$system" -- test_switch.Envelope >/dev/null
exec docker run --rm -v "$ROOT:/src:ro" -e PYTHONDONTWRITEBYTECODE=1 "$image" \
    bash -c 'cp -r /src /home/tester/agy-switch && python3 /home/tester/agy-switch/tests/mutants.py "$@"' run "$@"
