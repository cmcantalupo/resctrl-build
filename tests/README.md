# Integration evidence policy

Test what the out-of-tree integration can break, not unchanged Linux
algorithms. Unit fixtures and builds do not replace kernel and runtime
qualification. This page sets what a test result must show to count as
evidence. [Testing](../docs/testing.md) explains how to run the tests, and
[CI and releases](../docs/ci.md) what CI runs.

## Unprivileged gate

`make test` compiles local adapter fixtures and checks source and patch
boundaries, runner verdicts, capability dispatch and ownership bookkeeping.
Filesystem, process and privileged operations in live-runner fixtures are
mocked. [check-pmt-fallback.py](check-pmt-fallback.py) checks the local
fallback mappings. CI runs both when a change selects unit tests (see
[Which checks a change selects](../docs/ci.md#which-checks-a-change-selects)).
CI never runs the live entry points, loads a module or installs a host
kernel.

[access.sh](access.sh) is one of those live entry points. It loads the module
and tests, as an account without sudo rights, that writes, mounts, module
loading and debugfs are denied, that readable files show no kernel address,
and that the production defaults hold. A PASS counts as access evidence only
for the module and mount that the run records, and a SKIP is not a PASS.

## Source identity

Synchronization validates a staged tree before publishing upstream sources and
manifest-copied compatibility headers. The local state records the selected
baseline/revisions, patch ordering, all sync-input hashes and generated-file
hashes. Directory-sourced kernfs records content hashes as well as its path.
Interrupted or failed attempts block builds until a successful resync, while
preserving previous files for ordinary failures. Publication across multiple
paths is not power-loss atomic; the validity marker is published last.

Ordinary make holds a shared source lock until its kernel build exits. Direct
Kbuild checks validity at parse time only; use ordinary make, or hold the same
shared flock around the entire direct invocation, to exclude concurrent sync.
The gate deliberately works without the original source repository/directory.
It does not certify target ABI compatibility or defend against malicious local
writers. Keep kernel build/configuration, compiler and runtime evidence too.

## Live requirements and verdicts

Use a reserved, disposable host with recovery access and explicit authorization.

| Setting | Effect |
|---|---|
| Default feature suite | Detect allocation and monitoring resources; run applicable generic group/task checks. Absence of AET is an explicit optional SKIP. Advertised but malformed resources fail. |
| `REQUIRE_AET=1` | The module phase must advertise valid AET and pass counter liveness. The old host baseline need not implement AET. |
| `SELFTEST_EXCEPTIONS` | Optional path to a reviewed, exact-scope historical waiver described below. No default waivers exist. |

[pytests/test_features.py](pytests/test_features.py) run on its own takes `--require-aet` for the same requirement.
The AET OS-matrix target sets `REQUIRE_AET=1`. Other target requirements must be
chosen explicitly; do not infer them from a skipped result.

Conformance requires at least one actual PASS from both the module selftests
and feature suite. A skipped/waived-only suite is insufficient. Host PASSes must
remain PASSes; module improvements over host failures or SKIPs are allowed.
Each required feature must occur exactly once with PASS in the completed JSON.
Malformed reports, runner failures and missing reports always fail.

The runners share a host reservation, refuse a preloaded module (under any
`RESCTRL_MODNAME`), preserve host mount options, and release only their own
module/mount. A final PASS requires cleanup and restoration. A cleanup failure
retains the reservation for recovery.
Before removing a stale reservation, inspect mounts, loaded modules and surviving
test processes and restore the host deliberately. The reservation coordinates
these scripts only: unrelated administrators can still interfere. Signals and
power loss can interrupt any kernel operation, so recovery access remains vital.

Matrix runs take scripts from the row's saved build source, not the development
checkout at execution time. Rebuild old rows lacking the shared runner helper.

## Historical selftest exceptions

New selftests contain the iMC-name fix. MBM/MBA failures therefore fail by default;
live requalification and upstream submission remain open.
No example waiver with production values is shipped or enabled automatically.

A version-1 exception JSON must contain exactly these fields:

| Field | Required value |
|---|---|
| `schema_version` | Integer `1` |
| `kernel` | Exact running kernel release |
| `selftests_sha256` | Full lowercase SHA-256 of the executed selftest binary |
| `module_sha256` | Full lowercase SHA-256 of the module under test |
| `expires` | `YYYY-MM-DD`; valid through that local calendar date |
| `reason` | Nonempty explanation of why this exact historical case is waived |
| `issue` | Canonical HTTPS GitHub issue URL tracking resolution |
| `tests` | Nonempty unique list of exact `MBM: test` and/or `MBA: test` names |

Unknown/duplicate keys, wildcard names, missing scope, expired policy and changed
artifacts are rejected. Accepted scope, issue, reason and expiry appear in the
verdict. Waivers apply only to the module phase and do not override a lost host
PASS, malformed output, unexpected exit code or missing actual PASSes. Keep the
policy with the test artifacts; do not change expiry merely to turn CI green.

For deliberate offline replay, [pytests/check_results.py](pytests/check_results.py) accepts `--exceptions`,
`--selftests-binary`, `--module` and `--kernel`. Runtime conformance obtains the
kernel locally and resolves binary paths before execution. Retire the waiver
when its fix is qualified; historical published results remain historical.
