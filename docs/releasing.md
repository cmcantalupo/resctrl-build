# Releasing

For maintainers. Users want [Support](support.md). The version string
formats are in [Packages](packages.md#versions-and-releases); the
checks CI runs on a tag are in [CI and releases](ci.md#releases).

## Versioning

resctrl-build has its own [semantic version](https://semver.org/),
independent of the Linux version. The upstream revision it copies is metadata,
not part of the version: the Makefile's `LINUX_REV`, the `PROVENANCE` file
and the release notes name it.

- A release is an annotated tag `vX.Y.Z` on a `main` commit. Its version is
  `X.Y.Z`. Other commits get snapshot versions
  ([packaging/version.sh](../packaging/version.sh)).
- A release candidate is a tag `vX.Y.Z-rcN`, for example
  `v1.0.0-rc1`. Its package version is `X.Y.Z~rcN`, which sorts before
  `X.Y.Z`.
- The first release is `v1.0.0`.

**Major** is for an incompatible change to its own interfaces, **minor** for an
upstream bump, a new release or feature, or a scheduled lifecycle drop, and
**patch** for fixes, `patches/pending/` additions, build and packaging fixes,
changes to Build-tested rows, and documentation.

resctrl-build's own interfaces are:

- the module name (`resctrl_compat`) and its parameters (`rdt`);
- package names and install paths;
- make variables, Docker build arguments and targets;
- the list of Supported releases and the minimum kernel.

The resctrl filesystem ABI belongs to upstream. A bump that changes it is
called out in the CHANGELOG. A newer kernel for an existing row needs no new
version, because the kernel release is in the package name.

## Branches and tags

- `main` is the only long-lived branch. Changes reach it through pull
  requests from topic branches. There is no `next` branch and no release
  branch; a patch release is cut from `main`.
- Tags are `vX.Y.Z` and `vX.Y.Z-rcN`. Never move or delete a pushed tag: if a
  tag is wrong, fix `main` and tag the next patch version or candidate.
- Tag creation is restricted to maintainers by a repository ruleset
  ([Repository settings](#repository-settings)).
- A candidate is marked in four places, so nobody takes it for a release: the
  `-rcN` suffix, the package version `X.Y.Z~rcN`, GitHub's *pre-release* flag
  on the release, and a CHANGELOG heading `## [X.Y.Z-rcN] - YYYY-MM-DD`.

## Following upstream

- The default `LINUX_REV` is always a mainline release tag `vA.B`. A release
  is never built from an `-rc` tag, or master.
- Within about two weeks of a mainline release, open a bump pull request with
  the *Upstream source bump* issue template. The two weeks are for the pull
  request; hardware qualification can take longer. Release the bump as the
  next minor version once qualification passes.
- Urgent upstream fixes go into [patches/pending/](../patches/pending/README.md)
  with their provenance, and ship in a patch release. They drop out at the bump
  whose upstream contains them. linux-stable is not tracked.
- The pending DMR patch ships in releases and is recorded in `PROVENANCE`.
  Before a public release, check that the patch is posted publicly.
- A weekly, non-blocking CI job that syncs against the newest `-rc` or master
  is planned.
  Until it exists, check by hand before a bump.

## Update cycle

The maintainers run this cycle at least every 30 days, and before every
release. Step 2 is the CVE monitoring, so it also runs at least weekly, which
keeps the triage deadline below within reach:

1. Check `LINUX_REV` against the newest mainline tag, and open the bump pull
   request if the policy above calls for one. A bump changes `LINUX_REV` and
   `LINUX_COMMIT` together.
2. Check for upstream fixes to the copied resctrl and PMT files. Update a
   clone of the Linux kernel CNA's
   [vulns.git](https://git.kernel.org/pub/scm/linux/security/vulns.git) and
   your Linux checkout, then run:

   ```sh
   python3 scripts/check-upstream-fixes.py --vulns <vulns.git clone> \
       --linux <linux checkout> --to <newest mainline ref>
   ```

   It lists the CVE records that name the resctrl and PMT entries of
   [scripts/manifest.txt](../scripts/manifest.txt) with their status at
   `LINUX_REV` (fixed, open, not affected, or unknown), and the commits since
   `LINUX_REV` on those paths that carry `Fixes:` or `Cc: stable`. It needs a full
   (not shallow) Linux clone. It exits with 1 when a record is open or can't be
   decided, and with 2 on bad input or a git failure. Triage every open record
   and every listed commit against the [response time](#response-time).
   kernfs fixes come
   from the distribution's updated kernel source; rebuild for that kernel
   ([Rebuilding](security.md#rebuilding)). No scheduled CI job runs the
   script: this is a maintainer step.
3. Refresh the base-image digests with `scripts/update-base-images.sh`, and
   update the pinned GitHub Actions.
4. Record what changed in the CHANGELOG.

## Response time

A security fix for the copied source or the build follows these deadlines,
counted from the CVE's publication, or from the report if there is none:

- triage within 5 business days;
- a fix for a Critical vulnerability (CVSSv4 score of 9.0 or more) released
  within 30 days;
- a fix for any other vulnerability released within 90 days.

Reports arrive as described in [SECURITY.md](../SECURITY.md). A fix ships as a
patch release. The
CHANGELOG names the CVEs a release fixes, under Security.

## CHANGELOG

[CHANGELOG.md](../CHANGELOG.md) follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
It lists user-visible changes only, under Added, Changed, Removed, Fixed and
Security.

- Each pull request that changes behavior, a build option, a package, the
  support matrix or a limit adds a line under `## [Unreleased]`. The pull
  request template has a checkbox for it.
- A release renames `[Unreleased]` to `[X.Y.Z] - YYYY-MM-DD`, in a pull
  request, and opens a new empty `[Unreleased]`.
- A drop of a distribution release is announced in the CHANGELOG one release
  earlier.

## Release checklist

A release has only GitHub's unsigned source archive of the tag. No binaries
are published, and nothing is signed.

1. Run the [update cycle](#update-cycle). Check that no open issue blocks the
   release.
2. Check that the default `LINUX_REV` is the release the notes will name, and
   that `PROVENANCE` and the pending patch list are as expected.
3. Qualify the candidate commit on hardware for every Supported row, with the
   default `rdt=` and with `rdt=perf` ([Testing](testing.md#live-tests)).
   Record the results in [OS matrix results](os-matrix-results.md) and
   [Status](status.md). CI must be green on the commit.
4. In a pull request, rename `[Unreleased]` in the CHANGELOG and update the
   tables in [Support](support.md) and [Status](status.md).
5. Create the annotated tag on the merged commit, and push it with the
   maintainers' approval:

   ```sh
   git tag -a vX.Y.Z -m "resctrl-build X.Y.Z" <commit>
   git push origin vX.Y.Z
   ```

   CI builds and install-tests every row on the tag. Wait for that tag's
   Integration run to pass before creating the GitHub release. If it fails,
   follow step 7 instead.
6. Create the GitHub release by hand. For a candidate, set the *pre-release*
   flag:

   ```sh
   gh release create vX.Y.Z --verify-tag \
       --title "resctrl-build X.Y.Z (resctrl vA.B)" --notes-file notes.md
   ```

   The notes hold the CHANGELOG section, the default upstream revision (tag and
   commit) and the pending patches, the Supported and Build-tested matrix with
   the kernels and hardware results, and a link to [Status](status.md) for
   known issues. The release carries no assets: users build from the archive
   ([Packages](packages.md#releases)).
7. If the tag's CI run fails, fix `main` and release the next patch version or
   candidate.

## Repository settings

Repository administrators configure these; no workflow can. Check them on a
new repository, and after a move:

- `main` ruleset:
  - changes go through a pull request with at least one approval, review from
    code owners ([.github/CODEOWNERS](../.github/CODEOWNERS)), stale approvals
    dismissed on new commits, approval of the most recent push, and resolved
    conversations;
  - the **Integration result** check is required;
  - no force pushes or deletion, and an empty bypass list or a documented
    break-glass role.
- `v*` tag ruleset: only maintainers create tags; no updates or deletion.
- Actions setting: require actions to be pinned to a full-length commit SHA.
- `gh api repos/<owner>/<repo>/codeowners/errors` reports no errors.
