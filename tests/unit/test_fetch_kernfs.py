#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""scripts/fetch-kernfs.sh with fake package managers on PATH: no network, no root."""
import io
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'scripts/fetch-kernfs.sh'
# The kernfs files make copies, by the rule of scripts/sync-upstream.sh.
KERNFS = [line.split()[0] for line in (ROOT / 'scripts/manifest.txt').read_text().splitlines()
          if line.strip() and not line.lstrip().startswith('#') and '/kernfs' in line.split()[0]]
COMMANDS = ('sudo', 'rpm', 'rpmkeys', 'rpm2cpio', 'rpmbuild', 'dnf', 'tdnf', 'zypper',
            'apt-cache', 'apt-get', 'dpkg', 'dpkg-query')
# One stub for every command: it records its arguments, then acts as FAKE_CONF says.
FAKE = r'''#!/usr/bin/env python3
import json, os, pathlib, shutil, sys
name, args = pathlib.Path(sys.argv[0]).name, sys.argv[1:]
conf = json.loads(pathlib.Path(os.environ['FAKE_CONF']).read_text())
sysroot = pathlib.Path(os.environ['RESCTRL_BUILD_SYSROOT'])
with open(os.environ['FAKE_TRACE'], 'a') as trace:
    trace.write(json.dumps([name, *args]) + '\n')

def tree(directory, text):
    for path in conf['kernfs']:
        f = pathlib.Path(directory, path)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f'{text} {path}\n')

def option(prefix):
    return next(a[len(prefix):] for a in args if a.startswith(prefix))

if name == 'sudo':
    os.execvp(args[0], args)
elif name == 'rpm':
    if args[0] == '-qf':
        if not conf.get('rpm_qf'):
            sys.exit(1)
        print(conf['rpm_qf'])
        sys.exit(conf.get('rpm_qf_status', 0))
    elif args[0] == '-q':
        sys.exit(1 if set(args[1:]) & set(conf.get('rpm_missing', [])) else 0)
    elif args[0] == '-i':
        print('warning: user mockbuild does not exist - using root', file=sys.stderr)
        spec = pathlib.Path(args[2].removeprefix('_topdir '), 'SPECS/kernel.spec')
        spec.parent.mkdir(parents=True)
        spec.write_text('Name: kernel\n')
elif name == 'rpmkeys':
    # scripts/check-rpm-signature.sh has its own tests; here only the verdict matters.
    if '--checksig' in args:
        verdict = conf.get('checksig', 'digests signatures OK')
        print(f'{args[-1]}: {verdict}')
        sys.exit(1 if 'NOT OK' in verdict else 0)
elif name == 'rpm2cpio':
    sys.stdout.buffer.write(pathlib.Path(args[0]).read_bytes())
elif name == 'rpmbuild':
    top = pathlib.Path(args[args.index('--define') + 1].removeprefix('_topdir '))
    if conf.get('prep_fails'):
        print('+ fake %prep step\nerror: Bad exit status from fake (%prep)')
        sys.exit(1)
    for path, text in conf['prepared'].items():
        tree(top / 'BUILD' / path, text)
elif name == 'dnf':
    if args[:2] == ['download', '--help']:
        sys.exit(0)
    if args[1] == 'repoquery':
        sys.stdout.write(conf.get('repoquery', ''))
    elif args[1] == 'download':
        if not conf.get('srpm'):
            sys.exit('No package available.')
        shutil.copy(conf['srpm'], option('--destdir='))
elif name == 'tdnf':
    root = pathlib.Path(option('--installroot='), 'var/cache/tdnf')
    root.mkdir(parents=True)
    (root / 'repomd.xml').write_text('metadata\n')
    if not conf.get('srpm'):
        sys.exit('No package available.')
    shutil.copy(conf['srpm'], option('--downloaddir='))
elif name == 'zypper':
    if 'search' in args:
        # zypper translates its table unless the locale is C.
        lang = os.environ.get('LC_ALL') or os.environ.get('LC_MESSAGES') or os.environ.get('LANG') or 'C'
        types = {'package': 'Paket', 'srcpackage': 'Quellpaket'} if lang.startswith('de') else {}
        print('S  | Name          | Type       | Version | Arch   | Repository')
        print('---+---------------+------------+---------+--------+-----------')
        for kind, version in conf['zypper_search']:
            print(f'   | kernel-source | {types.get(kind, kind)} | {version} | noarch | repo-sle-update')
        sys.exit(0 if conf['zypper_search'] else 104)
    version = args[-1].removeprefix('kernel-source=')
    tree(sysroot / 'usr/src' / conf['zypper_installs'][version], 'suse')
elif name == 'dpkg-query':
    if not conf.get('dpkg_query'):
        sys.exit(1)
    sys.stdout.write(conf['dpkg_query'])
elif name == 'apt-cache':
    show = conf['apt_show'].get(args[-1])
    if not show:
        sys.exit(100)
    sys.stdout.write(show)
elif name == 'apt-get':
    tarball = sysroot / conf['tarball'].lstrip('/')
    tarball.parent.mkdir(parents=True, exist_ok=True)
    tarball.write_bytes(b'')
elif name == 'dpkg':
    print('\n'.join(['/.', '/usr', '/usr/src', conf['tarball'], '/usr/share/doc/linux-source']))
'''


class FetchKernfsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='resctrl-fetch-kernfs-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sysroot, self.bin, self.cache, self.tmp, self.fixtures = (
            self.root / name for name in ('sysroot', 'bin', 'cache', 'tmp', 'fixtures'))
        for path in (self.sysroot / 'etc', self.bin, self.tmp, self.fixtures):
            path.mkdir(parents=True)
        fake = self.root / 'fake'
        fake.write_text(FAKE)
        fake.chmod(0o755)
        for command in COMMANDS:
            (self.bin / command).symlink_to(fake)
        # The repository whose key checks the source RPMs (scripts/check-rpm-signature.sh).
        (self.sysroot / 'etc/yum.repos.d').mkdir()
        (self.sysroot / 'etc/yum.repos.d/fixture.repo').write_text(
            '[baseos]\nenabled=1\ngpgcheck=1\ngpgkey=file:///etc/pki/rpm-gpg/KEY\n')
        (self.sysroot / 'etc/pki/rpm-gpg').mkdir(parents=True)
        (self.sysroot / 'etc/pki/rpm-gpg/KEY').write_text('key\n')
        self.conf = {'kernfs': KERNFS}
        self.trace = self.root / 'trace'

    def os_release(self, os_id, version):
        (self.sysroot / 'etc/os-release').write_text(f'NAME="fixture"\nID={os_id}\nVERSION_ID="{version}"\n')

    def start_helper(self, *args, path=None, env=None):
        conf = self.root / 'conf.json'
        conf.write_text(json.dumps(self.conf))
        self.trace.write_text('')
        full = dict(os.environ, PATH=path or f'{self.bin}:{os.environ["PATH"]}', FAKE_CONF=str(conf),
                    FAKE_TRACE=str(self.trace), RESCTRL_BUILD_SYSROOT=str(self.sysroot),
                    SOURCE_CACHE=str(self.cache), TMPDIR=str(self.tmp))
        # None removes a variable.
        for key, value in (env or {}).items():
            if value is None:
                full.pop(key, None)
            else:
                full[key] = value
        return subprocess.Popen(['bash', str(HELPER), *args], env=full, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def run_helper(self, *args, **kwargs):
        helper = self.start_helper(*args, **kwargs)
        stdout, stderr = helper.communicate(timeout=120)
        return subprocess.CompletedProcess(helper.args, helper.returncode, stdout, stderr)

    def calls(self, command=None):
        calls = [json.loads(line) for line in self.trace.read_text().splitlines()]
        return [c for c in calls if command is None or c[0] == command]

    def tarball(self, name, top, text, skip=()):
        path = self.fixtures / name
        with tarfile.open(path, 'w:gz') as archive:
            for member in [*KERNFS, 'fs/kernfs/Makefile', 'fs/ext4/super.c']:
                if member in skip:
                    continue
                data = f'{text} {member}\n'.encode()
                info = tarfile.TarInfo(f'{top}/{member}')
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        return path

    def srpm(self, name, *members):
        """A source RPM as rpm2cpio prints it: a cpio archive (the stub passes it through)."""
        stage = self.fixtures / (name + '.d')
        stage.mkdir()
        for member in members:
            shutil.copy(member, stage) if isinstance(member, Path) else (stage / member).write_text('x\n')
        names = sorted(p.name for p in stage.iterdir())
        with open(self.fixtures / name, 'wb') as out:
            subprocess.run(['cpio', '-o', '-H', 'newc', '--quiet'], input='\n'.join(names).encode(),
                           cwd=stage, stdout=out, check=True)
        return str(self.fixtures / name)

    def assert_kernfs(self, directory, text):
        for path in KERNFS:
            self.assertEqual((directory / path).read_text(), f'{text} {path}\n', path)

    def assert_clean(self):
        self.assertEqual(list(self.tmp.iterdir()), [])
        if (self.cache / 'kernfs').is_dir():
            self.assertEqual([p.name for p in (self.cache / 'kernfs').iterdir() if p.name.startswith('.')], [])

    @unittest.skipUnless(shutil.which('cpio'), 'cpio builds the source RPM fixture')
    def test_rhel_extracts_kernfs_from_the_source_rpm_of_the_devel_package(self):
        kver, vr = '5.14.0-570.1.1.el9_8.x86_64', '5.14.0-570.1.1.el9_8'
        self.os_release('rocky', '9.8')
        self.conf.update(rpm_qf=f'kernel-devel-{vr}.x86_64 kernel-{vr}.src.rpm', srpm=self.srpm(
            f'kernel-{vr}.src.rpm', self.tarball(f'linux-{vr}.tar.gz', f'linux-{vr}', 'rhel'),
            'kernel.spec', 'linux-kernel-test.patch'))
        result = self.run_helper('dnf', kver)
        self.assertEqual(result.returncode, 0, result.stderr)
        target = self.cache / 'kernfs' / kver
        self.assert_kernfs(target, 'rhel')
        self.assertTrue((target / 'fs/kernfs/Makefile').is_file())
        self.assertFalse((target / 'fs/ext4').exists())
        self.assertEqual((target / 'SOURCE').read_text(), f'kernel {vr}\n')
        self.assertEqual(self.calls('rpm')[0][-1], str(self.sysroot / 'usr/src/kernels' / kver))
        download = self.calls('dnf')[-1]
        self.assertEqual(download[:4], ['dnf', '-q', 'download', '--source'])
        self.assertEqual(download[-1], f'kernel-devel-{vr}.x86_64')
        self.assertEqual(self.calls('sudo'), [])
        self.assert_clean()

        again = self.run_helper('dnf', kver)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn(f'already in {target} (kernel {vr})', again.stderr)
        self.assertEqual(self.calls(), [])

    @unittest.skipUnless(shutil.which('cpio'), 'cpio builds the source RPM fixture')
    def test_a_missing_decompressor_is_named_not_left_to_tar(self):
        # rockylinux:9 has tar but no xz; the fixture tarball is gzip's.
        kver, vr = '5.14.0-570.1.1.el9_8.x86_64', '5.14.0-570.1.1.el9_8'
        self.os_release('rocky', '9.8')
        self.conf.update(rpm_qf=f'kernel-devel-{vr}.x86_64 kernel-{vr}.src.rpm', srpm=self.srpm(
            f'kernel-{vr}.src.rpm', self.tarball(f'linux-{vr}.tar.gz', f'linux-{vr}', 'rhel'), 'kernel.spec'))
        # Every command on PATH but gzip.
        tools = self.root / 'tools'
        tools.mkdir()
        for directory in map(Path, os.environ['PATH'].split(os.pathsep)):
            for path in (directory.iterdir() if directory.is_dir() else ()):
                link = tools / path.name
                if path.name != 'gzip' and not os.path.lexists(link) and os.access(path, os.X_OK):
                    link.symlink_to(path)
        result = self.run_helper('dnf', kver, path=f'{self.bin}:{tools}')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('missing commands: gzip', result.stderr)
        self.assertNotIn('Child returned status', result.stderr)
        self.assertFalse((self.cache / 'kernfs' / kver).exists())
        self.assert_clean()

    def test_without_the_devel_package_the_repositories_name_the_source_rpm(self):
        # Amazon Linux's kernel6.12 stream has its own source RPM, which also needs %prep.
        kver, vr = '6.12.100-125.179.amzn2023.x86_64', '6.12.100-125.179.amzn2023'
        self.os_release('amzn', '2023')
        srpm = self.fixtures / f'kernel6.12-{vr}.src.rpm'
        srpm.write_text('source rpm\n')
        self.conf.update(rpm_qf='file is not owned by any package', rpm_qf_status=1,
                         repoquery=f'\nkernel6.12-devel-{vr}.x86_64 kernel6.12-{vr}.src.rpm\n', srpm=str(srpm),
                         prepared={'kernel-6.12.100.amzn2023/vanilla-6.12.100': 'vanilla',
                                   f'kernel-6.12.100.amzn2023/linux-{kver}': 'prepared'})
        result = self.run_helper('dnf', kver)
        self.assertEqual(result.returncode, 0, result.stderr)
        target = self.cache / 'kernfs' / kver
        self.assert_kernfs(target, 'prepared')
        self.assertEqual((target / 'SOURCE').read_text(), f'kernel6.12 {vr}\n')
        query = next(c for c in self.calls('dnf') if 'repoquery' in c)
        self.assertEqual(query[query.index('--whatprovides') + 1], f'kernel-devel-uname-r = {kver}')
        self.assertEqual(self.calls('dnf')[-1][-1], f'kernel6.12-devel-{vr}.x86_64')
        [rpmbuild] = self.calls('rpmbuild')
        top = rpmbuild[rpmbuild.index('--define') + 1].removeprefix('_topdir ')
        self.assertEqual(rpmbuild[1:4], ['-bp', '--nodeps', '--target=x86_64'])
        self.assertEqual(rpmbuild[-1], f'{top}/SPECS/kernel.spec')
        self.assertEqual(Path(top).parent.parent, self.tmp)
        self.assertNotIn('mockbuild', result.stderr)
        self.assert_clean()

    def test_fedora_prepares_the_source_with_the_packages_its_prep_needs(self):
        kver, vr = '7.2.13-100.fc43.x86_64', '7.2.13-100.fc43'
        self.os_release('fedora', '43')
        srpm = self.fixtures / f'kernel-{vr}.src.rpm'
        srpm.write_text('source rpm\n')
        self.conf.update(rpm_qf=f'kernel-devel-{vr}.x86_64 kernel-{vr}.src.rpm', srpm=str(srpm),
                         prepared={f'kernel-7.2.13-build/kernel-7.2.13/linux-{kver}': 'prepared'})
        with self.subTest('missing %prep packages'):
            self.conf['rpm_missing'] = ['openssl']
            result = self.run_helper('dnf', kver)
            self.assertEqual(result.returncode, 1)
            self.assertIn('needs: dnf install openssl', result.stderr)
            self.assertEqual([c for c in self.calls('dnf') if 'download' in c[1:3] and '--help' not in c], [])
        with self.subTest('failed %prep'):
            self.conf.update(rpm_missing=[], prep_fails=True)
            result = self.run_helper('dnf', kver)
            self.assertEqual(result.returncode, 1)
            self.assertIn('Bad exit status from fake (%prep)', result.stderr)
            self.assertIn(f'rpmbuild -bp failed for kernel-{vr}.src.rpm', result.stderr)
            self.assertFalse((self.cache / 'kernfs' / kver).exists())
            self.assert_clean()
        with self.subTest('prepared'):
            self.conf['prep_fails'] = False
            result = self.run_helper('dnf', kver)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assert_kernfs(self.cache / 'kernfs' / kver, 'prepared')
            self.assert_clean()

    def test_publication_waits_for_the_cache_lock_and_keeps_a_complete_result(self):
        # Another run for the same release, or make extracting kernfs, holds SOURCE_CACHE/kernfs/<release>.lock.
        kver, vr = '7.2.13-100.fc43.x86_64', '7.2.13-100.fc43'
        self.os_release('fedora', '43')
        srpm = self.fixtures / f'kernel-{vr}.src.rpm'
        srpm.write_text('source rpm\n')
        self.conf.update(rpm_qf=f'kernel-devel-{vr}.x86_64 kernel-{vr}.src.rpm', srpm=str(srpm),
                         prepared={f'kernel-7.2.13-build/kernel-7.2.13/linux-{kver}': 'prepared'})
        target = self.cache / 'kernfs' / kver
        target.parent.mkdir(parents=True)
        for meanwhile in ('complete', 'incomplete'):
            with self.subTest(meanwhile=meanwhile):
                shutil.rmtree(target, ignore_errors=True)
                with open(f'{target}.lock', 'w') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    helper = self.start_helper('dnf', kver)
                    self.addCleanup(helper.kill)
                    deadline = time.monotonic() + 60
                    while not list(target.parent.glob('.fetch-*/SOURCE')):
                        self.assertIsNone(helper.poll(), 'the helper ended before publishing')
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.05)
                    # Staged, and waiting for the lock.
                    time.sleep(0.5)
                    self.assertIsNone(helper.poll())
                    self.assertFalse(target.exists())
                    if meanwhile == 'complete':
                        for path in KERNFS:
                            (target / path).parent.mkdir(parents=True, exist_ok=True)
                            (target / path).write_text(f'other {path}\n')
                        (target / 'SOURCE').write_text(f'kernel {vr}\n')
                    else:
                        (target / 'fs/kernfs').mkdir(parents=True)
                        (target / 'fs/kernfs/stale.c').write_text('stale\n')
                _, stderr = helper.communicate(timeout=60)
                self.assertEqual(helper.returncode, 0, stderr)
                if meanwhile == 'complete':
                    self.assertIn(f'already in {target} (kernel {vr})', stderr)
                    self.assert_kernfs(target, 'other')
                else:
                    self.assert_kernfs(target, 'prepared')
                    self.assertFalse((target / 'fs/kernfs/stale.c').exists())
                self.assertEqual((target / 'SOURCE').read_text(), f'kernel {vr}\n')
                self.assertEqual(sorted(p.name for p in target.iterdir()), ['SOURCE', 'fs', 'include'])
                self.assert_clean()

    @unittest.skipUnless(shutil.which('cpio'), 'cpio builds the source RPM fixture')
    def test_azure_linux_downloads_from_its_source_repository(self):
        kver = '6.6.159.1-2.azl3'
        self.os_release('azurelinux', '3.0')
        top = 'CBL-Mariner-Linux-Kernel-rolling-lts-mariner-3-6.6.159.1'
        self.conf.update(rpm_qf=f'kernel-devel-{kver}.x86_64 kernel-{kver}.src.rpm', srpm=self.srpm(
            f'kernel-{kver}.src.rpm', self.tarball('kernel-6.6.159.1.tar.gz', top, 'azl'), 'kernel.spec'))
        result = self.run_helper('tdnf', kver)
        self.assertEqual(result.returncode, 0, result.stderr)
        target = self.cache / 'kernfs' / kver
        self.assert_kernfs(target, 'azl')
        self.assertEqual((target / 'SOURCE').read_text(), f'kernel {kver}\n')
        self.assertEqual(self.calls('rpm')[0][-1], str(self.sysroot / f'usr/src/linux-headers-{kver}'))
        [tdnf] = self.calls('tdnf')
        installroot = next(a for a in tdnf if a.startswith('--installroot=')).removeprefix('--installroot=')
        self.assertEqual(Path(installroot).parent.parent, self.tmp)
        for arg in ('-y', '--releasever=3.0', '--setopt=reposdir=/etc/yum.repos.d',
                    '--enablerepo=azurelinux-official-base-source', '--source', '--downloadonly'):
            self.assertIn(arg, tdnf)
        self.assertEqual(tdnf[-2:], ['install', f'kernel-{kver}'])
        if os.geteuid():
            self.assertEqual(self.calls('sudo'), [['sudo', *tdnf], ['sudo', 'rm', '-rf', '--', installroot]])
        self.assert_clean()

    def test_suse_installs_the_kernel_source_of_the_release_not_of_the_devel_package(self):
        # kernel-default-devel 23.60.5 came with kernel-source 23.60.4.
        self.os_release('opensuse-leap', '15.6')
        self.conf.update(
            zypper_search=[('package', '6.4.0-150600.23.7.2'), ('package', '6.4.0-150600.23.60.4'),
                           ('srcpackage', '6.4.0-150600.23.60.9'), ('package', '6.4.0-150600.23.70.1')],
            zypper_installs={'6.4.0-150600.23.7.2': 'linux-6.4.0-150600.23.7',
                             '6.4.0-150600.23.60.4': 'linux-6.4.0-150600.23.60'})
        for kver, version in (('6.4.0-150600.23.60-default', '6.4.0-150600.23.60.4'),
                              ('6.4.0-150600.23.7-default', '6.4.0-150600.23.7.2')):
            with self.subTest(kver=kver):
                # On a German host zypper prints "Paket" for "package", unless the helper asks for C.
                result = self.run_helper('zypper', kver,
                                         env={'LANG': 'de_DE.UTF-8', 'LC_ALL': None, 'LC_MESSAGES': None})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.calls('zypper')[-1], ['zypper', '-n', 'install', f'kernel-source={version}'])
                tree = self.sysroot / 'usr/src' / f'linux-{kver.removesuffix("-default")}'
                self.assert_kernfs(tree, 'suse')
                self.assertIn(f'from kernel-source {version}: {tree}', result.stderr)
                self.assertFalse(self.cache.exists())

    def test_debian_and_ubuntu_install_the_linux_source_of_the_headers_source_version(self):
        cases = (
            # Installed headers; Ubuntu's linux-source carries the full upstream version.
            ('ubuntu', '24.04', '6.8.0-147-generic', {'dpkg_query': 'ii |linux|6.8.0-147.147'},
             'linux-source-6.8.0=6.8.0-147.147', '/usr/src/linux-source-6.8.0/linux-source-6.8.0.tar.bz2'),
            # Headers known only to apt, with the source version in parentheses.
            ('debian', '13', '6.12.113+deb13-amd64',
             {'apt_show_headers': 'Package: linux-headers-6.12.113+deb13-amd64\n'
                                  'Source: linux (6.12.113-1)\nVersion: 6.12.113+1\n'},
             'linux-source-6.12=6.12.113-1', '/usr/src/linux-source-6.12.tar.xz'),
        )
        for os_id, version, kver, headers, package, tarball in cases:
            with self.subTest(os=os_id):
                self.os_release(os_id, version)
                name, src_ver = package.split('=')
                show = {package: f'Package: {name}\nSource: linux\nVersion: {src_ver}\n'}
                if 'apt_show_headers' in headers:
                    show[f'linux-headers-{kver}'] = headers['apt_show_headers']
                self.conf.update(dpkg_query=headers.get('dpkg_query', ''), apt_show=show, tarball=tarball)
                result = self.run_helper('apt', kver)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.calls('apt-get')[-1],
                                 ['apt-get', 'install', '-y', '--allow-downgrades',
                                  '--no-install-recommends', package])
                self.assertIn(f'from {name} {src_ver}: make extracts it from {tarball}', result.stderr)
                self.assertTrue((self.sysroot / tarball.lstrip('/')).is_file())
                self.assertFalse(self.cache.exists())

    def test_a_version_gone_from_the_repositories_points_to_the_archive(self):
        cases = (
            ('dnf', 'rocky', '9.6', '5.14.0-570.12.1.el9_6.x86_64', 'kernel-5.14.0-570.12.1.el9_6.src.rpm',
             'https://dl.rockylinux.org/vault/rocky/9.6/BaseOS/source/tree/Packages/k/'),
            ('dnf', 'fedora', '43', '6.17.1-300.fc43.x86_64', 'kernel-6.17.1-300.fc43.src.rpm',
             'https://kojipkgs.fedoraproject.org/packages/kernel/6.17.1/300.fc43/src/kernel-6.17.1-300.fc43.src.rpm'),
            ('dnf', 'amzn', '2023', '6.1.10-15.42.amzn2023.x86_64', 'kernel-6.1.10-15.42.amzn2023.src.rpm', None),
            ('tdnf', 'azurelinux', '3.0', '6.6.35.1-1.azl3', 'kernel-6.6.35.1-1.azl3.src.rpm',
             'https://packages.microsoft.com/azurelinux/3.0/prod/base/srpms/Packages/k/'),
            ('zypper', 'opensuse-leap', '15.6', '6.4.0-150600.21-default', 'kernel-source-6.4.0-150600.21.*.noarch.rpm',
             'https://download.opensuse.org/update/leap/15.6/sle/noarch/'),
            ('zypper', 'opensuse-leap', '16.0', '6.12.0-160000.5-default', 'kernel-source-6.12.0-160000.5.*', None),
            ('apt', 'ubuntu', '24.04', '6.8.0-31-generic', 'linux-source-6.8.0_6.8.0-31.31_all.deb',
             'https://launchpad.net/ubuntu/+archive/primary/+files/linux-source-6.8.0_6.8.0-31.31_all.deb'),
            ('apt', 'debian', '13', '6.12.94+deb13-amd64', 'linux-source-6.12_6.12.94-1_all.deb',
             'https://snapshot.debian.org/package/linux/6.12.94-1/'),
        )
        for family, os_id, version, kver, missing, url in cases:
            with self.subTest(os=os_id, version=version):
                if os_id in ('rocky', 'azurelinux') and not shutil.which('cpio'):
                    self.skipTest('the extracting layouts check for cpio before the download')
                self.os_release(os_id, version)
                vr = kver.removesuffix('.x86_64')
                src_ver = '6.8.0-31.31' if os_id == 'ubuntu' else '6.12.94-1'
                self.conf.update(rpm_qf=f'kernel-devel-{vr}.x86_64 kernel-{vr}.src.rpm', srpm=None,
                                 rpm_missing=[], zypper_search=[('package', '6.4.0-150600.23.103.1')],
                                 dpkg_query=f'ii |linux|{src_ver}', apt_show={})
                result = self.run_helper(family, kver)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f'is not in the enabled repositories, or no longer: {missing}', result.stderr)
                if url:
                    self.assertIn(f"The distribution's archive may still have it: {url}\n", result.stderr)
                else:
                    self.assertNotIn('archive', result.stderr)
                self.assertIn('Or set KERNFS_REV', result.stderr)
                self.assertFalse(self.cache.exists())
                self.assertEqual([c for c in self.calls() if 'install' in c and '--downloadonly' not in c], [])
                self.assert_clean()

    @unittest.skipUnless(shutil.which('cpio'), 'cpio builds the source RPM fixture')
    def test_dnf_refuses_a_source_rpm_without_a_good_signature_before_opening_it(self):
        kver, vr = '5.14.0-570.1.1.el9_8.x86_64', '5.14.0-570.1.1.el9_8'
        self.os_release('rocky', '9.8')
        self.conf.update(rpm_qf=f'kernel-devel-{vr}.x86_64 kernel-{vr}.src.rpm', srpm=self.srpm(
            f'kernel-{vr}.src.rpm', self.tarball(f'linux-{vr}.tar.gz', f'linux-{vr}', 'rhel'),
            'kernel.spec'))
        for verdict in ('digests OK', 'DIGESTS SIGNATURES NOT OK'):
            with self.subTest(verdict=verdict):
                self.conf['checksig'] = verdict
                result = self.run_helper('dnf', kver)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f'kernel-{vr}.src.rpm is not signed with a key of its repositories', result.stderr)
                self.assertIn(verdict, result.stderr)
                self.assertIn(f'the source RPM kernel-{vr}.src.rpm failed its signature check', result.stderr)
                self.assertEqual([c[0] for c in self.calls() if c[0] in ('rpm2cpio', 'rpmbuild')], [])
                self.assertEqual([c for c in self.calls('rpm') if c[0] == '-i'], [])
                self.assertFalse((self.cache / 'kernfs' / kver).exists())
                self.assert_clean()

    @unittest.skipUnless(shutil.which('cpio'), 'cpio builds the source RPM fixture')
    def test_dnf_checks_the_downloaded_file_and_tdnf_leaves_it_to_tdnf(self):
        kver, vr = '5.14.0-570.1.1.el9_8.x86_64', '5.14.0-570.1.1.el9_8'
        self.os_release('rocky', '9.8')
        srpm = self.srpm(f'kernel-{vr}.src.rpm', self.tarball(f'linux-{vr}.tar.gz', f'linux-{vr}', 'rhel'),
                         'kernel.spec')
        self.conf.update(rpm_qf=f'kernel-devel-{vr}.x86_64 kernel-{vr}.src.rpm', srpm=srpm)
        self.assertEqual(self.run_helper('dnf', kver).returncode, 0)
        [(_, *args)] = self.calls('rpmkeys')[-1:]
        self.assertEqual(Path(args[-1]).name, f'kernel-{vr}.src.rpm')
        self.assertEqual(Path(args[-1]).parent.parent, self.tmp)
        self.os_release('azurelinux', '3.0')
        akver = '6.6.159.1-2.azl3'
        self.conf.update(rpm_qf=f'kernel-devel-{akver}.x86_64 kernel-{akver}.src.rpm',
                         srpm=self.srpm(f'kernel-{akver}.src.rpm',
                                        self.tarball('kernel-6.6.159.1.tar.gz', 'top', 'azl'), 'kernel.spec'))
        self.assertEqual(self.run_helper('tdnf', akver).returncode, 0)
        self.assertEqual(self.calls('rpmkeys'), [])

    def test_arguments_and_unknown_distributions_are_refused(self):
        self.os_release('ol', '9.6')
        for args, code, message in ((('dnf',), 2, 'Usage'), (('yum', '6.8.0-1-generic'), 2, 'Usage'),
                                    (('dnf', '../6.8.0'), 1, 'unexpected kernel release'),
                                    (('dnf', ''), 1, 'unexpected kernel release'),
                                    (('dnf', '5.15.0-300.el9uek.x86_64'), 1, 'no known kernel source layout for dnf on ol')):
            with self.subTest(args=args):
                result = self.run_helper(*args)
                self.assertEqual(result.returncode, code)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.calls(), [])

    @unittest.skipUnless(shutil.which('cpio'), 'cpio builds the source RPM fixture')
    def test_a_source_without_every_kernfs_file_is_refused(self):
        kver, vr = '5.14.0-570.1.1.el9_8.x86_64', '5.14.0-570.1.1.el9_8'
        self.os_release('rocky', '9.8')
        self.conf.update(rpm_qf=f'kernel-devel-{vr}.x86_64 kernel-{vr}.src.rpm', srpm=self.srpm(
            f'kernel-{vr}.src.rpm',
            self.tarball(f'linux-{vr}.tar.gz', f'linux-{vr}', 'rhel', skip={'fs/kernfs/mount.c'})))
        result = self.run_helper('dnf', kver)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'kernel {vr} lacks some of: ', result.stderr)
        self.assertFalse((self.cache / 'kernfs' / kver).exists())
        self.assert_clean()


if __name__ == '__main__':
    unittest.main()
