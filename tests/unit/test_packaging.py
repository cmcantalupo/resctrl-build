#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Package versions, make dist and packaging templates, without containers."""
import fnmatch
import importlib.util
import io
import os
from pathlib import Path
import posixpath
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
EPOCH = '1791860400'  # 2026-10-13 03:00 UTC, 10-12 in the commits' -0700 zone.


def fixture_env(**extra):
    return dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                GIT_AUTHOR_NAME='Packaging Test', GIT_AUTHOR_EMAIL='test@example.invalid',
                GIT_COMMITTER_NAME='Packaging Test', GIT_COMMITTER_EMAIL='test@example.invalid',
                GIT_AUTHOR_DATE=f'@{EPOCH} -0700', GIT_COMMITTER_DATE=f'@{EPOCH} -0700',
                LINUX_URL='file:///nonexistent/resctrl-build-test', **extra)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='resctrl packaging ')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = fixture_env()

    def git(self, directory, *args):
        return subprocess.run(['git', '-C', str(directory), '-c', 'core.hooksPath=/dev/null',
                               '-c', 'commit.gpgsign=false', '-c', 'tag.gpgsign=false', *args],
                              env=self.env, check=True, text=True, capture_output=True).stdout

    def commit(self, directory, message='fixture'):
        self.git(directory, 'add', '-A')
        self.git(directory, 'commit', '-qm', message)
        return self.git(directory, 'rev-parse', 'HEAD').strip()


class VersionTests(Fixture):
    def setUp(self):
        super().setUp()
        self.repo = self.root / 'repo'
        (self.repo / 'packaging').mkdir(parents=True)
        shutil.copy2(ROOT / 'packaging/version.sh', self.repo / 'packaging/version.sh')
        self.git(self.root, 'init', '-q', str(self.repo))
        self.first = self.commit(self.repo)

    def version(self, repo=None):
        return subprocess.run(['bash', str(ROOT / 'packaging/version.sh'), str(repo or self.repo)],
                              env=self.env, text=True, capture_output=True)

    def test_untagged_snapshots_count_every_commit_and_use_the_utc_commit_date(self):
        self.assertEqual(self.version().stdout, f'0+git20261013.1.g{self.first[:12]}\n')
        (self.repo / 'file').write_text('change\n')
        second = self.commit(self.repo)
        self.assertEqual(self.version().stdout, f'0+git20261013.2.g{second[:12]}\n')

    def test_release_tags_give_the_release_and_count_snapshots_after_it(self):
        self.git(self.repo, 'tag', '-a', '-m', 'release', 'v1.2.3')
        self.assertEqual(self.version().stdout, '1.2.3\n')
        (self.repo / 'file').write_text('change\n')
        second = self.commit(self.repo)
        self.assertEqual(self.version().stdout, f'1.2.3+git20261013.1.g{second[:12]}\n')
        # RC tags are now supported; they give their own version if on-commit.
        self.git(self.repo, 'tag', 'v1.3.0-rc1')
        self.assertEqual(self.version().stdout, '1.3.0~rc1\n')
        (self.repo / 'file').write_text('change2\n')
        third = self.commit(self.repo)
        # And they reset the count for snapshots after them.
        self.assertEqual(self.version().stdout, f'1.3.0~rc1+git20261013.1.g{third[:12]}\n')
        self.git(self.repo, 'tag', 'dev')
        self.assertEqual(self.version().stdout, f'1.3.0~rc1+git20261013.1.g{third[:12]}\n')

    def test_release_wins_over_rc_on_same_commit(self):
        self.git(self.repo, 'tag', 'v1.2.3-rc1')
        self.assertEqual(self.version().stdout, '1.2.3~rc1\n')
        self.git(self.repo, 'tag', 'v1.2.3')
        self.assertEqual(self.version().stdout, '1.2.3\n')

    def test_malformed_rc_tags_are_ignored(self):
        self.git(self.repo, 'tag', 'v1.2.3')
        for tag in ('v1.3.0-rc', 'v1.3.0-rc01', 'v1.3.0rc1', 'v1.3.0-beta1', 'dev'):
            with self.subTest(tag=tag):
                self.git(self.repo, 'tag', tag)
                self.assertEqual(self.version().stdout, '1.2.3\n')

    def test_buildinfo_records_compiler_from_auto_conf(self):
        import shlex
        self.tmp_kdir = self.root / 'tmp_kdir'
        (self.tmp_kdir / 'include/config').mkdir(parents=True)
        cc_version = 'gcc 12.2.0'
        (self.tmp_kdir / 'include/config/auto.conf').write_text(f'CONFIG_CC_VERSION_TEXT={cc_version}\n')
        # We need some other files for buildinfo.sh to succeed
        (self.root / 'upstream').mkdir(parents=True, exist_ok=True)
        (self.root / 'upstream/UPSTREAM_TAG').write_text('v7.2\nkernfs: fixture\nkernfs-source: fixture 1\n')
        (self.root / 'packaging').mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / 'packaging/buildinfo.sh', self.root / 'packaging/buildinfo.sh')

        env = dict(self.env, LABEL='fixture', KVER='1.0', KDIR=str(self.tmp_kdir),
                   MODDIR='/lib/modules/1.0', RESCTRL_MODNAME='fixture_module')

        result = subprocess.run(['bash', str(self.root / 'packaging/buildinfo.sh'), 'apt', '/tmp/pkgs'],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

        # Parse output into a dict
        record = {}
        for line in result.stdout.splitlines():
            if '=' in line:
                k, v = line.split('=', 1)
                record[k] = shlex.split(v)[0] if v else ''

        self.assertEqual(record.get('KERNEL_CC'), cc_version)

    def test_nearer_malformed_tags_do_not_hide_the_last_release(self):

        self.git(self.repo, 'tag', 'v1.2.3')
        (self.repo / 'file').write_text('change\n')
        second = self.commit(self.repo)
        for tag in ('v2.0.0.1', 'v2.0', 'v3.0.0.0', 'v2.0.0v', 'v02.0.0x'):
            self.git(self.repo, 'tag', tag)
        self.assertEqual(self.version().stdout, f'1.2.3+git20261013.1.g{second[:12]}\n')
        self.git(self.repo, 'tag', 'v1.3.0')
        self.assertEqual(self.version().stdout, '1.3.0\n')

    def test_uncommitted_or_untracked_files_mark_the_version_dirty(self):
        self.git(self.repo, 'tag', 'v1.2.3')
        for name in ('packaging/version.sh', 'untracked'):
            with self.subTest(path=name):
                path = self.repo / name
                previous = path.read_text() if path.exists() else None
                path.write_text('#!/bin/bash\n' if previous is None else previous + '\n')
                self.assertEqual(self.version().stdout, f'1.2.3+git20261013.0.g{self.first[:12]}.dirty\n')
                if previous is None:
                    path.unlink()
                else:
                    path.write_text(previous)
        self.assertEqual(self.version().stdout, '1.2.3\n')

    def test_shallow_clones_and_missing_commits_are_refused(self):
        (self.repo / 'file').write_text('change\n')
        self.commit(self.repo)
        shallow = self.root / 'shallow'
        self.git(self.root, 'clone', '-q', '--depth=1', 'file://' + str(self.repo), str(shallow))
        result = self.version(shallow)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('shallow clone', result.stderr)
        empty = self.root / 'empty'
        self.git(self.root, 'init', '-q', str(empty))
        self.assertIn('has no commit', self.version(empty).stderr)

    @unittest.skipUnless(shutil.which('dpkg'), 'dpkg compares Debian versions')
    def test_snapshots_sort_between_releases(self):
        ordered = ['0+git20261012.1.gaaaaaaaaaaaa', '0+git20261013.2.gbbbbbbbbbbbb', '0.1.0~rc1',
                   '0.1.0~rc1+git20261014.1.gcccccccccccc', '0.1.0~rc2', '0.1.0',
                   '0.1.0+git20261014.1.gcccccccccccc', '0.1.0+git20261014.1.gcccccccccccc.dirty',
                   '0.1.0+git20261014.2.gdddddddddddd', '0.1.1']
        for lower, higher in zip(ordered, ordered[1:]):
            with self.subTest(lower=lower, higher=higher):
                subprocess.run(['dpkg', '--compare-versions', lower, 'lt', higher], check=True)


class DistTests(Fixture):
    def setUp(self):
        super().setUp()
        self.work = self.root / 'module'
        (self.work / 'scripts').mkdir(parents=True)
        (self.work / 'packaging').mkdir()
        (self.work / 'compat').mkdir()
        for name in ('sync-upstream.sh', 'rename.py', 'check-kernfs-compat.py', 'check-source-state.py',
                     'select-source.py'):
            shutil.copy2(ROOT / 'scripts' / name, self.work / 'scripts' / name)
        for name in ('Makefile', 'Kbuild', '.gitignore', 'packaging/dist.sh', 'packaging/version.sh', 'packaging/buildinfo.sh'):
            shutil.copy2(ROOT / name, self.work / name)
        (self.work / 'scripts/manifest.txt').write_text(
            'fs/resctrl/first.c fs/resctrl/first.c\n'
            'include/linux/kernfs.h include/resctrl_compat/linux/resctrl_compat_kernfs.h\n')
        (self.work / 'compat/module.c').write_text('/* compat */\n')
        self.git(self.root, 'init', '-q', str(self.work))
        self.commit_sha = self.commit(self.work)
        self.linux = self.root / 'linux'
        (self.linux / 'fs/resctrl').mkdir(parents=True)
        (self.linux / 'include/linux').mkdir(parents=True)
        (self.linux / 'fs/resctrl/first.c').write_text('int first;\n')
        (self.linux / 'include/linux/kernfs.h').write_text('void kernfs_show(void);\n')
        self.git(self.root, 'init', '-q', str(self.linux))
        self.linux_rev = self.commit(self.linux)
        self.kdir = self.root / 'kernel'
        self.kdir.mkdir()
        (self.kdir / 'Makefile').write_text('modules:\n\t@echo MODULE_BUILD\n')
        sync = subprocess.run(['bash', str(self.work / 'scripts/sync-upstream.sh'), str(self.linux),
                               self.linux_rev, self.linux_rev], env=self.env, text=True, capture_output=True)
        self.assertEqual(sync.returncode, 0, sync.stderr)
        # Kbuild output beside sources and ignored files stay out of the tarball.
        (self.work / 'upstream/fs/resctrl/first.o').write_bytes(b'object')
        (self.work / 'compat/module.o').write_bytes(b'object')
        self.out = self.root / 'dist'

    def make(self, directory, *args, env=None):
        return subprocess.run(['make', '-s', '-C', str(directory), 'AUTO_SYNC=0', f'KDIR={self.kdir}', *args],
                              env=env or self.env, text=True, capture_output=True)

    def dist(self, *args, env=None):
        result = self.make(self.work, 'dist', f'DIST_DIR={self.out}', *args, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return Path(result.stdout.strip())

    def test_tarball_holds_the_tree_and_synchronized_sources_and_builds_offline(self):
        tarball = self.dist()
        version = f'0+git20261013.1.g{self.commit_sha[:12]}'
        self.assertEqual(tarball, self.out / f'resctrl-build-{version}.tar.gz')
        prefix = f'resctrl-build-{version}/'
        with tarfile.open(tarball) as archive:
            members = {m.name: m for m in archive.getmembers()}
            provenance = archive.extractfile(prefix + 'PROVENANCE').read().decode()
            self.assertTrue(all(name.startswith(prefix) for name in members))
            self.assertTrue(all(m.uid == 0 and m.gid == 0 and m.mtime == int(EPOCH) for m in members.values()))
            names = {name[len(prefix):] for name in members}
            for name in ('Makefile', 'Kbuild', 'compat/module.c', 'packaging/dist.sh', '.source-state.json',
                         '.source-sync.lock', 'upstream/fs/resctrl/first.c', 'upstream/UPSTREAM_TAG',
                         'upstream/include/resctrl_compat/linux/resctrl_compat_kernfs.h', 'PROVENANCE'):
                self.assertIn(name, names)
            for name in ('compat/module.o', 'upstream/fs/resctrl/first.o'):
                self.assertNotIn(name, names)
            self.assertFalse(any(name.startswith('.git/') for name in names))
            # codeql[py/tarslip] the test extracts the tarball it just built, with filter='data'
            archive.extractall(self.root / 'extracted',
                               **({'filter': 'data'} if hasattr(tarfile, 'data_filter') else {}))
        self.assertIn(f'version: {version}\ncommit: {self.commit_sha}\nresctrl: ', provenance)
        self.assertIn(f'kernfs: {self.linux_rev[:7]}\nkernfs-source: git {self.linux_rev}\n', provenance)
        self.assertIn('baseline: linux\npending patches:\n', provenance)
        # No Linux checkout, network or git repository is needed to build it.
        shutil.rmtree(self.linux)
        result = self.make(self.root / 'extracted' / prefix)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('MODULE_BUILD', result.stdout)

    def test_an_extracted_tarball_is_a_docker_build_context_that_rebuilds(self):
        tarball = self.dist('RESCTRL_BUILD_VERSION=1.2.3')
        with tarfile.open(tarball) as archive:
            # codeql[py/tarslip] the test extracts the tarball it just built, with filter='data'
            archive.extractall(self.root / 'extracted',
                               **({'filter': 'data'} if hasattr(tarfile, 'data_filter') else {}))
        context = self.root / 'extracted/resctrl-build-1.2.3'
        # As docker/<label>/Dockerfile copies it, syncs, and packaging/build-package.sh runs make dist.
        ignored = [line[1:] for line in (ROOT / '.dockerignore').read_text().splitlines()
                   if line.startswith('/')]
        for path in list(context.iterdir()):
            if any(fnmatch.fnmatchcase(path.name, pattern) for pattern in ignored):
                shutil.rmtree(path) if path.is_dir() else path.unlink()
        sync = subprocess.run(['bash', str(context / 'scripts/sync-upstream.sh'), str(self.linux),
                               self.linux_rev, self.linux_rev], env=self.env, text=True, capture_output=True)
        self.assertEqual(sync.returncode, 0, sync.stderr)
        self.git(context, 'init', '-q')
        rebuilt = self.make(context, 'dist', f'DIST_DIR={self.root / "rebuilt"}', 'RESCTRL_BUILD_VERSION=1.2.3')
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)

    def test_repeated_dist_into_the_tree_stays_clean_and_identical(self):
        tarballs = []
        for _ in range(2):
            result = self.make(self.work, 'dist')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            tarball = Path(result.stdout.strip())
            tarballs.append((tarball, tarball.read_bytes()))
        (first, first_bytes), (second, second_bytes) = tarballs
        self.assertEqual(first.parent, self.work)
        self.assertEqual(first, second)
        self.assertNotIn('dirty', first.name)
        self.assertEqual(first_bytes, second_bytes)
        with tarfile.open(second) as archive:
            self.assertFalse([m.name for m in archive.getmembers() if '.tar' in m.name])
        self.assertEqual(self.git(self.work, 'status', '--porcelain'), '')

    def test_explicit_version_commit_and_timestamp_are_reproducible(self):
        env = fixture_env(RESCTRL_BUILD_COMMIT='f' * 40, SOURCE_DATE_EPOCH='1700000000')
        first = self.dist('RESCTRL_BUILD_VERSION=1.2.3', env=env).read_bytes()
        self.assertEqual(self.dist('RESCTRL_BUILD_VERSION=1.2.3', env=env).read_bytes(), first)
        with tarfile.open(fileobj=io.BytesIO(first)) as archive:
            provenance = archive.extractfile('resctrl-build-1.2.3/PROVENANCE').read().decode()
            self.assertEqual({m.mtime for m in archive.getmembers()}, {1700000000})
        self.assertTrue(provenance.startswith(f'version: 1.2.3\ncommit: {"f" * 40}\n'))

    def test_invalid_state_versions_and_trees_are_refused(self):
        for version in ('1.2.3-1', 'v1.2.3', '1 2', '../1'):
            with self.subTest(version=version):
                result = self.make(self.work, 'dist', f'DIST_DIR={self.out}', f'RESCTRL_BUILD_VERSION={version}')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('invalid version', result.stderr)
        (self.work / 'upstream/fs/resctrl/first.c').write_text('changed\n')
        result = self.make(self.work, 'dist', f'DIST_DIR={self.out}')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Source state rejected', result.stderr)
        self.assertFalse(self.out.exists() and any(self.out.iterdir()))
        shutil.rmtree(self.work / '.git')
        result = subprocess.run(['bash', str(self.work / 'packaging/dist.sh'), str(self.work), str(self.out),
                                 '1.2.3'], env=self.env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not the top of a git work tree', result.stderr)

    def test_buildinfo_records_compiler_from_auto_conf(self):
        # Setup auto.conf in the kernel build tree
        config_dir = self.kdir / 'include/config'
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / 'auto.conf').write_text('CONFIG_CC_VERSION_TEXT=gcc 12.2.0\n')
        # Also add .config for fallback
        (self.kdir / '.config').write_text('CONFIG_CC_VERSION_TEXT="gcc 11.0.0"\n')

        result = subprocess.run(['bash', str(self.work / 'packaging/buildinfo.sh'), 'dnf', str(self.out)],
                                env={**self.env, 'LABEL': 'test', 'KVER': '1.0', 'KDIR': str(self.kdir), 'MODDIR': str(self.kdir / 'mod'), 'RESCTRL_MODNAME': 'resctrl'},
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        # Decode shell-quoted output.
        output = {}
        for line in result.stdout.splitlines():
            if '=' in line:
                k, v = line.split('=', 1)
                output[k] = shlex.split(v.strip())[0]
        self.assertEqual(output.get('KERNEL_CC'), 'gcc 12.2.0')

class TemplateTests(unittest.TestCase):
    def test_every_template_placeholder_is_supplied_by_build_package(self):
        script = (ROOT / 'packaging/build-package.sh').read_text()
        supplied = set(re.findall(r'\b([A-Z_]+)=', script))
        templates = [*(ROOT / 'packaging').glob('*/*.in')]
        self.assertEqual(sorted(p.relative_to(ROOT).as_posix() for p in templates),
                         ['packaging/debian/changelog.in', 'packaging/debian/control.in',
                          'packaging/debian/postinst.in', 'packaging/debian/postrm.in',
                          'packaging/debian/rules.in', 'packaging/rpm/kmod-resctrl.spec.in',
                          'packaging/suse/resctrl-kmp.spec.in'])
        for template in templates:
            with self.subTest(template=template.name):
                names = set(re.findall(r'@([A-Z_]+)@', template.read_text()))
                self.assertTrue(names)
                self.assertLessEqual(names, supplied)

    def test_every_package_documents_its_build(self):
        script = (ROOT / 'packaging/build-package.sh').read_text()
        for spec in ('rpm/kmod-resctrl.spec.in', 'suse/resctrl-kmp.spec.in'):
            with self.subTest(spec=spec):
                text = (ROOT / 'packaging' / spec).read_text()
                self.assertRegex(text, r'(?m)^Source1:\s+BUILDINFO$')
                self.assertRegex(text, r'(?m)^cp %\{SOURCE1\} BUILDINFO$')
                self.assertRegex(text, r'(?m)^%doc .*\bBUILDINFO\b')
        self.assertIn('cp "$w/buildinfo.env" "$top/SOURCES/BUILDINFO"', script)
        self.assertIn('debian/BUILDINFO', (ROOT / 'packaging/debian/docs').read_text().split())
        self.assertIn('cp "$w/buildinfo.env" "$tree/debian/BUILDINFO"', script)
        self.assertIn('/BUILDINFO', (ROOT / 'packaging/install-test.sh').read_text())

    def test_multiversion_kmp_files_are_all_kernel_specific(self):
        text = (ROOT / 'packaging/suse/resctrl-kmp.spec.in').read_text()
        self.assertIn('Provides:       multiversion(kernel)', text)
        files = text.split('\n%files\n', 1)[1].split('\n%changelog', 1)[0].splitlines()
        for line in files:
            with self.subTest(line=line):
                path = line.split()[-1]
                self.assertTrue(path.startswith('%{'), 'relative %doc/%license paths share one directory')
                if not line.startswith('%dir'):
                    self.assertIn('%{kver}', path)
        self.assertIn('every file names this one', (ROOT / 'packaging/install-test.sh').read_text())

    def test_install_test_accepts_only_root_owned_644_files_and_755_directories(self):
        script = (ROOT / 'packaging/install-test.sh').read_text()
        program = re.search(r"loose=\$\(awk '(.*?)' <<<", script, re.S).group(1)

        def loose(*entries):
            return subprocess.run(['awk', program], input='\n'.join(entries) + '\n', text=True,
                                  capture_output=True, check=True).stdout.splitlines()

        self.assertEqual(loose('-rw-r--r-- root root /a/BUILDINFO', 'drwxr-xr-x root root /a',
                               'lrwxrwxrwx root root /a/link'), [])
        for entry in ('-rwxr-xr-x root root /a/f', '-rw-rw-r-- root root /a/f',
                      '-rw-r--rw- root root /a/f', '-rw-r--r-- user root /a/f',
                      '-rw-r--r-- root wheel /a/f', 'drwxrwxr-x root root /a',
                      'drwxrwxrwt root root /a', 'prw-r--r-- root root /a/fifo',
                      'lrwxrwxrwx user wheel /a/link'):
            with self.subTest(entry=entry):
                self.assertEqual(loose(entry), [entry])
        self.assertIn('strings -d "$module"', script)
        self.assertIn('nm --defined-only "$module"', script)
        self.assertNotIn('"$legacy_symbols" | grep', script)
        self.assertIn("grep -E 'pseudo_lock|cpu_resctrl_groups|proc_resctrl_show'", script)

    def test_debian_copyright_credits_linux_for_every_copied_file(self):
        text = (ROOT / 'packaging/debian/copyright').read_text()
        linux = next(p for p in text.split('\n\n') if 'Linux kernel contributors' in p)
        patterns = linux.split('Copyright:', 1)[0].replace('Files:', '').split()
        copied = {posixpath.normpath('upstream/' + line.split()[1])
                  for line in (ROOT / 'scripts/manifest.txt').read_text().splitlines()
                  if line.strip() and not line.startswith('#')}
        copied |= {p.relative_to(ROOT).as_posix() for p in (ROOT / 'compat').rglob('*.h')
                   if 'Backfill from Linux' in p.read_text()}
        self.assertIn('compat/include/linux/intel_vsec.h', copied)
        for path in sorted(copied):
            with self.subTest(path=path):
                self.assertTrue(any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns))

    def test_packages_never_load_the_module_and_build_offline(self):
        for template in ('rpm/kmod-resctrl.spec.in', 'suse/resctrl-kmp.spec.in', 'debian/rules.in'):
            with self.subTest(template=template):
                text = (ROOT / 'packaging' / template).read_text()
                self.assertIn('AUTO_SYNC=0', text)
                self.assertNotRegex(text, r'modprobe|insmod|modules-load')
        for script in ('debian/postinst.in', 'debian/postrm.in'):
            self.assertNotRegex((ROOT / 'packaging' / script).read_text(), r'modprobe|insmod')

class BuildInfoTests(Fixture):
    def test_buildinfo_records_correct_compiler(self):
        kdir = self.root / 'kdir'
        (kdir / 'include/config').mkdir(parents=True)
        (kdir / 'include/config/auto.conf').write_text('CONFIG_CC_VERSION_TEXT="gcc (Ubuntu 11.4.0-1ubuntu1~22.04) 11.4.0"\n')

        # Copy buildinfo.sh to the temporary root so it finds local upstream/
        (self.root / 'packaging').mkdir()
        shutil.copy2(ROOT / 'packaging/buildinfo.sh', self.root / 'packaging/buildinfo.sh')

        # Mock the shell environment
        env = self.env.copy()
        compiler = self.root / 'clang'
        compiler.write_text('#!/bin/sh\necho "clang version fixture"\n')
        compiler.chmod(0o700)
        env['CC'] = str(compiler)
        env['LABEL'] = 'test'
        env['KVER'] = '6.1.0'
        env['KDIR'] = str(kdir)
        env['MODDIR'] = str(self.root / 'mod')
        env['RESCTRL_MODNAME'] = 'resctrl_compat'

        # we need a dummy tag file for buildinfo.sh to run
        (self.root / 'upstream').mkdir(exist_ok=True)
        (self.root / 'upstream/UPSTREAM_TAG').write_text('v6.1\nv6.1-commit')

        result = subprocess.run(['bash', str(self.root / 'packaging/buildinfo.sh'), 'apt', 'pkgs'],
                                env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

        # The kernel's compiler comes from auto.conf; CC_VERSION is the one in use.
        out = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
        self.assertEqual(shlex.split(out['KERNEL_CC'])[0], 'gcc (Ubuntu 11.4.0-1ubuntu1~22.04) 11.4.0')
        self.assertIn('clang', shlex.split(out['CC_VERSION'])[0])

EXECUTABLE_FILES = frozenset('''
    packaging/build-package.sh packaging/buildinfo.sh packaging/dist.sh
    packaging/install-test.sh packaging/version.sh
    scripts/census-build.sh scripts/census-undef.sh scripts/check-rpm-signature.sh
    scripts/fetch-kernfs.sh
    scripts/rename.py scripts/sync-upstream.sh scripts/update-base-images.sh
    tests/access.sh tests/build-selftests.sh tests/conformance.sh tests/fuzz/build.py
    tests/os-matrix/build.sh tests/os-matrix/package.sh
    tests/os-matrix/run-target.sh tests/os-matrix/target.sh tests/smoke.sh
'''.split())


class RepositoryModeTests(unittest.TestCase):
    def tracked_modes(self):
        try:
            listing = subprocess.run(['git', '-C', str(ROOT), 'ls-files', '-s', '-z'],
                                     check=True, text=True, capture_output=True).stdout
        except (OSError, subprocess.CalledProcessError):
            self.skipTest('not a git checkout')
        modes = {}
        for entry in listing.split('\0')[:-1]:
            meta, path = entry.split('\t', 1)
            modes[path] = meta.split()[0]
        return modes

    def test_only_scripts_carry_the_execute_bit(self):
        executable = [path for path, mode in self.tracked_modes().items() if mode == '100755']
        documents = [path for path in executable if path.endswith('.md')]
        self.assertEqual(documents, [], 'executable document')
        no_shebang = [path for path in executable if not (ROOT / path).read_bytes().startswith(b'#!')]
        self.assertEqual(no_shebang, [], 'executable file without a #! line')

    def test_tracked_executable_files_are_the_intended_set(self):
        modes = self.tracked_modes()
        executable = {path for path, mode in modes.items() if mode == '100755'}
        self.assertEqual(sorted(EXECUTABLE_FILES - modes.keys()), [], 'listed but not tracked')
        self.assertEqual(sorted(executable - EXECUTABLE_FILES), [], 'tracked executable, not intended')
        self.assertEqual(sorted(EXECUTABLE_FILES - executable), [], 'intended executable, mode lost')


class SourceCacheModeTests(Fixture):
    def test_source_cache_directories_have_mode_0700(self):
        spec = importlib.util.spec_from_file_location('select_source', ROOT / 'scripts/select-source.py')
        select = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(select)
        old = os.umask(0)
        try:
            cache = self.root / '.cache' / 'linux'
            select.secure_mkdir(cache)
        finally:
            os.umask(old)
        self.assertEqual(cache.stat().st_mode & 0o777, 0o700)


if __name__ == '__main__':
    unittest.main()
