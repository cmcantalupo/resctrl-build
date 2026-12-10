# Contributing to resctrl-build

resctrl-build is a project that builds upstream resctrl to run on unchanged
customer kernels. Keep changes small, reuse Linux mechanisms, and preserve the
consumer interface at `/sys/fs/resctrl`. Start with an existing issue where
possible; discuss changes to architecture or supported targets before
implementing them.

New to the code? Read [Design](docs/design.md) first, then
[Building](docs/building.md) and [Testing](docs/testing.md). The
[documentation index](docs/README.md) lists every page.

Everyone who takes part in the project follows the
[Code of Conduct](CODE_OF_CONDUCT.md). It sets out expected behavior and how
to report a problem.

## Issues and pull requests

Use the [issue chooser](https://github.com/intel/resctrl-build/issues/new/choose)
for a bug report, feature request or upstream-source bump. Include enough
information to reproduce a failure, but remove credentials and confidential
host or customer data from logs. Say when a requested measurement is unavailable;
do not load a module or reboot a shared host just to complete a report.

Open a pull request from a topic branch, linked to the issue. Use `Relates to`
for partial work and `Fixes` only when the issue's acceptance criteria are met.
Explain the integration failure being addressed, the implementation, validation
and remaining limits. Keep unrelated changes in separate PRs. Submit changes
through PRs rather than pushing directly to main.

Merging needs the required **Integration result** check to pass and, for
changes to the paths in [.github/CODEOWNERS](.github/CODEOWNERS), an approval
from a code owner other than the author. The rules are listed in
[Releasing](docs/releasing.md#repository-settings).

Dependabot proposes updates to the pinned GitHub Actions. Its pull requests
get no **Integration result**, because the planner rejects bot authors before
any code reaches the runner. A maintainer reviews the bot's diff (only commit
SHAs and their version comments may change), pushes the same commit to a
branch in this repository and opens the pull request as themselves. Base-image
digests are refreshed with `scripts/update-base-images.sh`.

Each commit needs a DCO `Signed-off-by` trailer, added with `git commit -s`.
Sign off only work you can certify under the
[Developer Certificate of Origin](https://developercertificate.org/).
Use your own configured Git identity; never add another person's sign-off on
their behalf. Preserve authorship and existing sign-off/review trailers when
carrying upstream patches. An upstream review is not approval of our integration.

## License

resctrl-build is licensed under the terms in [LICENSE](LICENSE). By
contributing to the project, you agree to the license and copyright terms
therein and release your contribution under these terms.

## Sign your work

Please use the sign-off line at the end of the patch. Your signature certifies
that you wrote the patch or otherwise have the right to pass it on as an open
source patch. The rules are pretty simple: if you can certify the below (from
[developercertificate.org](https://developercertificate.org/)):

```
Developer Certificate of Origin
Version 1.1

Copyright (C) 2004, 2006 The Linux Foundation and its contributors.
660 York Street, Suite 102,
San Francisco, CA 94110 USA

Everyone is permitted to copy and distribute verbatim copies of this
license document, but changing it is not allowed.

Developer's Certificate of Origin 1.1

By making a contribution to this project, I certify that:

(a) The contribution was created in whole or in part by me and I
    have the right to submit it under the open source license
    indicated in the file; or

(b) The contribution is based upon previous work that, to the best
    of my knowledge, is covered under an appropriate open source
    license and I have the right under that license to submit that
    work with modifications, whether created in whole or in part
    by me, under the same open source license (unless I am
    permitted to submit under a different license), as indicated
    in the file; or

(c) The contribution was provided directly to me by some other
    person who certified (a), (b) or (c) and I have not modified
    it.

(d) I understand and agree that this project and the contribution
    are public and that a record of the contribution (including all
    personal information I submit with it, including my sign-off) is
    maintained indefinitely and may be redistributed consistent with
    this project or the open source license(s) involved.
```

Then you just add a line to every git commit message saying:

    Signed-off-by: Joe Smith <joe.smith@email.com>

Using your known identity (sorry, no anonymous contributions.)

If you set your `user.name` and `user.email` git configs, you can sign your
commit automatically with `git commit -s`.

## Where changes belong

- Generated upstream sources are not edited by hand or committed. Change
  [scripts/manifest.txt](scripts/manifest.txt) for source selection,
  [scripts/rename.py](scripts/rename.py) for mechanical transformations, or
  [patches/](patches/) for integration patches, then resynchronize.
- Keep temporary upstream backports in the
  [pending queue](patches/pending/README.md), with their original provenance.
  Patches must apply with `--fuzz=0`; partial or
  conflicting pending patches are errors, not permission to edit generated files.
- Name and place code by how long it will live, as described in
  [Design](docs/design.md#three-kinds-of-code): build infrastructure uses the
  project name (`resctrl_build_*`, `RESCTRL_BUILD_*`); changes headed upstream
  use upstream names and style; compatibility code for kernels without them
  goes in [compat/](compat/) (`resctrl_compat_*`, `RESCTRL_COMPAT_*`).
  Runtime names that must differ from the kernel's resctrl (log prefix, debugfs,
  trace system, slab caches) derive from `KBUILD_MODNAME`, which
  `RESCTRL_MODNAME` sets; never spell out the module name (see
  [Naming](docs/design.md#naming)). Some headers under `compat/include` are
  copied by the sync script; check the manifest before editing. Changes to
  copied headers must survive regeneration rather than being hand fixes.
- Select compatibility paths using header or exported-symbol probes in
  [Kbuild](Kbuild), not kernel-version comparisons. Distributions backport APIs;
  a release number alone does not establish availability.
- Prefer existing upstream algorithms and host APIs. Do not replace the host
  PMT, VSEC or TPMI drivers as a workaround for missing module interfaces.

## Build and validation

Follow the [build instructions](docs/building.md). The target kernel build tree,
compiler and kernfs source must match the target, including distribution VFS
backports. The copied resctrl baseline is separate from the target kernel.

Source defaults live in [Makefile](Makefile) (`LINUX_REV`);
[tests/os-matrix/build.sh](tests/os-matrix/build.sh) reads `LINUX_REV` as its
`UPSTREAM_REV` default. Plain `make` reuses the last synchronized sources
unless source variables on its command line select different ones, or sync
inputs changed, which resynchronizes the same selection (see
[Synchronization](docs/building.md#synchronization)). Record the generated UPSTREAM_TAG and
PENDING_PATCHES reports so reviewers know which sources were actually built.
The source-state gate also records hashes of sync inputs and generated files.
A failed sync preserves the previous files but blocks builds until a sync
succeeds. Use normal make to keep the source lock
for the whole build, rather than racing direct Kbuild against synchronization.

Validation should match the change, not require hardware for every PR:

- Run `make test` for the unprivileged integration unit suite. Add regression
  coverage for what the compat code, transformation, patch or runner can break;
  do not duplicate tests of unchanged upstream resctrl algorithms.
  The Integration workflow runs this suite and the fallback lookup check on
  its GitHub-hosted runner, without hardware access, elevated commands or
  secrets (see [CI and releases](docs/ci.md)). Do not move untrusted PR
  execution onto a self-hosted or hardware runner.
- For shell or Python changes, run `bash tests/ci/shellcheck.sh`. The Analysis
  workflow runs ShellCheck, and GitHub Code Scanning default setup runs CodeQL
  (see [Static analysis](docs/ci.md#static-analysis)).
- For code/build changes, resynchronize and build with `W=1` against affected
  target kernels. Exercise `FORCE_TASK_MAP=1` or `FORCE_PMT_DVSEC=1` when changing
  those paths, and native paths where available. Report warnings, including
  pre-existing ones, rather than describing a warning-bearing build as clean.
- For fallback GUID/feature changes, run the local lookup check,
  [tests/check-pmt-fallback.py](tests/check-pmt-fallback.py). `make test`
  includes the source and patch integration tests.
- For packaging changes, build the `packages` and `install-test` targets of
  the row Dockerfiles the change affects, as CI does. For every row, from the
  top of a full clone:

  ```sh
  for d in docker/*/; do
      label=$(basename "$d")
      docker build -f "${d}Dockerfile" --target install-test --output type=cacheonly . &&
          docker build -f "${d}Dockerfile" --output type=local,dest="out/$label" . ||
          echo "$label: FAIL"
  done
  ```

  The second build takes the first's cache, so it writes the packages that
  were install-tested. A PR builds one row per packaging recipe; the merge
  builds and install-tests all rows (see
  [CI and releases](docs/ci.md#what-each-event-runs)). CI publishes no
  packages: the project ships source only.
- Each row of [packaging/targets.sh](packaging/targets.sh) has a Dockerfile in
  [docker/](docker/README.md); `make test` checks them against the rows and
  each other. For Dockerfile changes, build the `packages` and `install-test`
  targets of every row the change affects.
- Use [the existing runners](docs/testing.md#live-tests) for runtime integration checks.
  Record exact commit, sources, kernel, host/CPU, module arguments, PASS/FAIL/SKIP
  results and logs. Keep historical results distinct from tests of the new change.
  Follow [the evidence policy](tests/README.md): designate required AET
  capabilities, fail all-SKIP qualification, and never reinstate blanket test
  waivers. Changes to scoped historical waivers need explicit review.
- Documentation-only changes need content, link and template checks, not a
  kernel rebuild. Explicitly mark builds or hardware tests not run and why.

**Hardware testing is disruptive.** The live runners load/unload modules,
change the resctrl mount and move tasks; the OS-matrix runner also installs
kernels and reboots. Get the host owner's approval and use a disposable or
reserved machine with recovery access. A kernel oops reboots hosts with
`kernel.panic_on_oops=1`. Do not run this on a customer's or shared production
system. Unmount and unload the module before intentional telemetry-device
unbind/removal; surprise removal is not qualified.

Update the [README](README.md) and the matching page in [docs/](docs/README.md)
when behavior, build options or status change. Add a line under
`[Unreleased]` in the [CHANGELOG](CHANGELOG.md) for each user-visible change
(see [Releasing](docs/releasing.md#changelog)). An upstream bump pull request
opens within about two weeks of a mainline release
(see [Releasing](docs/releasing.md#following-upstream)). The maintainers
check for upstream security fixes at least weekly and before each
release, and ship them within the
[response time](docs/releasing.md#response-time); the CHANGELOG names the
CVEs fixed.
Document durable interfaces and limitations, not personal worktrees or session
bookkeeping. Check that the diff contains no generated source, build artifacts,
unrelated edits or private logs before submitting the PR.
