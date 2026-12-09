#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Exercise the real CI row builds with fake Docker, never a daemon."""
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
BUILDER = 'resctrl-build-ci'
PRUNE = ['buildx', 'prune', '--builder', BUILDER, '--force', '--filter', 'until=24h']
# Records every call and each build's parsed options; CI_FAIL picks a failure.
# CI_BUILDER is the only builder the run may use; each builder has its own state.
FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, pathlib, shlex, sys
args = sys.argv[1:]
with open(os.environ['CI_TRACE'], 'a') as trace:
    trace.write(json.dumps(args) + '\n')
failure = os.environ['CI_FAIL']
name = os.environ['CI_BUILDER']
builder = pathlib.Path(os.environ['CI_BUILDER_STATE']) / name
scratch = pathlib.Path(os.environ['RUNNER_TEMP'])

def fail(code):
    # A failed step as BuildKit's plain progress shows it.
    print('#12 [kernel 3/4] RUN <<EOF (fixture step)')
    for i in range(1, 41):
        print(f'#12 0.4 fixture step line {i}')
    print(f'#12 ERROR: process "/bin/bash -euo pipefail -c fixture" did not complete successfully: exit code: {code}')
    print('#9 0.500 other step output after the failure')
    print(f'ERROR: failed to build: failed to solve: fixture step: exit code: {code}')
    sys.exit(code)

def attempt(target):
    # Which build of this target this is, counting from 1.
    counts = pathlib.Path(os.environ['CI_TRACE'] + '.attempts')
    seen = json.loads(counts.read_text()) if counts.exists() else {}
    seen[target] = seen.get(target, 0) + 1
    counts.write_text(json.dumps(seen))
    return seen[target]
if args == ['info']:
    sys.exit(1 if failure == 'info' else 0)
assert args[0] == 'buildx', args
command, args = args[1], args[2:]
if command == 'version':
    sys.exit(1 if failure == 'buildx' else 0)
if command == 'inspect':
    assert args == [name], args
    sys.exit(0 if builder.exists() else 1)
if command == 'create':
    assert args[:4] == ['--name', name, '--driver', 'docker-container'], args
    assert args[4::2] == ['--driver-opt'] * len(args[5::2]), args
    if failure == 'race':
        builder.write_text('[]')
    if failure in ('create', 'race'):
        sys.exit(1)
    assert not builder.exists()
    builder.write_text(json.dumps(args[5::2]))
    sys.exit(0)
if command == 'prune':
    assert args == ['--builder', name, '--force', '--filter', 'until=24h'], args
    sys.exit(1 if failure == 'prune' else 0)
assert command == 'build' and builder.exists(), args
assert args[:3] == ['--builder', name, '--progress=plain'], args
context = pathlib.Path(args[-1])
options, build_args, no_cache, i = {}, {}, False, 3
while i < len(args) - 1:
    if args[i] == '--no-cache':
        no_cache, i = True, i + 1
        continue
    name, value = args[i], args[i + 1]
    if name == '--build-arg':
        key, sep, val = value.partition('=')
        assert sep or key in ('http_proxy', 'https_proxy', 'no_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY')
        build_args[key] = val if sep else os.environ[key]
    else:
        assert name in ('-f', '--target', '--output') and name not in options, args
        options[name] = value
    i += 2
assert context.is_relative_to(scratch) and (context / '.git').is_dir()
assert (context / 'Makefile').read_text() == '# module fixture\n'
assert not (context / 'untracked-secret').exists()
dockerfile = pathlib.Path(options['-f'])
assert dockerfile.parent.parent == context / 'docker' and dockerfile.name == 'Dockerfile'
assert dockerfile.is_file()
label, target, output = dockerfile.parent.name, options['--target'], options['--output']
with open(os.environ['CI_TRACE'] + '.builds', 'a') as trace:
    trace.write(json.dumps({'label': label, 'target': target, 'no_cache': no_cache,
                            'output': output, 'args': build_args, 'context': str(context)}) + '\n')
print('#1 [internal] load build definition from Dockerfile')
print('#9 0.123 other step output')
n = attempt(target)
if target == 'install-test':
    assert no_cache and output == 'type=cacheonly', args
    if failure == 'install' or (failure == 'flaky-install' and n == 1):
        fail(7)
    sys.exit(0)
out = pathlib.Path(output.removeprefix('type=local,dest='))
assert output.startswith('type=local,dest=') and out.is_relative_to(scratch), output
info = {'LABEL': label, 'KVER': 'fixture-kernel', 'IMAGE': build_args.get('BASE_IMAGE', 'fixture:1'),
        'KERNFS': 'fixture-kernel', 'KERNFS_SOURCE': 'kernel fixture-1.1', 'AET': 'fixture',
        'RESCTRL_MODNAME': 'fixture_module'}
# kernfs not from the kernel's own source package.
if failure == 'git-kernfs':
    info.update(KERNFS='v6.8', KERNFS_SOURCE='git ' + 'a' * 40)
elif failure == 'unknown-kernfs':
    info['KERNFS_SOURCE'] = 'unknown'
elif failure == 'no-kernfs-source':
    del info['KERNFS_SOURCE']
if target == 'packages':
    assert not no_cache, args
    if failure == 'export':
        fail(5)
    print("#12 [build 1/1] RUN <<'EOF' (set -a...)")
    print('#12 DONE 9.9s' if failure == 'rebuild' else '#12 CACHED')
    info['PKG_VERSION'] = build_args['RESCTRL_BUILD_VERSION']
    files = {'kmod-resctrl-fixture.rpm': b'binary package',
             'kmod-resctrl-fixture.src.rpm': b'source package'}
else:
    assert target == 'module' and no_cache, args
    if failure == 'crash':
        print('ERROR: fixture builder unavailable')
        sys.exit(1)
    if failure == 'row' or (failure == 'flaky' and n == 1):
        fail(9)
    info.update(FORCE_TASK_MAP=build_args['FORCE_TASK_MAP'],
                FORCE_PMT_DVSEC='0' if failure == 'force' else build_args['FORCE_PMT_DVSEC'])
    files = {} if failure == 'artifact' else {'fixture_module.ko': b'fixture module'}
if failure != 'record':
    info['BUILD'] = 'ok'
out.mkdir(parents=True)
for name, data in files.items():
    (out / name).write_bytes(data)
(out / f'buildinfo-{label}.env').write_text(''.join(f'{k}={shlex.quote(v)}\n' for k, v in info.items()))
'''


def rows():
    listing = subprocess.check_output(
        ['bash', '-c', '. "$1"; printf "%s\\n" "${rows[@]%%|*}"', 'rows', ROOT / 'packaging/targets.sh'],
        text=True)
    return listing.split()


class CIBuildTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='resctrl-ci-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / 'module'
        self.scratch = self.root / 'scratch'
        self.bin = self.root / 'bin'
        self.builders = self.root / 'builders'
        for path in (self.repo, self.scratch, self.bin, self.builders):
            path.mkdir()
        self.trace = self.root / 'trace'
        self.builds_trace = self.root / 'trace.builds'
        # The runner's proxy and row pins are the tests' to set.
        inherited = {k: v for k, v in os.environ.items()
                     if k not in PROXIES and k not in ('MAINTAINER', 'PUBLISH') and not k.startswith('ROW_')}
        self.env = dict(inherited, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                        GIT_AUTHOR_NAME='CI Fixture', GIT_COMMITTER_NAME='CI Fixture',
                        GIT_AUTHOR_EMAIL='test@example.invalid', GIT_COMMITTER_EMAIL='test@example.invalid',
                        BASH_ENV='/dev/null', RUNNER_TEMP=str(self.scratch), BUILD_JOBS='4',
                        CI_TRACE=str(self.trace), CI_FAIL='', CI_BUILDER=BUILDER,
                        CI_BUILDER_STATE=str(self.builders),
                        PATH=str(self.bin) + ':' + os.environ['PATH'])
        for name in ('tests/ci/build.sh', 'packaging/targets.sh', 'packaging/version.sh', 'AUTHORS'):
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
            target.chmod(0o755)
        shutil.copytree(ROOT / 'docker', self.repo / 'docker')
        (self.repo / 'Makefile').write_text('# module fixture\n')
        self.git(self.repo, 'init', '-q')
        self.git(self.repo, 'add', '.')
        self.git(self.repo, '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture')
        docker = self.bin / 'docker'
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o700)
        sleep = self.bin / 'sleep'
        sleep.write_text(f'#!/bin/sh\necho "$@" >> "{self.trace}.sleep"\n')
        sleep.chmod(0o700)

    def git(self, directory, *args):
        return subprocess.check_output(['git', '-C', str(directory), *args],
                                       env=self.env, stderr=subprocess.STDOUT, text=True)

    def run_build(self, label='ubuntu2404', fallback='0', **env):
        result = subprocess.run(['bash', str(self.repo / 'tests/ci/build.sh'), label, fallback],
                                env=dict(self.env, **env), text=True, capture_output=True, timeout=20)
        calls = [json.loads(line) for line in self.trace.read_text().splitlines()] if self.trace.exists() else []
        return result, calls

    def builds(self):
        if not self.builds_trace.exists():
            return []
        return [json.loads(line) for line in self.builds_trace.read_text().splitlines()]

    def reset_trace(self):
        for suffix in ('', '.builds', '.attempts', '.sleep'):
            Path(f'{self.trace}{suffix}').unlink(missing_ok=True)

    def sleeps(self):
        path = Path(f'{self.trace}.sleep')
        return path.read_text().split() if path.exists() else []

    def assert_logs_kept(self, *names):
        # Left for the workflow to upload; the build's own scratch directory is gone.
        self.assertFalse(list(self.scratch.glob('resctrl-os-ci.*')))
        logs = self.scratch / 'resctrl-build-logs'
        self.assertEqual(sorted(p.name for p in logs.iterdir()) if logs.exists() else [], sorted(names))
        shutil.rmtree(logs, ignore_errors=True)

    def test_every_row_builds_the_module_target_of_its_dockerfile(self):
        for label in rows():
            for fallback in ('0', '1'):
                with self.subTest(label=label, fallback=fallback):
                    self.reset_trace()
                    result, calls = self.run_build(label, fallback)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn('PASS: distribution module build only', result.stdout)
                    self.assertIn('Kernel: fixture-kernel (fixture:1); AET: fixture; kernfs: kernel fixture-1.1\n',
                                  result.stdout)
                    self.assertIn('  fixture_module.ko', result.stdout)
                    [build] = self.builds()
                    self.assertEqual((build['label'], build['target'], build['no_cache']),
                                     (label, 'module', True))
                    self.assertEqual(build['args'], {'BUILD_JOBS': '4', 'FORCE_TASK_MAP': fallback,
                                                     'FORCE_PMT_DVSEC': fallback})
                    self.assertTrue(Path(build['context']).is_relative_to(self.scratch))
                    self.assertEqual(calls[-1], PRUNE)
                    self.assertEqual(list(self.scratch.iterdir()), [])
                    self.assertEqual(self.git(self.repo, 'status', '--porcelain'), '')

    def test_package_mode_exports_the_build_that_passed_the_install_test(self):
        commit = self.git(self.repo, 'rev-parse', 'HEAD').strip()
        result, calls = self.run_build('rhel9', 'package', FORCE_TASK_MAP='1', FORCE_PMT_DVSEC='1')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('PASS: distribution packages built and install-tested', result.stdout)
        install, export = self.builds()
        # Without cache: the newest kernel and a real install test; then that build's packages.
        self.assertEqual((install['target'], install['no_cache'], install['output']),
                         ('install-test', True, 'type=cacheonly'))
        self.assertEqual((export['target'], export['no_cache']), ('packages', False))
        self.assertEqual(install['args'], export['args'])
        args = install['args']
        self.assertEqual(set(args), {'BUILD_JOBS', 'RESCTRL_BUILD_VERSION', 'SOURCE_DATE_EPOCH', 'MAINTAINER'})
        self.assertRegex(args['RESCTRL_BUILD_VERSION'], rf'^0\+git[0-9]{{8}}\.1\.g{commit[:12]}$')
        self.assertEqual(args['SOURCE_DATE_EPOCH'], self.git(self.repo, 'show', '-s', '--format=%ct').strip())
        self.assertEqual(args['MAINTAINER'], (ROOT / 'AUTHORS').read_text().splitlines()[0])
        packages = self.scratch / 'resctrl-build-packages/rhel9'
        self.assertEqual(sorted(p.name for p in packages.iterdir()),
                         ['buildinfo-rhel9.env', 'kmod-resctrl-fixture.rpm',
                          'kmod-resctrl-fixture.src.rpm'])
        self.assertEqual([p.name for p in self.scratch.iterdir()], ['resctrl-build-packages'])
        self.assertNotIn('other step output', result.stdout + result.stderr)
        self.assertEqual(calls[-1], PRUNE)

    def test_package_mode_fails_on_install_test_rebuild_or_existing_output(self):
        # A failed build is retried once; a rebuild after the install test is not a build failure.
        for failure, targets, logs in (('install', ['install-test', 'install-test'],
                                        ['install-test.attempt1.log', 'install-test.attempt2.log']),
                                       ('rebuild', ['install-test', 'packages'],
                                        ['install-test.log', 'packages.log'])):
            with self.subTest(failure=failure):
                self.reset_trace()
                result, calls = self.run_build('ubuntu2604', 'package', CI_FAIL=failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('PASS:', result.stdout)
                self.assertNotIn('other step output', result.stdout + result.stderr)
                self.assertEqual([b['target'] for b in self.builds()], targets)
                self.assertEqual(self.sleeps(), ['60'] if failure == 'install' else [])
                self.assertFalse((self.scratch / 'resctrl-build-packages').exists())
                self.assertEqual(calls[-1], PRUNE)
                self.assert_logs_kept(*logs)
        self.assertIn('rebuilt the packages after the install test', result.stderr)
        self.reset_trace()
        (self.scratch / 'resctrl-build-packages/ubuntu2604').mkdir(parents=True)
        result, calls = self.run_build('ubuntu2604', 'package')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('already exists', result.stderr)
        self.assertEqual(calls, [['info'], ['buildx', 'version']])

    def test_package_mode_needs_full_history_for_the_version(self):
        shallow = self.root / 'shallow'
        self.git(self.root, 'clone', '-q', '--depth=1', 'file://' + str(self.repo), str(shallow))
        result = subprocess.run(['bash', str(shallow / 'tests/ci/build.sh'), 'rhel9', 'package'],
                                env=self.env, text=True, capture_output=True, timeout=20)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('shallow clone', result.stderr)
        self.assertEqual(self.builds(), [])

    def test_failed_build_or_incomplete_output_is_not_pass(self):
        for failure, fallback, message, logs in (
                ('row', '0', 'module build failed (attempt 2 of 2)', ['module.attempt1.log', 'module.attempt2.log']),
                ('artifact', '0', '', ['module.log']),
                ('record', '0', 'lacks BUILD=ok', ['module.log']),
                ('force', '1', 'lacks FORCE_PMT_DVSEC=1', ['module.log'])):
            with self.subTest(failure=failure):
                self.reset_trace()
                result, calls = self.run_build(fallback=fallback, CI_FAIL=failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('PASS: distribution', result.stdout)
                self.assertIn(message, result.stdout + result.stderr)
                self.assertEqual(len(self.builds()), len(logs))
                self.assertNotIn('other step output', result.stdout + result.stderr)
                self.assertEqual(calls[-1], PRUNE)
                self.assert_logs_kept(*logs)

    def test_a_failed_build_is_retried_once_from_scratch(self):
        for mode, failure, targets, logs in (
                ('0', 'flaky', ['module', 'module'], ['module.attempt1.log', 'module.log']),
                ('package', 'flaky-install', ['install-test', 'install-test', 'packages'],
                 ['install-test.attempt1.log', 'install-test.log', 'packages.log'])):
            with self.subTest(failure=failure):
                self.reset_trace()
                shutil.rmtree(self.scratch / 'resctrl-build-packages', ignore_errors=True)
                result, calls = self.run_build('rhel9', mode, CI_FAIL=failure)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('PASS: distribution', result.stdout)
                builds = self.builds()
                self.assertEqual([b['target'] for b in builds], targets)
                # The same build again, without cache, after a pause.
                self.assertEqual(builds[1], builds[0])
                self.assertTrue(builds[0]['no_cache'])
                self.assertEqual(self.sleeps(), ['60'])
                self.assertIn(f'The rhel9 {targets[0]} build failed (attempt 1 of 2):', result.stdout)
                self.assertIn(f'::warning title=Build retried::rhel9 {targets[0]}: attempt 1 failed',
                              result.stdout)
                self.assertNotIn('attempt 2 of 2', result.stdout)
                self.assertEqual(calls[-1], PRUNE)
                # The failed attempt's log is kept for upload although the job passed.
                self.assert_logs_kept(*logs)

    def test_the_package_export_is_not_retried(self):
        # A retry could serve a package stage that the failed export rebuilt, untested.
        result, calls = self.run_build('rhel9', 'package', CI_FAIL='export')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('PASS:', result.stdout)
        self.assertEqual([b['target'] for b in self.builds()], ['install-test', 'packages'])
        self.assertEqual(self.sleeps(), [])
        self.assertNotIn('::warning', result.stdout)
        self.assertFalse((self.scratch / 'resctrl-build-packages').exists())
        self.assertEqual(calls[-1], PRUNE)
        self.assert_logs_kept('install-test.log', 'packages.log')

    def test_a_failed_attempt_prints_its_whole_failed_step(self):
        result, _ = self.run_build('rhel9', '0', CI_FAIL='row')
        self.assertNotEqual(result.returncode, 0)
        step = ''.join(['#12 [kernel 3/4] RUN <<EOF (fixture step)\n',
                        *(f'#12 0.4 fixture step line {i}\n' for i in range(1, 41)),
                        '#12 ERROR: process "/bin/bash -euo pipefail -c fixture" did not complete '
                        'successfully: exit code: 9\n',
                        'ERROR: failed to build: failed to solve: fixture step: exit code: 9\n'])
        for n in (1, 2):
            self.assertIn(f'The rhel9 module build failed (attempt {n} of 2):\n{step}', result.stdout)
        # Other steps only in the full logs.
        self.assertNotIn('other step output', result.stdout + result.stderr)
        logs = self.scratch / 'resctrl-build-logs'
        self.assertIn('#9 0.123 other step output', (logs / 'module.attempt1.log').read_text())
        self.assert_logs_kept('module.attempt1.log', 'module.attempt2.log')
        # Without a failed step, the end of the log.
        self.reset_trace()
        result, _ = self.run_build('rhel9', '0', CI_FAIL='crash')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('#9 0.123 other step output\nERROR: fixture builder unavailable\n', result.stdout)
        self.assert_logs_kept('module.attempt1.log', 'module.attempt2.log')

    def test_builder_is_created_once_with_the_proxy_and_never_removed(self):
        proxy = {'http_proxy': 'http://proxy.example:911', 'no_proxy': 'localhost,.example',
                 'HTTPS_PROXY': 'http://proxy.example:"912"'}
        for label in ('rhel9', 'debian13'):
            result, _ = self.run_build(label, **proxy)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        _, calls = self.run_build('rhel9', 'package', **proxy)
        creates = [c for c in calls if c[:2] == ['buildx', 'create']]
        # buildx reads driver options as CSV: quote the commas and quotes.
        self.assertEqual(creates, [['buildx', 'create', '--name', 'resctrl-build-ci', '--driver',
                                    'docker-container',
                                    '--driver-opt', '"env.http_proxy=http://proxy.example:911"',
                                    '--driver-opt', '"env.no_proxy=localhost,.example"',
                                    '--driver-opt', '"env.HTTPS_PROXY=http://proxy.example:""912"""']])
        builds = [c for c in calls if c[:2] == ['buildx', 'build']]
        self.assertEqual(len(builds), 4)
        for call in builds:
            for name in proxy:
                self.assertIn(['--build-arg', name], [call[i:i + 2] for i in range(len(call) - 1)])
            self.assertFalse(any(value in ' '.join(call) for value in proxy.values()))
        for build in self.builds():
            self.assertEqual({k: build['args'][k] for k in proxy}, proxy)
        self.assertEqual({c[1] for c in calls if c[0] == 'buildx'},
                         {'version', 'inspect', 'create', 'build', 'prune'})
        self.assertTrue(all(c == PRUNE for c in calls if c[:2] == ['buildx', 'prune']))
        self.assertEqual(sum(c == PRUNE for c in calls), 3)

    def test_every_run_builds_in_the_one_ci_builder(self):
        # Nothing is published: a stale PUBLISH from an older workflow selects nothing.
        for publish, created in ((None, True), ('dev', False), ('release', False)):
            with self.subTest(publish=publish):
                self.reset_trace()
                shutil.rmtree(self.scratch / 'resctrl-build-packages', ignore_errors=True)
                env = {} if publish is None else {'PUBLISH': publish}
                result, calls = self.run_build('rhel9', 'package', **env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                named = [c for c in calls if c[0] == 'buildx' and c[1] != 'version']
                self.assertEqual({c[1] for c in named},
                                 {'inspect', 'build', 'prune'} | ({'create'} if created else set()))
                self.assertTrue(all(BUILDER in c for c in named), named)
                self.assertEqual(calls[-1], PRUNE)
        self.assertEqual([p.name for p in self.builders.iterdir()], [BUILDER])

    def test_builder_created_by_a_concurrent_job_is_used(self):
        result, calls = self.run_build(CI_FAIL='race')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([c[1] for c in calls if c[0] == 'buildx'],
                         ['version', 'inspect', 'create', 'inspect', 'build', 'prune'])

    def test_failed_builder_creation_builds_and_prunes_nothing(self):
        result, calls = self.run_build(CI_FAIL='create')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('PASS: distribution', result.stdout)
        self.assertEqual([c[1] for c in calls if c[0] == 'buildx'], ['version', 'inspect', 'create', 'inspect'])
        self.assert_logs_kept()

    def test_prune_failure_fails_the_verdict(self):
        result, calls = self.run_build(CI_FAIL='prune')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('PASS: distribution', result.stdout)
        self.assertIn('Could not prune the resctrl-build-ci builder', result.stderr)
        self.assertEqual(calls[-1], PRUNE)
        self.assert_logs_kept('module.log')

    def test_unavailable_docker_is_not_replaced_by_sudo(self):
        result, calls = self.run_build(CI_FAIL='info')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('no sudo fallback', result.stderr)
        self.assertEqual(calls, [['info']])
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_missing_buildx_fails_before_building(self):
        result, calls = self.run_build(CI_FAIL='buildx')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('buildx plugin', result.stderr)
        self.assertEqual(calls, [['info'], ['buildx', 'version']])
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_row_pins_set_the_base_image_and_kernel_of_that_row_only(self):
        pins = {'ROW_rhel9_IMAGE': 'mirror.example/rockylinux:9', 'ROW_rhel9_VERSION': '5.14.0-1.el9'}
        result, _ = self.run_build('rhel9', **pins)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Kernel: fixture-kernel (mirror.example/rockylinux:9)', result.stdout)
        result, _ = self.run_build('rhel10', **pins)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        pinned, other = self.builds()
        self.assertEqual((pinned['args']['BASE_IMAGE'], pinned['args']['KVER']),
                         ('mirror.example/rockylinux:9', '5.14.0-1.el9'))
        self.assertFalse({'BASE_IMAGE', 'KVER'} & set(other['args']))

    def test_invalid_row_or_fallback_fails_before_docker(self):
        for row, flag in (('missing', '0'), ('ubuntu2404', '2'), ('ubuntu2404', '0;echo oops'),
                          ('ubuntu2404', 'packages'), ('missing', 'package')):
            with self.subTest(row=row, flag=flag):
                result, calls = self.run_build(row, flag)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(calls, [])

    def test_dirty_or_untracked_inputs_cannot_enter_snapshot(self):
        for name in ('Makefile', 'untracked-secret'):
            with self.subTest(name=name):
                path = self.repo / name
                old = path.read_bytes() if path.exists() else None
                path.write_text('uncommitted fixture\n')
                result, calls = self.run_build()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('clean committed checkout', result.stderr)
                self.assertEqual(calls, [])
                if old is None:
                    path.unlink()
                else:
                    path.write_bytes(old)

    def test_a_row_whose_kernfs_is_not_its_kernels_source_package_fails(self):
        for mode, failure, kernfs, logs in (
                ('0', 'git-kernfs', f'v6.8 (git {"a" * 40})', ['module.log']),
                ('1', 'unknown-kernfs', 'fixture-kernel (unknown)', ['module.log']),
                ('0', 'no-kernfs-source', 'fixture-kernel (none)', ['module.log']),
                ('package', 'git-kernfs', f'v6.8 (git {"a" * 40})', ['install-test.log', 'packages.log'])):
            with self.subTest(mode=mode, failure=failure):
                self.reset_trace()
                result, calls = self.run_build('ubuntu2404', mode, CI_FAIL=failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('PASS:', result.stdout)
                self.assertIn(f"The ubuntu2404 build took kernfs {kernfs}, not from its kernel's source package",
                              result.stderr)
                # A wrong source is no network hiccup: not retried.
                self.assertEqual(self.sleeps(), [])
                self.assertEqual(len(self.builds()), len(logs))
                self.assertFalse((self.scratch / 'resctrl-build-packages').exists())
                self.assertEqual(calls[-1], PRUNE)
                self.assert_logs_kept(*logs)

    def test_the_build_record_names_the_kernfs_as_upstream_tag_records_it(self):
        sync = (ROOT / 'scripts/sync-upstream.sh').read_text()
        self.assertIn('echo "kernfs: $(basename "$kernfs_rev")" >> "$out/UPSTREAM_TAG"', sync)
        self.assertIn('echo "kernfs-source: $kernfs_from" >> "$out/UPSTREAM_TAG"', sync)
        text = (ROOT / 'packaging/buildinfo.sh').read_text()
        [line] = re.findall(r'(?m)^info KERNFS .*$', text)
        self.assertIn("sed -n 's/^kernfs: //p'", line)
        [line] = re.findall(r'(?m)^info KERNFS_SOURCE .*$', text)
        self.assertIn("sed -n 's/^kernfs-source: //p'", line)

if __name__ == '__main__':
    unittest.main()