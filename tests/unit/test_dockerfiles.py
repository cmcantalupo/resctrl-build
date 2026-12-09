#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""docker/<label>/Dockerfile against the rows of packaging/targets.sh, without Docker."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
FIELDS = ('label', 'image', 'family', 'meta', 'pack')
INSTALLER = {'dnf': 'dnf', 'tdnf': 'tdnf', 'zypper': 'zypper', 'apt': 'apt-get'}
STAGES = ['kernel', 'source', 'build', 'module-build', 'install-test', 'module',
          'test-host-build', 'test-host', 'packages']
# What tests/os-matrix/package.sh and run-target.sh read from a row directory.
TEST_HOST = ['FROM scratch AS test-host',
             'COPY --from=test-host-build /w/out/ /out/',
             'COPY --from=test-host-build /w/pkgs/ /pkgs/',
             'COPY --from=test-host-build /w/stage/ /stage/',
             'COPY --from=test-host-build /w/buildinfo.env /buildinfo.env']
FAMILY_SCRIPTS = r'\b(buildinfo|build-package|install-test|fetch-kernfs)\.sh (\w+)(?![\w/])'
# The end of every kernel stage, before COPY . /w/src: make's own selection then finds the source.
KERNFS_STEP = ('COPY scripts/fetch-kernfs.sh scripts/manifest.txt /w/src/scripts/\n'
               'RUN . /w/kernel.env && bash /w/src/scripts/fetch-kernfs.sh {family} "$KVER"')
APT_CONF = r'''printf 'Acquire::Retries "5";\nAPT::Update::Error-Mode "any";\n' > /etc/apt/apt.conf.d/80resctrl-build'''


def rows():
    text = (ROOT / 'packaging/targets.sh').read_text()
    return [dict(zip(FIELDS, line.split('|'))) for line in re.findall(r'^\s*"([^"]+)"$', text, re.M)]


def stages(text):
    """{stage: its text}, in Dockerfile order."""
    return {re.match(r'FROM \S+ AS (\S+)', part).group(1): part
            for part in re.split(r'(?m)^(?=FROM )', text)[1:]}


class DockerfileTests(unittest.TestCase):
    def setUp(self):
        self.rows = rows()
        self.text = {row['label']: (ROOT / 'docker' / row['label'] / 'Dockerfile').read_text()
                     for row in self.rows}

    def test_every_row_and_only_the_rows_have_a_dockerfile(self):
        self.assertEqual(len(self.rows), 11)
        self.assertEqual(sorted(p.name for p in (ROOT / 'docker').iterdir() if p.is_dir()),
                         sorted(row['label'] for row in self.rows))

    def test_each_dockerfile_names_its_row(self):
        for row in self.rows:
            with self.subTest(row=row['label']):
                text = self.text[row['label']]
                header = re.sub(r'\n#\s*', ' ', text.split('\nARG ', 1)[0])
                self.assertRegex(header, rf'\(row {row["label"]} of packaging/targets\.sh[;)]')
                self.assertEqual(re.findall(r'(?m)^ARG BASE_IMAGE=(.*)$', text), [row['image']])
                self.assertRegex(header, rf'BASE_IMAGE +default {re.escape(row["image"])}$')
                self.assertEqual(re.findall(r'(?m)^ENV LABEL=(\S+) IMAGE=\$\{BASE_IMAGE\} PACK=(\S+)', text),
                                 [(row['label'], row['pack'] or 'repack')])
                self.assertEqual(set(re.findall(r'docker/([\w-]+)/Dockerfile', text)), {row['label']})
                self.assertEqual(set(re.findall(r'buildinfo-([\w-]+)\.env', text)), {row['label']})

    def test_default_base_images_are_pinned_by_digest(self):
        for row in self.rows:
            with self.subTest(row=row['label']):
                self.assertRegex(row['image'], r'^[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}$')
                self.assertRegex(self.text[row['label']], r'(?m)^ARG LINUX_COMMIT$')

    def test_family_matches_the_package_manager(self):
        for row in self.rows:
            with self.subTest(row=row['label']):
                text = self.text[row['label']]
                kernel = stages(text)['kernel']
                self.assertEqual({family for _, family in re.findall(FAMILY_SCRIPTS, text)}, {row['family']})
                self.assertEqual(len(re.findall(FAMILY_SCRIPTS, text)), 5)
                self.assertEqual(set(re.findall(r'(?<![\w-])(tdnf|dnf|zypper|apt-get)(?!\w)', kernel)),
                                 {INSTALLER[row['family']]})
                self.assertRegex(kernel, rf'(?m)^RUN {INSTALLER[row["family"]]} ')

    def test_only_the_kernel_stage_differs_between_rows(self):
        def shared(row):
            parts = stages(self.text[row['label']])
            self.assertEqual(list(parts), STAGES, 'packages must stay last: it is the default target')
            text = ''.join(parts[name] for name in STAGES[1:])
            text = text.replace(f'buildinfo-{row["label"]}.env', 'buildinfo-@LABEL@.env')
            return re.sub(FAMILY_SCRIPTS, r'\1.sh @FAMILY@', text)

        reference = shared(self.rows[0])
        for row in self.rows:
            with self.subTest(row=row['label']):
                self.assertEqual(shared(row), reference)
                kernel = stages(self.text[row['label']])['kernel']
                self.assertIn('SHELL ["/bin/bash", "-euo", "pipefail", "-c"]\n', kernel)
                self.assertIn('\nARG KVER\n', kernel)
                self.assertIn("printf 'KVER=%q\\nKDIR=%q\\nMODDIR=%q\\n'", kernel)

    def test_test_host_exports_the_module_with_the_unpacked_kernel(self):
        for row in self.rows:
            with self.subTest(row=row['label']):
                parts = stages(self.text[row['label']])
                lines = [line for line in parts['test-host'].splitlines()
                         if line.strip() and not line.startswith('#')]
                self.assertEqual(lines, TEST_HOST)
                build = parts['test-host-build']
                self.assertTrue(build.startswith('FROM module-build AS test-host-build\n'))
                self.assertIn('rpm2cpio "$f" | cpio -idm', build)
                self.assertIn('dpkg-deb -x "$f" /w/stage', build)
                # CI's targets (module, install-test, packages) never build these stages.
                others = ''.join(text for name, text in parts.items() if not name.startswith('test-host'))
                self.assertNotIn('test-host', re.sub(r'(?m)^#.*\n', '', others))

    def test_no_build_argument_has_an_empty_default(self):
        # ARG X= exports X="" to RUN, which a Makefile's X ?= default takes as set.
        for row in self.rows:
            with self.subTest(row=row['label']):
                self.assertEqual(re.findall(r'(?m)^ARG \w+=\s*$', self.text[row['label']]), [])

    def test_every_row_takes_kernfs_from_the_kernels_own_source(self):
        for row in self.rows:
            with self.subTest(row=row['label']):
                text = self.text[row['label']]
                kernel = stages(text)['kernel'].rstrip('\n')
                step = KERNFS_STEP.format(family=row['family'])
                self.assertTrue(kernel.endswith('\n' + step), 'the kernel stage must end with the kernfs step')
                # scripts/fetch-kernfs.sh alone fetches it, and make alone selects it.
                self.assertNotRegex(kernel[:-len(step)], r'\.cache/kernfs|kernel-source|linux-source|\.src\.rpm')
                self.assertNotIn('KERNFS_REV', text)

    def test_the_dnf_rows_check_the_signature_of_what_they_download(self):
        # dnf download checks only the repository's checksum; the other families' tools check signatures.
        check = 'bash /w/src/scripts/check-rpm-signature.sh /w/pkgs/*.rpm'
        for row in self.rows:
            with self.subTest(row=row['label']):
                kernel = stages(self.text[row['label']])['kernel']
                if row['family'] != 'dnf':
                    self.assertNotIn('check-rpm-signature', self.text[row['label']])
                    continue
                copy = 'COPY scripts/check-rpm-signature.sh /w/src/scripts/\n'
                self.assertEqual(kernel.count(copy), 1)
                self.assertEqual(kernel.count(check), 1)
                self.assertLess(kernel.index('ARG KVER'), kernel.index(copy))
                self.assertLess(kernel.index(copy), kernel.index("RUN <<'EOF'"))
                self.assertLess(kernel.index('dnf -q download'), kernel.index(check))
                self.assertLess(kernel.index(check), kernel.index('dnf -y install "kernel-devel-'))
                self.assertLess(kernel.index(check), kernel.index('rpm -qlp /w/pkgs/*.rpm'))
                self.assertNotIn('--nogpgcheck', self.text[row['label']])

    def test_package_downloads_fail_loudly(self):
        # apt-get update only warns about a failed download; || true would hide a missing package.
        for row in self.rows:
            with self.subTest(row=row['label']):
                kernel = stages(self.text[row['label']])['kernel']
                self.assertNotRegex(kernel, r'download[^\n]*\|\| *true')
                if row['family'] == 'apt':
                    self.assertLess(kernel.index(APT_CONF), kernel.index('RUN apt-get'))
        script = (ROOT / 'packaging/install-test.sh').read_text()
        self.assertLess(script.index(APT_CONF), re.search(r'(?m)^\s*apt-get update', script).start())

    def test_the_build_context_keeps_git_history(self):
        lines = (ROOT / '.dockerignore').read_text().split('\n')
        self.assertFalse([line for line in lines if re.fullmatch(r'(/|\*\*/)?\.git/?', line.strip())])

    def test_module_build_command_has_bounded_explicit_flags(self):
        # The shared stages are the same in every row (above).
        build = stages(self.text[self.rows[0]['label']])['module-build']
        start = build.index('\nmake KDIR=') + 1
        command = build[start:build.index('\n', build.index('FORCE_PMT_DVSEC=', start))]
        # The real command against recording make and nproc.
        script = 'set -eu\nmake() { printf "%s\\n" "$@"; }\nnproc() { echo 7; }\n' + command
        for flag in ('0', '1'):
            for jobs, expected in (('4', '-j4'), ('', '-j7')):
                with self.subTest(flag=flag, jobs=jobs):
                    result = subprocess.run(['bash', '-c', script], env={
                        'PATH': os.environ['PATH'], 'KDIR': '/fixture', 'BUILD_JOBS': jobs,
                        'RESCTRL_MODNAME': 'fixture_module', 'FORCE_TASK_MAP': flag, 'FORCE_PMT_DVSEC': flag},
                        capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.splitlines(), [
                        'KDIR=/fixture', expected, 'W=1', 'RESCTRL_MODNAME=fixture_module',
                        f'FORCE_TASK_MAP={flag}', f'FORCE_PMT_DVSEC={flag}'])

    def test_the_rows_have_no_kernfs_column(self):
        text = (ROOT / 'packaging/targets.sh').read_text()
        for line in re.findall(r'^\s*"([^"]+)"$', text, re.M):
            with self.subTest(row=line):
                self.assertEqual(len(line.split('|')), len(FIELDS))

    def test_the_toolchain_has_what_the_kernfs_helper_prepares_with(self):
        # Rows whose source rpmbuild -bp prepares, by os-release ID.
        helper = dict(re.findall(r'(?m)^\s*dnf:(\w+)\) method=prep prep=\(([^)]*)\)',
                                 (ROOT / 'scripts/fetch-kernfs.sh').read_text()))
        self.assertEqual(set(helper), {'fedora', 'amzn'})
        rows = {row['label']: row for row in self.rows}
        for os_id, label in (('fedora', 'fedora44'), ('fedora', 'fedora45'), ('amzn', 'amazonlinux2023')):
            with self.subTest(row=label):
                self.assertEqual(rows[label]['family'], 'dnf')
                # The kernel stage's toolchain installation.
                toolchain = re.search(r'(?m)^RUN dnf .*?install (?:.*\\\n)*.*$', stages(self.text[label])['kernel'])[0]
                self.assertLessEqual({'rpm-build', *helper[os_id].split()}, set(toolchain.split()))

    def test_the_build_record_takes_the_revision_from_the_build_argument(self):
        # tests/os-matrix/build.sh passes the checkout's: a linked worktree's .git names a
        # directory outside the build context. The shared stages are the same in every row.
        parts = stages(self.text[self.rows[0]['label']])
        for name in ('build', 'module-build'):
            with self.subTest(stage=name):
                self.assertIn('\nARG RESCTRL_BUILD_REV\n', parts[name])
                self.assertLess(parts[name].index('ARG RESCTRL_BUILD_REV'), parts[name].index('buildinfo.sh'))
        with tempfile.TemporaryDirectory(prefix='resctrl-buildinfo-test-') as temp:
            temp = Path(temp)
            src, kdir, pkgs = temp / 'src', temp / 'kdir', temp / 'pkgs'
            for path in (src / 'packaging', src / 'upstream', kdir, pkgs):
                path.mkdir(parents=True)
            shutil.copy(ROOT / 'packaging/buildinfo.sh', src / 'packaging')
            (src / 'upstream/UPSTREAM_TAG').write_text('v7.2\nkernfs: fixture\nkernfs-source: fixture 1\n')
            (kdir / 'Module.symvers').write_text('')
            env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'RESCTRL_'))}
            env.update(LABEL='fixture', KVER='1.0', KDIR=str(kdir), MODDIR='/lib/modules/1.0',
                       RESCTRL_MODNAME='fixture_module', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                       GIT_AUTHOR_NAME='Fixture', GIT_COMMITTER_NAME='Fixture',
                       GIT_AUTHOR_EMAIL='test@example.invalid', GIT_COMMITTER_EMAIL='test@example.invalid')

            def revision(**extra):
                result = subprocess.run(['bash', str(src / 'packaging/buildinfo.sh'), 'apt', str(pkgs)],
                                        env=dict(env, **extra), capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                return re.findall(r'(?m)^RESCTRL_BUILD_REV=(.*)$', result.stdout)

            git = ['git', '-C', str(src)]
            subprocess.run([*git, 'init', '-q'], env=env, check=True)
            subprocess.run([*git, 'add', '.'], env=env, check=True)
            subprocess.run([*git, '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture'], env=env, check=True)
            short = subprocess.run([*git, 'rev-parse', '--short', 'HEAD'], env=env, check=True,
                                   capture_output=True, text=True).stdout.strip()
            self.assertEqual(revision(), [short])
            self.assertEqual(revision(RESCTRL_BUILD_REV='abc1234-dirty'), ['abc1234-dirty'])
            # As a linked worktree's build context: git describe fails there.
            shutil.rmtree(src / '.git')
            (src / '.git').write_text(f'gitdir: {temp}/elsewhere/.git/worktrees/src\n')
            self.assertEqual(revision(), ["''"])
            self.assertEqual(revision(RESCTRL_BUILD_REV='abc1234'), ['abc1234'])

    def test_dockerfiles_contain_no_secrets_or_bind_mounts(self):
        for row in self.rows:
            with self.subTest(row=row['label']):
                text = self.text[row['label']]
                self.assertNotRegex(text, r'docker\.sock|/var/run/docker\.sock')
                # Only cache mounts are permitted; an omitted type means bind.
                for mount in re.findall(r'--mount=(\S+)', text):
                    mount_types = [option for option in mount.split(',')
                                   if option.startswith('type=')]
                    self.assertEqual(mount_types, ['type=cache'], mount)
                parts = stages(text)
                user_pattern = r'(?mi)^[ \t]*USER[ \t]+(\S+)'
                self.assertEqual(re.findall(user_pattern, parts['source']), ['1000:1000'])
                for name, parent in (('build', 'source'), ('module-build', 'source'),
                                     ('test-host-build', 'module-build')):
                    self.assertTrue(parts[name].startswith(f'FROM {parent} AS {name}\n'), name)
                    for user in re.findall(user_pattern, parts[name]):
                        self.assertEqual(user, '1000:1000', name)


class UpdateBaseImagesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'clone'
        (self.root / 'scripts').mkdir(parents=True)
        (self.root / 'packaging').mkdir()
        shutil.copy2(ROOT / 'scripts/update-base-images.sh', self.root / 'scripts')
        shutil.copy2(ROOT / 'packaging/targets.sh', self.root / 'packaging')
        for row in rows():
            (self.root / 'docker' / row['label']).mkdir(parents=True)
            shutil.copy2(ROOT / 'docker' / row['label'] / 'Dockerfile', self.root / 'docker' / row['label'])
        # A registry whose digest for <ref> is the sha256 of the tag.
        bin_dir = Path(tmp.name) / 'bin'
        bin_dir.mkdir()
        docker = bin_dir / 'docker'
        docker.write_text('#!/bin/bash\n[[ "$1 $2 $3" == "buildx imagetools inspect" && $4 != *@* ]] || exit 1\n'
                          'echo "Name: $4"; echo "Digest:    sha256:$(printf %s "$4" | sha256sum | cut -c1-64)"\n')
        docker.chmod(0o755)
        self.env = dict(os.environ, PATH=f'{bin_dir}:{os.environ["PATH"]}')

    def run_script(self, *args):
        return subprocess.run(['bash', str(self.root / 'scripts/update-base-images.sh'), *args],
                              env=self.env, text=True, capture_output=True, check=False)

    def current(self):
        text = (self.root / 'packaging/targets.sh').read_text()
        return {line.split('|')[0]: line.split('|')[1] for line in re.findall(r'^\s*"([^"]+)"$', text, re.M)}

    def test_repins_every_row_in_the_table_and_the_dockerfile(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        for label, image in self.current().items():
            tag = image.split('@')[0]
            digest = subprocess.check_output(['bash', '-c', 'printf %s "$1" | sha256sum | cut -c1-64', '_', tag],
                                             text=True).strip()
            self.assertEqual(image, f'{tag}@sha256:{digest}', label)
            text = (self.root / 'docker' / label / 'Dockerfile').read_text()
            self.assertEqual(re.findall(r'(?m)^ARG BASE_IMAGE=(.*)$', text), [image])
            self.assertRegex(text, rf'(?m)^#   BASE_IMAGE +default {re.escape(image)}$')

    def test_named_rows_only_and_an_old_digest_is_replaced(self):
        before = self.current()
        result = self.run_script('rhel9', 'fedora45')
        self.assertEqual(result.returncode, 0, result.stderr)
        after = self.current()
        self.assertEqual({label for label in before if before[label] != after[label]}, {'rhel9', 'fedora45'})
        self.assertEqual(self.run_script('rhel9').returncode, 0)
        self.assertEqual(self.current(), after)

    def test_unknown_row_and_a_missing_digest_fail_without_changes(self):
        before = self.current()
        self.assertEqual(self.run_script('nope').returncode, 2)
        silent = Path(self.root.parent) / 'silent'
        silent.mkdir()
        (silent / 'docker').write_text('#!/bin/bash\necho "Name: $4"\n')
        (silent / 'docker').chmod(0o755)
        self.env['PATH'] = f'{silent}:{os.environ["PATH"]}'
        self.assertNotEqual(self.run_script('rhel9').returncode, 0)
        self.assertEqual(self.current(), before)


if __name__ == '__main__':
    unittest.main()
