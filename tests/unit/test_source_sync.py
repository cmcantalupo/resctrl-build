#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Tests of source selection and patch/compat glue, not Linux algorithms."""
import difflib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
BEFORE = "/* start */\nint value = 0;\n/* end */\n"
AFTER = BEFORE.replace("value = 0", "value = 1")


def fixture_env():
    # Developer hooks or signing policy must not decide fixture commits.
    return dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                GIT_AUTHOR_NAME="Source Sync Test",
                GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_NAME="Source Sync Test",
                GIT_COMMITTER_EMAIL="test@example.invalid")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SourceSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="resctrl sync ")
        self.addCleanup(self.tmp.cleanup)
        # Any fetch a test did not arrange fails locally instead of using the network.
        environment = mock.patch.dict(os.environ, {"LINUX_URL": "file:///nonexistent/resctrl-build-test"})
        environment.start()
        self.addCleanup(environment.stop)
        self.root = Path(self.tmp.name)
        self.work = self.root / "module"
        (self.work / "scripts").mkdir(parents=True)
        (self.work / "patches/pending").mkdir(parents=True)
        for name in ("sync-upstream.sh", "rename.py", "check-kernfs-compat.py", "check-source-state.py",
                     "select-source.py"):
            shutil.copy2(ROOT / "scripts" / name, self.work / "scripts" / name)
        shutil.copy2(ROOT / "Makefile", self.work / "Makefile")
        # The fixtures' v7.3 is not Linux's: tests of the pin set their own.
        self.pin(None)
        shutil.copy2(ROOT / "Kbuild", self.work / "Kbuild")
        (self.work / "scripts/manifest.txt").write_text(
            "fs/resctrl/first.c fs/resctrl/first.c\n"
            "fs/resctrl/second.c fs/resctrl/second.c\n"
            "fs/resctrl/origin origin\n"
            "include/linux/intel_vsec.h ../compat/include/linux/intel_vsec.h\n"
            "include/linux/kernfs.h include/resctrl_compat/linux/resctrl_compat_kernfs.h\n")
        self.patch = self.work / "patches/pending/0001-feature.patch"
        self.patch.write_text("".join(self.diff(name, BEFORE, AFTER)
                                      for name in ("first.c", "second.c")))
        self.linux, self.linux_rev = self.repo("linux", BEFORE, BEFORE)
        self.after, self.after_rev = self.repo("after", AFTER, AFTER)
        # The kernfs of the main linux checkout, for syncs that take resctrl from another one.
        self.linux_kernfs = self.root / "linux-kernfs"
        (self.linux_kernfs / "include/linux").mkdir(parents=True)
        (self.linux_kernfs / "include/linux/kernfs.h").write_text(
            "/* linux kernfs */\nvoid kernfs_show(void);\n")
        self.kdir = self.root / "kernel"
        self.kdir.mkdir()
        (self.kdir / "Makefile").write_text("modules:\n\t@echo MODULE_BUILD\n")

    def pin(self, commit):
        makefile = self.work / "Makefile"
        text = re.sub(r"(?m)^LINUX_COMMIT \?= .*$", f"LINUX_COMMIT ?= {commit or ''}", makefile.read_text())
        makefile.write_text(text)

    @staticmethod
    def diff(name, before, after):
        path = "upstream/fs/resctrl/" + name
        return "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                             "a/" + path, "b/" + path))

    def repo(self, name, first, second):
        path = self.root / name
        path.mkdir()
        env = fixture_env()
        subprocess.run(["git", "init", "-q", str(path)], check=True, env=env)
        for file, content in {"fs/resctrl/first.c": first, "fs/resctrl/second.c": second,
                              "fs/resctrl/origin": name + "\n",
                              "include/linux/intel_vsec.h": "/* " + name + " compat */\n",
                              "include/linux/kernfs.h": "/* " + name + " kernfs */\nvoid kernfs_show(void);\n"}.items():
            target = path / file
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        subprocess.run(["git", "-C", str(path), "add", "."], check=True, env=env)
        subprocess.run(["git", "-C", str(path), "-c", "commit.gpgsign=false",
                        "commit", "-qm", "source fixture"], check=True, env=env)
        sha = subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()
        return path, sha

    def sync(self, source=None, rev=None, kernfs=None):
        args = ["bash", str(self.work / "scripts/sync-upstream.sh")]
        if source is None:
            args += [str(self.linux), self.linux_rev, str(kernfs or self.linux_rev)]
        else:
            args += [str(source), rev, str(kernfs or self.linux_kernfs)]
        return subprocess.run(args, text=True, capture_output=True, check=False)

    def read(self, name):
        return (self.work / "upstream" / name).read_text()

    def build(self, *args):
        # The strict gate: implicit synchronization is tested separately.
        return self.make("AUTO_SYNC=0", *args)

    def make(self, *args, env=None):
        return subprocess.run(["make", "-s", "-C", str(self.work), f"KDIR={self.kdir}", *args],
                              text=True, capture_output=True, check=False,
                              env=dict(os.environ, **(env or {})))

    def release(self, name):
        path = self.kdir / "include/config/kernel.release"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name + "\n")

    def distribution_kernfs(self, release, source, header="void kernfs_show(void);\n"):
        """kernfs as scripts/fetch-kernfs.sh leaves it in SOURCE_CACHE/kernfs/<release>."""
        target = self.work / ".cache/kernfs" / release
        (target / "include/linux").mkdir(parents=True)
        (target / "include/linux/kernfs.h").write_text(header)
        (target / "SOURCE").write_text(source + "\n")
        return target

    def remote(self, name="remote", resctrl=BEFORE):
        """A file:// remote with release tags that serves partial clones, like GitHub."""
        path, _ = self.repo(name, resctrl, resctrl)
        env = fixture_env()
        header = path / "include/linux/kernfs.h"
        for tag, text in (("v6.8", "struct kernfs_node {\n\tstruct kernfs_node\t*parent;\n};\n"
                                   "static inline void *up(struct kernfs_node *kn) { return kn->parent; }\n"),
                          ("v7.3", "struct kernfs_node {\n\tstruct kernfs_node __rcu\t*__parent;\n};\n"
                                   "static inline void *up(struct other *d) { return d->parent; }\n")):
            header.write_text(text + "void kernfs_show(void);\n")
            for args in (["commit", "-qam", tag], ["tag", "-a", tag, "-m", tag]):
                subprocess.run(["git", "-C", str(path), "-c", "commit.gpgsign=false", *args],
                               check=True, env=env)
        for key in ("uploadpack.allowFilter", "uploadpack.allowAnySHA1InWant"):
            subprocess.run(["git", "-C", str(path), "config", key, "true"], check=True, env=env)
        return {"LINUX_URL": "file://" + str(path)}

    def caches(self):
        return sorted(p for p in (self.work / ".cache/linux").iterdir() if p.is_dir())

    def state(self):
        return json.loads((self.work / ".source-state.json").read_text())

    def outputs(self):
        return {str(p.relative_to(self.work)): p.read_bytes()
                for directory in ("upstream", "compat")
                for p in (self.work / directory).rglob("*") if p.is_file()}

    def assert_rejected(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("MODULE_BUILD", result.stdout)

    def direct(self, *goals, dispatcher="direct.mk"):
        # Evaluate actual Kbuild without invoking a compiler or external Linux.
        # Escape the include filename for make; shell probes must quote theirs.
        include = str(self.work / "Kbuild").replace(" ", "\\ ")
        driver = self.root / dispatcher
        driver.parent.mkdir(parents=True, exist_ok=True)
        default = "__clean" if dispatcher == "scripts/Makefile.clean" else "modules"
        driver.write_text(f".DEFAULT_GOAL := {default}\n"
                          f"src := {self.work}\nsrctree := {self.kdir}\nobjtree := {self.kdir}\n"
                          f"include {include}\nmodules probe all:\n\t@echo MODULE_BUILD\n"
                          "clean __clean:\n\t@echo CLEAN_DISPATCH\n")
        return subprocess.run(["make", "-s", "-f", str(driver), *goals],
                              text=True, capture_output=True, check=False)

    def test_regular_linux_applies_pending_patch(self):
        result = self.sync()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(self.read("fs/resctrl/first.c"), AFTER)
        self.assertEqual(self.read("fs/resctrl/second.c"), AFTER)
        self.assertIn("baseline: linux", self.read("UPSTREAM_TAG"))
        self.assertIn(self.linux_rev, self.read("UPSTREAM_TAG"))
        self.assertIn("applied patches/pending/0001-feature.patch", self.read("PENDING_PATCHES"))
        self.assertIn(hashlib.sha256(self.patch.read_bytes()).hexdigest(), self.read("PENDING_PATCHES"))

    def test_fully_present_patch_is_skipped_and_kernfs_comes_from_its_own_source(self):
        result = self.sync(self.after, self.after_rev)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(self.read("origin"), "after\n")
        self.assertEqual(self.read("fs/resctrl/first.c"), AFTER)
        self.assertEqual(self.read("include/resctrl_compat/linux/resctrl_compat_kernfs.h"),
                 "/* linux kernfs */\nvoid resctrl_compat_kernfs_show(void);\n")
        self.assertIn(self.after_rev, self.read("UPSTREAM_TAG"))
        self.assertIn("baseline: linux", self.read("UPSTREAM_TAG"))
        self.assertTrue(self.read("PENDING_PATCHES").startswith("in-baseline "))

    def test_partially_present_change_fails_without_applying_other_file(self):
        self.assertEqual(self.sync().returncode, 0)
        previous = self.outputs()
        source, rev = self.repo("partial", AFTER, BEFORE)
        result = self.sync(source, rev)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not fully present", result.stderr)
        self.assertEqual(self.outputs(), previous)
        self.assert_rejected(self.build())

    def test_conflict_fails_not_silently_skipped(self):
        source, rev = self.repo("conflict", BEFORE.replace("value = 0", "different = 2"), BEFORE)
        result = self.sync(source, rev)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not fully present", result.stderr)
        self.assertFalse((self.work / "upstream").exists())
        self.assertFalse((self.work / "compat").exists())

    def test_repeated_sync_recreates_source_without_duplicate_changes(self):
        for _ in range(2):
            result = self.sync()
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertEqual(self.read("fs/resctrl/first.c"), AFTER)
            self.assertEqual(len(self.read("PENDING_PATCHES").splitlines()), 1)

    def test_missing_source_revision_preserves_previous_output(self):
        self.assertEqual(self.sync().returncode, 0)
        previous = self.read("UPSTREAM_TAG")
        result = self.sync(self.after, "missing-revision")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("UPSTREAM_TAG"), previous)
        self.assert_rejected(self.build())

    def test_missing_kernfs_revision_preserves_previous_output(self):
        self.assertEqual(self.sync().returncode, 0)
        previous = self.read("UPSTREAM_TAG")
        result = self.sync(self.after, self.after_rev, kernfs="missing-kernfs")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("UPSTREAM_TAG"), previous)
        self.assert_rejected(self.build())

    def test_invalid_arguments_do_not_delete_previous_output(self):
        self.assertEqual(self.sync().returncode, 0)
        previous = self.read("UPSTREAM_TAG")
        for args in ([], ["--unknown"], [str(self.linux)] * 4):
            result = subprocess.run(["bash", str(self.work / "scripts/sync-upstream.sh"), *args],
                                    text=True, capture_output=True, check=False)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(self.read("UPSTREAM_TAG"), previous)
            self.assertEqual(self.build().returncode, 0)

    def test_kernfs_directory_remains_independent(self):
        target = self.root / "target source"
        (target / "include/linux").mkdir(parents=True)
        (target / "include/linux/kernfs.h").write_text("/* target __parent; */\nvoid kernfs_show(void);\n")
        result = self.sync(self.after, self.after_rev, kernfs=target)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(self.read("include/resctrl_compat/linux/resctrl_compat_kernfs.h"),
                 "/* target __parent; */\nvoid resctrl_compat_kernfs_show(void);\n")

    def test_permanent_queue_runs_before_pending(self):
        self.patch.write_text(self.diff("first.c", AFTER, AFTER.replace("value = 1", "value = 2")))
        (self.work / "patches/0001-integration.patch").write_text(self.diff("first.c", BEFORE, AFTER))
        result = self.sync()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("value = 2", self.read("fs/resctrl/first.c"))

    def test_empty_pending_queue(self):
        self.patch.unlink()
        result = self.sync()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(self.read("PENDING_PATCHES"), "")

    def test_private_kernfs_only_mechanically_renamed_with_or_without_show(self):
        target = self.root / "target kernfs"
        (target / "include/linux").mkdir(parents=True)
        (target / "fs/kernfs").mkdir(parents=True)
        manifest = self.work / "scripts/manifest.txt"
        manifest.write_text(manifest.read_text() + "fs/kernfs/dir.c fs/kernfs/dir.c\n")
        for native in (False, True):
            with self.subTest(native=native):
                header = "void kernfs_activate(void);\n"
                source = "void kernfs_activate(void) {}\n"
                if native:
                    header += "void kernfs_show(void);\n"
                    source += "void kernfs_show(void) {}\n"
                (target / "include/linux/kernfs.h").write_text(header)
                (target / "fs/kernfs/dir.c").write_text(source)
                for _ in range(2):
                    result = self.sync(self.after, self.after_rev, kernfs=target)
                    self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                    self.assertEqual(self.read("fs/kernfs/dir.c"),
                                     source.replace("kernfs_", "resctrl_compat_kernfs_"))
                    self.assertEqual(self.read("include/resctrl_compat/linux/resctrl_compat_kernfs.h"),
                                     header.replace("kernfs_", "resctrl_compat_kernfs_"))
                    self.assertEqual((target / "fs/kernfs/dir.c").read_text(), source)
                    self.assertEqual((target / "include/linux/kernfs.h").read_text(), header)

    def test_legacy_visibility_check_rejects_uses_added_by_pending_patch(self):
        self.assertEqual(self.sync().returncode, 0)
        previous = self.outputs()
        target = self.root / "legacy kernfs"
        (target / "include/linux").mkdir(parents=True)
        (target / "include/linux/kernfs.h").write_text("/* no visibility API */\n")
        # The extra use is introduced after copying/renaming, not in the input.
        added = AFTER + "void extra(void) { resctrl_compat_kernfs_show(0, true); }\n"
        self.patch.write_text(self.diff("first.c", BEFORE, added))
        result = self.sync(kernfs=target)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unreviewed resctrl_compat_kernfs_show use", result.stderr)
        self.assertEqual(self.outputs(), previous)
        self.assert_rejected(self.build())

        # With a real private API, the stub's caller restriction does not apply.
        (target / "include/linux/kernfs.h").write_text("void kernfs_show(void);\n")
        result = self.sync(kernfs=target)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.read("fs/resctrl/first.c"), added)

    def test_plain_make_keeps_last_source_without_requiring_repositories(self):
        self.assertEqual(self.sync(self.after, self.after_rev).returncode, 0)
        previous = self.read("UPSTREAM_TAG")
        shutil.rmtree(self.linux)
        shutil.rmtree(self.after)
        result = subprocess.run(["make", "-s", "-C", str(self.work), f"KDIR={self.kdir}"],
                                text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("MODULE_BUILD", result.stdout)
        self.assertEqual(self.read("UPSTREAM_TAG"), previous)
        self.assertEqual(self.direct("modules").returncode, 0)

    def test_make_rejects_invalid_flag_or_missing_source_arguments(self):
        for flag in ("AUTO_SYNC=2",):
            result = subprocess.run(["make", "-s", "-C", str(self.work), flag],
                                    text=True, capture_output=True, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("MODULE_BUILD", result.stdout)

    def test_default_revision_must_resolve_to_the_pinned_commit(self):
        url = self.remote()
        self.release("6.8.0-1-generic")
        self.distribution_kernfs("6.8.0-1-generic", "linux-source-6.8.0 6.8.0-1.1")
        result = self.make(env=url)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        sha = self.state()["selection"]["revision"]
        wrong = "0" * 40

        self.pin(wrong)
        result = self.make("sync", env=url)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"resolves to {sha}, not the expected LINUX_COMMIT={wrong}", result.stderr)
        # A failed attempt leaves nothing to build from.
        self.assertNotEqual(self.make(env=url).returncode, 0)

        self.pin(sha)
        result = self.make("sync", env=url)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

        # Existing valid sources are checked against a LINUX_COMMIT given on the command line.
        result = self.make(env=url)
        self.assertNotIn("Synchronizing", result.stdout)
        result = self.make("LINUX_COMMIT=" + sha, env=url)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertNotIn("Synchronizing", result.stdout)
        result = self.make("LINUX_COMMIT=" + wrong, env=url)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"resolves to {sha}, not the expected LINUX_COMMIT={wrong}", result.stderr)

        # An overridden revision is not held to the Makefile's commit...
        self.pin(wrong)
        result = self.make("sync", "LINUX_REV=" + sha, env=url)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        # ...unless the caller names one.
        result = self.make("sync", "LINUX_REV=" + sha, "LINUX_COMMIT=" + wrong, env=url)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not the expected", result.stderr)
        result = self.make("sync", "LINUX_REV=v7.3", "LINUX_COMMIT=" + sha, env=url)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_makefile_pins_the_default_revision_to_a_full_commit(self):
        text = (ROOT / "Makefile").read_text()
        self.assertRegex(text, r"(?m)^LINUX_COMMIT \?= [0-9a-f]{40}$")
        self.assertRegex(text, r"(?m)^LINUX_REV \?= v\d+\.\d+$")

    def test_plain_make_fetches_defaults_into_shallow_cache_once(self):
        url = self.remote()
        self.release("6.8.0-1-generic")
        # The distribution's kernfs, from before v6.15 like v6.8's.
        kernfs = self.distribution_kernfs(
            "6.8.0-1-generic", "linux-source-6.8.0 6.8.0-1.1",
            "/* distribution */\nstruct kernfs_node {\n\tstruct kernfs_node\t*parent;\n};\n"
            "static inline void *up(struct kernfs_node *kn) { return kn->parent; }\nvoid kernfs_show(void);\n")
        result = self.make(env=url)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("no valid source state", result.stdout)
        self.assertIn("distribution source for kernel 6.8.0-1-generic", result.stdout)
        self.assertIn("MODULE_BUILD", result.stdout)
        tag = self.read("UPSTREAM_TAG").splitlines()
        self.assertEqual((tag[0], tag[2], tag[3]),
                         ("v7.3", "kernfs: 6.8.0-1-generic", "kernfs-source: linux-source-6.8.0 6.8.0-1.1"))
        # The pre-v6.15 header gets the RCU-parent rename, probed without history.
        header = self.read("include/resctrl_compat/linux/resctrl_compat_kernfs.h")
        self.assertIn("/* distribution */", header)
        self.assertIn("kn->__parent", header)
        cache, = self.caches()
        for args, expected in ((["rev-parse", "--is-shallow-repository"], "true"),
                               (["config", "remote.origin.promisor"], "true"),
                               (["config", "remote.origin.partialclonefilter"], "blob:none"),
                               # resctrl only: kernfs comes from no upstream release.
                               (["for-each-ref", "--format=%(refname)"], "refs/tags/v7.3")):
            self.assertEqual(subprocess.check_output(["git", "-C", str(cache), *args], text=True).strip(),
                             expected)
        state = self.state()
        for args in ((), ("LINUX_REV=v7.3",), (f"KERNFS_REV={kernfs}",)):
            with self.subTest(args=args):
                result = self.make(*args, env=url)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertNotIn("Synchronizing", result.stdout)
                self.assertEqual(self.state(), state)

        # An upstream release only when KERNFS_REV names it.
        result = self.make("KERNFS_REV=v6.8", env=url)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("KERNFS_REV select different sources", result.stdout)
        sha = subprocess.check_output(["git", "-C", str(cache), "rev-parse", "v6.8^{commit}"], text=True).strip()
        self.assertEqual(self.read("UPSTREAM_TAG").splitlines()[2:4], ["kernfs: v6.8", f"kernfs-source: git {sha}"])
        header = self.read("include/resctrl_compat/linux/resctrl_compat_kernfs.h")
        self.assertNotIn("/* distribution */", header)
        self.assertIn("kn->__parent", header)
        result = self.make("KERNFS_REV=v7.3", env=url)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("KERNFS_REV select different sources", result.stdout)
        # A v6.15+ header keeps unrelated ->parent uses; ancestry checks failed here.
        header = self.read("include/resctrl_compat/linux/resctrl_compat_kernfs.h")
        self.assertIn("d->parent", header)
        self.assertNotIn("d->__parent", header)
        result = self.make(env=url)
        self.assertNotIn("Synchronizing", result.stdout)
        self.assertIn("kernfs: v7.3", self.read("UPSTREAM_TAG"))
        self.assertIn("is kernel 6.8.0-1-generic", result.stderr)

    def test_cache_is_per_remote_and_survives_interrupted_initialization(self):
        first, second = self.remote(), self.remote("other", AFTER)
        self.release("6.8.0-1-generic")
        self.distribution_kernfs("6.8.0-1-generic", "linux-source-6.8.0 6.8.0-1.1")
        select = load("select_source", self.work / "scripts/select-source.py")
        # git init completed, but the remote was never added.
        broken = select.Cache(self.work / ".cache", second["LINUX_URL"]).path
        broken.parent.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--bare", str(broken)], check=True, env=fixture_env())
        result = self.make(env=first)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        revision = self.state()["selection"]["revision"]
        # The same tag in another repository names another commit, not a cache hit.
        result = self.make(f"LINUX_URL={second['LINUX_URL']}")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("LINUX_URL select different sources", result.stdout)
        self.assertNotEqual(self.state()["selection"]["revision"], revision)
        self.assertEqual(self.read("origin"), "other\n")
        self.assertEqual(len(self.caches()), 2)

    def test_network_fetch_is_retried_with_backoff_local_fetch_is_not(self):
        local = self.remote()["LINUX_URL"]
        select = load("select_source", self.work / "scripts/select-source.py")
        real_git, attempts = select.git, []

        def flaky(repo, *args, **kwargs):
            if args[:1] == ("fetch",):
                attempts.append(args)
                if len(attempts) <= failures:
                    return subprocess.CompletedProcess(args, 128, "", "error: 429 Too Many Requests")
            return real_git(repo, *args, **kwargs)

        url = "https://example.invalid/linux.git"
        # The network remote is the local fixture underneath.
        rewrite = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{local}.insteadOf",
                   "GIT_CONFIG_VALUE_0": url}
        for remote, failures, delays, fetched in ((url, 2, [10, 30], True), (url, 3, [10, 30], False),
                                                  (local, 1, [], False)):
            with self.subTest(remote=remote, failures=failures):
                attempts.clear()
                shutil.rmtree(self.work / ".cache", ignore_errors=True)
                cache = select.Cache(self.work / ".cache", remote)
                with mock.patch.dict(os.environ, rewrite), mock.patch.object(select, "git", flaky), \
                        mock.patch.object(select.time, "sleep") as sleep, \
                        mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    if fetched:
                        self.assertRegex(cache.fetch("v7.3", ["fs/resctrl/first.c"]), r"^[0-9a-f]{40}$")
                    else:
                        with self.assertRaisesRegex(select.Failure, "Cannot fetch v7.3 .*\n.*429"):
                            cache.fetch("v7.3", ["fs/resctrl/first.c"])
                self.assertEqual([c.args[0] for c in sleep.call_args_list], delays)
                self.assertEqual(len(attempts), len(delays) + 1)
                self.assertEqual(stderr.getvalue().count("retrying"), len(delays))

    def test_python_override_reaches_sync_and_kbuild_gate(self):
        bin_dir = Path(tempfile.mkdtemp(prefix="resctrl-python-"))
        self.addCleanup(shutil.rmtree, str(bin_dir))
        log, wrapper = bin_dir / "log", bin_dir / "python"
        wrapper.write_text(f'#!/bin/sh\necho "$1" >> {log}\nexec {sys.executable} "$@"\n')
        wrapper.chmod(0o755)
        result = self.make("sync", f"PYTHON={wrapper}", f"LINUX={self.linux}",
                           f"LINUX_REV={self.linux_rev}", f"KERNFS_REV={self.linux_rev}")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        used = {Path(line).name for line in log.read_text().splitlines()}
        self.assertLessEqual({"select-source.py", "check-source-state.py", "rename.py",
                              "check-kernfs-compat.py"}, used)
        log.write_text("")
        self.assertEqual(self.direct("modules", f"RESCTRL_BUILD_PYTHON={wrapper}").returncode, 0)
        self.assertIn("check-source-state.py", log.read_text())

    def test_utf8_sources_sync_when_the_locale_decodes_ascii(self):
        source, rev = self.repo("utf8", BEFORE + "/* caf\u00e9 \u2014 */\n", BEFORE)
        # Python 3.6 (SLES 15) behaves like this under sync-upstream.sh's LC_ALL=C.
        env = dict(os.environ, PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
        result = subprocess.run(["bash", str(self.work / "scripts/sync-upstream.sh"), str(source), rev, rev],
                                text=True, capture_output=True, check=False, env=env)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual((self.work / "upstream/fs/resctrl/first.c").read_bytes(),
                         (AFTER + "/* caf\u00e9 \u2014 */\n").encode())

    def test_an_existing_source_cache_is_made_private(self):
        cache = self.work / ".cache"
        cache.mkdir()
        cache.chmod(0o755)
        result = self.make(f"LINUX={self.linux}", f"LINUX_REV={self.linux_rev}",
                           f"KERNFS_REV={self.linux_rev}")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(cache.stat().st_mode & 0o777, 0o700)

    def test_stale_inputs_resync_the_recorded_selection(self):
        result = self.make(f"LINUX={self.linux}", f"LINUX_REV={self.linux_rev}",
                           f"KERNFS_REV={self.linux_rev}")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        selection = self.state()["selection"]
        manifest = self.work / "scripts/manifest.txt"
        manifest.write_text(manifest.read_text() + "# changed input\n")
        result = self.make()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("reusing the last selection", result.stdout)
        self.assertIn("MODULE_BUILD", result.stdout)
        self.assertEqual(self.state()["selection"], selection)
        self.assertFalse((self.work / ".cache").exists())
        manifest.write_text(manifest.read_text() + "# changed again\n")
        shutil.rmtree(self.linux)
        result = self.make()
        self.assert_rejected(result)
        self.assertIn("no longer exists", result.stderr)

    def test_auto_sync_disabled_never_fetches(self):
        result = self.make("AUTO_SYNC=0")
        self.assert_rejected(result)
        self.assertIn("Run make, or make sync", result.stderr)
        result = self.make("AUTO_SYNC=0", "LINUX_REV=v7.3")
        self.assert_rejected(result)
        self.assertIn("AUTO_SYNC=0", result.stderr)
        self.assertFalse((self.work / ".cache").exists())

    def test_kernel_without_its_kernfs_source_fails_before_fetching(self):
        # The fixture path has spaces: the printed commands must still work.
        helper = shlex.quote(str(self.work / "scripts/fetch-kernfs.sh"))
        for release, command in (
                ("5.14.0-687.el9.x86_64", f"\n  {helper} dnf 5.14.0-687.el9.x86_64\nthen run make again"),
                ("6.4.0-150600.23.103-default", f"\n  {helper} zypper 6.4.0-150600.23.103-default\n"),
                # Not a known distribution kernel here: dpkg owns no fixture KDIR.
                ("6.8.0-1-generic", f"\n    {helper} <dnf|tdnf|zypper|apt> 6.8.0-1-generic\n")):
            with self.subTest(release=release):
                self.release(release)
                result = self.make()
                self.assert_rejected(result)
                self.assertIn(f"No kernfs source for kernel {release}.", result.stderr)
                self.assertIn(command, result.stderr)
                self.assertIn("KERNFS_REV to a directory", result.stderr)
                if "<dnf|" not in command:
                    # A distribution kernel is never pointed at an upstream release.
                    self.assertNotIn("KERNFS_REV=v", result.stderr)
                self.assertFalse((self.work / ".cache/linux").exists())
                self.assertEqual(self.state(), {"status": "failed"})
        # The upstream release is offered only for a kernel no distribution claims, as a choice.
        self.assertIn("KERNFS_REV=v6.8 names its upstream release explicitly", result.stderr)
        # The source as scripts/fetch-kernfs.sh leaves it is found by kernel release.
        release = "5.14.0-687.el9.x86_64"
        self.distribution_kernfs(release, "kernel 5.14.0-687.el9", "/* rhel kernfs */\nvoid kernfs_show(void);\n")
        self.release(release)
        result = self.make(f"LINUX={self.linux}", f"LINUX_REV={self.linux_rev}")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        tag = self.read("UPSTREAM_TAG")
        self.assertIn(f"\nkernfs: {release}\nkernfs-source: kernel 5.14.0-687.el9\n", tag)
        self.assertIn(f"target: {release}", tag)
        self.assertIn("rhel kernfs", self.read("include/resctrl_compat/linux/resctrl_compat_kernfs.h"))
        self.assertNotIn("warning", self.make().stderr)
        # A directory label carries no version: the recorded target detects the change.
        self.release("5.14.0-688.el9.x86_64")
        result = self.make()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn(f"selected for kernel {release}, but KDIR=", result.stderr)

    def test_the_printed_command_gets_the_source_that_make_then_records(self):
        # As a user pastes it on a Fedora host; scripts/fetch-kernfs.sh's fake package managers.
        fake = load("test_fetch_kernfs", ROOT / "tests/unit/test_fetch_kernfs.py")
        shutil.copy2(ROOT / "scripts/fetch-kernfs.sh", self.work / "scripts")
        shutil.copy2(ROOT / "scripts/check-rpm-signature.sh", self.work / "scripts")
        kver, vr = "7.2.13-100.fc43.x86_64", "7.2.13-100.fc43"
        self.release(kver)
        source = (f"LINUX={self.linux}", f"LINUX_REV={self.linux_rev}")
        result = self.make(*source)
        self.assert_rejected(result)
        [command] = [line.strip() for line in result.stderr.splitlines() if "fetch-kernfs.sh" in line]
        stubs, sysroot, tmp = self.root / "bin", self.root / "sysroot", self.root / "tmp"
        for path in (stubs, sysroot / "etc/yum.repos.d", sysroot / "etc/pki/rpm-gpg", tmp):
            path.mkdir(parents=True)
        (sysroot / "etc/yum.repos.d/fixture.repo").write_text(
            "[fedora]\ngpgcheck=1\ngpgkey=file:///etc/pki/rpm-gpg/KEY\n")
        (sysroot / "etc/pki/rpm-gpg/KEY").write_text("key\n")
        (sysroot / "etc/os-release").write_text('ID=fedora\nVERSION_ID="43"\n')
        (self.root / "fake").write_text(fake.FAKE)
        (self.root / "fake").chmod(0o755)
        for name in fake.COMMANDS:
            (stubs / name).symlink_to(self.root / "fake")
        srpm = self.root / f"kernel-{vr}.src.rpm"
        srpm.write_text("source rpm\n")
        conf = self.root / "conf.json"
        conf.write_text(json.dumps({
            "kernfs": ["fs/kernfs/dir.c", "include/linux/kernfs.h"], "srpm": str(srpm),
            "rpm_qf": f"kernel-devel-{vr}.x86_64 kernel-{vr}.src.rpm",
            "prepared": {f"kernel-7.2.13-build/kernel-7.2.13/linux-{kver}": "fedora"}}))
        env = {k: v for k, v in os.environ.items() if k != "SOURCE_CACHE"}
        env.update(PATH=f"{stubs}:{os.environ['PATH']}", FAKE_CONF=str(conf), FAKE_TRACE=str(self.root / "trace"),
                   RESCTRL_BUILD_SYSROOT=str(sysroot), TMPDIR=str(tmp))
        fetched = subprocess.run(["bash", "-c", command], env=env, text=True, capture_output=True, check=False)
        self.assertEqual(fetched.returncode, 0, fetched.stderr)
        result = self.make(*source)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn(f"distribution source for kernel {kver}", result.stdout)
        self.assertIn(f"\nkernfs: {kver}\nkernfs-source: kernel {vr}\n", self.read("UPSTREAM_TAG"))
        self.assertIn("fedora include/linux/kernfs.h",
                      self.read("include/resctrl_compat/linux/resctrl_compat_kernfs.h"))

    def test_kernfs_source_names_the_package_a_kernfs_directory_came_from(self):
        manifest = self.work / "scripts/manifest.txt"
        manifest.write_text(manifest.read_text() + "fs/kernfs/dir.c fs/kernfs/dir.c\n"
                            "fs/kernfs/kernfs-internal.h fs/kernfs/kernfs-internal.h\n")
        kernfs = self.root / "usr src/linux-6.4.0-150600.23.103"
        for path in ("include/linux/kernfs.h", "fs/kernfs/dir.c", "fs/kernfs/kernfs-internal.h"):
            (kernfs / path).parent.mkdir(parents=True, exist_ok=True)
            (kernfs / path).write_text("void kernfs_show(void);\n")
        stubs, trace = self.root / "bin", self.root / "trace"
        stubs.mkdir()
        # rpm and dpkg-query as they answer for owned and unowned files.
        for name, body in (("rpm", '[ "$1" = -qf ] || exit 2\n'
                                   '[ -n "$FAKE_RPM" ] || { echo "file $4 is not owned by any package"; exit 1; }\n'
                                   'printf "%s" "$FAKE_RPM"\n'),
                           ("dpkg-query", 'case $1 in\n-S) printf "%s" "$FAKE_DPKG"; [ -n "$FAKE_DPKG" ] ;;\n'
                                          '-W) echo "$4 6.8.0-147.147" ;;\n*) exit 2 ;;\nesac\n')):
            (stubs / name).write_text(f'#!/bin/sh\nprintf "%s\\n" "{name} $*" >> "{trace}"\n{body}')
            (stubs / name).chmod(0o755)
        dir_c = kernfs / "fs/kernfs/dir.c"
        cases = (({"SOURCE": "kernel 5.14.0-687.61.1.el9_8\n", "FAKE_RPM": "other 1-1\n"},
                  "kernel 5.14.0-687.61.1.el9_8"),
                 ({"FAKE_RPM": "kernel-source 6.4.0-150600.23.103.1\n"}, "kernel-source 6.4.0-150600.23.103.1"),
                 ({"FAKE_RPM": "kernel-devel 6.4.0-1.1\nkernel-source 6.4.0-1.1\n"}, "unknown"),
                 ({"FAKE_DPKG": f"linux-source-6.8.0: {dir_c}\n"}, "linux-source-6.8.0 6.8.0-147.147"),
                 ({"FAKE_DPKG": f"linux-source-6.8.0, linux-other: {dir_c}\n"}, "unknown"),
                 ({}, "unknown"))
        for env, expected in cases:
            with self.subTest(expected=expected, env=sorted(env)):
                trace.write_text("")
                source = kernfs / "SOURCE"
                source.unlink(missing_ok=True)
                if "SOURCE" in env:
                    source.write_text(env["SOURCE"])
                result = subprocess.run(
                    ["bash", str(self.work / "scripts/sync-upstream.sh"), str(self.linux), self.linux_rev, str(kernfs)],
                    env=dict(os.environ, PATH=f"{stubs}:{os.environ['PATH']}", FAKE_RPM=env.get("FAKE_RPM", ""),
                             FAKE_DPKG=env.get("FAKE_DPKG", "")),
                    text=True, capture_output=True, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"\nkernfs: linux-6.4.0-150600.23.103\nkernfs-source: {expected}\n",
                              self.read("UPSTREAM_TAG"))
                calls = trace.read_text().splitlines()
                if "SOURCE" in env:
                    self.assertEqual(calls, [])
                else:
                    # Only the fs/kernfs/*.c files: SUSE's kernel-devel may own the headers.
                    self.assertEqual(calls[0], f"rpm -qf --qf %{{NAME}} %{{VERSION}}-%{{RELEASE}}\\n {dir_c}")
        previous = self.outputs()
        for content in ("kernel\n", "kernel 1-1 extra\n", "", "kernel 1-1;reboot\n"):
            with self.subTest(source=content):
                (kernfs / "SOURCE").write_text(content)
                result = self.sync(kernfs=kernfs)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("SOURCE does not hold '<package> <version>'", result.stderr)
                self.assertEqual(self.outputs(), previous)
                self.assert_rejected(self.build())

    def test_stale_sync_of_the_former_upstream_fallback_is_not_reused(self):
        manifest = self.work / "scripts/manifest.txt"
        tag = self.work / "upstream/UPSTREAM_TAG"
        for label, keep in (("v6.8", "v6.8"), (self.linux_rev[:7], self.linux_rev)):
            with self.subTest(label=label):
                result = self.make(f"LINUX={self.linux}", f"LINUX_REV={self.linux_rev}",
                                   f"KERNFS_REV={self.linux_rev}")
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                # As a sync before kernfs-source was recorded left it, then a git pull.
                text = re.sub(r"(?m)^kernfs-source: .*\n", "", tag.read_text())
                tag.write_text(re.sub(r"(?m)^kernfs: .*$", f"kernfs: {label}", text))
                manifest.write_text(manifest.read_text() + "# changed input\n")
                result = self.make()
                self.assert_rejected(result)
                self.assertIn(f"The last sync took kernfs from Linux revision {label}", result.stderr)
                self.assertIn(f"or make sync KERNFS_REV={keep} to keep it.", result.stderr)
        # A distribution kernfs directory of such a sync is reused.
        kernfs = self.distribution_kernfs("5.14.0-687.el9.x86_64", "kernel 5.14.0-687.el9")
        result = self.make(f"LINUX={self.linux}", f"LINUX_REV={self.linux_rev}", f"KERNFS_REV={kernfs}")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        tag.write_text(re.sub(r"(?m)^kernfs-source: .*\n", "", tag.read_text()))
        manifest.write_text(manifest.read_text() + "# changed again\n")
        result = self.make()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("reusing the last selection", result.stdout)
        self.assertIn("kernfs-source: kernel 5.14.0-687.el9\n", tag.read_text())

    def test_failed_selection_invalidates_the_previous_sync(self):
        bad = (f"LINUX={self.linux}", "LINUX_REV=missing", f"KERNFS_REV={self.linux_rev}")
        for args in (("sync", *bad), bad):
            with self.subTest(args=args[0]):
                self.assertEqual(self.sync().returncode, 0)
                result = self.make(*args)
                self.assert_rejected(result)
                self.assertIn("has no missing", result.stderr)
                self.assertEqual(self.state(), {"status": "failed"})
                self.assert_rejected(self.build())
        # Help and AUTO_SYNC=0 refusals are not sync attempts.
        self.assertEqual(self.sync().returncode, 0)
        state = self.state()
        self.assertEqual(self.make("help", "LINUX_REV=missing").returncode, 0)
        self.assert_rejected(self.make("AUTO_SYNC=0", "LINUX_REV=missing"))
        self.assertEqual(self.state(), state)

    def test_help_lists_variables_and_resolves_without_fetching(self):
        self.release("6.8.0-1-generic")
        result = self.make("help", "LINUX_REV=v7.1")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        for name in ("KDIR", "LINUX", "LINUX_URL", "LINUX_REV", "KERNFS_REV", "SOURCE_CACHE", "AUTO_SYNC",
                     "STUBS", "FORCE_TASK_MAP",
                     "FORCE_PMT_DVSEC", "PYTHON"):
            self.assertRegex(result.stdout, rf"\n  {name} = ")
        self.assertIn("LINUX_REV = v7.1  [command line]", result.stdout)
        # Without the kernel's source, help shows make's failure and its instructions.
        self.assertIn("No kernfs source for kernel 6.8.0-1-generic.", result.stdout)
        self.assertIn("scripts/fetch-kernfs.sh' <dnf|tdnf|zypper|apt> 6.8.0-1-generic", result.stdout)
        self.assertIn("Last sync: none", result.stdout)
        result = self.make("help", "KERNFS_REV=v6.8")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("kernfs   v6.8 from", result.stdout)
        self.assertIn(": KERNFS_REV\n", result.stdout)
        kernfs = self.distribution_kernfs("6.8.0-1-generic", "linux-source-6.8.0 6.8.0-1.1")
        result = self.make("help")
        self.assertIn(f"kernfs   {kernfs}: distribution source for kernel 6.8.0-1-generic", result.stdout)
        self.assertFalse((self.work / ".cache/linux").exists())

    def test_missing_failed_in_progress_and_corrupt_state_reject_both_entries(self):
        self.assert_rejected(self.build())
        self.assert_rejected(self.direct("modules"))
        self.assertEqual(self.sync().returncode, 0)
        state = self.work / ".source-state.json"
        good = state.read_bytes()
        for content in (None, b'{"status":"failed"}', b'{"status":"in-progress"}', b'{}', b'{', b'[]'):
            with self.subTest(content=content):
                if content is None:
                    state.unlink()
                else:
                    state.write_bytes(content)
                self.assert_rejected(self.build())
                self.assert_rejected(self.direct("modules"))
        state.write_bytes(good)
        self.assertEqual(self.build().returncode, 0)
        self.assertEqual(self.direct("modules").returncode, 0)
        self.assertEqual(self.direct("modules", "KERNELRELEASE=fixture",
                         f"KBUILD_EXTMOD={self.work}").returncode, 0)

    def test_changed_inputs_generated_and_compat_bytes_reject_both_entries(self):
        self.assertEqual(self.sync().returncode, 0)
        for name in ("scripts/manifest.txt", "scripts/rename.py", "scripts/check-kernfs-compat.py",
                     "scripts/check-source-state.py", "scripts/sync-upstream.sh", "scripts/select-source.py",
                     "Kbuild", "Makefile",
                     "patches/pending/0001-feature.patch", "upstream/fs/resctrl/first.c",
                     "upstream/UPSTREAM_TAG", "upstream/PENDING_PATCHES",
                     "compat/include/linux/intel_vsec.h"):
            with self.subTest(name=name):
                path = self.work / name
                before = path.read_bytes()
                path.write_bytes(before + b"\n")
                self.assert_rejected(self.build())
                self.assert_rejected(self.direct("modules"))
                path.write_bytes(before)
        self.assertEqual(self.build().returncode, 0)

    def test_missing_generated_file_and_added_source_reject(self):
        self.assertEqual(self.sync().returncode, 0)
        path = self.work / "upstream/fs/resctrl/first.c"
        before = path.read_bytes()
        path.unlink()
        self.assert_rejected(self.build())
        path.write_bytes(before)
        extra = self.work / "upstream/include/injected.h"
        extra.write_text("/* new include */\n")
        self.assert_rejected(self.build())
        extra.unlink()
        # A completed build must not invalidate its own source snapshot.
        for name in ("first.o", ".first.o.cmd", ".first.o.d", ".first.o.tmp", "first.su",
                     "first.dwo", "first.gcno", "first.i", "first.s", "first.lst"):
            (path.parent / name).write_bytes(b"build output")
        self.assertEqual(self.build().returncode, 0)
        extra = self.work / "upstream/fs/resctrl/injected.S"
        extra.write_text("/* new assembler source */\n")
        self.assert_rejected(self.build())

    def test_queue_inventory_and_all_effective_patch_hashes_are_bound(self):
        for name in ("patches/0000.patch", "patches/pending/0000.patch"):
            with self.subTest(name=name):
                self.assertEqual(self.sync().returncode, 0)
                path = self.work / name
                path.write_text(self.diff("first.c", BEFORE, AFTER))
                self.assert_rejected(self.build())
                path.unlink()
        base = self.work / "patches/0000.patch"
        base.write_text(self.diff("first.c", BEFORE, AFTER))
        self.patch.unlink()
        self.assertEqual(self.sync().returncode, 0)
        self.assertEqual(self.state()["queues"]["permanent"], ["patches/0000.patch"])
        before = base.read_bytes()
        base.write_bytes(before + b"\n")
        self.assert_rejected(self.build())
        base.write_bytes(before)
        base.unlink()
        self.assert_rejected(self.build())

    def test_late_permanent_failure_preserves_tree_and_copied_compat(self):
        self.assertEqual(self.sync().returncode, 0)
        previous = self.outputs()
        (self.work / "patches/9999-broken.patch").write_text(
            self.diff("first.c", "absent\n", "replacement\n"))
        result = self.sync()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.outputs(), previous)
        self.assertEqual(self.state()["status"], "failed")
        self.assert_rejected(self.build())
        self.assertEqual(list(self.work.glob(".source-stage.*")), [])
        (self.work / "patches/9999-broken.patch").unlink()
        # Restoring inputs cannot resurrect a stamp after a failed attempt.
        self.assert_rejected(self.build())
        self.assertEqual(self.sync().returncode, 0)
        self.assertEqual(self.build().returncode, 0)

    def test_directory_identity_and_source_switches(self):
        target = self.root / "target kernfs source"
        (target / "include/linux").mkdir(parents=True)
        (target / "fs/kernfs").mkdir(parents=True)
        header = target / "include/linux/kernfs.h"
        header.write_text("void kernfs_show(void);\n")
        unrelated = target / "fs/kernfs/not-in-manifest.c"
        unrelated.write_text("/* directory identity */\n")
        self.assertEqual(self.sync(kernfs=target).returncode, 0)
        first = self.state()
        self.assertEqual(first["selection"]["revision"], self.linux_rev)
        self.assertEqual(first["selection"]["kernfs"]["files"]["include/linux/kernfs.h"],
                         hashlib.sha256(header.read_bytes()).hexdigest())
        unrelated.write_text("/* changed directory identity */\n")
        self.assertEqual(self.sync(kernfs=target).returncode, 0)
        self.assertNotEqual(first["identity"], self.state()["identity"])
        self.assertEqual(first["generated"], self.state()["generated"])
        self.assertEqual(self.sync(self.after, self.after_rev, kernfs=target).returncode, 0)
        self.assertEqual(self.state()["selection"]["revision"], self.after_rev)
        self.assertIn("after compat", (self.work / "compat/include/linux/intel_vsec.h").read_text())
        shutil.rmtree(target)
        self.assertEqual(self.build().returncode, 0)
        self.assertEqual(self.sync().returncode, 0)
        self.assertEqual(self.state()["selection"]["baseline"], "linux")
        self.assertEqual(self.state()["selection"]["kernfs"]["revision"], self.linux_rev)

    def test_a_new_source_record_or_directory_alone_selects_again(self):
        # Identical kernfs files, but kernfs-source and the kernfs label must follow the selection.
        first = self.root / "a/6.8.0-1-generic"
        (first / "include/linux").mkdir(parents=True)
        (first / "include/linux/kernfs.h").write_text("void kernfs_show(void);\n")
        (first / "SOURCE").write_text("linux-source-6.8.0 6.8.0-1.1\n")
        second = self.root / "b/6.8.0-2-generic"
        shutil.copytree(first, second)
        source = (f"LINUX={self.linux}", f"LINUX_REV={self.linux_rev}")
        result = self.make(*source, f"KERNFS_REV={first}")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("\nkernfs: 6.8.0-1-generic\nkernfs-source: linux-source-6.8.0 6.8.0-1.1\n",
                      self.read("UPSTREAM_TAG"))
        self.assertEqual(self.state()["selection"]["kernfs"]["files"]["SOURCE"],
                         hashlib.sha256(b"linux-source-6.8.0 6.8.0-1.1\n").hexdigest())
        result = self.make(*source, f"KERNFS_REV={first}")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertNotIn("Synchronizing sources", result.stdout)
        # First another directory with the same files and record, then a new record alone.
        for change, record in (("directory", "6.8.0-1.1"), ("SOURCE", "6.8.0-1.2")):
            with self.subTest(change=change):
                (second / "SOURCE").write_text(f"linux-source-6.8.0 {record}\n")
                result = self.make(*source, f"KERNFS_REV={second}")
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertIn("Synchronizing sources", result.stdout)
                self.assertIn("MODULE_BUILD", result.stdout)
                self.assertIn(f"\nkernfs: 6.8.0-2-generic\nkernfs-source: linux-source-6.8.0 {record}\n",
                              self.read("UPSTREAM_TAG"))

    def test_direct_kbuild_probe_exception_never_allows_modules(self):
        # A probe-only fixture has no module/kernel context. No variable can
        # turn the exception on for modules, mixed goals, or the default goal.
        self.assertEqual(self.direct("probe").returncode, 0)
        for goals in ((), ("modules",), ("probe", "modules"),
                      ("probe", "KERNELRELEASE=fixture"), ("probe", "KBUILD_EXTMOD=fixture")):
            with self.subTest(goals=goals):
                self.assert_rejected(self.direct(*goals))

    def test_kbuild_names_the_module_after_resctrl_modname(self):
        # Direct Kbuild use takes the Makefile's default; make passes any other.
        default = re.search(r"^RESCTRL_MODNAME \?= (\w+)$", (ROOT / "Makefile").read_text(), re.M)[1]
        include = str(self.work / "Kbuild").replace(" ", "\\ ")
        driver = self.root / "names.mk"
        driver.write_text(f"src := {self.work}\nsrctree := {self.kdir}\nobjtree := {self.kdir}\n"
                          f"include {include}\n"
                          "probe:\n\t@echo '$(obj-m)|$($(RESCTRL_MODNAME)-y)|$(ccflags-y)'\n")
        for args, name in (((), default), (("RESCTRL_MODNAME=other_name",), "other_name")):
            with self.subTest(name=name):
                result = subprocess.run(["make", "-s", "-f", str(driver), "probe", *args],
                                        text=True, capture_output=True, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                obj, objects, flags = result.stdout.strip().split("|")
                self.assertEqual(obj, f"{name}.o")
                self.assertIn("compat/module.o", objects.split())
                self.assertIn(f"-DRESCTRL_COMPAT_TRACE_SYSTEM={name}", flags.split())
        for name in ("", "dash-name", "1st"):
            with self.subTest(name=name):
                result = subprocess.run(["make", "-s", "-f", str(driver), "probe", f"RESCTRL_MODNAME={name}"],
                                        text=True, capture_output=True, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("RESCTRL_MODNAME must be a C identifier", result.stderr)

    def test_clean_dispatcher_accepts_missing_failed_and_stale_state(self):
        # Only synthetic recipes print a marker: never clean this repository
        # or any real kernel tree.
        context = ("KERNELRELEASE=fixture", f"KBUILD_EXTMOD={self.work}")
        for state in ("missing", "failed", "in-progress", "stale", "ready"):
            with self.subTest(state=state):
                if state in ("stale", "ready"):
                    self.assertEqual(self.sync().returncode, 0)
                    if state == "stale":
                        (self.work / "upstream/fs/resctrl/first.c").write_text(BEFORE)
                elif state != "missing":
                    (self.work / ".source-state.json").write_text(json.dumps({"status": state}))
                for goals in ((), ("__clean",)):
                    with self.subTest(goals=goals):
                        result = self.direct(*goals, *context, dispatcher="scripts/Makefile.clean")
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertIn("CLEAN_DISPATCH", result.stdout)
                        self.assertNotIn("MODULE_BUILD", result.stdout)
                if state != "ready":
                    self.assert_rejected(self.direct("modules", *context))

    def test_clean_dispatcher_exception_never_allows_building_goals(self):
        context = ("KERNELRELEASE=fixture", f"KBUILD_EXTMOD={self.work}")
        for state in ("missing", "stale"):
            with self.subTest(state=state):
                if state == "stale":
                    self.assertEqual(self.sync().returncode, 0)
                    (self.work / "upstream/fs/resctrl/first.c").write_text(BEFORE)
                for goals in (("modules",), ("all",), ("__clean", "modules"),
                              ("modules", "__clean"), ("__clean", "all"), ("probe",)):
                    with self.subTest(goals=goals):
                        result = self.direct(*goals, *context, dispatcher="scripts/Makefile.clean")
                        self.assert_rejected(result)
                        self.assertIn("Source state is not buildable", result.stderr)
                        self.assertNotIn("CLEAN_DISPATCH", result.stdout)
                # Goal names are not evidence that Makefile.clean included us.
                for goals in (("clean",), ("__clean",), ("clean", "modules"),
                              ("modules", "MAKECMDGOALS=clean"),
                              ("modules", "MAKECMDGOALS=__clean")):
                    with self.subTest(goals=goals):
                        self.assert_rejected(self.direct(*goals, *context,
                                                         dispatcher="scripts/Makefile.build"))

    def test_exclusive_sync_lock_rejects_both_build_entry_points(self):
        self.assertEqual(self.sync().returncode, 0)
        with (self.work / ".source-sync.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assert_rejected(self.build())
            self.assert_rejected(self.direct("modules"))
            self.assertNotEqual(self.sync().returncode, 0)
        self.assertEqual(self.build().returncode, 0)

    def test_normal_make_holds_lock_until_child_build_exits(self):
        self.assertEqual(self.sync().returncode, 0)
        before = self.state()
        (self.kdir / "Makefile").write_text("modules:\n\t@echo MODULE_BUILD\n\t@read answer\n")
        proc = subprocess.Popen(["make", "-s", "-C", str(self.work), f"KDIR={self.kdir}"],
                                text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        try:
            self.assertTrue(select.select([proc.stdout], [], [], 10)[0], "build did not start")
            self.assertEqual(proc.stdout.readline().strip(), "MODULE_BUILD")
            result = self.sync(self.after, self.after_rev)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("already in progress", result.stderr)
            self.assertEqual(self.state(), before)
        finally:
            stdout, stderr = proc.communicate("done\n", timeout=10)
        self.assertEqual(proc.returncode, 0, stdout + stderr)

    def test_actual_sync_in_progress_and_late_input_drift_preserve_outputs(self):
        target = self.root / "mutable target kernfs"
        (target / "include/linux").mkdir(parents=True)
        header = target / "include/linux/kernfs.h"
        header.write_text("void kernfs_show(void);\n")
        rename = self.work / "scripts/rename.py"
        original = rename.read_text()
        for changed in (rename, header):
            with self.subTest(changed=changed.name):
                rename.write_text(original)
                self.assertEqual(self.sync(kernfs=target).returncode, 0)
                previous = self.outputs()
                rename.write_text("import sys\nprint('SYNC_READY', flush=True)\n"
                                  "sys.stdin.readline()\n" + original)
                proc = subprocess.Popen(["bash", str(self.work / "scripts/sync-upstream.sh"),
                                         str(self.linux), self.linux_rev, str(target)],
                                        text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE)
                try:
                    self.assertTrue(select.select([proc.stdout], [], [], 10)[0], "sync did not start")
                    self.assertEqual(proc.stdout.readline().strip(), "SYNC_READY")
                    self.assertEqual(self.state()["status"], "in-progress")
                    self.assertEqual(self.outputs(), previous)
                    self.assert_rejected(self.build())
                    self.assert_rejected(self.direct("modules"))
                    changed.write_text(changed.read_text() + "\n")
                finally:
                    stdout, stderr = proc.communicate("continue\n", timeout=10)
                self.assertNotEqual(proc.returncode, 0, stdout + stderr)
                self.assertIn("changed before publication", stderr)
                self.assertEqual(self.outputs(), previous)
                self.assertEqual(self.state()["status"], "failed")
                self.assert_rejected(self.build())

    def test_publication_refuses_symlink_into_external_compat_tree(self):
        self.assertEqual(self.sync().returncode, 0)
        external = self.root / "external headers"
        shutil.move(str(self.work / "compat/include"), external)
        (self.work / "compat/include").symlink_to(external, target_is_directory=True)
        before = (external / "linux/intel_vsec.h").read_bytes()
        tree = {name: data for name, data in self.outputs().items() if name.startswith("upstream/")}
        result = self.sync(self.after, self.after_rev)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlink in generated path", result.stderr)
        self.assertEqual((external / "linux/intel_vsec.h").read_bytes(), before)
        self.assertEqual({name: data for name, data in self.outputs().items()
                          if name.startswith("upstream/")}, tree)
        self.assert_rejected(self.build())

    def test_publication_error_rolls_back_upstream_and_copied_compat(self):
        self.assertEqual(self.sync().returncode, 0)
        previous = self.outputs()
        stage = self.root / "publication stage"
        shutil.copytree(self.work, stage)
        state = self.state()
        del state["generated"], state["identity"]
        (stage / ".source-state.json").write_text(json.dumps(state))
        (stage / "upstream/fs/resctrl/first.c").write_text("/* new generation */\n")
        compat = "compat/include/linux/intel_vsec.h"
        (stage / compat).write_text("/* new compat generation */\n")
        # The shell invalidates state before entering publication.
        (self.work / ".source-state.json").write_text('{"status":"in-progress"}\n')
        spec = importlib.util.spec_from_file_location("source_state", ROOT / "scripts/check-source-state.py")
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        replace = os.replace

        def fail_new_header(src, dst):
            if src == stage / compat:
                raise OSError("injected publication failure")
            return replace(src, dst)

        with mock.patch.object(helper.os, "replace", side_effect=fail_new_header):
            with self.assertRaisesRegex(OSError, "injected publication failure"):
                helper.publish(self.work, stage)
        self.assertEqual(self.outputs(), previous)
        self.assert_rejected(self.build())


class DefaultKernfsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="resctrl select ")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.select = load("select_source", ROOT / "scripts/select-source.py")
        (self.root / "scripts").mkdir()
        (self.root / "scripts/manifest.txt").write_text(
            "fs/resctrl/monitor.c fs/resctrl/monitor.c\nfs/kernfs/dir.c fs/kernfs/dir.c\n"
            "include/linux/kernfs.h include/resctrl_compat/linux/resctrl_compat_kernfs.h\n")
        self.kdir = self.root / "kdir"
        (self.kdir / "include/config").mkdir(parents=True)
        (self.kdir / "include/config/kernel.release").write_text("6.8.0-146-generic\n")
        self.src = self.root / "usr src"
        self.src.mkdir()
        patcher = mock.patch.object(self.select, "SRC", self.src)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_upstream_tag_for_kernel_release(self):
        for release, tag in (("6.8.0-146-generic", "v6.8"), ("7.0.12", "v7.0"), ("6.19.0-rc1", "v6.19-rc1"),
                             ("6.12.43+deb13-amd64", "v6.12"), ("6.6.157.1-1.azl3", "v6.6"),
                             ("7.2.9-100.fc43.x86_64", "v7.2")):
            self.assertEqual(self.select.upstream_tag(release), tag)

    def test_without_its_source_a_kernel_fails_with_its_familys_command(self):
        helper = shlex.quote(str(self.root / "scripts/fetch-kernfs.sh"))
        default, other = self.root / ".cache", self.root / "other cache"
        for release, family in (("5.14.0-687.61.1.el9_8.x86_64", "dnf"), ("6.12.0-211.68.1.el10_2.x86_64", "dnf"),
                                ("7.2.13-100.fc43.x86_64", "dnf"), ("6.1.180-225.360.amzn2023.x86_64", "dnf"),
                                ("6.6.159.1-2.azl3", "tdnf"), ("6.4.0-150600.23.103-default", "zypper"),
                                ("6.12.0-160000.40-default", "zypper"), ("6.8.0-147-generic", "apt"),
                                ("6.12.113+deb13-amd64", "apt"), ("7.0.12", None), ("6.19.0-rc1", None)):
            (self.kdir / "include/config/kernel.release").write_text(release + "\n")
            owner = "linux-headers-" + release if family == "apt" else None
            for cache in (default, other):
                with self.subTest(release=release, cache=cache.name), \
                        mock.patch.object(self.select, "dpkg_owner", lambda path: owner), \
                        mock.patch.object(self.select, "dpkg_source", lambda package: None), \
                        self.assertRaises(self.select.Failure) as caught:
                    self.select.default_kernfs(self.root, self.kdir, cache, True)
                text = str(caught.exception)
                self.assertTrue(text.startswith(f"No kernfs source for kernel {release}. "), text)
                # Only dnf and tdnf write into SOURCE_CACHE.
                env = f"SOURCE_CACHE={shlex.quote(str(other))} " if (
                    cache == other and family not in ("zypper", "apt")) else ""
                if family:
                    self.assertIn(f"\n  {env}{helper} {family} {shlex.quote(release)}\nthen run make again.", text)
                    self.assertNotIn("KERNFS_REV=v", text)
                else:
                    self.assertIn(f"\n    {env}{helper} <dnf|tdnf|zypper|apt> {release}\n", text)
                    self.assertIn("set KDIR to its source tree", text)
                    self.assertIn(f"KERNFS_REV={self.select.upstream_tag(release)} names its upstream release", text)
                self.assertTrue(text.endswith("include/linux/kernfs.h from exactly this kernel's source."), text)
                self.assertFalse(cache.exists())

    def test_an_extraction_without_its_source_record_is_extracted_again(self):
        tarball = self.src / "linux-source-6.8.0.tar.xz"
        with tarfile.open(tarball, "w:xz") as archive:
            for name in ("linux-source-6.8.0/fs/kernfs/dir.c", "linux-source-6.8.0/include/linux/kernfs.h"):
                info = tarfile.TarInfo(name)
                info.size = len(b"tarball\n")
                archive.addfile(info, io.BytesIO(b"tarball\n"))
        cache = self.root / "cache"
        extracted = cache / "kernfs/6.8.0-146-generic"
        for path in ("fs/kernfs/dir.c", "include/linux/kernfs.h"):
            (extracted / path).parent.mkdir(parents=True, exist_ok=True)
            (extracted / path).write_text("older\n")
        owners = {str(self.kdir.resolve()): "linux-headers-6.8.0-146-generic", str(tarball): "linux-source-6.8.0"}
        for tarball_there, expected in ((False, "older\n"), (True, "tarball\n"), (True, "tarball\n")):
            with self.subTest(tarball=tarball_there, expected=expected), \
                    mock.patch.object(self.select, "dpkg_owner",
                                      lambda path: owners.get(str(path)) if tarball_there else None), \
                    mock.patch.object(self.select, "dpkg_source", lambda package: "linux 6.8.0-146.146"):
                directory, reason = self.select.default_kernfs(self.root, self.kdir, cache, True)
                self.assertEqual(directory, extracted)
                self.assertEqual((directory / "fs/kernfs/dir.c").read_text(), expected)
                if tarball_there:
                    self.assertEqual((directory / "SOURCE").read_text(), "linux-source-6.8.0 6.8.0-146.146\n")
        # Recorded now: taken as it is.
        self.assertEqual(reason, "distribution source for kernel 6.8.0-146-generic")

    def test_a_new_source_version_of_the_same_release_is_extracted_again(self):
        # Debian and Ubuntu can update a kernel's source package without changing its release.
        tarball = self.src / "linux-source-6.8.0.tar.xz"

        def install(text):
            with tarfile.open(tarball, "w:xz") as archive:
                for name in ("linux-source-6.8.0/fs/kernfs/dir.c", "linux-source-6.8.0/include/linux/kernfs.h"):
                    info = tarfile.TarInfo(name)
                    info.size = len(text)
                    archive.addfile(info, io.BytesIO(text))

        cache = self.root / "cache"
        extracted = cache / "kernfs/6.8.0-146-generic"
        owners = {str(self.kdir.resolve()): "linux-headers-6.8.0-146-generic", str(tarball): "linux-source-6.8.0"}
        # The headers' source version, the installed linux-source's and its content.
        for headers, source, text in (("6.8.0-146.146", "6.8.0-146.146", "first\n"),
                                      ("6.8.0-146.147", "6.8.0-146.146", None),
                                      ("6.8.0-146.147", "6.8.0-146.147", "second\n"),
                                      ("6.8.0-146.147", "6.8.0-146.147", "second\n")):
            install((text or "first\n").encode())
            with self.subTest(headers=headers, source=source), \
                    mock.patch.object(self.select, "dpkg_owner", lambda path: owners.get(str(path))), \
                    mock.patch.object(self.select, "dpkg_source", lambda package: "linux " + (
                        headers if package.startswith("linux-headers") else source)):
                if text is None:
                    # The old extraction is not this kernel's source: the helper installs the new one.
                    with self.assertRaisesRegex(self.select.Failure, r"fetch-kernfs\.sh' apt 6\.8\.0-146-generic\n"):
                        self.select.default_kernfs(self.root, self.kdir, cache, True)
                    self.assertEqual((extracted / "fs/kernfs/dir.c").read_text(), "first\n")
                    continue
                directory, reason = self.select.default_kernfs(self.root, self.kdir, cache, True)
                self.assertEqual(directory, extracted)
                self.assertEqual((directory / "fs/kernfs/dir.c").read_text(), text)
                self.assertEqual((directory / "SOURCE").read_text(), f"linux-source-6.8.0 {source}\n")
        # Recorded now: taken as it is.
        self.assertEqual(reason, "distribution source for kernel 6.8.0-146-generic")
        self.assertEqual(sorted(p.name for p in (cache / "kernfs").iterdir()),
                         ["6.8.0-146-generic", "6.8.0-146-generic.lock"])

    def test_a_stale_extraction_does_not_hide_a_later_source_tree(self):
        cache = self.root / "cache"
        extracted = cache / "kernfs/6.8.0-146-generic"
        for path in ("fs/kernfs/dir.c", "include/linux/kernfs.h"):
            (extracted / path).parent.mkdir(parents=True, exist_ok=True)
            (extracted / path).write_text("stale\n")
        (extracted / "SOURCE").write_text("linux-source-6.8.0 6.8.0-146.146\n")
        owners = {str(self.kdir.resolve()): "linux-headers-6.8.0-146-generic"}
        for tree, reason in ((self.kdir / "source", "kernel source tree linked from KDIR"),
                             (self.src / "linux-6.8.0-146-generic", "distribution source")):
            with self.subTest(tree=tree.name):
                for path in ("fs/kernfs/dir.c", "include/linux/kernfs.h"):
                    (tree / path).parent.mkdir(parents=True, exist_ok=True)
                    (tree / path).write_text("tree\n")
                # The headers moved on to a new source version; no linux-source tarball.
                with mock.patch.object(self.select, "dpkg_owner", lambda path: owners.get(str(path))), \
                        mock.patch.object(self.select, "dpkg_source", lambda package: "linux 6.8.0-146.147"):
                    directory, found = self.select.default_kernfs(self.root, self.kdir, cache, True)
                self.assertEqual(directory, tree.resolve())
                self.assertEqual(found, f"{reason} for kernel 6.8.0-146-generic")
                self.assertEqual((extracted / "fs/kernfs/dir.c").read_text(), "stale\n")
                shutil.rmtree(tree)

    def test_only_same_package_version_linux_source_is_extracted(self):
        tarball = self.src / "linux-source-6.8.0/linux-source-6.8.0.tar.xz"
        tarball.parent.mkdir()
        members = {"linux-source-6.8.0/fs/kernfs/dir.c": b"dir\n",
                   "linux-source-6.8.0/include/linux/kernfs.h": b"kernfs\n",
                   "linux-source-6.8.0/fs/kernfs/../../evil": b"outside\n",
                   "linux-source-6.8.0/include/linux/sysfs.h": b"unrelated\n"}
        with tarfile.open(tarball, "w:xz") as archive:
            for name, data in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        owners = {str(self.kdir.resolve()): "linux-headers-6.8.0-146-generic", str(tarball): "linux-source-6.8.0"}
        for version, expected in (("linux 6.8.0-146.146", "extracted"), ("linux 6.8.0-147.147", "missing")):
            with self.subTest(version=version), \
                    mock.patch.object(self.select, "dpkg_owner", lambda path: owners.get(str(path))), \
                    mock.patch.object(self.select, "dpkg_source", lambda package: (
                        "linux 6.8.0-146.146" if package.startswith("linux-headers") else version)):
                cache = self.root / f"cache {expected}"
                # An interrupted or hand-made extraction is replaced, not reused.
                (cache / "kernfs/6.8.0-146-generic/fs/kernfs").mkdir(parents=True)
                (cache / "kernfs/6.8.0-146-generic/fs/kernfs/stale.c").write_text("stale\n")
                if expected == "missing":
                    # Another version's source is no source: no upstream fallback either.
                    with self.assertRaisesRegex(self.select.Failure, r"fetch-kernfs\.sh' apt 6\.8\.0-146-generic\n"):
                        self.select.default_kernfs(self.root, self.kdir, cache, True)
                    continue
                directory, reason = self.select.default_kernfs(self.root, self.kdir, cache, True)
                self.assertEqual(directory, cache / "kernfs/6.8.0-146-generic")
                self.assertIn("linux-source-6.8.0 6.8.0-146.146", reason)
                self.assertEqual(sorted(str(p.relative_to(directory)) for p in directory.rglob("*")
                                        if p.is_file()), ["SOURCE", "fs/kernfs/dir.c", "include/linux/kernfs.h"])
                self.assertEqual((directory / "SOURCE").read_text(), "linux-source-6.8.0 6.8.0-146.146\n")
                self.assertFalse((cache / "kernfs/evil").exists())
                self.assertEqual(sorted(p.name for p in (cache / "kernfs").iterdir()),
                                 ["6.8.0-146-generic", "6.8.0-146-generic.lock"])


class PatchQueueTests(unittest.TestCase):
    def test_patches_name_files_of_the_copied_tree(self):
        # sync-upstream.sh applies both queues with -p1 in the copied tree, not in Linux.
        copied = {"upstream/" + line.split()[1]
                  for line in (ROOT / "scripts/manifest.txt").read_text().splitlines()
                  if line.strip() and not line.startswith("#")}
        for patch in sorted((ROOT / "patches").glob("**/*.patch")):
            paths = re.findall(r"^(?:---|\+\+\+) [ab]/(\S+)", patch.read_text(), re.M)
            with self.subTest(patch=str(patch.relative_to(ROOT))):
                self.assertTrue(paths)
                for path in paths:
                    self.assertTrue(path in copied or (ROOT / path).is_file(), path)


class CompatibilityTests(unittest.TestCase):
    def test_flex_backfill_passes_count_and_uses_host_macro_when_present(self):
        source = (ROOT / "compat/kcompat.h").read_text()
        macro = re.search(r"#ifndef kzalloc_flex\n.*?\n#endif", source, re.S)[0]
        # Fake Linux allocators record arguments; do not duplicate/test Linux's
        # overflow arithmetic. struct_size supplies that guarantee on targets.
        common = """#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#define GFP_KERNEL 42
static size_t seen_count;
static int seen_flags, calls;
static void *allocate(size_t count, int flags)
{ seen_count = count; seen_flags = flags; calls++; return NULL; }
struct flex { int count; long *values[]; };
"""
        with tempfile.TemporaryDirectory() as directory:
            for native in (False, True):
                code = common
                code += ("#define kzalloc_flex(P, M, N) allocate(N, 99)\n" if native else
                         "#define struct_size(P, M, N) (N)\n#define kzalloc(S, F) allocate(S, F)\n")
                code += macro + "\nint main(void) {\nstruct flex *p; size_t count = 3;\n"
                code += "p = kzalloc_flex(*p, values, count++);\n"
                code += f"assert(p == NULL && seen_count == 3 && count == 4 && calls == 1 && seen_flags == {99 if native else 42});\n"
                code += "p = kzalloc_flex(*p, values, SIZE_MAX);\nassert(p == NULL && seen_count == SIZE_MAX);\nreturn 0; }\n"
                binary = str(Path(directory) / "flex")
                subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-x", "c", "-",
                                "-o", binary], input=code, text=True, check=True)
                subprocess.run([binary], check=True)

    def test_nodes_per_package_backfill_counts_only_nodes_with_cpus(self):
        source = (ROOT / "compat/kcompat.h").read_text()
        block = re.search(r"#ifndef RESCTRL_COMPAT_HAVE_TOPOLOGY_NUM_NODES_PER_PACKAGE.*?\n#endif\n",
                          source, re.S)[0]
        common = """#include <assert.h>
#define NUMA_NO_NODE (-1)
#define DIV_ROUND_UP(n, d) (((n) + (d) - 1) / (d))
typedef struct { unsigned long bits; } nodemask_t;
#define nodes_clear(m) ((m).bits = 0)
#define node_set(n, m) ((m).bits |= 1UL << (n))
#define nodes_weight(m) __builtin_popcountl((m).bits)
static int cpu_node[8], cpu_present[8], packages;
/* Nodes 2 and 3 hold only memory. */
#define num_possible_nodes() 4
#define for_each_present_cpu(cpu) for ((cpu) = 0; (cpu) < 8; (cpu)++) if (cpu_present[cpu])
#define cpu_to_node(cpu) cpu_node[cpu]
#define topology_max_packages() packages
"""
        main = """int main(void)
{
    /* Two packages with one node of CPUs each. */
    int i;
    packages = 2;
    for (i = 0; i < 8; i++) {
        cpu_node[i] = i / 4;
        cpu_present[i] = 1;
    }
    cpu_node[7] = NUMA_NO_NODE;
    assert(topology_num_nodes_per_package() == 1);
    /* Absent hotplug slots that numa_init_array() mapped onto the memory-only nodes. */
    cpu_present[5] = cpu_present[6] = 0;
    cpu_node[5] = 2;
    cpu_node[6] = 3;
    assert(topology_num_nodes_per_package() == 1);
    /* SNC 2: four nodes with CPUs over two packages. */
    for (i = 0; i < 8; i++) {
        cpu_node[i] = i / 2;
        cpu_present[i] = 1;
    }
    assert(topology_num_nodes_per_package() == 2);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "linux").mkdir()
            for header in ("nodemask.h", "topology.h"):
                (Path(directory) / "linux" / header).write_text("")
            binary = str(Path(directory) / "nodes")
            subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-I", directory,
                            "-x", "c", "-", "-o", binary],
                           input=common + block + main, text=True, check=True)
            subprocess.run([binary], check=True)

    def test_copied_exports_removed_without_touching_calls(self):
        spec = importlib.util.spec_from_file_location("rename", ROOT / "scripts/rename.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        text = ('EXPORT_SYMBOL(one);\nEXPORT_SYMBOL_GPL(two);\n'
                'EXPORT_SYMBOL_NS_GPL(three, "INTEL_PMT");\n'
                'EXPORT_SYMBOL_NS_GPL(four, INTEL_PMT);\nthree();\n')
        self.assertEqual(module.rename(text, "intel_aet.c"), "three();\n")

    def test_names_shared_with_the_kernel_follow_the_module_name(self):
        # Kbuild supplies both at build time, so RESCTRL_MODNAME needs no resync.
        spec = importlib.util.spec_from_file_location("rename", ROOT / "scripts/rename.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.rename("#undef TRACE_SYSTEM\n#define TRACE_SYSTEM resctrl\n", "monitor_trace.h"),
                         "#undef TRACE_SYSTEM\n#define TRACE_SYSTEM RESCTRL_COMPAT_TRACE_SYSTEM\n")
        self.assertEqual(module.rename('#define pr_fmt(fmt)\t"resctrl: " fmt\n', "monitor.c"),
                         '#define pr_fmt(fmt)\tKBUILD_MODNAME ": " fmt\n')
        self.assertEqual(module.rename('kernfs_node_cache = kmem_cache_create("kernfs_node_cache",\n',
                                       "fs/kernfs/mount.c"),
                         'resctrl_compat_kernfs_node_cache = kmem_cache_create(KBUILD_MODNAME '
                         '"_kernfs_node_cache",\n')

    def test_kernfs_lock_allocation_failure_returns_before_use(self):
        # compat/module.c then fails the load; kernfs_mutex_init() would oops.
        spec = importlib.util.spec_from_file_location("rename", ROOT / "scripts/rename.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        text = ("static void __init kernfs_lock_init(void)\n{\n"
                "\tkernfs_locks = kmalloc_obj(struct kernfs_global_locks);\n"
                "\tWARN_ON(!kernfs_locks);\n\n\tkernfs_mutex_init();\n}\n")
        self.assertEqual(module.rename(text, "fs/kernfs/mount.c"),
                         "static void __init resctrl_compat_kernfs_lock_init(void)\n{\n"
                         "\tresctrl_compat_kernfs_locks = "
                         "kmalloc_obj(struct resctrl_compat_kernfs_global_locks);\n"
                         "\tif (!resctrl_compat_kernfs_locks)\n\t\treturn;\n\n"
                         "\tresctrl_compat_kernfs_mutex_init();\n}\n")

    def test_cpumask_initializer_for_both_storage_types(self):
        source = (ROOT / "compat/kcompat.h").read_text()
        macro = re.search(r"#ifndef CPUMASK_VAR_NULL\n.*?\n#endif\n#endif", source, re.S)[0]
        with tempfile.TemporaryDirectory() as directory:
            for offstack in (False, True):
                code = "#include <stddef.h>\n"
                code += ("#define CONFIG_CPUMASK_OFFSTACK 1\ntypedef void *cpumask_var_t;\n" if offstack
                         else "typedef struct { unsigned long bits[2]; } cpumask_var_t[1];\n")
                code += macro + "\ncpumask_var_t mask = CPUMASK_VAR_NULL;\n"
                subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", "-x", "c", "-c", "-",
                                "-o", str(Path(directory) / "mask.o")], input=code, text=True, check=True)


if __name__ == "__main__":
    unittest.main()
