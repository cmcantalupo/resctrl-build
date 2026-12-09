#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""scripts/check-rpm-signature.sh with a fake rpmkeys: no network, no root, no real keys."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'scripts/check-rpm-signature.sh'
# A key file holds a key ID. --import copies it into the --dbpath directory, as rpm
# stores it, and --checksig reads what rpm prints for a package signed by FAKE_SIGNERS[package]:
# null is unsigned. Like rpm, it prints its verdicts in German unless LC_ALL is C.
FAKE = r'''#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
with open(os.environ['FAKE_TRACE'], 'a') as trace:
    trace.write(json.dumps(args) + '\n')
db = pathlib.Path(args[args.index('--dbpath') + 1])
if '--import' in args:
    key = pathlib.Path(args[-1])
    if not key.read_text().strip():
        sys.exit('error: key is not armored')
    db.mkdir(exist_ok=True)
    with open(db / 'keys', 'a') as keys:
        keys.write(key.read_text())
elif '--checksig' in args:
    lang = os.environ.get('LC_ALL') or os.environ.get('LANG') or 'C'
    de = lang.startswith('de')
    package = pathlib.Path(args[-1])
    signer = json.loads(os.environ['FAKE_SIGNERS']).get(package.name, 'unknown')
    known = (db / 'keys').read_text().split() if (db / 'keys').exists() else []
    if signer is None:
        print(f'{package}: digests OK')
    elif signer in known:
        print(f'{package}: ' + ('Digests Signaturen OK' if de else 'digests signatures OK'))
    else:
        print(f'{package}: ' + ('Digests SIGNATUREN NICHT OK' if de else 'digests SIGNATURES NOT OK'))
        sys.exit(1)
'''


class CheckRpmSignatureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='resctrl-check-rpm-signature-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sysroot, self.bin, self.tmp = (self.root / name for name in ('sysroot', 'bin', 'tmp'))
        for path in (self.sysroot / 'etc/yum.repos.d', self.sysroot / 'etc/pki/rpm-gpg', self.bin, self.tmp):
            path.mkdir(parents=True)
        (self.bin / 'rpmkeys').write_text(FAKE)
        (self.bin / 'rpmkeys').chmod(0o755)
        self.trace = self.root / 'trace'
        self.signers = {}
        (self.sysroot / 'etc/os-release').write_text('ID=fedora\nVERSION_ID="44"\n')

    def key(self, name, key_id, directory='etc/pki/rpm-gpg'):
        path = self.sysroot / directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key_id + '\n')

    def repo(self, text, name='fixture.repo', directory='etc/yum.repos.d'):
        path = self.sysroot / directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def run_helper(self, *packages, path=None, env=None):
        self.trace.write_text('')
        env = dict(os.environ, PATH=path or f'{self.bin}:{os.environ["PATH"]}', FAKE_TRACE=str(self.trace),
                   FAKE_SIGNERS=json.dumps(self.signers), RESCTRL_BUILD_SYSROOT=str(self.sysroot),
                   TMPDIR=str(self.tmp), **(env or {}))
        return subprocess.run(['bash', str(HELPER), *packages], env=env, capture_output=True, text=True,
                              timeout=60)

    def imported(self):
        return [Path(call[-1]).name for call in map(json.loads, self.trace.read_text().splitlines())
                if '--import' in call]

    def test_a_package_signed_by_the_repositorys_key_passes(self):
        self.repo('[baseos]\nenabled=1\ngpgcheck=1\ngpgkey=file:///etc/pki/rpm-gpg/KEY-A\n')
        self.key('KEY-A', 'AAAA')
        self.signers = {'kernel.src.rpm': 'AAAA'}
        result = self.run_helper('/pkgs/kernel.src.rpm')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.imported(), ['KEY-A'])
        # The keys go to a temporary database that is gone afterwards.
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_unsigned_badly_signed_and_foreign_signed_packages_are_refused_by_name(self):
        self.repo('[baseos]\ngpgcheck=1\ngpgkey=file:///etc/pki/rpm-gpg/KEY-A\n')
        self.key('KEY-A', 'AAAA')
        self.signers = {'good.rpm': 'AAAA', 'unsigned.rpm': None, 'foreign.rpm': 'BBBB'}
        result = self.run_helper('/p/good.rpm', '/p/unsigned.rpm', '/p/foreign.rpm', '/p/unlisted.rpm')
        self.assertEqual(result.returncode, 1)
        for name in ('unsigned.rpm', 'foreign.rpm', 'unlisted.rpm'):
            self.assertIn(f'{name} is not signed with a key of its repositories', result.stderr)
        self.assertNotIn('good.rpm is not signed', result.stderr)
        # "digests OK" is what an unsigned package gets, with exit status 0.
        self.assertIn('unsigned.rpm: digests OK', result.stderr)
        self.assertIn(str(self.sysroot / 'etc/pki/rpm-gpg/KEY-A'), result.stderr)

    def test_only_enabled_repositories_that_check_signatures_name_keys(self):
        self.repo('''# comment
[off]
enabled=0
gpgcheck=1
gpgkey=file:///etc/pki/rpm-gpg/KEY-OFF
[nocheck]
enabled=1
gpgcheck=0
gpgkey=file:///etc/pki/rpm-gpg/KEY-NOCHECK
[unset]
gpgkey=file:///etc/pki/rpm-gpg/KEY-UNSET
[main]
gpgcheck=1
[on]
enabled=True
gpgcheck=yes
gpgkey=file:///etc/pki/rpm-gpg/KEY-ON1
       file:///etc/pki/rpm-gpg/KEY-ON2, https://example.invalid/KEY-NET
''')
        for name in ('OFF', 'NOCHECK', 'UNSET', 'ON1', 'ON2'):
            self.key(f'KEY-{name}', name)
        self.signers = {'a.rpm': 'ON2'}
        result = self.run_helper('/p/a.rpm')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.imported(), ['KEY-ON1', 'KEY-ON2'])

    def test_indented_options_cannot_enable_a_disabled_repositorys_key(self):
        self.repo('''[indented-off]
  enabled=0
gpgcheck=1
gpgkey=file:///etc/pki/rpm-gpg/KEY-OFF1
[continued-off]
enabled=1
  0
gpgcheck=1
gpgkey=file:///etc/pki/rpm-gpg/KEY-OFF2
[continued-check]
enabled=1
gpgcheck=1
 0
gpgkey=file:///etc/pki/rpm-gpg/KEY-OFF3
[after-blank]
enabled=1
gpgcheck=1
gpgkey=file:///etc/pki/rpm-gpg/KEY-OFF4

  file:///etc/pki/rpm-gpg/KEY-OFF5
[replaced]
enabled=1
gpgcheck=1
gpgkey=file:///etc/pki/rpm-gpg/KEY-OLD
gpgkey=file:///etc/pki/rpm-gpg/KEY-ON1
 file:///etc/pki/rpm-gpg/KEY-ON2
''')
        for name in ('OFF1', 'OFF2', 'OFF3', 'OFF4', 'OFF5', 'OLD', 'ON1', 'ON2'):
            self.key(f'KEY-{name}', name)
        self.signers = {'good.rpm': 'ON2', 'off.rpm': 'OFF1', 'old.rpm': 'OLD'}
        result = self.run_helper('/p/good.rpm')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(self.imported()), ['KEY-ON1', 'KEY-ON2'])
        for package in ('off.rpm', 'old.rpm'):
            self.assertEqual(self.run_helper(f'/p/{package}').returncode, 1, package)

    def test_variables_in_a_keys_path_and_the_dnf5_directories(self):
        (self.sysroot / 'etc/os-release').write_text('ID=rocky\nVERSION_ID="9.8"\n')
        arch = subprocess.run(['uname', '-m'], capture_output=True, text=True).stdout.strip()
        self.repo('[a]\ngpgcheck=1\ngpgkey=file:///k/${releasever}-$releasever_major-$basearch-A '
                  'file:///k/$unknown-B\n', directory='usr/share/dnf5/repos.d', name='a.repo')
        self.repo('[b]\ngpgcheck=1\ngpgkey=file:///k/$releasever-C\n', directory='etc/dnf/repos.d', name='b.repo')
        self.key(f'9.8-9-{arch}-A', 'A', 'k')
        self.key('$unknown-B', 'B', 'k')
        self.key('9.8-C', 'C', 'k')
        self.signers = {'a.rpm': 'C'}
        result = self.run_helper('/p/a.rpm')
        self.assertEqual(result.returncode, 0, result.stderr)
        # A path that still names a variable is skipped.
        self.assertEqual(sorted(self.imported()), [f'9.8-9-{arch}-A', '9.8-C'])

    def test_no_usable_key_refuses_without_asking_rpmkeys(self):
        self.repo('[baseos]\ngpgcheck=1\ngpgkey=https://example.invalid/KEY\n')
        self.signers = {'a.rpm': 'AAAA'}
        result = self.run_helper('/p/a.rpm')
        self.assertEqual(result.returncode, 1)
        self.assertIn('no local gpgkey= file of an enabled repository with gpgcheck=1', result.stderr)
        self.assertEqual(self.trace.read_text(), '')

    def test_a_key_that_does_not_import_leaves_the_rest_in_use(self):
        self.repo('[baseos]\ngpgcheck=1\ngpgkey=file:///etc/pki/rpm-gpg/KEY-BAD file:///etc/pki/rpm-gpg/KEY-A\n')
        (self.sysroot / 'etc/pki/rpm-gpg/KEY-BAD').write_text('\n')
        self.key('KEY-A', 'AAAA')
        self.signers = {'a.rpm': 'AAAA', 'b.rpm': 'BBBB'}
        self.assertEqual(self.run_helper('/p/a.rpm').returncode, 0)
        self.assertEqual(self.run_helper('/p/b.rpm').returncode, 1)

    def test_the_verdict_is_read_in_the_c_locale_whatever_the_hosts_is(self):
        self.repo('[baseos]\ngpgcheck=1\ngpgkey=file:///etc/pki/rpm-gpg/KEY-A\n')
        self.key('KEY-A', 'AAAA')
        self.signers = {'good.rpm': 'AAAA', 'foreign.rpm': 'BBBB'}
        for locale in ({'LANG': 'de_DE.UTF-8'}, {'LC_ALL': 'de_DE.UTF-8'}):
            with self.subTest(locale=locale):
                env = dict(locale, **{key: '' for key in ('LANG', 'LC_ALL') if key not in locale})
                self.assertEqual(self.run_helper('/p/good.rpm', env=env).returncode, 0)
                result = self.run_helper('/p/foreign.rpm', env=env)
                self.assertEqual(result.returncode, 1)
                self.assertIn('digests SIGNATURES NOT OK', result.stderr)

    def test_usage_and_a_missing_rpmkeys(self):
        self.assertEqual(self.run_helper().returncode, 2)
        result = self.run_helper('/p/a.rpm', path='/usr/bin:/bin')
        if (Path('/usr/bin/rpmkeys').exists() or Path('/bin/rpmkeys').exists()):
            self.skipTest('this host has a real rpmkeys')
        self.assertEqual(result.returncode, 1)
        self.assertIn('missing command: rpmkeys', result.stderr)


if __name__ == '__main__':
    unittest.main()
