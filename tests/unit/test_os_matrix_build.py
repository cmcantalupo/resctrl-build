#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Exercise tests/os-matrix/build.sh with fake Docker, never a daemon."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
PROXIES = ('http_proxy', 'https_proxy', 'no_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY')
MODULE = re.search(r'(?m)^RESCTRL_MODNAME \?= (\S+)$', (ROOT / 'Makefile').read_text())[1]
LINUX_REV = re.search(r'(?m)^LINUX_REV \?= (\S+)$', (ROOT / 'Makefile').read_text())[1]
LINUX_COMMIT = re.search(r'(?m)^LINUX_COMMIT \?= (\S+)$', (ROOT / 'Makefile').read_text())[1]
# Records every call with the environment values docker would read, and writes
# what the Dockerfile targets and package.sh write. OS_FAIL picks failures:
# build:<label>, export:<label> (no stage/), package:<label>, buildx.
FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, pathlib, shlex, sys
args = sys.argv[1:]
names = ('http_proxy', 'https_proxy', 'no_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY',
         'PKG_VERSION', 'MAINTAINER', 'BUILDX_BUILDER')
line = json.dumps({'args': args, 'env': {k: os.environ[k] for k in names if k in os.environ}})
with open(os.environ['OS_TRACE'], 'a') as trace:
    trace.write(line + '\n')
failures = os.environ.get('OS_FAIL', '').split(',')
if args[:2] == ['buildx', 'version']:
    sys.exit(1 if 'buildx' in failures else 0)
if args[:2] == ['buildx', 'build']:
    options, i = {}, 2
    while i < len(args) - 1:
        if args[i] in ('--no-cache', '--progress=plain'):
            i += 1
            continue
        options.setdefault(args[i], args[i + 1])
        i += 2
    label = pathlib.Path(options['-f']).parent.name
    if f'build:{label}' in failures:
        print('#7 ERROR: fixture build failed')
        sys.exit(1)
    out = pathlib.Path(options['--output'].removeprefix('type=local,dest='))
    info = {'LABEL': label, 'KVER': f'fixture-{label}', 'AET': 'PCI DVSEC', 'PACK': 'repack',
            'RESCTRL_MODNAME': os.environ['OS_MODULE'], 'BUILD': 'ok'}
    record = ''.join(f'{k}={shlex.quote(v)}\n' for k, v in info.items())
    module = os.environ['OS_MODULE'] + '.ko'
    if options['--target'] == 'module':
        out.mkdir(parents=True)
        (out / module).write_text('module')
        (out / f'buildinfo-{label}.env').write_text(record)
    else:
        for d in ('out', 'pkgs', 'stage/boot'):
            if not (d == 'stage/boot' and f'export:{label}' in failures):
                (out / d).mkdir(parents=True)
        (out / 'out' / module).write_text('module')
        (out / 'pkgs' / 'kernel.rpm').write_text('kernel')
        if f'export:{label}' not in failures:
            (out / 'stage/boot' / f'vmlinuz-fixture-{label}').write_text('kernel')
        (out / 'buildinfo.env').write_text(record)
    sys.exit(0)
assert args[0] == 'run', args
if args[-1] == '/os-matrix/package.sh':
    w = pathlib.Path(next(v for v in args if v.endswith(':/w')).removesuffix(':/w'))
    if f'package:{w.name}' in failures:
        sys.exit(1)
    (w / 'debs').mkdir()
    (w / 'debs' / f'fixture-{w.name}.deb').write_text('deb')
'''


def rows():
    listing = subprocess.check_output(
        ['bash', '-c', '. "$1"; printf "%s\\n" "${rows[@]}"', 'rows', ROOT / 'packaging/targets.sh'],
        text=True)
    return [line.split('|') for line in listing.split()]


class OSMatrixBuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='resctrl-os-matrix-test-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / 'module'
        self.linux = self.root / 'linux'
        self.out = self.root / 'out'
        self.bin = self.root / 'bin'
        self.trace = self.root / 'trace'
        for path in (self.repo, self.linux, self.bin):
            path.mkdir()
        # The caller's proxies, pins and build settings are the tests' to set.
        inherited = {k: v for k, v in os.environ.items()
                     if k not in PROXIES and not k.startswith(('ROW_', 'FORCE_', 'BUILDX_', 'GIT_')) and
                     k not in ('BUILD_JOBS', 'MAINTAINER', 'PKG_VERSION', 'RESCTRL_MODNAME', 'UPSTREAM_REV')}
        self.env = dict(inherited, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                        GIT_AUTHOR_NAME='Fixture', GIT_COMMITTER_NAME='Fixture',
                        GIT_AUTHOR_EMAIL='test@example.invalid', GIT_COMMITTER_EMAIL='test@example.invalid',
                        BASH_ENV='/dev/null', OS_TRACE=str(self.trace), OS_MODULE=MODULE,
                        # build.sh runs $DOCKER: an inherited one would reach a real daemon.
                        DOCKER=str(self.bin / 'docker'), PATH=str(self.bin) + ':' + os.environ['PATH'])
        for name in ('tests/os-matrix/build.sh', 'tests/os-matrix/package.sh', 'packaging/targets.sh',
                     'packaging/version.sh', 'Makefile', 'AUTHORS', '.dockerignore', '.gitignore'):
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        shutil.copytree(ROOT / 'docker', self.repo / 'docker')
        self.git(self.repo, 'init', '-q')
        self.git(self.repo, 'add', '.')
        self.git(self.repo, '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture')
        self.git(self.linux, 'init', '-q')
        self.git(self.linux, '-c', 'commit.gpgsign=false', 'commit', '-q', '--allow-empty', '-m', 'linux')
        self.git(self.linux, 'tag', LINUX_REV)
        # What the host's git describe gives build.sh for the build record.
        self.rev = self.git(self.repo, 'describe', '--always', '--dirty').strip()
        docker = self.bin / 'docker'
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o700)
        self.labels = [row[0] for row in rows()]

    def git(self, directory, *args):
        return subprocess.check_output(['git', '-C', str(directory), *args],
                                       env=self.env, stderr=subprocess.STDOUT, text=True)

    def run_matrix(self, *args, out=None, repo=None, **env):
        self.trace.unlink(missing_ok=True)
        result = subprocess.run(['bash', str((repo or self.repo) / 'tests/os-matrix/build.sh'), *args,
                                 str(self.linux), str(out or self.out)],
                                env=dict(self.env, **env), text=True, capture_output=True, timeout=60)
        calls = [json.loads(line) for line in self.trace.read_text().splitlines()] if self.trace.exists() else []
        return result, calls

    @staticmethod
    def build(call):
        """The options of a buildx build call; build args as a dict, name-only ones as None."""
        args = call['args']
        assert args[:2] == ['buildx', 'build'], args
        flags, options, build_args, i = [], {}, {}, 2
        while i < len(args) - 1:
            if args[i] in ('--no-cache', '--progress=plain'):
                flags.append(args[i])
                i += 1
                continue
            name, value = args[i], args[i + 1]
            if name == '--build-arg':
                key, sep, val = value.partition('=')
                assert key not in build_args, value
                build_args[key] = val if sep else None
            else:
                assert name not in options, name
                options[name] = value
            i += 2
        return {'flags': flags, 'options': options, 'args': build_args, 'context': args[-1]}

    def builds(self, calls):
        return [self.build(call) for call in calls if call['args'][:2] == ['buildx', 'build']]

    def runs(self, calls):
        return [call for call in calls if call['args'][0] == 'run']

    def test_default_mode_builds_the_test_host_target_then_repacks(self):
        result, calls = self.run_matrix()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls[0]['args'], ['buildx', 'version'])
        builds = self.builds(calls)
        self.assertEqual([Path(b['options']['-f']) for b in builds],
                         [self.repo / 'docker' / label / 'Dockerfile' for label in self.labels])
        for label, build in zip(self.labels, builds):
            with self.subTest(label=label):
                self.assertEqual(build['flags'], ['--no-cache', '--progress=plain'])
                self.assertEqual(build['options']['--target'], 'test-host')
                self.assertEqual(build['options']['--output'], f'type=local,dest={self.out / label}/export')
                self.assertEqual(build['args'], {'LINUX_REV': LINUX_REV, 'LINUX_COMMIT': LINUX_COMMIT,
                                                 'FORCE_TASK_MAP': '0', 'FORCE_PMT_DVSEC': '0',
                                                 'RESCTRL_BUILD_REV': self.rev})
                self.assertEqual(build['context'], str(self.repo))
                w = self.out / label
                self.assertEqual(sorted(p.name for p in w.iterdir()),
                                 ['.ok', '.os-matrix', 'build.log', 'buildinfo.env', 'debs', 'out',
                                  'package.log', 'pkgs', 'src', 'stage'])
                self.assertTrue((w / 'out' / f'{MODULE}.ko').is_file())
                self.assertTrue((w / 'stage/boot' / f'vmlinuz-fixture-{label}').is_file())
                # run-target.sh ships the test scripts saved with the row.
                self.assertTrue((w / 'src/tests/os-matrix/build.sh').is_file())
                self.assertRegex(result.stdout, rf'(?m)^\| {label} +\| fixture-{label} +\| PCI DVSEC +\| ok +'
                                 rf'\| fixture-{label}\.deb \|$')
        # The selftests first, then each row's build and its package.sh, in row order.
        runs = self.runs(calls)
        self.assertIn('ubuntu:26.04', runs[0]['args'])
        self.assertIn('/tests/build-selftests.sh /linux "$UPSTREAM_REV" /o/selftests', runs[0]['args'][-1])
        kinds = [c['args'][1] if c['args'][0] == 'buildx' else c['args'][-1] for c in calls[2:]]
        self.assertEqual(kinds, ['build', '/os-matrix/package.sh'] * len(self.labels))
        for label, run in zip(self.labels, runs[1:]):
            with self.subTest(label=label):
                args = run['args']
                self.assertEqual(args[-3:], ['ubuntu:26.04', 'bash', '/os-matrix/package.sh'])
                self.assertIn(f'{self.out / label}:/w', args)
                self.assertIn(f'{self.repo / "tests/os-matrix"}:/os-matrix:ro', args)
                self.assertEqual([args[i + 1] for i, a in enumerate(args) if a == '-e'],
                                 [f'HOST_UID={os.getuid()}', f'HOST_GID={os.getgid()}', 'PKG_VERSION', 'MAINTAINER'])
                # The defaults: packaging/version.sh and the first AUTHORS entry.
                self.assertRegex(run['env']['PKG_VERSION'], r'^0\+git[0-9]{8}\.1\.g[0-9a-f]{12}$')
                self.assertEqual(run['env']['MAINTAINER'], (ROOT / 'AUTHORS').read_text().splitlines()[0])

    def test_build_only_builds_the_module_target_and_no_debs(self):
        result, calls = self.run_matrix('--build-only', '--only', 'rhel9,debian13')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.runs(calls), [])
        builds = self.builds(calls)
        self.assertEqual([Path(b['options']['-f']).parent.name for b in builds], ['rhel9', 'debian13'])
        for label, build in zip(['rhel9', 'debian13'], builds):
            with self.subTest(label=label):
                self.assertEqual(build['flags'], ['--no-cache', '--progress=plain'])
                self.assertEqual(build['options']['--target'], 'module')
                w = self.out / label
                self.assertEqual(sorted(p.name for p in w.iterdir()),
                                 ['.ok', '.os-matrix', 'build.log', 'buildinfo.env', 'out', 'src'])
                self.assertEqual([p.name for p in (w / 'out').iterdir()], [f'{MODULE}.ko'])
                self.assertIn(f'LABEL={label}\n', (w / 'buildinfo.env').read_text())
                self.assertRegex(result.stdout, rf'(?m)^\| {label} +\| .*\| build-only \(not runtime qualified\) \|$')
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ['debian13', 'rhel9'])

    def test_pins_and_build_settings_become_build_arguments(self):
        result, calls = self.run_matrix(
            '--only', 'rhel9,ubuntu2404', ROW_rhel9_IMAGE='mirror.example/rockylinux:9',
            ROW_rhel9_VERSION='5.14.0-1.el9.x86_64', BUILD_JOBS='3', FORCE_TASK_MAP='1', FORCE_PMT_DVSEC='1',
            UPSTREAM_REV=LINUX_REV, BUILDX_BUILDER='fixture-builder')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('== rhel9 (mirror.example/rockylinux:9): ', result.stdout)
        self.assertIn('== ubuntu2404 (ubuntu:24.04@sha256:', result.stdout)
        # An explicit revision is not held to the Makefile's commit.
        common = {'LINUX_REV': LINUX_REV, 'FORCE_TASK_MAP': '1', 'FORCE_PMT_DVSEC': '1', 'BUILD_JOBS': '3',
                  'RESCTRL_BUILD_REV': self.rev}
        pinned, other = self.builds(calls)
        self.assertEqual(pinned['args'], dict(common, BASE_IMAGE='mirror.example/rockylinux:9',
                                              KVER='5.14.0-1.el9.x86_64'))
        self.assertEqual(other['args'], common)
        # The caller's builder, never one of build.sh's own and never pruned.
        self.assertTrue(all(c['env'].get('BUILDX_BUILDER') == 'fixture-builder' for c in calls))
        self.assertFalse([c for c in calls if c['args'][0] == 'buildx' and c['args'][1] not in ('version', 'build')])
        self.assertFalse([c for c in calls if '--builder' in c['args']])

    def test_unsupported_settings_are_refused_before_docker(self):
        inside = self.repo / 'matrix'
        for args, env, message in (
                (['--packages'], {}, '--packages is gone: build the packages with docker/<label>/Dockerfile'),
                ([], {'ROW_debian13_KERNFS': 'v6.12'}, 'ROW_debian13_KERNFS is gone'),
                ([], {'ROW_rhel9_PKGS': 'clang'}, 'ROW_rhel9_PKGS is gone'),
                ([], {'ROW_fedora44_CC': 'clang'}, 'ROW_fedora44_CC is gone'),
                # Even for a row that is not selected.
                (['--only', 'rhel9'], {'ROW_sles16_KERNFS': 'v6.12'}, 'ROW_sles16_KERNFS is gone'),
                ([], {'RESCTRL_MODNAME': 'other_name'}, f"build the Makefile's {MODULE}"),
                ([], {'BUILD_JOBS': '0'}, 'invalid BUILD_JOBS'),
                ([], {'FORCE_TASK_MAP': '2'}, 'invalid FORCE_TASK_MAP'),
                ([], {'FORCE_PMT_DVSEC': 'yes'}, 'invalid FORCE_PMT_DVSEC'),
                (['-j', '0'], {}, 'jobs must be a positive integer'),
                (['--only', 'rhel9,nosuchrow'], {}, 'unknown row: nosuchrow')):
            with self.subTest(args=args, env=env):
                result, calls = self.run_matrix(*args, **env)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(calls, [])
                self.assertFalse(self.out.exists())
        self.assertIn('make KERNFS_REV=', self.run_matrix(ROW_debian13_KERNFS='v6.12')[0].stderr)
        # The checkout is the build context: earlier rows' output stays out of it.
        for out in (self.repo, inside, self.repo / 'docker' / 'out', self.repo / 'out-matrix'):
            with self.subTest(out=out):
                result, calls = self.run_matrix(out=out)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('is in the build context', result.stderr)
                self.assertEqual(calls, [])
                self.assertEqual(out.exists(), out == self.repo)

    def test_upstream_rev_is_a_tag_or_full_hash_that_linux_has(self):
        head = self.git(self.linux, 'rev-parse', 'HEAD').strip()
        branch = self.git(self.linux, 'symbolic-ref', '--short', 'HEAD').strip()
        # Forms that each build's fetch (scripts/select-source.py) rejects.
        for rev in ('HEAD~1', f'{LINUX_REV}^{{commit}}', head[:12], head[:39]):
            with self.subTest(rev=rev):
                result, calls = self.run_matrix(UPSTREAM_REV=rev)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(f'UPSTREAM_REV={rev}: each build fetches it from torvalds/linux on GitHub, '
                              'so use a tag or a full commit hash', result.stderr)
                self.assertEqual(calls, [])
                self.assertFalse(self.out.exists())
        # Fetchable forms that <linux> lacks: a branch is not a tag.
        for rev in (branch, 'v0.0', '0' * 40):
            with self.subTest(rev=rev):
                result, calls = self.run_matrix(UPSTREAM_REV=rev)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f'{self.linux} has no tag or full commit {rev}', result.stderr)
                self.assertEqual(calls, [])
                self.assertFalse(self.out.exists())
        result, calls = self.run_matrix('--build-only', '--only', 'rhel9', UPSTREAM_REV=head)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [build] = self.builds(calls)
        self.assertEqual(build['args']['LINUX_REV'], head)

    def test_a_linked_worktree_passes_its_revision_for_the_build_record(self):
        # Its .git names a directory outside the build context, where git describe cannot run.
        tree = self.root / 'worktree'
        self.git(self.repo, 'worktree', 'add', '-q', '--detach', str(tree))
        self.assertTrue((tree / '.git').is_file())
        with open(tree / 'AUTHORS', 'a') as authors:
            authors.write('Changed <changed@example.invalid>\n')
        rev = self.git(tree, 'describe', '--always', '--dirty').strip()
        self.assertEqual(rev, self.rev + '-dirty')
        result, calls = self.run_matrix('--build-only', '--only', 'debian13', repo=tree)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [build] = self.builds(calls)
        self.assertEqual(build['context'], str(tree))
        self.assertEqual(build['args']['RESCTRL_BUILD_REV'], rev)

    def test_the_makefile_module_name_and_an_ignored_out_directory_are_accepted(self):
        out = self.repo / 'out' / 'matrix'
        result, calls = self.run_matrix('--build-only', '--only', 'rhel9', out=out, RESCTRL_MODNAME=MODULE)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [build] = self.builds(calls)
        self.assertEqual(build['options']['--output'], f'type=local,dest={out}/rhel9/export')
        self.assertTrue((out / 'rhel9/.ok').exists())
        # Not copied into the next row's saved source either.
        self.assertFalse((out / 'rhel9/src/out').exists())

    def test_proxy_values_never_reach_the_command_line(self):
        proxies = {name: f'http://user:secret-{name}@proxy.example:911' for name in PROXIES}
        result, calls = self.run_matrix('--only', 'debian13', **proxies)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('secret', json.dumps([c['args'] for c in calls]))
        [build] = self.builds(calls)
        self.assertEqual({k: v for k, v in build['args'].items() if k in PROXIES}, dict.fromkeys(PROXIES))
        selftests, package = self.runs(calls)
        args = selftests['args']
        self.assertEqual([args[i + 1] for i, a in enumerate(args) if a == '-e' and args[i + 1] in PROXIES],
                         list(PROXIES))
        # docker reads them from its environment; package.sh needs no network.
        for call in calls:
            self.assertEqual({k: v for k, v in call['env'].items() if k in PROXIES}, proxies)
        self.assertFalse(set(PROXIES) & set(package['args']))

    def test_a_failed_row_fails_the_summary_and_the_others_continue(self):
        for jobs in ('1', '3'):
            for failure, log in (('build:rhel10', 'build.log'), ('export:sles16', 'build.log'),
                                 ('package:debian13', 'package.log')):
                label = failure.split(':')[1]
                with self.subTest(jobs=jobs, failure=failure):
                    result, calls = self.run_matrix('-j', jobs, OS_FAIL=failure)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertEqual(len(self.builds(calls)), len(self.labels))
                    self.assertRegex(result.stdout, rf'(?m)^\| {label} +\| .*\| FAIL, see {self.out / label}/\*\.log \|$')
                    self.assertTrue((self.out / label / log).is_file())
                    self.assertFalse((self.out / label / '.ok').exists())
                    for other in self.labels:
                        if other != label:
                            self.assertTrue((self.out / other / '.ok').exists(), other)
                            self.assertRegex(result.stdout, rf'(?m)^\| {other} +\| fixture-{other} .*\.deb \|$')
                    packaged = [c for c in self.runs(calls) if f'{self.out / label}:/w' in c['args']]
                    self.assertEqual(len(packaged), int(failure.startswith('package:')))
                    if failure.startswith('build:'):
                        self.assertIn('ERROR: fixture build failed', (self.out / label / log).read_text())
                    if failure.startswith('export:'):
                        # A partial export is no row: package.sh never sees it.
                        self.assertIn('export/stage', (self.out / label / log).read_text())

    def test_a_directory_that_is_not_a_row_is_kept(self):
        foreign = self.out / 'rhel9'
        foreign.mkdir(parents=True)
        (foreign / 'keep').write_text('not a row\n')
        result, calls = self.run_matrix('--build-only', '--only', 'rhel9,debian13')
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'{foreign} exists and is not a build.sh row', result.stderr)
        self.assertEqual(sorted(p.name for p in foreign.iterdir()), ['keep'])
        self.assertEqual([Path(b['options']['-f']).parent.name for b in self.builds(calls)], ['debian13'])
        # A second run replaces its own rows.
        (self.out / 'debian13/stale').write_text('old\n')
        result, _ = self.run_matrix('--build-only', '--only', 'debian13')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.out / 'debian13/stale').exists())

    def test_without_buildx_nothing_is_built(self):
        result, calls = self.run_matrix(OS_FAIL='buildx')
        self.assertEqual(result.returncode, 1)
        self.assertIn('needs BuildKit', result.stderr)
        self.assertEqual([c['args'] for c in calls], [['buildx', 'version']])

    def test_list_prints_every_row(self):
        result = subprocess.run(['bash', str(self.repo / 'tests/os-matrix/build.sh'), '--list'],
                                env=self.env, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([line.split() for line in result.stdout.splitlines()], [row[:2] for row in rows()])


if __name__ == '__main__':
    unittest.main()
