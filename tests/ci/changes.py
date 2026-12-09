#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Base-branch CI routing: metadata only, never import or execute PR code."""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

BUILD_FILES = {'tests/ci/build.sh'}
# The labels of packaging/targets.sh, in its order.
ROWS = ('rhel9', 'rhel10', 'ubuntu2404', 'ubuntu2604', 'sles16', 'sles161',
        'debian13', 'amazonlinux2023', 'fedora44', 'fedora45', 'azurelinux30')
# PR gate: the oldest kernel, each way scripts/fetch-kernfs.sh gets a kernel's
# source (extracted, rpmbuild -bp, kernel-source, linux-source), each package
# manager, both AET discovery paths, and the forced fallbacks once.
PR_BUILDS = (('rhel9', 0), ('sles16', 0), ('fedora44', 0), ('azurelinux30', 0),
             ('ubuntu2604', 0), ('ubuntu2404', 1))
# One row per packaging recipe: RPM, SUSE RPM, Debian.
PR_PACKAGES = ('rhel9', 'sles16', 'ubuntu2604')
RELEASE_TAG = re.compile(r'refs/tags/(v[0-9]+\.[0-9]+\.[0-9]+(-rc[1-9][0-9]*)?)')
TRUSTED_ASSOCIATIONS = {'OWNER', 'MEMBER', 'COLLABORATOR'}
WRITE_PERMISSIONS = {'admin', 'maintain', 'write'}


def selection(files: list[dict], *, complete: bool = True) -> tuple[bool, bool, bool]:
    """(tests, builds, packages) over old/new names, including deletes; ambiguity selects all."""
    if not complete or not files:
        return True, True, True
    tests = builds = packages = False
    for entry in files:
        names = [entry.get('filename')]
        if entry.get('status') == 'renamed':
            if not entry.get('previous_filename'):
                return True, True, True
            names.append(entry['previous_filename'])
        for name in names:
            if (not isinstance(name, str) or not name or name.startswith('/')
                    or '..' in PurePosixPath(name).parts):
                return True, True, True
            if name.endswith('.md') or name in {'AUTHORS', 'LICENSE', 'COPYING'}:
                continue
            if name in BUILD_FILES:
                builds = packages = True
            elif name == 'packaging/targets.sh':
                tests = builds = packages = True
            elif name.startswith('docker/') or name in {'.dockerignore', 'scripts/fetch-kernfs.sh',
                                                       'scripts/check-rpm-signature.sh'}:
                # Module and package builds; the unit suite checks them against the rows.
                # Every Dockerfile's kernel stage runs fetch-kernfs.sh, and the dnf rows
                # check-rpm-signature.sh.
                tests = builds = packages = True
            elif name.startswith('packaging/'):
                tests = packages = True
            elif name in {'Makefile', '.gitignore'}:
                # make dist and the files it includes.
                tests = builds = packages = True
            elif (name == 'Kbuild'
                  or name.startswith(('compat/', 'patches/', 'scripts/', 'upstream/'))):
                tests = builds = True
            elif name.startswith(('.github/workflows/', 'tests/ci/')):
                tests = builds = packages = True
            elif name.startswith('tests/'):
                tests = True
            else:
                tests = builds = packages = True
    return tests, builds, packages


def classify(files: list[dict], *, complete: bool = True) -> tuple[bool, bool]:
    """Union old/new names, including deletes; ambiguity selects both suites."""
    return selection(files, complete=complete)[:2]


def outputs(tests: bool, builds: bool, packages: bool, revision: str, *, full: bool) -> dict:
    """PRs build the subsets; otherwise every row, with the default builds as packages."""
    if full:
        packages = packages or builds
        build_rows = [(row, 1) for row in ROWS] if builds else []
        package_rows = list(ROWS) if packages else []
    else:
        build_rows = list(PR_BUILDS) if builds else []
        package_rows = list(PR_PACKAGES) if packages else []
    compact = (',', ':')
    return {'tests': str(tests).lower(), 'builds': str(bool(build_rows)).lower(),
            'packages': str(bool(package_rows)).lower(),
            'build_matrix': json.dumps({'include': [{'os': row, 'fallback': fallback}
                                                    for row, fallback in build_rows]},
                                       separators=compact),
            'package_matrix': json.dumps({'os': package_rows}, separators=compact),
            'ref': revision}


def release_commit(api, name: str, event: dict, revision: str) -> str:
    """The commit of a new release tag, which must already be in main."""
    if event.get('deleted') or event.get('forced'):
        raise ValueError('Release tags are only built when created')
    target = api.get('/git/ref/tags/' + name)['object']
    tag = sha(target['sha'])
    if target['type'] == 'tag':
        tagged = api.get('/git/tags/' + tag)['object']
        if tagged['type'] != 'commit':
            raise ValueError('Release tag does not name a commit')
        commit = sha(tagged['sha'])
    elif target['type'] == 'commit':
        commit = tag
    else:
        raise ValueError('Release tag does not name a commit')
    if sha(event['after']) not in (tag, commit) or revision not in (tag, commit):
        raise ValueError('Tag event does not match the tag')
    if api.get(f'/compare/{commit}...main', per_page=1).get('status') not in ('ahead', 'identical'):
        raise ValueError('Release tag is not in main')
    return commit


def sha(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{40}', value):
        raise ValueError('Missing or invalid commit identity')
    return value


def trusted(pr: dict, repository: str) -> bool:
    return (pr.get('state') == 'open' and not pr.get('draft', True)
            and (pr.get('head', {}).get('repo') or {}).get('full_name') == repository
            and pr.get('user', {}).get('type') == 'User'
            and pr.get('author_association') in TRUSTED_ASSOCIATIONS)


class GitHub:
    def __init__(self, repository: str):
        # Never silently fall back to the runner account's stored gh credentials.
        self.token = os.environ['GH_TOKEN']
        if not self.token:
            raise ValueError('The job-scoped GitHub token is required')
        self.root = os.environ.get('GITHUB_API_URL', 'https://api.github.com').rstrip('/')
        if not self.root.startswith('https://'):
            raise ValueError('GitHub API must use HTTPS')
        self.root += '/repos/' + repository

    def get(self, path: str, **params):
        url = self.root + path + ('?' + urlencode(params) if params else '')
        request = Request(url, headers={'Authorization': 'Bearer ' + self.token,
                                       'Accept': 'application/vnd.github+json',
                                       'X-GitHub-Api-Version': '2022-11-28'})
        try:
            with urlopen(request, timeout=30) as response:
                return json.load(response)
        except HTTPError as error:
            raise ValueError(f'GitHub metadata request failed (HTTP {error.code})') from None
        except URLError:
            raise ValueError('GitHub metadata request failed (network)') from None


def plan(event_name: str, event: dict, repository: str, revision: str, api) -> dict:
    revision = sha(revision)
    if event_name == 'workflow_dispatch':
        return outputs(True, True, True, revision, full=True)
    if event_name == 'pull_request_target':
        if not trusted(event['pull_request'], repository):
            raise ValueError('PR is not eligible for CI')
        number = event['number']
        if type(number) is not int or number < 1:
            raise ValueError('Invalid PR number')
        pr = api.get(f'/pulls/{number}')
        if not trusted(pr, repository):
            raise ValueError('PR trust or state changed')
        head = sha(pr['head']['sha'])
        base = sha(pr['base']['sha'])
        if head != sha(event['pull_request']['head']['sha']):
            raise ValueError('PR event is superseded; use the newer run')
        login = quote(pr['user']['login'], safe='')
        permission = api.get(f'/collaborators/{login}/permission')
        if permission.get('permission') not in WRITE_PERMISSIONS:
            raise ValueError('PR author must currently have repository write access')
        if pr.get('mergeable') is not True:
            raise ValueError('Merge preview unavailable/conflicting; rerun when ready')
        revision = sha(pr['merge_commit_sha'])
        commit = api.get('/git/commits/' + revision)
        if [p['sha'] for p in commit['parents']] != [base, head]:
            raise ValueError('Merge preview does not match current PR base and head')
        files = []
        for page in range(1, 31):  # GitHub caps PR file listings at 3000.
            batch = api.get(f'/pulls/{number}/files', per_page=100, page=page)
            files.extend(batch)
            if len(batch) < 100:
                break
        count = pr.get('changed_files')
        complete = type(count) is int and len(files) == count and len(files) < 3000
        tests, builds, packages = selection(files, complete=complete)
        current = api.get(f'/pulls/{number}')
        if (not trusted(current, repository) or current['head']['sha'] != head
                or current['base']['sha'] != base or current['merge_commit_sha'] != revision):
            raise ValueError('PR changed during planning; use the newer run')
        return outputs(tests, builds, packages, revision, full=False)
    if event_name == 'push':
        ref = event.get('ref')
        if isinstance(ref, str) and ref.startswith('refs/tags/'):
            tag = RELEASE_TAG.fullmatch(ref)
            if not tag:
                raise ValueError('Unsupported tag')
            return outputs(True, True, True, release_commit(api, tag.group(1), event, revision),
                           full=True)
        if sha(event['after']) != revision:
            raise ValueError('Push revision mismatch')
        before = sha(event['before'])
        if event.get('forced') or before == '0' * 40:
            tests, builds, packages = True, True, True
        else:
            comparison = api.get(f'/compare/{before}...{revision}', per_page=100)
            files = comparison.get('files', [])
            complete = (comparison.get('status') == 'ahead' and len(files) < 300
                        and comparison.get('total_commits', 251) <= 250)
            tests, builds, packages = selection(files, complete=complete)
        return outputs(tests, builds, packages, revision, full=True)
    raise ValueError('Unsupported CI event')


OUTPUTS = ('tests', 'builds', 'packages', 'build_matrix', 'package_matrix', 'ref')


def main() -> int:
    try:
        event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
        repository = os.environ['GITHUB_REPOSITORY']
        if (not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository)
            or any(part in {'.', '..'} for part in repository.split('/'))):
            raise ValueError('Invalid repository identity')
        result = plan(os.environ['GITHUB_EVENT_NAME'], event, repository,
                      os.environ['GITHUB_SHA'], GitHub(repository))
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            for key in OUTPUTS:
                output.write(f'{key}={result[key]}\n')
        # Do not log arbitrary changed paths, event bodies, URLs or credentials.
        print(f"CI selection: tests={result['tests']}, builds={result['builds']}, "
              f"packages={result['packages']}, ref={result['ref']}")
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print('CI planning failed; no revision authorized. Check event, access and merge preview.',
              file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())