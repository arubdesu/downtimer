#!/bin/bash
# Every check, all at once, reported in a fixed order.
#
# The gates run from one venv whose tools are pinned in dev-requirements.txt; the Python suite
# itself is stdlib unittest and the Swift suite is XCTest from the toolchain. The venv is the
# repository's `.venv`, or DOWNTIMER_VENV, and the first gate fails when its tools are not the
# pinned versions: an unpinned type checker is how one tree passed here and showed 12 warnings
# to a reviewer on a newer release.
#
# The Python suite and the documentation audit run under managed_python3 alone, the only
# interpreter the daemon runs under: dependencies.py floors it at minimum_version (3.14.5), and the
# app's defaultPythonPath names it. /usr/bin/python3 is never the runtime, so it is not a gate, and
# code here may use syntax 3.9 cannot parse. docs/decisions.md records the trade under *The suite
# runs under managed_python3 alone*.
#
# Every gate starts at once and writes to its own log; the logs print afterwards in the order
# below, so nothing interleaves and the report reads the same however the race finished. The run
# takes as long as the slowest gate - the Python suite - instead of every gate added together.
# The gates share nothing: each linter keeps its own cache directory, and every test builds its
# fixtures under its own temp directory.
set -uo pipefail

# A missing tool is a failed gate, not a passed one. A branch that printed "skipped" without
# setting FAILED would let a machine without ruff - or without Swift, or without managed_python3 -
# print "all checks passed" having run less than the contract. There is no
# exception: every tool here, ty included, fails the run when absent.

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${DOWNTIMER_VENV:-${REPO_ROOT}/.venv}"
VENV="${VENV_DIR}/bin"
MANAGED_PYTHON="/usr/local/bin/managed_python3"
# Suite workers. The suite is mostly launching git, and this Mac launches at most about 120
# processes a second, `/usr/bin/true` included, so workers past the launch rate only queue. 6 was
# measured beside a second interpreter's run and is kept, unmeasured alone; docs/EFFICIENCY.md
# has the numbers.
UNITTEST_JOBS="${UNITTEST_JOBS:-6}"
FAILED=0

note() { printf '    %s\n' "$1"; }

# Named for what it runs. It used to say "lint + format check" and run only the lint, which is
# the kind of label that makes "all checks passed" and "the prescribed checks passed" quietly
# different sentences.
#
# `ruff format --check` as well as the lint, because the pre-commit chain's ruff-format hook
# runs it at commit time: without it here, a file edited outside the chain passes this gate and
# fails the next commit that touches it. pylint and flake8 are not gates: ruff covers flake8's
# rules and pylint's error class through PLE, and mypy and ty catch the inference errors the
# rest of that class reports, a name possibly used before assignment included.
gate_ruff() {
    [ -x "${VENV}/ruff" ] || { note "ruff is not in ${VENV} - a required gate cannot be skipped"; return 1; }
    local targets=("${REPO_ROOT}/daemon" "${REPO_ROOT}/sidecar" "${REPO_ROOT}/tests" "${REPO_ROOT}/osquery-extensions" "${REPO_ROOT}/tools")
    "${VENV}/ruff" check "${targets[@]}" || return 1
    "${VENV}/ruff" format --check "${targets[@]}"
}

# A gate beside mypy --strict, not under it: it has caught what mypy passed - a `sorted` key
# declared over `Dict[str, Any]` and handed TypedDicts, which mypy accepted because the call
# sat inside a `Dict[str, Any]` value. Imports that are the environment rather than the code
# are named in `ty.toml`, so anything it prints is about the code.
#
# daemon, tests and tools, because the pre-commit hook runs `ty check` on whichever of those a
# commit touches: a gate narrower than the hook passes a tree the next commit then fails. ty is
# pre-1.0 and its rules change between releases, which is why its version is pinned in
# dev-requirements.txt and checked by the first gate.
#
# --project, because ty finds its project from the working directory: run from anywhere but the
# repository root it reads no `ty.toml`, resolves none of the daemon's sibling imports, and the
# Unknown types those leave hide the diagnostics that matter.
# Every pin in dev-requirements.txt, read back from the venv's own package metadata, so a tool
# that is present but at another version fails here with both versions named rather than as a
# lint result nobody else can reproduce.
gate_pins() {
    [ -x "${VENV}/python" ] || { note "no venv at ${VENV_DIR}; create it from dev-requirements.txt, or set DOWNTIMER_VENV"; return 1; }
    "${VENV}/python" - "${REPO_ROOT}/dev-requirements.txt" <<'PINS'
import importlib.metadata
import sys

wrong = []
with open(sys.argv[1]) as handle:
    for line in handle:
        requirement = line.split("#", 1)[0].strip()
        if not requirement:
            continue
        name, wanted = requirement.split("==")
        try:
            found = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            found = "not installed"
        if found != wanted:
            wrong.append("{} {} (pinned {})".format(name, found, wanted))
if wrong:
    print("    venv does not match dev-requirements.txt: " + "; ".join(wrong))
    sys.exit(1)
PINS
}

gate_ty() {
    [ -x "${VENV}/ty" ] || { note "${VENV}/ty not present"; return 1; }
    # --python, so third-party imports (pyobjc, Markdown) resolve from this venv rather than
    # from whichever environment ty finds first.
    "${VENV}/ty" check --project "${REPO_ROOT}" --python "${VENV_DIR}" \
        "${REPO_ROOT}/daemon" "${REPO_ROOT}/sidecar" "${REPO_ROOT}/tests" "${REPO_ROOT}/tools"
}

# Two invocations, one after the other because they share `.mypy_cache`. --python-version is the
# managed_python3 minimum, not the venv's interpreter, which may be newer. The daemon and tools
# are held to --strict. The tests are held to what the pre-commit mypy hook runs on them - its
# own args, `--ignore-missing-imports --scripts-are-modules`, with no --strict - so the hook
# and this gate cannot disagree about a test file. MYPYPATH resolves the daemon and tool
# modules the tests import, the way the hook does when a commit includes them; without it each
# of those imports is Any and a fixture missing a TypedDict key passes unseen. Both add
# `possibly-undefined`, pylint's E0606, the one mistake ruff, mypy's defaults and ty all missed.
gate_mypy() {
    [ -x "${VENV}/mypy" ] || { note "mypy is not in ${VENV} - a required gate cannot be skipped"; return 1; }
    "${VENV}/mypy" --strict --python-version 3.14 --ignore-missing-imports \
        --enable-error-code possibly-undefined "${REPO_ROOT}/daemon" "${REPO_ROOT}/sidecar" \
        "${REPO_ROOT}/tools" || return 1
    MYPYPATH="${REPO_ROOT}/daemon:${REPO_ROOT}/sidecar:${REPO_ROOT}/tests:${REPO_ROOT}/tools" "${VENV}/mypy" \
        --python-version 3.14 --ignore-missing-imports --scripts-are-modules \
        --enable-error-code possibly-undefined "${REPO_ROOT}/tests"
}

# host_guard is unittest with two additions: a child process the suite has not declared fails
# the run, so a test cannot pass by asking this Mac instead of a fixture; and `--jobs` spreads
# the test classes over guarded workers, a refusal in any of which still fails the run.
gate_unittest() {
    [ -x "${MANAGED_PYTHON}" ] || { note "${MANAGED_PYTHON} is not installed - the daemon runs under nothing else"; return 1; }
    note "$("${MANAGED_PYTHON}" -V 2>&1)"
    PYTHONPATH="${REPO_ROOT}/daemon:${REPO_ROOT}/tests" "${MANAGED_PYTHON}" \
        -m host_guard --jobs "${UNITTEST_JOBS}" \
        discover -s "${REPO_ROOT}/tests" -t "${REPO_ROOT}/tests" -q
}

# Gated on the interpreter it actually runs; the tools it starts run under the same one.
gate_docs() {
    [ -x "${MANAGED_PYTHON}" ] || { note "${MANAGED_PYTHON} is not there to run the documentation audit"; return 1; }
    "${MANAGED_PYTHON}" "${REPO_ROOT}/tools/docs_audit.py"
}

gate_swift() {
    command -v swift >/dev/null 2>&1 || { note "no swift toolchain - half the app is unverified without it"; return 1; }
    # Captured once: piping straight into grep would report grep's status, not the suite's.
    local swift_log status
    swift_log="$(mktemp)"
    # Every warning is an error, here and in build.sh's release build. Tools version 5.9 has no
    # setting for it, so it is the compiler flag, which -Xswiftc hands to every target SwiftPM
    # compiles. Package.swift has no package dependencies, so that is only this package's own
    # targets; tests/test_swift_warnings.py fails if one is added without revisiting this.
    swift test --package-path "${REPO_ROOT}/app" -Xswiftc -warnings-as-errors >"${swift_log}" 2>&1
    status=$?
    if [ "${status}" -eq 0 ]; then
        grep -E "Executed [0-9]+ tests" "${swift_log}" | tail -1 | sed 's/^/    /'
    else
        grep -E "error:|failed" "${swift_log}" | head -5 | sed 's/^/    /'
    fi
    rm -f "${swift_log}"
    return "${status}"
}

# The latest redirect's Worker logic, under node's own test runner with no dependencies, as
# 7bridge's web/test runs. node is not installed for this: the gate uses the one on PATH, and
# fails without it like every other missing tool.
gate_worker() {
    command -v node >/dev/null 2>&1 || { note "no node on PATH - the latest redirect is unverified without it"; return 1; }
    note "node $(node --version)"
    (cd "${REPO_ROOT}/workers/latest-redirect" && node --test test/)
}

# The report order, and each gate's heading. Parallel arrays rather than an associative one,
# because macOS ships bash 3.2.
GATES=(pins ruff ty mypy unittest docs swift worker)
TITLES=(
    "tool versions (dev-requirements.txt)"
    "ruff (check: lint, line length, pycodestyle; format --check)"
    "ty (type check: daemon, sidecar, tests, tools)"
    "mypy (--strict: daemon, sidecar, tools; the hook's args: tests)"
    "python unittest — ${MANAGED_PYTHON}"
    "docs audit"
    "swift test"
    "worker (node --test)"
)

GATE_LOGS="$(mktemp -d "${TMPDIR:-/tmp}/downtimer-gates.XXXXXX")"
trap 'rm -rf "${GATE_LOGS}"' EXIT
gate_pids=()
for gate in "${GATES[@]}"; do
    "gate_${gate}" >"${GATE_LOGS}/${gate}.log" 2>&1 &
    gate_pids+=("$!")
done
for index in "${!GATES[@]}"; do
    # `wait <pid>` returns that gate's own status, which is the only thing that decides it.
    if wait "${gate_pids[${index}]}"; then gate_status=0; else gate_status=1; fi
    printf '\n=== %s\n' "${TITLES[${index}]}"
    cat "${GATE_LOGS}/${GATES[${index}]}.log"
    if [ "${gate_status}" -ne 0 ]; then
        printf '    FAILED: %s\n' "${TITLES[${index}]}"
        FAILED=1
    fi
done

printf '\n'
if [ "${FAILED}" -eq 0 ]; then
    echo "all required checks passed"
else
    echo "one or more checks FAILED"
fi
exit "${FAILED}"
