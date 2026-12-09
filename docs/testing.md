# Testing

This page explains how to run resctrl-build's tests. The
[evidence policy](../tests/README.md) sets what a result must show, and
[CI and releases](ci.md) describes what CI runs automatically.

| Tests | Needs | Covers |
|---|---|---|
| [Unit tests](#unit-tests) | A Linux host with Python 3, GCC and make; no privileges | Source synchronization and patches, compat code with mocked kernel APIs, packaging, Dockerfiles, the matrix build, CI planning, test-runner verdicts |
| [Fuzzing](#fuzzing) | Clang with libFuzzer, and LLVM's coverage tools; no privileges | The PCI DVSEC walk and the task map, with mocked kernel APIs |
| [Live tests](#live-tests) | A disposable target with the module, passwordless sudo | Load, mount, layout, task moves, the kernel's resctrl selftests and a behavioural suite, compared with the kernel's resctrl |
| [Distribution kernel matrix](#distribution-kernel-matrix) | Docker with BuildKit (buildx), a Linux checkout, and a test host that can boot other kernels | The module built against each distribution's kernel and tested on hardware |

> **Live tests are disruptive.** They load and unload modules, change the
> resctrl mount and move tasks; the matrix also installs kernels and
> reboots. A kernel oops reboots any host that has
> `kernel.panic_on_oops=1`. Use a reserved machine with recovery access that
> you can afford to lose for a few minutes, with its owner's approval.

## Unit tests

```sh
make test                            # all of tests/unit; test-source-sync is an alias
python3 tests/check-pmt-fallback.py  # the PCI fallback's GUID table and lookup
```

Neither loads a module or needs the generated sources. Many tests compile the
real `compat/` code into userspace harnesses against mocked kernel APIs. Run
one file with, for example:

```sh
python3 -m unittest discover -s tests/unit -p test_pmt_cleanup.py -v
```

These tests check the integration: what the compat code, transformations,
patches, packaging and runners can break. They do not test unchanged upstream
resctrl algorithms.

## Fuzzing

[tests/fuzz/](../tests/fuzz/) has libFuzzer targets for the PCI DVSEC walk
of `compat/pmt_dvsec.c` and the task map of `compat/sched.c`, compiled into
userspace against mocked kernel APIs like the unit tests. Its README shows
how to build and run them and measure their coverage. `make test` replays
their seeds and saved regression inputs without libFuzzer.

## Live tests

Run them on the target, as a user with passwordless sudo, with a module
built for the running kernel.

### Smoke test

```sh
tests/smoke.sh <module.ko> [insmod args, e.g. rdt=perf]
```

It loads the module and mounts it, compares the layout with the kernel's
resctrl when that was mounted, moves tasks and checks `IA32_PQR_ASSOC`
against the group IDs, moves 1001 threads into a group and runs 2000
fork/exit cycles in it, then unloads. If the kernel's resctrl was mounted, the
test unmounts it first and mounts it again afterwards if the module unloaded
cleanly.

### Access test

```sh
tests/access.sh --user <name> [--buildinfo <file>] [<module.ko> | <module-name>]
```

It checks that the module does not widen access to resctrl, and that the
production defaults hold. `<name>` must be an account that has no sudo rights
(the script refuses one that has) and exists only for this test; create it
only on a reserved host. The script loads the module with no parameters (a
`.ko` with `insmod`, else the installed module with `modprobe`, by default
`resctrl_compat`), mounts it with no options, and unloads it at the end. As in
the smoke test, it unmounts the kernel's resctrl first and mounts it again
afterwards. Run it against the installed default package to test what users
get.

Each case prints `PASS`, `FAIL` or `SKIP` with the reason, and any `FAIL`
makes the exit status nonzero. The cases are the validation plan's V-01 to
V-05 and V-16:

| Case | What it checks |
|---|---|
| V-01 | The user's write of `0` is denied (`EACCES` or `EPERM`) on every file under the mount that root can write |
| V-02 | The user can't `mkdir` a group, mount resctrl (in the initial and in a user namespace, or with `-o bogus`), `insmod` or unload (`rmmod --force`) the module, write the `rdt` parameter, or list debugfs and the trace events |
| V-03 | A user who owns a group's `tasks` can move their own task, but not root's. The write fails, and `info/last_cmd_status` says "No permission to move task" |
| V-04 | No kernel address in any file the user can read, with the default mount and with `-o debug`, or in the module's kernel log lines (x86-64 pointers with 4-level or 5-level paging). The default mount shows no file that the kernel's resctrl lacks, when the kernel's was mounted without `cdp` or `cdpl2` |
| V-05 | As root and as the user, an empty write, one longer than a page, a NUL byte, an invalid value and one at an odd offset. The user's writes are all denied. Root's invalid writes fail, and `last_cmd_status` says why when the write ends in a newline. `mount -o bogus` is rejected |
| V-16 | `rdt` is empty, the mount has no options, the `debugfs` directory is empty, the trace events are off, and the package's `BUILDINFO` has `FORCE_TASK_MAP=0`, `FORCE_PMT_DVSEC=0` and no explicit kernfs revision (`KERNFS_SOURCE` isn't `git <rev>`). `BUILDINFO` is the one under `/usr/share/doc` that matches the running kernel, or `--buildinfo` |

Each group of cases also checks that the kernel log gets no warning, oops or
sanitizer report, and so does the whole run, including the unload. Run it on a
KASAN kernel when possible. The cases that depend on debugfs, tracefs, user
namespaces, a package's `BUILDINFO`, a module file that the user can read, or
a kernel log that is readable and still holds the run's markers are skipped,
with the reason, where the host lacks them. A relative `<module.ko>` is
resolved before the script changes directory.

### Conformance test

```sh
tests/build-selftests.sh <linux-checkout> <rev> <out-dir>   # once
tests/conformance.sh <module.ko> <out-dir>/resctrl_tests [insmod args]
```

`build-selftests.sh` builds the kernel's resctrl selftests statically, with
a filesystem-type adapter and the [iMC name fix](../tests/selftests-imc.patch),
so the binary runs on hosts without a compiler. `conformance.sh` then runs the
same suites against the kernel's resctrl and against the module, and compares
them test by test:

- the kernel's resctrl selftests;
- a normalized filesystem tree comparison and a behavioural suite from
  `tests/pytests/` (or the directory in `PYTESTS`).

It passes when the module's results are complete, contain actual PASSes and
no failures, and keep every tree entry and PASS of the kernel's resctrl.
Improvements over the kernel's failures or SKIPs are allowed, and so are the
upstream ABI entries that older kernels lack (AET, `mbm_assign_mode`). The
kernel's own failures are reported but do not fail the run. On a kernel
without a resctrl of its own, it tests the module alone. If resctrl stays
busy after a suite, it records the holders (`fuser`, `lsof`) before failing.

| Setting | Effect |
|---|---|
| default | Generic allocation and monitoring checks. Missing AET is an optional SKIP; advertised but malformed capabilities fail. |
| `REQUIRE_AET=1` | The module must advertise working AET (not the kernel's resctrl, which may predate it). The AET distribution matrix sets it. |
| `SELFTEST_EXCEPTIONS=<file>` | A narrowly scoped, expiring waiver for a historical selftest failure; see the [evidence policy](../tests/README.md#historical-selftest-exceptions). There are no default waivers. |
| `OUT=<dir>` | Where results go (default `/tmp/resctrl-build-conformance`) |

### Host safety

Both runners reserve the host with an exclusive directory under `/run`, and
refuse to start if a resctrl-build module is already loaded (under any
`RESCTRL_MODNAME`, which would pass for the kernel's resctrl) or if the
baseline mount is unsafe. They save the host's mount options, clean up only
what they created, and report PASS only after cleanup and restoration
succeeded. A failed cleanup leaves the reservation in place for recovery: do
not remove it blindly. The reservation coordinates these runners only, not
other administrators, so still reserve the machine.

## Distribution kernel matrix

[tests/os-matrix/](../tests/os-matrix/) builds the module against each
distribution's current kernel packages and tests it on an Ubuntu 26.04 AET
host, booting each kernel in turn.

```sh
tests/os-matrix/build.sh [-j <jobs>] [--build-only] [--only <labels>] <linux> <out-dir>
tests/os-matrix/run-target.sh [--keep] <host> <out-dir> <label>...
```

- `build.sh` builds, for each row, the `test-host` target of its
  [Dockerfile](../docker/README.md) with BuildKit (`docker buildx build
  --no-cache`): the module against the distribution's current kernel, that
  kernel's packages and their unpacked files. It repacks kernel and module
  as `.deb` files for the test host, and builds the static selftests once
  from `<linux>`, a Linux checkout with tags. `--build-only` builds the
  `module` target only, without `.deb` files or selftests. Native packages
  come only from the Dockerfiles (see [Packages](packages.md)). `--list`
  prints the rows.
  As in every Dockerfile build, each row takes kernfs from its kernel's own
  source with [scripts/fetch-kernfs.sh](../scripts/fetch-kernfs.sh), which
  downloads that source on each run, and fetches the upstream resctrl files
  itself from torvalds/linux on GitHub: `UPSTREAM_REV`, by default the
  Makefile's `LINUX_REV`. That must be a tag or a full commit hash that
  GitHub has, not a branch or an abbreviated hash, and `<linux>` must have
  it too. The build record names both (`KERNFS_SOURCE`,
  `UPSTREAM`). `<out-dir>` must be outside the checkout, which is the build
  context, or under its `out/`, which the context leaves out.
- `ROW_<label>_IMAGE` and `ROW_<label>_VERSION` set a row's `BASE_IMAGE`
  and `KVER`: a kernel release as `uname -r` prints it, or, on dnf, tdnf and
  zypper rows, the kernel package's version-release. `BUILD_JOBS`,
  `FORCE_TASK_MAP` and `FORCE_PMT_DVSEC` are passed as build arguments, and
  the proxy variables by name. So is the checkout's `git describe` as
  `RESCTRL_BUILD_REV`, which keeps the build record's revision from a linked
  worktree too. Rows build with the Dockerfile's toolchain and
  the Makefile's module name: for another kernfs revision or compiler, build
  on a host ([Building](building.md#variables)).
- The builds run on the current buildx builder, or on `BUILDX_BUILDER`;
  `build.sh` never prunes it. On a shared host, create a dedicated
  `docker-container` builder (its BuildKit pulls the images itself: give it
  the proxy variables as `env.<name>` driver options, as
  [tests/ci/build.sh](../tests/ci/build.sh) does), and remove it with
  `docker buildx rm` after the run: it keeps about 1 GB of cache per row.
  Such a builder cannot use local images, so a `ROW_<label>_IMAGE` that
  exists only locally needs the default `docker` builder.
- `run-target.sh` installs a row on the host, checks that the host can boot
  its kernel (`target.sh preflight`), boots it once, runs both live tests
  with the default `rdt=` and with `rdt=perf`, then boots back. The host
  needs passwordless sudo, UEFI and GRUB with `GRUB_DEFAULT=saved`.

Matrix runs use the test scripts saved with the row's build, not the
current checkout. The last results, with the problems they found and the
test-host lessons now encoded in `target.sh preflight`, are in
[OS matrix results](os-matrix-results.md).
