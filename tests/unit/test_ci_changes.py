#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Metadata-only CI planner regressions: fake API, no credentials or live jobs."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import importlib.util
import io
import itertools
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('ci_changes_under_test', ROOT / 'tests/ci/changes.py')
changes = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(changes)

REPOSITORY = 'example/module'
NUMBER = 17
BASE = '1' * 40
HEAD = '2' * 40
MERGE = '3' * 40
BEFORE = '4' * 40
AFTER = '5' * 40
OTHER = '6' * 40
FAILURE = 'CI planning failed; no revision authorized. Check event, access and merge preview.\n'
ROWS = ('rhel9', 'rhel10', 'ubuntu2404', 'ubuntu2604', 'sles16', 'sles161',
        'debian13', 'amazonlinux2023', 'fedora44', 'fedora45', 'azurelinux30')
PR_BUILD_MATRIX = ('{"include":[{"os":"rhel9","fallback":0},{"os":"sles16","fallback":0},'
                   '{"os":"fedora44","fallback":0},{"os":"azurelinux30","fallback":0},'
                   '{"os":"ubuntu2604","fallback":0},{"os":"ubuntu2404","fallback":1}]}')
PR_PACKAGE_MATRIX = '{"os":["rhel9","sles16","ubuntu2604"]}'
FULL_BUILD_MATRIX = '{"include":[' + ','.join(f'{{"os":"{row}","fallback":1}}' for row in ROWS) + ']}'
FULL_PACKAGE_MATRIX = '{"os":[' + ','.join(f'"{row}"' for row in ROWS) + ']}'
NO_BUILDS = '{"include":[]}'
NO_PACKAGES = '{"os":[]}'


def output_text(tests, builds, packages, build_matrix, package_matrix, ref):
    return (f'tests={str(tests).lower()}\nbuilds={str(builds).lower()}\n'
            f'packages={str(packages).lower()}\nbuild_matrix={build_matrix}\n'
            f'package_matrix={package_matrix}\nref={ref}\n')


def file_entry(name, status='modified', **metadata):
    return {'filename': name, 'status': status, **metadata}


def pull_request():
    return {'state': 'open', 'draft': False, 'author_association': 'MEMBER',
            'head': {'sha': HEAD, 'repo': {'full_name': REPOSITORY}},
            'base': {'sha': BASE}, 'user': {'login': 'contributor', 'type': 'User'},
            'mergeable': True, 'merge_commit_sha': MERGE, 'changed_files': 1}


class FakeAPI:
    """Strict recording transport; unexpected endpoints/parameters are failures."""

    def __init__(self, files=None):
        self.files = [file_entry('docs/guide.md')] if files is None else deepcopy(files)
        self.pr = pull_request()
        self.pr['changed_files'] = len(self.files)
        self.event = {'number': NUMBER, 'pull_request': deepcopy(self.pr)}
        self.current = None
        self.permission = {'permission': 'write'}
        self.commit = {'parents': [{'sha': BASE}, {'sha': HEAD}]}
        self.comparison = {'status': 'ahead', 'total_commits': 1, 'files': deepcopy(self.files)}
        self.tag_ref = {'object': {'type': 'commit', 'sha': AFTER}}
        self.tag_object = {'object': {'type': 'commit', 'sha': AFTER}}
        self.main_comparison = {'status': 'ahead'}
        self.calls = []
        self.pr_reads = 0
        self.errors = {}

    def get(self, path, **params):
        self.calls.append((path, params))
        if path in self.errors:
            raise self.errors[path]
        if path == f'/pulls/{NUMBER}':
            assert not params, params
            self.pr_reads += 1
            result = self.current if self.pr_reads > 1 and self.current is not None else self.pr
        elif path.startswith('/collaborators/') and path.endswith('/permission'):
            assert not params, params
            result = self.permission
        elif path == '/git/commits/' + MERGE:
            assert not params, params
            result = self.commit
        elif path == f'/pulls/{NUMBER}/files':
            assert set(params) == {'per_page', 'page'} and params['per_page'] == 100, params
            page = params['page']
            assert type(page) is int and 1 <= page <= 30, page
            result = self.files[(page - 1) * 100:page * 100]
        elif path == f'/compare/{BEFORE}...{AFTER}':
            assert params == {'per_page': 100}, params
            result = self.comparison
        elif path in ('/git/ref/tags/v1.2.3', '/git/ref/tags/v1.2.3-rc1'):
            assert not params, params
            result = self.tag_ref
        elif path == '/git/tags/' + OTHER:
            assert not params, params
            result = self.tag_object
        elif path == f'/compare/{AFTER}...main':
            assert params == {'per_page': 1}, params
            result = self.main_comparison
        else:
            raise AssertionError('Unexpected fake API call: ' + path)
        return deepcopy(result)


class OfflineTests(unittest.TestCase):
    def setUp(self):
        # Even accidental construction of the production transport cannot reach
        # a socket or use the developer's token/gh configuration.
        environment = mock.patch.dict(os.environ, {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        network = mock.patch.object(changes, 'urlopen',
                                    side_effect=AssertionError('Network forbidden in planner tests'))
        self.network = network.start()
        self.addCleanup(network.stop)

    def assert_selection(self, result, tests, builds, revision):
        self.assertEqual(set(result), set(changes.OUTPUTS))
        self.assertEqual({key: result[key] for key in ('tests', 'builds', 'ref')},
                         {'tests': str(tests).lower(), 'builds': str(builds).lower(), 'ref': revision})

    def pr_plan(self, api):
        return changes.plan('pull_request_target', api.event, REPOSITORY, BASE, api)

    def push_plan(self, api, **overrides):
        event = {'ref': 'refs/heads/main', 'before': BEFORE, 'after': AFTER, 'forced': False,
                 **overrides}
        return changes.plan('push', event, REPOSITORY, AFTER, api)


class ClassificationTests(OfflineTests):
    def test_source_compat_patches_and_sync_require_both(self):
        for name in ('upstream/fs/resctrl/rdtgroup.c', 'upstream/arch/x86/kernel/cpu/resctrl/core.c',
                     'upstream/UPSTREAM_TAG', 'upstream/PENDING_PATCHES', 'compat/kcompat.h',
                     'compat/include/linux/kernfs.h', 'compat/sched.c',
                     'patches/0001-fix.patch', 'patches/pending/0001-feature.patch',
                     'scripts/sync-upstream.sh', 'scripts/rename.py', 'scripts/manifest.txt',
                     'Makefile', 'Kbuild', '.gitignore'):
            with self.subTest(path=name):
                self.assertEqual(changes.classify([file_entry(name)]), (True, True))

    def test_tests_require_only_tests(self):
        for name in ('tests/unit/test_ci_policy.py', 'tests/unit/test_ci_changes.py',
                     'tests/unit/pmt_cleanup_harness.c', 'tests/pytests/test_features.py',
                     'tests/smoke.sh', 'tests/conformance.sh', 'tests/build-selftests.sh',
                     'tests/check-pmt-fallback.py', 'tests/goresctrl-check/go.mod',
                     'tests/os-matrix/run-target.sh', 'tests/os-matrix/target.sh',
                     # CI builds the Dockerfiles; the hardware-matrix build is checked by unit tests.
                     'tests/os-matrix/build.sh', 'tests/os-matrix/package.sh'):
            with self.subTest(path=name):
                self.assertEqual(changes.classify([file_entry(name)]), (True, False))

    def test_exact_build_orchestration_paths_require_only_builds(self):
        for name in ('tests/ci/build.sh',):
            with self.subTest(path=name):
                self.assertEqual(changes.classify([file_entry(name)]), (False, True))

    def test_documentation_only_requires_neither_suite(self):
        for name in ('README.md', 'CONTRIBUTING.md', 'AUTHORS', 'LICENSE', 'COPYING',
                     'docs/pmt-acquisition.md', 'tests/README.md', 'patches/pending/README.md',
                     'docker/README.md'):
            with self.subTest(path=name):
                self.assertEqual(changes.classify([file_entry(name)]), (False, False))

    def test_workflow_planner_and_unknown_paths_require_both(self):
        for name in ('.github/workflows/integration.yml', '.github/workflows/new.yml',
                     'tests/ci/changes.py', 'tests/ci/new-helper.py', 'new-source.c',
                     '.source-state.json', 'unknown/config.json', 'tests-old/example.py'):
            with self.subTest(path=name):
                self.assertEqual(changes.classify([file_entry(name)]), (True, True))

    def test_classification_is_order_independent_union(self):
        fixtures = [('docs/guide.md', (False, False)), ('tests/unit/test_example.py', (True, False)),
                    ('tests/ci/build.sh', (False, True)), ('compat/example.c', (True, True))]
        for length in range(1, len(fixtures) + 1):
            for entries in itertools.permutations(fixtures, length):
                with self.subTest(paths=[name for name, _ in entries]):
                    expected = tuple(any(flags[index] for _, flags in entries) for index in (0, 1))
                    self.assertEqual(changes.classify([file_entry(name) for name, _ in entries]), expected)

    def test_renames_union_previous_and_current_names(self):
        for new, old, expected in (
                ('docs/new.md', 'compat/old.c', (True, True)),
                ('docs/new.md', 'tests/unit/test_old.py', (True, False)),
                ('docs/new.md', 'tests/ci/build.sh', (False, True)),
                ('tests/unit/test_new.py', 'tests/ci/build.sh', (True, True)),
                ('tests/ci/build.sh', 'tests/unit/test_old.py', (True, True)),
                ('docs/new.md', 'docs/old.md', (False, False))):
            with self.subTest(new=new, old=old):
                self.assertEqual(changes.classify([file_entry(new, 'renamed', previous_filename=old)]), expected)

    def test_deleted_files_still_select_their_suites(self):
        for name, expected in (('compat/old.h', (True, True)),
                               ('tests/unit/test_old.py', (True, False)),
                               ('tests/ci/build.sh', (False, True)),
                               ('docs/old.md', (False, False))):
            with self.subTest(path=name):
                self.assertEqual(changes.classify([file_entry(name, 'removed')]), expected)

    def test_missing_invalid_or_incomplete_file_metadata_selects_both(self):
        entries = [{}, {'status': 'removed'}, file_entry(None), file_entry(7), file_entry(''),
                   file_entry('/absolute/file.md'), file_entry('../outside.md'),
                   file_entry('docs/../outside.md'), file_entry('docs/new.md', 'renamed'),
                   file_entry('docs/new.md', 'renamed', previous_filename=''),
                   file_entry('docs/new.md', 'renamed', previous_filename=7)]
        for entry in entries:
            with self.subTest(entry=entry):
                self.assertEqual(changes.classify([entry]), (True, True))
        self.assertEqual(changes.classify([]), (True, True))
        self.assertEqual(changes.classify([file_entry('docs/guide.md')], complete=False), (True, True))


class PullRequestTests(OfflineTests):
    def test_trusted_associations_require_live_write_admin_or_maintain_permission(self):
        for association, permission in itertools.product(('OWNER', 'MEMBER', 'COLLABORATOR'),
                                                          ('write', 'admin', 'maintain')):
            with self.subTest(association=association, permission=permission):
                api = FakeAPI()
                api.event['pull_request']['author_association'] = association
                api.pr['author_association'] = association
                api.permission = {'permission': permission}
                self.assert_selection(self.pr_plan(api), False, False, MERGE)
                self.assertEqual(api.calls, [
                    (f'/pulls/{NUMBER}', {}), ('/collaborators/contributor/permission', {}),
                    ('/git/commits/' + MERGE, {}),
                    (f'/pulls/{NUMBER}/files', {'per_page': 100, 'page': 1}),
                    (f'/pulls/{NUMBER}', {}),
                ])

    def test_event_and_live_pr_must_both_remain_eligible(self):
        mutations = {
            'draft': lambda pr: pr.update(draft=True),
            'missing draft': lambda pr: pr.pop('draft'),
            'closed': lambda pr: pr.update(state='closed'),
            'fork': lambda pr: pr['head'].update(repo={'full_name': 'outsider/module'}),
            'deleted repository': lambda pr: pr['head'].update(repo=None),
            'missing repository': lambda pr: pr['head'].pop('repo'),
        }
        for association in ('NONE', 'CONTRIBUTOR', 'FIRST_TIMER', 'FIRST_TIME_CONTRIBUTOR', 'MANNEQUIN', ''):
            mutations['association ' + association] = lambda pr, value=association: pr.update(author_association=value)
        for stage, (label, mutate) in itertools.product(('event', 'live'), mutations.items()):
            with self.subTest(stage=stage, reason=label):
                api = FakeAPI()
                mutate(api.event['pull_request'] if stage == 'event' else api.pr)
                with self.assertRaises(ValueError):
                    self.pr_plan(api)
                self.assertEqual(api.calls, [] if stage == 'event' else [(f'/pulls/{NUMBER}', {})])

    def test_bots_cannot_authorize_code_even_with_trusted_association_and_write_access(self):
        # A bot can be a collaborator; association/permission alone is not a
        # human-author check. Both event and live metadata must reject bots.
        for stage in ('event', 'live', 'both', 'final'):
            with self.subTest(stage=stage):
                api = FakeAPI()
                api.current = deepcopy(api.pr)
                for pr in {'event': [api.event['pull_request']], 'live': [api.pr],
                           'both': [api.event['pull_request'], api.pr], 'final': [api.current]}[stage]:
                    pr['user'] = {'login': 'automation[bot]', 'type': 'Bot'}
                with self.assertRaises(ValueError, msg='Bot authors must not authorize this runner'):
                    self.pr_plan(api)

    def test_read_triage_missing_or_unknown_live_permission_is_not_authorization(self):
        for permission in ({'permission': 'read'}, {'permission': 'triage'}, {'permission': 'none'},
                           {'permission': 'WRITE'}, {'permission': 'unknown'}, {},
                           {'permission': None}, {'permissions': {'push': True}}):
            with self.subTest(permission=permission):
                api = FakeAPI()
                api.permission = permission
                with self.assertRaisesRegex(ValueError, 'write access'):
                    self.pr_plan(api)
                self.assertEqual(api.calls, [(f'/pulls/{NUMBER}', {}),
                                             ('/collaborators/contributor/permission', {})])

    def test_author_login_is_quoted_as_one_api_path_segment(self):
        api = FakeAPI()
        api.pr['user']['login'] = 'name/with ?#'
        self.assert_selection(self.pr_plan(api), False, False, MERGE)
        self.assertIn(('/collaborators/name%2Fwith%20%3F%23/permission', {}), api.calls)

    def test_invalid_pr_numbers_never_reach_the_api(self):
        for number in (0, -1, '17', True, 1.5, None):
            with self.subTest(number=number):
                api = FakeAPI()
                api.event['number'] = number
                with self.assertRaises(ValueError):
                    self.pr_plan(api)
                self.assertEqual(api.calls, [])

    def test_output_ref_is_verified_merge_not_event_base_or_raw_head(self):
        api = FakeAPI([file_entry('tests/unit/test_example.py')])
        self.assert_selection(self.pr_plan(api), True, False, MERGE)
        self.assertNotIn(('/git/commits/' + HEAD, {}), api.calls)
        self.assertNotIn(('/git/commits/' + BASE, {}), api.calls)

    def test_merge_parents_must_be_exact_current_base_then_exact_pr_head(self):
        for parents in ([], [BASE], [HEAD], [HEAD, BASE], [OTHER, HEAD], [BASE, OTHER],
                        [BASE, HEAD, OTHER], [BASE, 'A' * 40]):
            with self.subTest(parents=parents):
                api = FakeAPI()
                api.commit['parents'] = [{'sha': value} for value in parents]
                with self.assertRaisesRegex(ValueError, 'base and head'):
                    self.pr_plan(api)
                self.assertFalse(any(path.endswith('/files') for path, _ in api.calls))

    def test_merge_validation_uses_live_base_not_stale_event_base(self):
        api = FakeAPI()
        api.pr['base']['sha'] = OTHER
        api.commit['parents'] = [{'sha': OTHER}, {'sha': HEAD}]
        self.assert_selection(self.pr_plan(api), False, False, MERGE)
        self.assertEqual(api.event['pull_request']['base']['sha'], BASE)

    def test_missing_or_invalid_event_head_live_head_and_live_base_are_rejected(self):
        for field, identity in itertools.product(('event head', 'live head', 'live base'),
                                                 (None, '', 42, 'main', 'a' * 39, 'A' * 40)):
            with self.subTest(field=field, identity=identity):
                api = FakeAPI()
                target = {'event head': api.event['pull_request']['head'],
                          'live head': api.pr['head'], 'live base': api.pr['base']}[field]
                target['sha'] = identity
                with self.assertRaises(ValueError):
                    self.pr_plan(api)
                self.assertFalse(any(path.endswith('/files') for path, _ in api.calls))

    def test_unavailable_conflicting_or_missing_merge_preview_is_rejected(self):
        for mergeable in (False, None, 'true', 1):
            with self.subTest(mergeable=mergeable):
                api = FakeAPI()
                api.pr['mergeable'] = mergeable
                with self.assertRaisesRegex(ValueError, 'Merge preview'):
                    self.pr_plan(api)
        for identity in (None, '', 'refs/pull/17/merge', 'a' * 39, 'A' * 40):
            with self.subTest(merge_sha=identity):
                api = FakeAPI()
                api.pr['merge_commit_sha'] = identity
                with self.assertRaises(ValueError):
                    self.pr_plan(api)

    def test_superseded_event_head_is_rejected_before_permission_or_file_requests(self):
        api = FakeAPI()
        api.pr['head']['sha'] = OTHER
        with self.assertRaisesRegex(ValueError, 'superseded'):
            self.pr_plan(api)
        self.assertEqual(api.calls, [(f'/pulls/{NUMBER}', {})])

    def test_planner_rechecks_pr_identity_and_trust_after_file_pagination(self):
        mutations = {
            'head': lambda pr: pr['head'].update(sha=OTHER),
            'base': lambda pr: pr['base'].update(sha=OTHER),
            'merge': lambda pr: pr.update(merge_commit_sha=OTHER),
            'closed': lambda pr: pr.update(state='closed'),
            'draft': lambda pr: pr.update(draft=True),
            'fork': lambda pr: pr['head'].update(repo={'full_name': 'outsider/module'}),
            'deleted repository': lambda pr: pr['head'].update(repo=None),
            'association': lambda pr: pr.update(author_association='NONE'),
        }
        for label, mutate in mutations.items():
            with self.subTest(change=label):
                api = FakeAPI()
                api.current = deepcopy(api.pr)
                mutate(api.current)
                with self.assertRaisesRegex(ValueError, 'changed during planning'):
                    self.pr_plan(api)
                self.assertEqual(api.pr_reads, 2)
                self.assertEqual(api.calls[-1], (f'/pulls/{NUMBER}', {}))

    def test_file_pages_are_unioned_including_renames_and_deletions(self):
        files = [file_entry(f'docs/page-{index}.md') for index in range(100)]
        files += [file_entry('docs/new.md', 'renamed', previous_filename='tests/ci/build.sh'),
                  file_entry('tests/unit/test_removed.py', 'removed')]
        api = FakeAPI(files)
        self.assert_selection(self.pr_plan(api), True, True, MERGE)
        self.assertEqual([params for path, params in api.calls if path.endswith('/files')],
                         [{'per_page': 100, 'page': 1}, {'per_page': 100, 'page': 2}])

    def test_complete_pagination_below_cap_can_select_docs_only(self):
        for count, pages in ((1, 1), (99, 1), (100, 2), (101, 2), (200, 3), (2999, 30)):
            with self.subTest(count=count):
                api = FakeAPI([file_entry(f'docs/page-{index}.md') for index in range(count)])
                self.assert_selection(self.pr_plan(api), False, False, MERGE)
                self.assertEqual([params['page'] for path, params in api.calls if path.endswith('/files')],
                                 list(range(1, pages + 1)))

    def test_pr_api_cap_of_3000_is_never_treated_as_complete(self):
        for count in (3000, 3001, 5000):
            with self.subTest(count=count):
                api = FakeAPI([file_entry(f'docs/page-{index}.md') for index in range(3000)])
                api.pr['changed_files'] = count
                self.assert_selection(self.pr_plan(api), True, True, MERGE)
                pages = [params['page'] for path, params in api.calls if path.endswith('/files')]
                self.assertEqual(pages, list(range(1, 31)))

    def test_missing_or_inconsistent_changed_file_count_falls_back_to_both(self):
        for count in (None, '1', True, -1, 0, 2, 101):
            with self.subTest(count=count):
                api = FakeAPI()
                api.pr['changed_files'] = count
                self.assert_selection(self.pr_plan(api), True, True, MERGE)
        api = FakeAPI()
        del api.pr['changed_files']
        self.assert_selection(self.pr_plan(api), True, True, MERGE)

    def test_empty_or_prematurely_terminated_file_listing_falls_back_to_both(self):
        for count, actual in ((0, 0), (10, 0), (101, 99), (201, 100)):
            with self.subTest(count=count, actual=actual):
                api = FakeAPI([file_entry('docs/guide.md') for _ in range(actual)])
                api.pr['changed_files'] = count
                self.assert_selection(self.pr_plan(api), True, True, MERGE)


class PushAndDispatchTests(OfflineTests):
    def test_push_compares_entire_before_after_range_and_returns_exact_after_ref(self):
        api = FakeAPI([file_entry('tests/unit/test_example.py')])
        # Payload head_commit/commits can omit earlier changes; they are not the
        # file source. Deliberately disagree with the authoritative comparison.
        self.assert_selection(self.push_plan(api, head_commit={'modified': ['docs/guide.md']},
                                             commits=[{'modified': ['docs/guide.md']}]),
                              True, False, AFTER)
        self.assertEqual(api.calls, [(f'/compare/{BEFORE}...{AFTER}', {'per_page': 100})])

    def test_push_routes_all_four_selection_combinations(self):
        for name, expected in (('docs/guide.md', (False, False)),
                               ('tests/unit/test_example.py', (True, False)),
                               ('tests/ci/build.sh', (False, True)),
                               ('compat/example.h', (True, True))):
            with self.subTest(path=name):
                self.assert_selection(self.push_plan(FakeAPI([file_entry(name)])), *expected, AFTER)

    def test_push_rejects_event_after_that_is_not_the_exact_run_revision(self):
        for after in (OTHER, None, 'main', 'A' * 40, 'a' * 39):
            with self.subTest(after=after):
                api = FakeAPI()
                with self.assertRaises(ValueError):
                    self.push_plan(api, after=after)
                self.assertEqual(api.calls, [])

    def test_push_comparison_at_300_file_limit_falls_back_to_both(self):
        for count in (299, 300, 301):
            with self.subTest(count=count):
                api = FakeAPI([file_entry(f'docs/page-{index}.md') for index in range(count)])
                self.assert_selection(self.push_plan(api), count >= 300, count >= 300, AFTER)

    def test_push_long_or_unknown_commit_range_falls_back_to_both(self):
        for count in (1, 250, 251, 1000, None):
            with self.subTest(count=count):
                api = FakeAPI()
                if count is None:
                    del api.comparison['total_commits']
                else:
                    api.comparison['total_commits'] = count
                both = count is None or count > 250
                self.assert_selection(self.push_plan(api), both, both, AFTER)

    def test_push_missing_empty_or_non_ahead_diff_is_conservative(self):
        for comparison in ({}, {'status': 'ahead', 'total_commits': 1},
                           {'status': 'ahead', 'total_commits': 1, 'files': []},
                           *({'status': status, 'total_commits': 1, 'files': [file_entry('docs/guide.md')]}
                             for status in ('behind', 'diverged', 'identical', None))):
            with self.subTest(comparison=comparison):
                api = FakeAPI()
                api.comparison = comparison
                self.assert_selection(self.push_plan(api), True, True, AFTER)

    def test_forced_push_and_new_branch_select_both_without_api_comparison(self):
        for forced, before in ((True, BEFORE), (False, '0' * 40), (True, '0' * 40)):
            with self.subTest(forced=forced, before=before):
                api = FakeAPI()
                self.assert_selection(self.push_plan(api, forced=forced, before=before), True, True, AFTER)
                self.assertEqual(api.calls, [])

    def test_invalid_push_before_cannot_authorize_a_revision(self):
        for before in (None, '', 'main', 'a' * 39, 'A' * 40):
            with self.subTest(before=before):
                api = FakeAPI()
                with self.assertRaises(ValueError):
                    self.push_plan(api, before=before)
                self.assertEqual(api.calls, [])

    def test_manual_dispatch_always_selects_both_without_reading_file_metadata(self):
        api = FakeAPI()
        result = changes.plan('workflow_dispatch', {'inputs': {'self_hosted': False}}, REPOSITORY, AFTER, api)
        self.assert_selection(result, True, True, AFTER)
        self.assertEqual(api.calls, [])

    def test_unsupported_events_and_invalid_run_revisions_fail_before_api_calls(self):
        for event_name in ('pull_request', 'schedule', 'issues', 'repository_dispatch', ''):
            with self.subTest(event=event_name):
                api = FakeAPI()
                with self.assertRaisesRegex(ValueError, 'Unsupported'):
                    changes.plan(event_name, {}, REPOSITORY, AFTER, api)
                self.assertEqual(api.calls, [])
        for revision in (None, '', 42, 'main', 'A' * 40, 'a' * 39, 'g' * 40, AFTER + '\n'):
            with self.subTest(revision=revision):
                api = FakeAPI()
                with self.assertRaises(ValueError):
                    changes.plan('workflow_dispatch', {}, REPOSITORY, revision, api)
                self.assertEqual(api.calls, [])


class PackagingTests(OfflineTests):
    def tag_plan(self, api, ref='refs/tags/v1.2.3', revision=AFTER, **overrides):
        event = {'ref': ref, 'before': '0' * 40, 'after': AFTER, 'forced': False, **overrides}
        return changes.plan('push', event, REPOSITORY, revision, api)

    def test_rows_match_the_target_table_and_subsets_cover_each_family(self):
        text = (ROOT / 'packaging/targets.sh').read_text()
        rows = [line.split('|') for line in re.findall(r'^\s*"([^"]+)"$', text, re.M)]
        self.assertEqual(tuple(row[0].strip() for row in rows), changes.ROWS)
        self.assertEqual(changes.ROWS, ROWS)
        family = {row[0].strip(): row[2] for row in rows}
        self.assertEqual({family[row] for row, _ in changes.PR_BUILDS}, {'dnf', 'zypper', 'tdnf', 'apt'})
        self.assertEqual({fallback for _, fallback in changes.PR_BUILDS}, {0, 1})
        self.assertEqual([family[row] for row in changes.PR_PACKAGES], ['dnf', 'zypper', 'apt'])

    def test_selection_adds_packages_for_packaging_and_its_drivers_only(self):
        for name, expected in (
                ('packaging/rpm/kmod-resctrl.spec.in', (True, False, True)),
                ('packaging/debian/rules.in', (True, False, True)),
                ('packaging/targets.sh', (True, True, True)),
                ('docker/rhel9/Dockerfile', (True, True, True)),
                ('docker/new-row/Dockerfile', (True, True, True)),
                ('.dockerignore', (True, True, True)),
                ('tests/os-matrix/build.sh', (True, False, False)),
                ('tests/os-matrix/package.sh', (True, False, False)),
                ('tests/ci/build.sh', (False, True, True)),
                ('tests/ci/changes.py', (True, True, True)),
                ('.github/workflows/integration.yml', (True, True, True)),
                ('Makefile', (True, True, True)), ('.gitignore', (True, True, True)),
                ('Kbuild', (True, True, False)), ('compat/module.c', (True, True, False)),
                ('scripts/sync-upstream.sh', (True, True, False)),
                ('scripts/fetch-kernfs.sh', (True, True, True)),
                ('scripts/check-rpm-signature.sh', (True, True, True)),
                ('tests/unit/test_packaging.py', (True, False, False)),
                ('docs/packaging.md', (False, False, False)), ('new-source.c', (True, True, True))):
            with self.subTest(path=name):
                self.assertEqual(changes.selection([file_entry(name)]), expected)
                self.assertEqual(changes.classify([file_entry(name)]), expected[:2])
        self.assertEqual(changes.selection([]), (True, True, True))
        self.assertEqual(changes.selection([file_entry('docs/a.md')], complete=False), (True, True, True))

    def test_pull_requests_build_the_subsets(self):
        for name, build_matrix, package_matrix in (
                ('compat/module.c', PR_BUILD_MATRIX, NO_PACKAGES),
                ('packaging/suse/resctrl-kmp.spec.in', NO_BUILDS, PR_PACKAGE_MATRIX),
                ('Makefile', PR_BUILD_MATRIX, PR_PACKAGE_MATRIX),
                ('docs/guide.md', NO_BUILDS, NO_PACKAGES)):
            with self.subTest(path=name):
                result = self.pr_plan(FakeAPI([file_entry(name)]))
                self.assertEqual((result['build_matrix'], result['package_matrix']),
                                 (build_matrix, package_matrix))
                self.assertEqual(result['packages'], str(package_matrix != NO_PACKAGES).lower())

    def test_main_builds_every_row_and_packages_default_builds(self):
        for name, builds, packages in (('compat/module.c', True, True),
                                       ('packaging/rpm/kmod-resctrl.spec.in', False, True),
                                       ('tests/unit/test_example.py', False, False),
                                       ('docs/guide.md', False, False)):
            with self.subTest(path=name):
                result = self.push_plan(FakeAPI([file_entry(name)]))
                self.assertEqual(result['build_matrix'], FULL_BUILD_MATRIX if builds else NO_BUILDS)
                self.assertEqual(result['package_matrix'], FULL_PACKAGE_MATRIX if packages else NO_PACKAGES)

    def test_other_branches_and_dispatch_build_everything(self):
        for ref in ('refs/heads/topic', 'refs/heads/main-old', None):
            with self.subTest(ref=ref):
                result = self.push_plan(FakeAPI([file_entry('compat/example.c')]), ref=ref)
                self.assertEqual(result['package_matrix'], FULL_PACKAGE_MATRIX)
        result = changes.plan('workflow_dispatch', {}, REPOSITORY, AFTER, FakeAPI())
        self.assertEqual((result['build_matrix'], result['package_matrix']),
                         (FULL_BUILD_MATRIX, FULL_PACKAGE_MATRIX))

    def test_release_candidate_tags_in_main_build_everything(self):
        result = self.tag_plan(FakeAPI(), ref='refs/tags/v1.2.3-rc1')
        self.assertEqual(result['ref'], AFTER)
        self.assertEqual(result['package_matrix'], FULL_PACKAGE_MATRIX)

    def test_release_tags_in_main_build_everything(self):
        for kind in ('lightweight', 'annotated'):
            with self.subTest(kind=kind):
                api = FakeAPI()
                after = AFTER
                if kind == 'annotated':
                    api.tag_ref = {'object': {'type': 'tag', 'sha': OTHER}}
                    after = OTHER
                for revision in {after, AFTER}:
                    result = self.tag_plan(api, after=after, revision=revision)
                    self.assertEqual(result, {'tests': 'true', 'builds': 'true', 'packages': 'true',
                                              'build_matrix': FULL_BUILD_MATRIX,
                                              'package_matrix': FULL_PACKAGE_MATRIX, 'ref': AFTER})
                self.assertIn((f'/compare/{AFTER}...main', {'per_page': 1}), api.calls)
        api = FakeAPI()
        api.main_comparison = {'status': 'identical'}
        self.assertEqual(self.tag_plan(api)['ref'], AFTER)

    def test_other_or_moved_tags_and_tags_outside_main_are_rejected(self):
        for ref in ('refs/tags/v1.2', 'refs/tags/dev', 'refs/tags/1.2.3',
                    'refs/tags/v1.2.3/x', 'refs/tags/v1.2.3-rc', 'refs/tags/v1.2.3-rc0',
                    'refs/tags/v1.2.3-rc01', 'refs/tags/v1.2.3-beta1'):
            with self.subTest(ref=ref):
                api = FakeAPI()
                with self.assertRaisesRegex(ValueError, 'Unsupported tag'):
                    self.tag_plan(api, ref=ref)
                self.assertEqual(api.calls, [])
        for overrides in ({'deleted': True, 'after': '0' * 40}, {'forced': True}):
            with self.subTest(overrides=overrides):
                api = FakeAPI()
                with self.assertRaises(ValueError):
                    self.tag_plan(api, **overrides)
                self.assertEqual(api.calls, [])
        mutations = {
            'not in main': lambda api: api.main_comparison.update(status='diverged'),
            'main behind': lambda api: api.main_comparison.update(status='behind'),
            'event after': lambda api: api.tag_ref['object'].update(sha=BEFORE),
            'tree': lambda api: api.tag_ref['object'].update(type='tree'),
            'tag of a tag': lambda api: (api.tag_ref.update(object={'type': 'tag', 'sha': OTHER}),
                                         api.tag_object['object'].update(type='tag')),
            'invalid sha': lambda api: api.tag_ref['object'].update(sha='A' * 40),
        }
        for label, mutate in mutations.items():
            with self.subTest(reason=label):
                api = FakeAPI()
                mutate(api)
                with self.assertRaises(ValueError):
                    self.tag_plan(api)
        with self.assertRaises(ValueError):
            self.tag_plan(FakeAPI(), revision=BEFORE)


class MainTests(OfflineTests):
    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory(prefix='ci-metadata-test-')
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.event_path = self.directory / 'event.json'
        self.output_path = self.directory / 'output'
        self.env = {'GITHUB_EVENT_PATH': str(self.event_path), 'GITHUB_OUTPUT': str(self.output_path),
                    'GITHUB_EVENT_NAME': 'pull_request_target', 'GITHUB_REPOSITORY': REPOSITORY,
                    'GITHUB_SHA': BASE, 'GH_TOKEN': 'TEST_ONLY_TOKEN_MARKER'}

    def invoke(self, api, *, event=None, event_text=None, env=None, existing=None, error=None):
        self.event_path.write_text(event_text if event_text is not None else
                                   json.dumps(api.event if event is None else event))
        if existing is not None:
            self.output_path.write_text(existing)
        else:
            self.output_path.unlink(missing_ok=True)
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env if env is None else env, clear=True), \
                mock.patch.object(changes, 'GitHub', return_value=api, side_effect=error) as factory, \
                redirect_stdout(stdout), redirect_stderr(stderr):
            rc = changes.main()
        self.network.assert_not_called()
        output = self.output_path.read_text() if self.output_path.exists() else None
        return rc, stdout.getvalue(), stderr.getvalue(), output, factory

    def assert_failure(self, result, existing=None):
        rc, stdout, stderr, output, _ = result
        self.assertEqual(rc, 1)
        self.assertEqual(stdout, '')
        self.assertEqual(stderr, FAILURE)
        self.assertEqual(output, existing)
        self.assertNotIn('TEST_ONLY_TOKEN_MARKER', stdout + stderr)
        self.assertNotIn('EVENT_BODY_MARKER', stdout + stderr)

    def test_main_appends_only_authorized_outputs_and_logs_only_selection(self):
        for name, tests, builds, packages in (('docs/guide.md', False, False, False),
                                              ('tests/unit/test_example.py', True, False, False),
                                              ('tests/ci/build.sh', False, True, True),
                                              ('compat/example.c', True, True, False)):
            with self.subTest(path=name):
                api = FakeAPI([file_entry(name, patch='EVENT_BODY_MARKER')])
                api.event['pull_request']['body'] = 'EVENT_BODY_MARKER'
                rc, stdout, stderr, output, factory = self.invoke(api, existing='previous=value\n')
                self.assertEqual(rc, 0)
                self.assertEqual(stderr, '')
                self.assertEqual(output, 'previous=value\n' + output_text(
                    tests, builds, packages, PR_BUILD_MATRIX if builds else NO_BUILDS,
                    PR_PACKAGE_MATRIX if packages else NO_PACKAGES, MERGE))
                self.assertEqual(stdout, f'CI selection: tests={str(tests).lower()}, '
                                         f'builds={str(builds).lower()}, '
                                         f'packages={str(packages).lower()}, ref={MERGE}\n')
                factory.assert_called_once_with(REPOSITORY)

    def test_main_dispatch_and_push_select_only_the_exact_authorized_ref(self):
        for event_name, event in (
                ('workflow_dispatch', {}),
                ('push', {'ref': 'refs/heads/main', 'before': BEFORE, 'after': AFTER, 'forced': True})):
            with self.subTest(event=event_name):
                api = FakeAPI()
                result = self.invoke(api, event=event,
                                     env=dict(self.env, GITHUB_EVENT_NAME=event_name, GITHUB_SHA=AFTER))
                self.assertEqual(result[:4], (
                    0, f'CI selection: tests=true, builds=true, packages=true, ref={AFTER}\n', '',
                    output_text(True, True, True, FULL_BUILD_MATRIX, FULL_PACKAGE_MATRIX, AFTER)))
                self.assertEqual(api.calls, [])

    def test_unsupported_event_fails_without_outputs_or_event_leakage(self):
        for existing in (None, 'previous=value\n'):
            with self.subTest(existing=existing):
                api = FakeAPI()
                self.assert_failure(self.invoke(api, event={'body': 'EVENT_BODY_MARKER'},
                                               env=dict(self.env, GITHUB_EVENT_NAME='issues'), existing=existing),
                                    existing=existing)
                self.assertEqual(api.calls, [])

    def test_api_errors_at_every_pr_stage_fail_without_partial_outputs_or_details(self):
        for endpoint, exception in itertools.product(
                (f'/pulls/{NUMBER}', '/collaborators/contributor/permission',
                 '/git/commits/' + MERGE, f'/pulls/{NUMBER}/files'),
                (ValueError, OSError, KeyError, TypeError)):
            with self.subTest(endpoint=endpoint, error=exception.__name__):
                api = FakeAPI()
                api.errors[endpoint] = exception('EVENT_BODY_MARKER TEST_ONLY_TOKEN_MARKER https://example.invalid/private')
                self.assert_failure(self.invoke(api))

    def test_push_comparison_error_never_publishes_outputs_or_error_details(self):
        api = FakeAPI()
        api.errors[f'/compare/{BEFORE}...{AFTER}'] = ValueError('EVENT_BODY_MARKER TEST_ONLY_TOKEN_MARKER')
        self.assert_failure(self.invoke(api, event={'before': BEFORE, 'after': AFTER},
                                        env=dict(self.env, GITHUB_EVENT_NAME='push', GITHUB_SHA=AFTER)))

    def test_pagination_error_cannot_publish_a_partial_docs_only_plan(self):
        api = FakeAPI([file_entry('docs/guide.md') for _ in range(101)])
        original = api.get

        def get(path, **params):
            if path.endswith('/files') and params['page'] == 2:
                raise ValueError('EVENT_BODY_MARKER TEST_ONLY_TOKEN_MARKER')
            return original(path, **params)

        with mock.patch.object(api, 'get', side_effect=get):
            self.assert_failure(self.invoke(api, existing='previous=value\n'), existing='previous=value\n')

    def test_final_live_pr_error_cannot_publish_an_already_classified_plan(self):
        api = FakeAPI()
        original = api.get

        def get(path, **params):
            if path == f'/pulls/{NUMBER}' and api.pr_reads:
                raise ValueError('EVENT_BODY_MARKER TEST_ONLY_TOKEN_MARKER')
            return original(path, **params)

        with mock.patch.object(api, 'get', side_effect=get):
            self.assert_failure(self.invoke(api))

    def test_superseded_or_changed_pr_never_writes_an_authorized_ref(self):
        for stage in ('initial', 'final'):
            with self.subTest(stage=stage):
                api = FakeAPI()
                if stage == 'initial':
                    api.pr['head']['sha'] = OTHER
                else:
                    api.current = deepcopy(api.pr)
                    api.current['base']['sha'] = OTHER
                self.assert_failure(self.invoke(api))

    def test_bots_receive_no_outputs_even_with_live_write_permission(self):
        api = FakeAPI()
        api.pr['user'] = {'login': 'automation[bot]', 'type': 'Bot'}
        api.event['pull_request']['user'] = deepcopy(api.pr['user'])
        self.assert_failure(self.invoke(api))

    def test_invalid_json_repository_or_required_environment_fails_closed(self):
        for body in ('{EVENT_BODY_MARKER', ''):
            with self.subTest(body=body):
                self.assert_failure(self.invoke(FakeAPI(), event_text=body))
        for repository in ('', 'example', 'example/module/extra', 'example/module\n'):
            with self.subTest(repository=repository):
                result = self.invoke(FakeAPI(), env=dict(self.env, GITHUB_REPOSITORY=repository))
                self.assert_failure(result)
                result[-1].assert_not_called()
        for key in ('GITHUB_EVENT_PATH', 'GITHUB_REPOSITORY', 'GITHUB_EVENT_NAME', 'GITHUB_SHA', 'GITHUB_OUTPUT'):
            with self.subTest(missing=key):
                env = dict(self.env)
                del env[key]
                self.assert_failure(self.invoke(FakeAPI(), env=env))

    def test_repository_dot_segments_are_rejected_before_transport_or_authorization(self):
        for repository in ('../module', './module', 'example/..', 'example/.'):
            with self.subTest(repository=repository):
                result = self.invoke(FakeAPI(), event={},
                                     env=dict(self.env, GITHUB_EVENT_NAME='workflow_dispatch',
                                              GITHUB_REPOSITORY=repository))
                self.assert_failure(result)
                result[-1].assert_not_called()

    def test_malformed_pr_metadata_fails_closed_without_tracebacks_or_outputs(self):
        for field in ('event pull_request', 'live pull_request', 'permission'):
            with self.subTest(field=field):
                api = FakeAPI()
                if field == 'event pull_request':
                    api.event['pull_request'] = None
                elif field == 'live pull_request':
                    api.pr = None
                else:
                    api.permission = None
                self.assert_failure(self.invoke(api))

    def test_malformed_push_metadata_fails_closed_without_tracebacks_or_outputs(self):
        api = FakeAPI()
        api.comparison = None
        self.assert_failure(self.invoke(api, event={'before': BEFORE, 'after': AFTER},
                                        env=dict(self.env, GITHUB_EVENT_NAME='push', GITHUB_SHA=AFTER)))

    def test_missing_event_and_unwritable_output_fail_without_authorizing_revision(self):
        for key in ('GITHUB_EVENT_PATH', 'GITHUB_OUTPUT'):
            with self.subTest(path=key):
                env = dict(self.env)
                env[key] = str(self.directory / 'missing' / 'file')
                self.assert_failure(self.invoke(FakeAPI(), env=env))

    def test_transport_construction_errors_are_sanitized(self):
        for exception in (ValueError, KeyError, OSError):
            with self.subTest(error=exception.__name__):
                result = self.invoke(FakeAPI(), error=exception('TEST_ONLY_TOKEN_MARKER EVENT_BODY_MARKER'))
                self.assert_failure(result)

    def test_real_transport_rejects_absent_token_without_falling_back_to_runner_credentials(self):
        # No token is provided, no request is made, and no gh subprocess exists.
        for env in ({}, {'GH_TOKEN': ''}):
            with self.subTest(env=env), mock.patch.dict(os.environ, env, clear=True):
                with self.assertRaises((ValueError, KeyError)):
                    changes.GitHub(REPOSITORY)
        self.network.assert_not_called()


if __name__ == '__main__':
    unittest.main()