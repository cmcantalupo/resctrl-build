#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""CODEOWNERS covers the paths that need review and gives each two owners."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
CODEOWNERS = ROOT / ".github/CODEOWNERS"
REQUIRED = ('/compat/', '/patches/', '/Kbuild', '/Makefile', '/scripts/',
            '/packaging/', '/docker/', '/.dockerignore', '/.github/',
            '/tests/ci/', '/SECURITY.md', '/.github/CODEOWNERS')


def rules():
    result = {}
    for line in CODEOWNERS.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith('#'):
            pattern, *owners = line.split()
            result[pattern] = owners
    return result


class CodeownersTests(unittest.TestCase):
    def test_required_paths_have_two_distinct_owners(self):
        found = rules()
        for path in REQUIRED:
            with self.subTest(path=path):
                self.assertIn(path, found)
        for path, owners in found.items():
            with self.subTest(path=path):
                self.assertGreaterEqual(len(set(owners)), 2)
                for owner in owners:
                    self.assertRegex(owner, r'^@[\w-]+(/[\w-]+)?$')

    def test_paths_exist(self):
        for path in rules():
            with self.subTest(path=path):
                self.assertTrue((ROOT / path.lstrip('/')).exists())


if __name__ == '__main__':
    unittest.main()
