#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Resolve and fetch the copied sources for make, then synchronize them.

Usage: select-source.py auto|sync|help <root> NAME=value NAME:origin ...

make passes each variable's value and origin. ``auto`` synchronizes only when
no valid source state exists, or when source variables set on the make command
line select different sources. ``sync`` always synchronizes. ``help`` prints
the variables and what they resolve to, without fetching anything.

This script only selects and fetches. scripts/sync-upstream.sh still copies,
transforms and publishes, and scripts/check-source-state.py gates builds.
"""
import fcntl
import fnmatch
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

SOURCE_VARS = ("LINUX", "LINUX_URL", "LINUX_REV", "LINUX_COMMIT", "KERNFS_REV")
HELP = (
    ("KDIR", "Target kernel build tree (headers and Module.symvers)."),
    ("LINUX", "Linux git checkout holding LINUX_REV and the kernfs revision. "
              "Empty: fetch them into SOURCE_CACHE."),
    ("LINUX_URL", "Remote for SOURCE_CACHE. It should support partial clone; "
                  "git.kernel.org does not and sends ~280 MB per revision."),
    ("LINUX_REV", "resctrl source: a release tag or full commit hash."),
    ("LINUX_COMMIT", "The commit the Makefile's LINUX_REV must resolve to. Not checked when LINUX_REV "
                     "is set and LINUX_COMMIT is not; set it to check another revision."),
    ("KERNFS_REV", "kernfs source: a revision, or a directory with fs/kernfs and "
                   "include/linux/kernfs.h. Empty: the target kernel's own source, found from KDIR "
                   "(see below)."),
    ("SOURCE_CACHE", "Fetched revisions (linux/<LINUX_URL hash>/) and extracted distribution kernfs "
                     "(kernfs/<kernel release>/). Safe to delete."),
    ("AUTO_SYNC", "1: make synchronizes when needed. 0: build only from the last make sync."),
    ("RESCTRL_MODNAME", "The module name (a C identifier), which also names its log prefix, debugfs "
                        "directory, trace system and slab caches."),
    ("STUBS", "0: omit replacements for unexported symbols (symbol census only)."),
    ("FORCE_TASK_MAP", "1: XArray task storage even if task_struct has the fields."),
    ("FORCE_PMT_DVSEC", "1: PCI DVSEC AET discovery even if the kernel has the PMT API."),
    ("PYTHON", "Python 3.6 or later, for the selection, sync and source-state scripts."),
    ("RESCTRL_BUILD_VERSION", "make dist: the tarball version. Empty: from git (packaging/version.sh)."),
    ("DIST_DIR", "make dist: where to write resctrl-build-<version>.tar.gz."),
)
# Distribution kernels by release suffix, with the scripts/fetch-kernfs.sh
# family that gets their source. Debian and Ubuntu: dpkg owns KDIR.
FAMILIES = (
    (re.compile(r"\.(el\d+|fc\d+|amzn\d+)"), "dnf", "RHEL, Rocky, Fedora or Amazon Linux"),
    (re.compile(r"\.azl\d+"), "tdnf", "Azure Linux"),
    (re.compile(r"-1[56]0[0-9]00\."), "zypper", "SUSE Linux Enterprise or openSUSE Leap"),
)
SRC = Path("/usr/src")
HASH = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# A commit missing from the blobless cache would be fetched with its history.
GIT_ENV = dict(os.environ, GIT_NO_LAZY_FETCH="1")
# Seconds before each retry of a network fetch: GitHub answers bursts with HTTP 429.
FETCH_RETRY_DELAYS = (10, 30)


class Failure(Exception):
    pass


def load_state_helper(root):
    spec = importlib.util.spec_from_file_location("source_state",
                                                  str(root / "scripts/check-source-state.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(command, env=None, input=None):
    # Not text=/capture_output=: SLES 15 ships Python 3.6.
    return subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, input=input,
                          env=env, encoding="utf-8", errors="replace", check=False)


def git(repo, *args, check=True, env=None, input=None):
    result = run(["git", "-C", str(repo), *args], env=env, input=input)
    if check and result.returncode:
        raise Failure(f"git {' '.join(args)} failed in {repo}:\n{result.stderr.strip()}")
    return result


def commit(repo, rev):
    result = git(repo, "rev-parse", "--verify", "-q", f"{rev}^{{commit}}", check=False, env=GIT_ENV)
    return result.stdout.strip() if result.returncode == 0 else None


def manifest(root, kernfs):
    paths = []
    for line in (root / "scripts/manifest.txt").read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            src = line.split()[0]
            # Same rule as sync-upstream.sh.
            if fnmatch.fnmatchcase(src, "*/kernfs*") == kernfs:
                paths.append(src)
    return paths


def kernel_release(kdir):
    release = None
    path = kdir / "include/config/kernel.release"
    if path.is_file() and path.read_text().strip():
        release = path.read_text().strip()
    path = kdir / "include/generated/utsrelease.h"
    if not release and path.is_file():
        match = re.search(r'UTS_RELEASE\s+"([^"]+)"', path.read_text())
        release = match and match[1]
    if not release:
        raise Failure(f"Cannot read the kernel release from KDIR={kdir}. Install the target kernel's "
                      "headers (devel) package, set KDIR to its build tree, or set KERNFS_REV.")
    # It names cache directories and a line of UPSTREAM_TAG.
    if not re.fullmatch(r"[\w.+~-]+", release):
        raise Failure(f"Unexpected kernel release {release!r} in KDIR={kdir}; set KERNFS_REV.")
    return release


def upstream_tag(release):
    match = re.match(r"(\d+)\.(\d+)(?:\.\d+)?(?:-(rc\d+))?", release)
    if not match:
        raise Failure(f"Cannot derive an upstream kernfs release from kernel {release}; set KERNFS_REV.")
    return f"v{match[1]}.{match[2]}" + (f"-{match[3]}" if match[3] else "")


def has_kernfs(directory, paths):
    return all((directory / p).is_file() for p in paths)


def dpkg_owner(path):
    if not shutil.which("dpkg-query"):
        return None
    result = run(["dpkg-query", "-S", str(path)])
    if result.returncode or ": " not in result.stdout:
        return None
    return result.stdout.split(": ", 1)[0].split(",")[0].strip()


def dpkg_source(package):
    result = run(["dpkg-query", "-W", "-f", "${source:Package} ${source:Version}", package])
    return result.stdout.strip() if result.returncode == 0 else None


def dpkg_headers_source(kdir):
    """'<source package> <version>' of the package that owns KDIR (Debian, Ubuntu), or None."""
    owner = dpkg_owner(kdir.resolve())
    return (owner and dpkg_source(owner)) or None


def dpkg_tarball(want):
    """A linux-source tarball built from exactly the source package and version WANT."""
    for tarball in sorted([*SRC.glob("linux-source-*.tar.*"),
                           *SRC.glob("linux-source-*/linux-source-*.tar.*")]):
        package = dpkg_owner(tarball)
        if package and dpkg_source(package) == want:
            return tarball, f"{package} {want.split()[1]}"
    return None


def recorded(directory):
    """The package and version that directory/SOURCE records, or None."""
    path = directory / "SOURCE"
    return path.read_text().strip() if path.is_file() else None


def extract(tarball, target, paths, source):
    """kernfs from a linux-source tarball, with a SOURCE file naming its package and version."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{target}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if has_kernfs(target, paths) and recorded(target) == source:
            return
        stage = Path(tempfile.mkdtemp(prefix=".extract-", dir=str(target.parent)))
        trash = Path(tempfile.mkdtemp(prefix=".incomplete-", dir=str(target.parent)))
        try:
            with tarfile.open(tarball) as archive:
                for member in archive:
                    name = PurePosixPath(*PurePosixPath(member.name).parts[1:])
                    wanted = str(name) == "include/linux/kernfs.h" or name.parts[:2] == ("fs", "kernfs")
                    if not member.isfile() or not wanted or ".." in name.parts:
                        continue
                    (stage / name).parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(member) as data, (stage / name).open("wb") as out:
                        shutil.copyfileobj(data, out)
            if not has_kernfs(stage, paths):
                raise Failure(f"{tarball} lacks some of: {', '.join(paths)}")
            # Read back as the kernfs-source of UPSTREAM_TAG, as scripts/fetch-kernfs.sh writes it.
            (stage / "SOURCE").write_text(source + "\n")
            # An incomplete or unrecorded earlier extraction is cache content: replace it.
            if target.exists() or target.is_symlink():
                os.replace(target, trash / "previous")
            os.replace(stage, target)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
            shutil.rmtree(trash, ignore_errors=True)


def distribution(release, kdir):
    """(scripts/fetch-kernfs.sh family, distributions) of a distribution kernel, or None."""
    for pattern, family, distributions in FAMILIES:
        if pattern.search(release):
            return family, distributions
    if dpkg_owner(kdir.resolve()):
        return "apt", "Debian or Ubuntu"
    return None


def missing_kernfs(root, release, kdir, cache):
    helper = shlex.quote(str(root / "scripts/fetch-kernfs.sh"))
    known = distribution(release, kdir)
    # dnf and tdnf write into make's SOURCE_CACHE; zypper and apt install into /usr/src.
    env = ""
    if (not known or known[0] in ("dnf", "tdnf")) and cache.resolve() != (root / ".cache").resolve():
        env = f"SOURCE_CACHE={shlex.quote(str(cache))} "
    text = (f"No kernfs source for kernel {release}. make takes kernfs only from the target kernel's own "
            "source, which carries the distribution's kernfs fixes (docs/building.md, Source selection).")
    if known:
        family, distributions = known
        text += (f" For this {distributions} kernel, get it with:\n"
                 f"  {env}{helper} {family} {shlex.quote(release)}\n"
                 "then run make again.")
    else:
        text += ("\n- A distribution kernel: install its devel or headers package, then get its source with\n"
                 f"    {env}{helper} <dnf|tdnf|zypper|apt> {shlex.quote(release)}\n"
                 "- A self-built kernel: set KDIR to its source tree, or to a build tree linked to it "
                 "(KDIR/source).")
        try:
            text += (f"\n- Development against a mainline kernel: KERNFS_REV={upstream_tag(release)} names "
                     "its upstream release explicitly (without the kernel's later kernfs fixes).")
        except Failure:
            pass
    return Failure(text + "\nOr set KERNFS_REV to a directory with fs/kernfs and include/linux/kernfs.h "
                   "from exactly this kernel's source.")


def secure_mkdir(path):
    """Create a directory with 0700 permissions."""
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def default_kernfs(root, kdir, cache, fetch):
    """Return (directory, reason): kernfs from the target kernel's own source. No fallback."""
    release = kernel_release(kdir)
    paths = manifest(root, True)
    extracted = cache / "kernfs" / release
    base = re.sub(r"-[a-z][a-z0-9_]*$", "", release)
    candidates = ((extracted, "distribution source"), (kdir, "kernel source tree in KDIR"),
                  (kdir / "source", "kernel source tree linked from KDIR"),
                  (SRC / f"linux-{release}", "distribution source"),
                  (SRC / f"linux-{base}", "distribution source"))
    # Debian and Ubuntu can update a kernel's source package without changing its release. Where dpkg
    # owns KDIR, an extraction counts only if its SOURCE file records the headers' source version;
    # otherwise the other candidates come next, then extracting it again from linux-source.
    want = dpkg_headers_source(kdir)
    current = not want or (recorded(extracted) or "").split()[-1:] == want.split()[-1:]
    for directory, reason in candidates:
        if has_kernfs(directory, paths):
            if directory == extracted and not current:
                continue
            return directory.resolve(), f"{reason} for kernel {release}"
    found = want and dpkg_tarball(want)
    if found:
        tarball, package = found
        if fetch:
            secure_mkdir(cache)
            extract(tarball, extracted, paths, package)
            return extracted, f"extracted from {package} for kernel {release}"
        return extracted, f"to be extracted from {package} for kernel {release}"
    raise missing_kernfs(root, release, kdir, cache)


class Cache:
    def __init__(self, cache, url):
        # One repository per remote: a tag can name different commits in different ones.
        self.path = cache / "linux" / hashlib.sha256(url.encode()).hexdigest()[:16]
        self.url = url

    def ref(self, rev):
        if HASH.fullmatch(rev):
            return f"refs/resctrl-build/{rev}", rev
        if re.fullmatch(r"[0-9a-f]{7,39}", rev):
            raise Failure(f"{rev} looks like an abbreviated commit, which cannot be fetched. Use a tag "
                          "or full commit hash, or set LINUX to a checkout that has it.")
        if git(".", "check-ref-format", f"refs/tags/{rev}", check=False).returncode:
            raise Failure(f"{rev} is not a tag or full commit hash")
        return f"refs/tags/{rev}", f"+refs/tags/{rev}:refs/tags/{rev}"

    def lookup(self, rev):
        ref, _ = self.ref(rev)
        if (self.path / "HEAD").is_file() and not git(self.path, "show-ref", "--verify", "-q", ref,
                                                       check=False).returncode:
            return commit(self.path, ref)
        return None

    def fetch(self, rev, paths):
        sha = self.lookup(rev)
        if sha:
            return sha
        ref, refspec = self.ref(rev)
        secure_mkdir(self.path.parent)
        with open(f"{self.path}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            sha = self.lookup(rev)
            if sha:
                return sha
            if not (self.path / "HEAD").is_file():
                git(self.path.parent, "init", "-q", "--bare", str(self.path))
            # Checked separately: an interrupted earlier initialization may lack the remote.
            if git(self.path, "config", "--get", "remote.origin.url", check=False).returncode:
                git(self.path, "remote", "add", "origin", self.url)
            print(f"Fetching {rev} from {self.url} into {self.path}", flush=True)
            delays = () if self.url.startswith(("file:", "/")) else FETCH_RETRY_DELAYS
            for delay in (*delays, None):
                result = git(self.path, "fetch", "-q", "--depth=1", "--filter=blob:none", "--no-tags",
                             "origin", refspec, check=False)
                if not result.returncode or delay is None:
                    break
                print(f"Fetching {rev} failed, retrying in {delay} s:\n{result.stderr.strip()}",
                      file=sys.stderr, flush=True)
                time.sleep(delay)
            if result.returncode:
                raise Failure(f"Cannot fetch {rev} from {self.url}:\n{result.stderr.strip()}\n"
                              "Check the network or proxy settings, or set LINUX to a local checkout "
                              "that has it.")
            if ref.startswith("refs/resctrl-build/"):
                git(self.path, "update-ref", ref, rev)
            sha = commit(self.path, ref)
            # One request for the copied files instead of one lazy fetch each.
            blobs = [git(self.path, "rev-parse", "--verify", "-q", f"{sha}:{p}", check=False,
                         env=GIT_ENV).stdout.strip() for p in paths]
            git(self.path, "-c", "fetch.negotiationAlgorithm=noop", "fetch", "-q", "origin", "--no-tags",
                "--no-write-fetch-head", "--recurse-submodules=no", "--filter=blob:none", "--stdin",
                check=False, input="".join(b + "\n" for b in blobs if b))
        return sha


class Selection:
    def __init__(self, values, root, fetch):
        self.notes = []
        self.baseline = "linux"
        cache_dir = Path(values["SOURCE_CACHE"]).absolute()
        linux = values["LINUX"]
        if cache_dir.exists() or (fetch and not linux):
            secure_mkdir(cache_dir)  # on cache hits too; with LINUX it still holds kernfs/
        if linux:
            self.linux = Path(linux).absolute()
            if not self.linux.is_dir():
                raise Failure(f"LINUX={linux} is not a directory")
            self.cache = None
        else:
            self.cache = Cache(cache_dir, values["LINUX_URL"])
            self.linux = self.cache.path
        resctrl_paths, kernfs_paths = manifest(root, False), manifest(root, True)

        # Resolve kernfs first: a kernel without its own kernfs source must fail before any fetch.
        self.kernfs_dir, kernfs_rev = None, values["KERNFS_REV"]
        if kernfs_rev and Path(kernfs_rev).is_dir():
            self.kernfs_dir, kernfs_rev = Path(kernfs_rev).resolve(), None
            self.kernfs_reason = "KERNFS_REV"
            if not has_kernfs(self.kernfs_dir, kernfs_paths):
                raise Failure(f"KERNFS_REV={values['KERNFS_REV']} lacks some of: "
                              f"{', '.join(kernfs_paths)}")
        elif kernfs_rev:
            self.kernfs_reason = "KERNFS_REV"
        else:
            kernfs_rev = None
            self.kernfs_dir, self.kernfs_reason = default_kernfs(root, Path(values["KDIR"]), cache_dir, fetch)
        self.kernfs_label = kernfs_rev or str(self.kernfs_dir)
        self.kernfs_sha = kernfs_rev and self.resolve(kernfs_rev, kernfs_paths, fetch, "KERNFS_REV")

        self.source, self.source_label = self.linux, values["LINUX_REV"]
        self.source_sha = self.resolve(self.source_label, resctrl_paths, fetch, "LINUX_REV")
        expected = values.get("LINUX_COMMIT", "")
        if expected and self.source_sha and self.source_sha != expected:
            raise Failure(f"LINUX_REV={values['LINUX_REV']} resolves to {self.source_sha}, not the expected "
                          f"LINUX_COMMIT={expected}. The tag moved or the source is not Linux's; stop "
                          "and check it, or set LINUX_COMMIT to the commit you verified.")
        self.linux_rev = values["LINUX_REV"]
        try:
            self.release = kernel_release(Path(values["KDIR"]))
        except Failure:
            self.release = None

    def resolve(self, rev, paths, fetch, name):
        if self.cache is None:
            sha = commit(self.linux, rev)
            if not sha:
                raise Failure(f"LINUX={self.linux} has no {rev} ({name}). Fetch it (git -C {self.linux} "
                              f"fetch --tags), leave LINUX empty to use the source cache, or set {name}.")
            return sha
        if fetch:
            return self.cache.fetch(rev, paths)
        sha = self.cache.lookup(rev)
        if not sha:
            self.notes.append(f"{rev} is fetched from {self.cache.url} when needed")
        return sha

    def args(self):
        kernfs = str(self.kernfs_dir) if self.kernfs_dir else self.kernfs_sha
        linux = self.linux if self.linux.is_dir() else self.source
        return [str(linux), self.source_sha, kernfs]

    def same_as(self, recorded, helper):
        kernfs = recorded.get("kernfs", {})
        if recorded.get("baseline") != self.baseline or recorded.get("revision") != self.source_sha:
            return False
        if self.kernfs_dir:
            # The directory's name is the kernfs label, so identical files elsewhere are another source.
            return (kernfs.get("directory") == str(Path(self.kernfs_dir).resolve())
                    and kernfs.get("files") == helper.directory_identity(self.kernfs_dir))
        return kernfs.get("revision") == self.kernfs_sha

    def describe(self, values):
        def short(sha):
            return f" ({sha[:12]})" if sha else ""
        linux = f"{self.linux} ({self.cache.url})" if self.cache else str(self.linux)
        source = linux if self.source == self.linux else str(self.source)
        lines = [f"  resctrl  {self.source_label}{short(self.source_sha)} from {source}",
                 f"  kernfs   {self.kernfs_label}{short(self.kernfs_sha)}"
                 f"{'' if self.kernfs_dir else ' from ' + linux}: {self.kernfs_reason}",
                 f"  KDIR     {values['KDIR']}"]
        return "\n".join(lines + [f"  note     {n}" for n in self.notes])


def source_status(root, helper):
    """Return ("valid" | "stale" | "invalid", recorded selection or None)."""
    lock, path = root / helper.LOCK, root / helper.STATE
    if not lock.is_file() or not path.is_file():
        return "invalid", None
    with lock.open("rb") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("A source sync is in progress; retry when it has finished.") from None
        try:
            state = json.loads(path.read_text())
            body = {k: v for k, v in state.items() if k != "identity"}
            if (state.get("version") != 1 or state.get("status") != "ready"
                    or state.get("identity") != helper.identity(body)):
                return "invalid", None
        except (OSError, ValueError, AttributeError):
            return "invalid", None
        try:
            helper.check(root)
            return "valid", state["selection"]
        except (OSError, ValueError, KeyError, TypeError):
            return "stale", state.get("selection")


def recorded_args(recorded):
    kernfs = recorded["kernfs"]
    linux = kernfs.get("repository", recorded["repository"])
    for path in {recorded["repository"], linux}:
        if not Path(path).is_dir():
            raise Failure(f"The last sync used {path}, which no longer exists. Run make sync, or make "
                          "with source variables, to select the sources again.")
    return [linux, recorded["revision"], kernfs.get("directory") or kernfs["revision"]]


def sync(root, values, args, release):
    env = {k: v for k, v in os.environ.items() if k != "RESCTRL_BUILD_TARGET_RELEASE"}
    env["RESCTRL_BUILD_PYTHON"] = values.get("PYTHON") or sys.executable
    if release:
        env["RESCTRL_BUILD_TARGET_RELEASE"] = release
    return subprocess.run(["bash", str(root / "scripts/sync-upstream.sh"), *args], env=env,
                          check=False).returncode


def invalidate(root, helper):
    """Fail closed like sync-upstream.sh: a failed attempt leaves no buildable state."""
    with (root / helper.LOCK).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("Source sync/build already in progress") from None
        helper.write_json(root / helper.STATE, {"status": "failed"})


def recorded_line(root, name):
    try:
        match = re.search(rf"^{name}: (.+)$", (root / "upstream/UPSTREAM_TAG").read_text(), re.M)
    except OSError:
        return None
    return match and match[1]


def warn_kdir_mismatch(root, kdir):
    kernfs, target = recorded_line(root, "kernfs"), recorded_line(root, "target")
    upstream = bool(kernfs and re.fullmatch(r"v\d+\.\d+(-rc\d+)?", kernfs))
    try:
        release = kernel_release(kdir)
        # An upstream release serves every kernel built from it.
        mismatch = upstream_tag(release) != kernfs if upstream else bool(target) and target != release
    except Failure:
        return
    if mismatch:
        selected = "" if upstream else f" selected for kernel {target}"
        print(f"warning: the last sync used kernfs {kernfs}{selected}, but KDIR={kdir} is kernel "
              f"{release}. Run make sync to select kernfs for it.", file=sys.stderr)


def auto(root, values, origins, helper):
    explicit = [v for v in SOURCE_VARS if origins.get(v) == "command line"]
    if values["AUTO_SYNC"] == "0":
        if explicit:
            raise Failure(f"{', '.join(explicit)} need a sync, which AUTO_SYNC=0 disables. "
                          "Run make sync with them first.")
        return 0
    status, recorded = source_status(root, helper)
    if status == "valid" and not explicit:
        warn_kdir_mismatch(root, Path(values["KDIR"]))
        return 0
    if status == "stale" and recorded and not explicit:
        try:
            args = recorded_args(recorded)
            kernfs = recorded["kernfs"]
            kernfs = kernfs.get("directory") or f"{kernfs['revision'][:12]} from {kernfs['repository']}"
            summary = (f"  resctrl  {recorded['revision'][:12]} from {recorded['repository']}\n"
                       f"  kernfs   {kernfs}")
        except KeyError:
            args = None
        if args:
            # Syncs before kernfs-source was recorded fell back to an upstream release by default.
            if "directory" not in recorded["kernfs"] and not recorded_line(root, "kernfs-source"):
                label = recorded_line(root, "kernfs") or recorded["kernfs"]["revision"][:12]
                keep = label if re.fullmatch(r"v\d+\.\d+(-rc\d+)?", label) else recorded["kernfs"]["revision"]
                raise Failure(f"The last sync took kernfs from Linux revision {label}, which make no longer "
                              "selects unless KERNFS_REV names it. Run make sync to take kernfs from the "
                              f"target kernel's own source, or make sync KERNFS_REV={keep} to keep it.")
            print(f"Synchronizing sources (sync inputs changed; reusing the last selection):\n{summary}",
                  flush=True)
            return sync(root, values, args, recorded_line(root, "target"))
    try:
        selection = Selection(values, root, fetch=True)
    except BaseException:
        try:
            invalidate(root, helper)
        except Failure:
            pass
        raise
    if status == "valid" and selection.same_as(recorded, helper):
        return 0
    reason = {"valid": f"{', '.join(explicit)} select different sources",
              "stale": "sync inputs changed"}.get(status, "no valid source state")
    print(f"Synchronizing sources ({reason}):\n{selection.describe(values)}", flush=True)
    return sync(root, values, selection.args(), selection.release)


def show_help(root, values, origins, helper):
    print("Usage: make [all|sync|dist|clean|test|help] [VARIABLE=value ...]\n\nVariables:")
    for name, text in HELP:
        origin = origins.get(name, "")
        where = "" if origin == "file" else f"  [{origin}]"
        print(f"  {name} = {values.get(name, '')}{where}\n      {text}")
    print("\nkernfs without KERNFS_REV, first match: SOURCE_CACHE/kernfs/<kernel release>; a full source\n"
          "tree in KDIR or KDIR/source; /usr/src/linux-<kernel release>; a dpkg linux-source tarball from\n"
          "the same package version as KDIR. Otherwise make stops with the scripts/fetch-kernfs.sh command\n"
          "that gets the kernel's source: kernfs never comes from an upstream release unless KERNFS_REV\n"
          "names it.\n")
    print("Sources make would select now:")
    try:
        print(Selection(values, root, fetch=False).describe(values))
    except Failure as error:
        print("  " + str(error).replace("\n", "\n  "))
    try:
        status, recorded = source_status(root, helper)
    except Failure as error:
        status, recorded = str(error), None
    status = {"valid": "valid; make reuses it",
              "stale": "inputs changed; make synchronizes the same sources again",
              "invalid": "none, failed or interrupted; make synchronizes the sources above"}.get(status, status)
    print(f"\nLast sync: {status}")
    tag = root / "upstream/UPSTREAM_TAG"
    if recorded and tag.is_file():
        print("".join("  " + line + "\n" for line in tag.read_text().splitlines()), end="")
    return 0


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("auto", "sync", "help"):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    action, root = sys.argv[1], Path(sys.argv[2]).resolve()
    values, origins = {}, {}
    for item in sys.argv[3:]:
        name, sep, value = item.partition("=")
        if sep and re.fullmatch(r"\w+", name):
            values[name] = value
        else:
            name, _, origin = item.partition(":")
            origins[name] = origin
    # An overridden LINUX_REV has no expected commit unless the caller names one.
    if origins.get("LINUX_REV") != "file" and origins.get("LINUX_COMMIT", "file") == "file":
        values["LINUX_COMMIT"] = ""
    helper = load_state_helper(root)
    try:
        if action == "help":
            return show_help(root, values, origins, helper)
        if action == "auto":
            return auto(root, values, origins, helper)
        invalidate(root, helper)
        selection = Selection(values, root, fetch=True)
        print(f"Synchronizing sources:\n{selection.describe(values)}", flush=True)
        return sync(root, values, selection.args(), selection.release)
    except (Failure, OSError, tarfile.TarError) as error:
        print(f"resctrl-build: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
