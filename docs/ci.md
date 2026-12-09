# CI and releases

This page is for maintainers: what the
[Integration workflow](../.github/workflows/integration.yml) and the
[Analysis workflow](../.github/workflows/analysis.yml) run, which
runners they use and what they trust, how CI builds and install-tests each
distribution's packages, and what a release is. [Testing](testing.md) covers
running the tests yourself.

The project ships source only. CI publishes and keeps no packages: it builds
and install-tests them, and a release tag produces only GitHub's source
archive (see [Releases](#releases)).

CI never loads a module, mounts resctrl, installs a host kernel, reboots or
uses hardware. Runtime qualification stays with the
[live tests](testing.md#live-tests).

## Jobs

| Job | Runs | When |
|---|---|---|
| Select integration checks | [tests/ci/changes.py](../tests/ci/changes.py) decides what this change needs and authorizes the exact revision | Always first |
| Integration unit tests | `make test` and `python3 tests/check-pmt-fallback.py` | When tests are selected |
| OS build | The `module` target of a row's Dockerfile, with `W=1` | When builds are selected, and selected tests passed |
| Packages | A row's `install-test` and `packages` targets; uploads no package | When packages are selected, and selected tests passed |
| Integration result | Succeeds only if planning and every selected job succeeded | Always last |

A job that was intentionally not selected is not a failure. Configure the
**Integration result** check as required in `main`'s ruleset; it aggregates the
selected jobs. Enforcement is pending repository configuration.
[.github/CODEOWNERS](../.github/CODEOWNERS) names the owners
whose approval changes to kernel code, patches, packaging, Docker and CI need
([Repository settings](releasing.md#repository-settings)).

## Which checks a change selects

The planner unions these rules over all changed files:

| Changes | Unit tests and fallback lookup | OS builds | Packages |
|---|---|---|---|
| Test suites, harnesses, consumers and live-runner scripts, including all of `tests/os-matrix/` | Yes | No | No |
| CI build wrapper (`tests/ci/build.sh`) | No | Yes | Yes |
| Packaging recipes and scripts (`packaging/`) | Yes | Only `targets.sh` | Yes |
| Dockerfiles (`docker/`, `.dockerignore`) and the kernfs source helper their `kernel` stage runs (`scripts/fetch-kernfs.sh`) | Yes | Yes | Yes |
| Module source, compatibility headers, patches, sync scripts, Kbuild | Yes | Yes | No |
| Makefile, `.gitignore` (they also define `make dist`) | Yes | Yes | Yes |
| Workflow, CI scripts, new or unclassified files | Yes | Yes | Yes |
| Markdown documentation, AUTHORS, LICENSE or COPYING only | No | No | No |

Renames count both the old and the new path, and deletions count too. PR
file lists are paginated; an empty or truncated comparison selects
everything. An API or trust error fails planning; it never becomes a
successful skip. The planner prints the selections and the exact revision,
but not file lists or tokens.

## What each event runs

| Event | OS builds | Packages |
|---|---|---|
| PR | `rhel9`, `sles16`, `fedora44`, `azurelinux30`, `ubuntu2604` default; `ubuntu2404` forced fallbacks (6 jobs) | `rhel9`, `sles16`, `ubuntu2604`: one per recipe |
| Push to `main` | All 11 rows, forced fallbacks | All 11 rows, also when only builds are selected: they are the default builds |
| `vX.Y.Z` or `vX.Y.Z-rcN` tag on a `main` commit | All 11 rows, forced fallbacks | All 11 rows |
| **Run workflow** | All 11 rows, forced fallbacks | All 11 rows |

No event publishes anything, and no job keeps a package: the only artifacts
are logs (see [Packages](#packages)).

The PR subset covers the oldest kernel, each way
[scripts/fetch-kernfs.sh](../scripts/fetch-kernfs.sh) gets a kernel's source
(an extracted source RPM, `rpmbuild -bp` on Fedora, `kernel-source`,
`linux-source`), every package manager, both AET discovery paths and the
forced fallbacks once; the merge then builds every row. A row that breaks only
after a merge fails the `main` run.

**Run workflow** (`workflow_dispatch`) on a reviewed, trusted ref runs every
suite, with no flag or custom runner label.

## Trust boundary

Every job runs on a GitHub-hosted runner, `ubuntu-26.04`: a fresh virtual
machine that GitHub discards when the job ends (see [Runners](#runners)). No
self-hosted runner exists, and no workflow may name one. Repository tests and
build commands run as the runner's account, which has passwordless sudo and
Docker access, on that disposable machine. The gates below keep untrusted code
away from the job's token and from the project's Actions minutes and
artifacts, not from a host that outlives the job:

- `pull_request_target` uses the base branch's workflow and planner. Before
  any PR code is checked out, the planner requires a same-repository,
  non-draft, open PR, a trusted author association, a human author and
  current write, maintain or admin permission. It validates the exact merge
  preview's parents, and checks the PR state again before it hands over the
  revision to check out.
- Forks, bots and non-writers are not authorized. Unknown mergeability, a
  changed PR state or an unavailable merge preview fail closed; rerun once
  ready. Bring external contributions in through a reviewed same-repository
  branch, not a label that grants a fork access.
- Anyone with write access can still run any code on a hosted runner by
  pushing a branch with an edited workflow to a trigger that runs the pushed
  ref (**Run workflow**, a tag). The reviewed workflow requests a read-only
  token and uses no secrets; an edited workflow can request write permissions or
  reference available secrets, subject to repository and organization controls.
  Fresh runners isolate host state, not repository privileges. Restrict who can
  push tags and who can write (see
  [Repository settings](releasing.md#repository-settings)).

Nothing a job produces is an input of another job's build. Jobs share no
cache: the workflow uses no `actions/cache` and downloads no artifact, so the
artifacts (packages and build logs) are outputs only, and a job passes the
planner only the revision to check out. The `main` and tag runs that qualify a
release therefore build from the same fresh state as any pull request.

The planner uses only the job's short-lived built-in token, with read-only
contents and PR permissions, in the planning step. It is not passed to build
or test commands, and the planner never falls back to saved CLI credentials.
No job gets a write token: the workflow's permissions are read-only and no
job overrides them, and no CI code creates or edits releases, tags or release
assets. No custom token, credential, proxy setting or machine path is
committed. [tests/unit/test_ci_policy.py](../tests/unit/test_ci_policy.py)
enforces these properties and fails on a `self-hosted` label.

## Runners

The project chose GitHub-hosted runners
over ephemeral or hardened persistent self-hosted runners: CI loads no
module and needs no hardware, so a runner's only jobs are compiling in Docker
and running the unprivileged unit tests, and a hosted runner is fresh for each
job and costs no machine to secure. GitHub recommends self-hosted runners
only for private repositories.

- The label is `ubuntu-26.04`, not `ubuntu-latest`: it fixes the Ubuntu
  release, so the alias moving to a later release does not change CI. It is
  not an immutable image. GitHub keeps updating the packages and tools behind
  the label, so Docker, Python or GCC can change without a maintainer editing
  the workflow; the job's **Set up job** log records the image version it
  ran on. Replace the label before GitHub retires the release's image.
- The image has Docker with the buildx plugin, Git, Python 3, GNU make, GCC,
  binutils, patch, tar and util-linux, which [tests/ci/build.sh](../tests/ci/build.sh)
  and the unit suite need. Distribution compilers, headers and packages are
  installed only inside the builds; the runner's kernel is not used.
- Nothing is configured on the runner: no registry login, proxy or custom
  token. `build.sh` creates its `resctrl-build-ci` builder in each job.
- The builds fetch the distributions' base images, package repositories and
  kernel sources, and the upstream Linux files from GitHub, over the public
  internet. Without a cache, every build pulls its base image from its
  registry again; a registry that rate limits anonymous pulls by address
  (Docker Hub does) can fail a build, which the one retry may not fix.
- Each build matrix allows up to four simultaneous jobs (`max-parallel`), so
  OS builds and package builds together can run eight jobs per workflow run;
  separate runs can overlap. Each job has its own machine and uses four compiler
  workers (`BUILD_JOBS`). A build fetches the newest kernel and packages, so a
  row can still fail because a distribution changed.
- The job needs the runner's disk for the BuildKit state, 1–2 GB per row
  build. A row that fails with no space left needs a smaller build or a
  larger runner, never a persistent one.
- Build jobs upload their logs after a failed attempt, to the Actions artifact
  storage; they are the only things a job keeps.

The organization that owns the repository must allow GitHub-hosted runners and
the actions the workflow uses (they are pinned to full commit hashes).

### Before the repository is public

The repository cannot use GitHub-hosted runners before it moves to its public
home, so these runs wait for the move. In the repository's current
organization, on 2026-11-25,
every hosted job of the pull request and `main` runs failed in its first
checkout with HTTP 403: "The repository owner has an IP allow list enabled,
and <address> is not permitted to access this repository." The organization's
allow list does not admit GitHub's hosted runners. No workflow change fixes
that, so none was made. Until the move, qualify a change with the loop in
[CONTRIBUTING.md](../CONTRIBUTING.md#build-and-validation) on a maintainer's
host. On the first
runs in the new repository, check and record the result in this page:

1. Every row's `module` and `packages` build passes, within the job timeouts.
2. The base images, package mirrors and kernel sources are reachable, and no
   registry rate limit stops a row. If Docker Hub does, authenticate the
   pulls or take the base images from a registry that does not rate limit;
   both change the workflow and its policy test, and neither needs a
   self-hosted runner.
3. The combined load does not hit a limit: a full run starts up to eight build
   jobs at once (four per matrix), and runs can overlap. Lower `max-parallel`
   if it does.
4. No job runs out of disk space.
5. Before publication, no self-hosted runner can reach the repository: the
   old persistent runner's service is stopped and the runner unregistered,
   the repository's runner list (**Settings**, **Actions**, **Runners**, or
   `gh api repos/<owner>/<repo>/actions/runners`) is empty, and no
   organization runner group grants it access. Changing `runs-on` does not
   remove the runner, and a writer's edited workflow could still target it.

If a hosted runner cannot do this work, record why before choosing another
model. Any self-hosted runner then needs, before it is used: an ephemeral or
single-purpose machine; an organization runner group restricted to selected
workflows, so that only the reviewed `integration.yml` from `main` can use it
(check how tag and **Run workflow** runs match that allowlist); a review of
the writer list; and an update of this page and of
`test_ci_policy.py`.

## How CI builds a row

Each row is a distribution of [packaging/targets.sh](../packaging/targets.sh)
with its [Dockerfile](../docker/README.md), the same file users build:

| Row | Distribution source |
|---|---|
| `rhel9`, `rhel10` | Rocky Linux 9 and 10 |
| `ubuntu2404`, `ubuntu2604` | Ubuntu 24.04 and 26.04 |
| `sles16` | openSUSE Leap 16.0 |
| `sles161` | openSUSE Leap 16.1 |
| `debian13` | Debian 13 |
| `amazonlinux2023` | Amazon Linux 2023 |
| `fedora44` | Fedora 44 |
| `fedora45` | Fedora 45 |
| `azurelinux30` | Azure Linux 3.0 |

Each row builds with the distribution's compiler, its matching devel package
and kernfs source. OS build jobs build the `module` target with `W=1` and
the selected fallback flags. Package jobs build the default paths, which use
native APIs where the kernel has them. Up to four jobs of a matrix run at
once, each with four compiler workers; a failed row does not cancel the
others, and a new run does not cancel an active one.

[tests/ci/build.sh](../tests/ci/build.sh) builds the row's Dockerfile from a
private snapshot of the commit under `RUNNER_TEMP`, with `--no-cache`. Every
build resolves the distribution's newest kernel and packages, which change
over time, so a build is not reproducible. `ROW_<label>_IMAGE` and
`ROW_<label>_VERSION` in the environment of a local run of the script replace
a row's base image and pin its kernel (`BASE_IMAGE`, `KVER`); the workflow
sets neither. The default images carry pinned
digests; an override needs none, but is then not pinned. A row whose build record does not name its
kernel's kernfs source package (`KERNFS_SOURCE`: a Linux revision, `unknown`
or missing) fails, without a retry.

- **OS builds.** With a fallback flag of 1, the helper builds the `module`
  target with `FORCE_TASK_MAP` and `FORCE_PMT_DVSEC` set to it.
- **Packages.** The helper derives the version from the job's full-history
  checkout (`X.Y.Z` on a release tag, `X.Y.Z~rcN` on a release-candidate tag,
  a snapshot version otherwise), runs the `install-test`
  target, then exports the `packages` target, and requires that BuildKit reused
  the build that passed the install test. The packages are checked and
  discarded with the job; nothing uploads them. The packages name the first
  [AUTHORS](../AUTHORS) entry as maintainer. The package job checks out the
  full history into its own `packages-src` directory.

### Builder

Every build runs in `resctrl-build-ci`, a buildx builder that `build.sh`
creates in the job. buildx's `docker-container` driver runs BuildKit in a
privileged container; the build steps get the snapshot as build context, but
no Docker socket, host mounts, devices or host PID namespace. A PR's jobs run
its code on a disposable runner (see [Trust boundary](#trust-boundary)).

The builder starts empty in every job: base images and the upstream Linux
files are fetched again, and the end-of-job prune of what no build used for
24 hours is a no-op on a hosted runner. The prune must succeed before PASS;
it never touches another builder or Docker's own cache. A maintainer who runs
the script on a machine that persists keeps the builder between runs. The
snapshot is removed after every job.

### Retries and logs

A failed build is retried once, from scratch, after a minute, because package
mirrors, Docker Hub and GitHub fail transiently. The job shows a
`Build retried` warning and the first attempt's error. Inside the builds,
`apt-get update` fails on a failed download instead of only warning, dnf rows
download exactly the kernel packages the repositories list and fail if one
cannot be fetched, and `make sync` retries a failed GitHub fetch twice.

Not retried: a check that fails after a successful build (missing output, a
wrong build record, a rebuild after the install test), and the export of the
install-tested packages, since a retry could reuse a package stage that the
failed attempt rebuilt without an install test.

Commit IDs, row results, kernels and module or package hashes appear in the
Actions output. For each failed attempt the job prints the whole failed step
and BuildKit's error. The full BuildKit logs of a job with a failed attempt,
also one whose retry passed, are uploaded as the
`build-logs-<row>-<0|1|package>-<run attempt>` artifact (14 days). Logs and
artifacts are visible to everyone who can read the repository: keep
credentials out of the build's environment.

## Packages

The `install-test` target of each package job installs the row's kernel
packages without their scripts, then the new package with its scripts, in a
fresh container of the same image
([packaging/install-test.sh](../packaging/install-test.sh)). It checks the
module's vermagic, that `modprobe` finds it, that its symbols resolve against
the kernel's `System.map` (skipped where the distribution ships a
placeholder, as Debian does), and that removal leaves no module behind. It
also checks that every file the package owns is root-owned with mode 0644 (a
directory 0755, symlinks included for owner and group), and that the module has no
`pseudo_lock`, `cpu_resctrl_groups` or `proc_resctrl_show` string in the sections the
kernel loads or among its defined symbols. It loads nothing.

The `install-test` and `packages` targets check each row's packages and
nothing keeps them: CI uploads no package. To test a change on a host, build
the package yourself from the same Dockerfile (see [Packages](packages.md)).
The only artifacts are the logs of a failed attempt (see
[Retries and logs](#retries-and-logs)).

## Static analysis

The [Analysis workflow](../.github/workflows/analysis.yml) runs on every pull
request, every push to `main`, every release tag and **Run workflow**. It
uses no secret and never runs on `pull_request_target`. Each job is a check on its own: configure them as
required in `main`'s ruleset, like **Integration result**.

| Job | Checks |
|---|---|
| ShellCheck | [tests/ci/shellcheck.sh](../tests/ci/shellcheck.sh): every tracked `*.sh` file and every file that starts with a `sh` or `bash` shebang, at every severity, with the repository's `.shellcheckrc` |
| CodeQL (python) | The `security-extended` queries on the Python files |
| CodeQL (actions) | The same on the workflows: untrusted checkouts, injection, permissions |

C and C++ are not analyzed here; Enterprise Coverity covers them (SDL417).

CodeQL uploads its results to GitHub Code Scanning, so its job has the
`security-events: write` permission and no other job has any write permission.
The alerts are visible to the repository's writers (**Security**, **Code
scanning**). A maintainer dismisses a false positive in Code Scanning with a
reason; that is where later scans see it as flagged (SDL417). The `analyze`
step uploads by default, also for a pull request from a fork: GitHub accepts
the upload of a `pull_request` run, whose token is read-only, so a fork's
results can reach Code Scanning. The CodeQL job restores no cache: both
`dependency-caching` and `trap-caching` are off, because a job of the
Integration workflow that runs a pull request's code could otherwise write one
that this job restores. Two facts about the Integration workflow explain its
alerts, and
[test_ci_policy.py](../tests/unit/test_ci_policy.py) keeps them true: it
restores no cache and downloads no artifact, and its planner authorizes the
revision that the other jobs check out (see
[Trust boundary](#trust-boundary)).

To run them locally, use `bash tests/ci/shellcheck.sh`, and the CodeQL command
line with the same suites (`codeql database create --language=python
--build-mode=none`, then `codeql database analyze`).

## Releases

A `vX.Y.Z` tag on a `main` commit runs every row's builds and package
install tests, like a push to `main`. The release itself holds only GitHub's
source archive; no job creates a release or attaches files to one. Restrict
who can create `v*` tags with a repository ruleset; the workflow cannot
configure that.

The source archive has no git history, so its Docker builds need the version
as a build argument, for example
`--build-arg RESCTRL_BUILD_VERSION=1.2.3` for `v1.2.3` (see
[Docker builds](../docker/README.md#build-arguments)). Mention this in the
release notes.
