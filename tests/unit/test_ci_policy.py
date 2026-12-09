#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Review the path-aware CI policy without YAML dependencies or live builds.

Only the aggregate verdict's reviewed shell is executed; distribution rows and
all other scripts are read or syntax-checked, never run. These targeted policy
checks are review tripwires, not a sandbox for code subsequently executed by CI.
"""
import ast
import importlib.util
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/integration.yml"


def mapping_blocks(text, indent):
    """Extract this workflow's fixed-indent keys, not a general YAML parser."""
    matches = list(re.finditer(r'^' + ' ' * indent + r'([\w-]+):', text, re.M))
    if not matches or text[:matches[0].start()].strip():
        raise AssertionError('Unexpected workflow mapping layout')
    blocks = {}
    for index, match in enumerate(matches):
        key = match.group(1)
        if key in blocks:
            raise AssertionError('Duplicate workflow key: ' + key)
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        blocks[key] = text[match.end():end].strip('\n')
    return blocks


def normalized(text):
    return textwrap.dedent(text).strip()


def folded(text):
    return ' '.join(text.strip().removeprefix('>-').split())


TRUST_GATE = """github.event_name != 'pull_request_target' ||
    (!github.event.pull_request.draft &&
     github.event.pull_request.head.repo.full_name == github.repository &&
     contains(fromJSON('["OWNER","MEMBER","COLLABORATOR"]'), github.event.pull_request.author_association))"""
BUILD_GATE = """always() && needs.plan.result == 'success' &&
    needs.plan.outputs.builds == 'true' &&
    (needs.tests.result == 'success' || needs.tests.result == 'skipped')"""
PACKAGE_GATE = BUILD_GATE.replace('outputs.builds', 'outputs.packages')
RESULT_SHELL = """\
[[ $PLAN_RESULT == success ]]
[[ $TESTS_REQUIRED == false || $TESTS_RESULT == success ]]
[[ $BUILDS_REQUIRED == false || $BUILDS_RESULT == success ]]
[[ $PACKAGES_REQUIRED == false || $PACKAGES_RESULT == success ]]
echo "Selected checks passed (tests=$TESTS_REQUIRED, OS builds=$BUILDS_REQUIRED, packages=$PACKAGES_REQUIRED)"
"""
STATUSES = ('success', 'failure', 'skipped', 'cancelled')
# Step comparisons see every pin as @PINNED, so an update bot's SHA and version bump keeps them valid.
CHECKOUT = 'actions/checkout@PINNED'
UPLOAD = 'actions/upload-artifact@PINNED'
PIN = re.compile(r'@[0-9a-f]{40} # v\d+(?:\.\d+)*$', re.M)


def upload_logs(mode):
    """The step that uploads the logs tests/ci/build.sh keeps, whatever the job's result."""
    return f"""
            - uses: {UPLOAD}
              if: always()
              with:
                name: build-logs-${{{{ matrix.os }}}}-{mode}-${{{{ github.run_attempt }}}}
                path: ${{{{ runner.temp }}}}/resctrl-build-logs
                if-no-files-found: ignore
                retention-days: 14
    """


def ref_filter(pattern):
    """GitHub's branch/tag filter syntax (workflow syntax, filter pattern cheat sheet) as a regex."""
    regex, index = '', 0
    while index < len(pattern):
        char = pattern[index]
        if pattern.startswith('**', index):
            regex, index = regex + '.*', index + 2
            continue
        if char == '*':
            regex += '[^/]*'
        elif char in '?+':
            regex += char  # Zero or one / one or more of the preceding character.
        elif char == '[':
            end = pattern.index(']', index)
            regex += pattern[index:end + 1]
            index = end
        else:
            regex += re.escape(char)
        index += 1
    return re.compile(regex)


def evaluate(gate, values):
    """Evaluate a workflow condition of constant comparisons, never calls or names."""
    expression = gate.replace('always()', 'True')
    for name, value in values.items():
        expression = expression.replace(name, repr(value))
    expression = expression.replace('&&', ' and ').replace('||', ' or ')
    tree = ast.parse(expression, mode='eval')
    allowed = (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.Compare, ast.Eq, ast.Constant)
    if not all(isinstance(node, allowed) for node in ast.walk(tree)):
        raise AssertionError('Unexpected expression: ' + expression)
    return eval(compile(tree, '<gate>', 'eval'), {'__builtins__': {}})


class CIPolicyTests(unittest.TestCase):
    def setUp(self):
        self.workflow = WORKFLOW.read_text()
        # Ignore comments and blank lines, retaining key indentation and values.
        policy = '\n'.join(PIN.sub('@PINNED', line.rstrip()) for line in self.workflow.splitlines()
                           if line.strip() and not line.lstrip().startswith('#'))
        self.top = mapping_blocks(policy, 0)
        self.jobs = {name: mapping_blocks(body, 4)
                     for name, body in mapping_blocks(self.top['jobs'], 2).items()}

    def assert_block(self, actual, expected):
        self.assertEqual(normalized(actual), normalized(expected))

    def test_automatic_events_read_permissions_and_cleanup_safe_concurrency(self):
        self.assertEqual(set(self.top), {'name', 'on', 'permissions', 'concurrency', 'jobs'})
        self.assert_block(self.top['name'], 'Integration')
        self.assert_block(self.top['on'], """
            pull_request_target:
              branches: [main]
              types: [opened, synchronize, reopened, ready_for_review]
            push:
              branches: [main]
              tags: ['v[0-9]+.[0-9]+.[0-9]+', 'v[0-9]+.[0-9]+.[0-9]+-rc[1-9]', 'v[0-9]+.[0-9]+.[0-9]+-rc[1-9][0-9]+']
            workflow_dispatch:
        """)
        self.assert_block(self.top['permissions'], """
            contents: read
            pull-requests: read
        """)
        self.assert_block(self.top['concurrency'], """
            group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}
            cancel-in-progress: false
        """)

    def test_only_reviewed_jobs_and_job_overrides(self):
        common = {'name', 'if', 'runs-on', 'timeout-minutes', 'steps'}
        expected = {
            'plan': common | {'outputs'},
            'tests': common | {'needs', 'defaults', 'env'},
            'os_builds': common | {'needs', 'strategy', 'defaults', 'env'},
            'packages': common | {'needs', 'strategy', 'defaults', 'env'},
            'result': common | {'needs'},
        }
        self.assertEqual(set(self.jobs), set(expected))
        for name, keys in expected.items():
            with self.subTest(job=name):
                self.assertEqual(set(self.jobs[name]), keys)
                self.assert_block(self.jobs[name]['runs-on'], 'ubuntu-26.04')
                self.assert_block(self.jobs[name]['timeout-minutes'],
                                  {'plan': '5', 'tests': '10', 'os_builds': '90', 'packages': '120',
                                   'result': '5'}[name])

    def test_pr_gates_are_automatic_same_repo_nondraft_trusted_associations(self):
        self.assertEqual(folded(self.jobs['plan']['if']), folded(TRUST_GATE))
        self.assertEqual(folded(self.jobs['result']['if']),
                         'always() && (' + folded(TRUST_GATE) + ')')
        self.assertNotRegex(self.workflow, r'(?i)\blabels?\b|inputs\.self_hosted')

    def test_release_tag_filter_admits_exactly_the_tags_the_planner_accepts(self):
        push = mapping_blocks(mapping_blocks(self.top['on'], 2)['push'], 4)
        patterns = re.findall(r"'([^']+)'", push['tags'])
        self.assertEqual(patterns, ['v[0-9]+.[0-9]+.[0-9]+', 'v[0-9]+.[0-9]+.[0-9]+-rc[1-9]', 'v[0-9]+.[0-9]+.[0-9]+-rc[1-9][0-9]+'])
        spec = importlib.util.spec_from_file_location('ci_changes_tags', ROOT / 'tests/ci/changes.py')
        planner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(planner)
        releases = ('v1.2.3', 'v0.0.1', 'v10.20.300', 'v1.2.3-rc1', 'v0.1.0-rc12')
        for tag in (*releases, 'v1.2', 'v1.2.3-rc', 'v1.2.3-rc0', 'v1.2.3-rc01', 'v1.2.3-rc1a', 'v1.2.3.4', 'v1..3', 'v1x2y3', '1.2.3', 'dev',
                    'v1.2.3/x', 'va.b.c', 'V1.2.3', 'v1.2.3-beta1'):
            with self.subTest(tag=tag):
                admitted = any(ref_filter(p).fullmatch(tag) for p in patterns)
                self.assertEqual(admitted, tag in releases)
                self.assertEqual(bool(planner.RELEASE_TAG.fullmatch('refs/tags/' + tag)), tag in releases)

    def test_planner_uses_trusted_base_and_step_scoped_ephemeral_token(self):
        self.assert_block(self.jobs['plan']['outputs'], """
            tests: ${{ steps.changes.outputs.tests }}
            builds: ${{ steps.changes.outputs.builds }}
            packages: ${{ steps.changes.outputs.packages }}
            build_matrix: ${{ steps.changes.outputs.build_matrix }}
            package_matrix: ${{ steps.changes.outputs.package_matrix }}
            ref: ${{ steps.changes.outputs.ref }}
        """)
        self.assert_block(self.jobs['plan']['steps'], """
            - uses: actions/checkout@PINNED
              with:
                ref: ${{ github.event.pull_request.base.sha || github.sha }}
                persist-credentials: false
            - name: Select paths and authorize exact revision
              id: changes
              env:
                GH_TOKEN: ${{ github.token }}
                PYTHONDONTWRITEBYTECODE: '1'
              run: python3 tests/ci/changes.py
        """)

    def test_tests_job_only_checks_the_planned_revision(self):
        job = self.jobs['tests']
        self.assert_block(job['needs'], 'plan')
        # GitHub implicitly adds success() to this condition.
        self.assertEqual(folded(job['if']), "needs.plan.outputs.tests == 'true'")
        self.assert_block(job['defaults'], 'run:\n  shell: bash')
        self.assert_block(job['env'], "PYTHONDONTWRITEBYTECODE: '1'")
        self.assert_block(job['steps'], """
            - uses: actions/checkout@PINNED
              with:
                ref: ${{ needs.plan.outputs.ref }}
                persist-credentials: false
            - name: Integration unit tests
              run: make test
            - name: PMT fallback lookup
              run: python3 tests/check-pmt-fallback.py
        """)

    def test_builds_require_successful_plan_but_allow_intentionally_skipped_tests(self):
        for job, gate, output in (('os_builds', BUILD_GATE, 'builds'),
                                  ('packages', PACKAGE_GATE, 'packages')):
            self.assert_block(self.jobs[job]['needs'], '[plan, tests]')
            self.assertEqual(folded(self.jobs[job]['if']), folded(gate))
            for plan_result, selected, tests_result in itertools.product(STATUSES, ('true', 'false'),
                                                                         STATUSES):
                with self.subTest(job=job, plan=plan_result, selected=selected, tests=tests_result):
                    actual = evaluate(folded(gate), {'needs.plan.result': plan_result,
                                                     f'needs.plan.outputs.{output}': selected,
                                                     'needs.tests.result': tests_result})
                    expected = (plan_result == 'success' and selected == 'true'
                                and tests_result in ('success', 'skipped'))
                    self.assertEqual(actual, expected)

    def test_no_job_can_write_and_nothing_touches_releases(self):
        # Source only: packages stay run artifacts; nothing creates releases, tags or assets.
        self.assertNotRegex(self.workflow, r'(?i)\b(?:contents|packages|actions):\s*write|write-all')
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertNotIn('permissions', job)
        # No job's output feeds another job's build (docs/ci.md#trust-boundary).
        code = '\n'.join(line for line in self.workflow.splitlines() if not line.lstrip().startswith('#'))
        self.assertNotIn('download-artifact', code)
        self.assertNotIn('actions/cache', code)
        self.assertFalse((ROOT / 'tests/ci/publish.py').exists())
        for path in [WORKFLOW, *sorted(p for p in (ROOT / 'tests/ci').iterdir() if p.is_file())]:
            with self.subTest(path=path.name):
                text = path.read_text()
                self.assertNotRegex(text, r'(?i)gh\s+release|/releases\b|/git/refs\b|uploads\.github')
                self.assertNotRegex(text, r"(?i)method\s*=\s*'(?:POST|PATCH|PUT|DELETE)'")

    def test_every_job_runs_on_a_pinned_github_hosted_image_never_a_self_hosted_runner(self):
        # docs/ci.md#runners: a fresh VM per job; a self-hosted label needs a recorded decision.
        for path in sorted((ROOT / '.github/workflows').iterdir()):
            with self.subTest(path=path.name):
                self.assertNotRegex(path.read_text(), r'(?i)self-hosted')
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertRegex(normalized(job['runs-on']), r'ubuntu-\d\d\.\d\d')

    def test_package_job_is_bounded_and_uploads_only_build_logs(self):
        job = self.jobs['packages']
        strategy = mapping_blocks(job['strategy'], 6)
        self.assertEqual(set(strategy), {'fail-fast', 'max-parallel', 'matrix'})
        self.assert_block(strategy['fail-fast'], 'false')
        self.assert_block(strategy['max-parallel'], '4')
        self.assert_block(strategy['matrix'], '${{ fromJSON(needs.plan.outputs.package_matrix) }}')
        self.assert_block(job['defaults'], 'run:\n  shell: bash')
        self.assert_block(job['env'], "PYTHONDONTWRITEBYTECODE: '1'\nBUILD_JOBS: '4'")
        self.assert_block(job['steps'], normalized(f"""
            - uses: {CHECKOUT}
              with:
                ref: ${{{{ needs.plan.outputs.ref }}}}
                persist-credentials: false
                fetch-depth: 0
                path: packages-src
            - name: Build and install-test distribution packages
              env:
                MATRIX_OS: ${{{{ matrix.os }}}}
              run: bash packages-src/tests/ci/build.sh "$MATRIX_OS" package
        """) + '\n' + normalized(upload_logs('package')))

    def test_no_job_uploads_a_package(self):
        # Source only: the only artifacts are build logs (docs/ci.md#packages).
        self.assertNotRegex(self.workflow, r'(?i)name:\s*packages-|resctrl-build-packages|artifact-url')
        uploads = len(re.findall(r'uses:\s*actions/upload-artifact@', self.workflow))
        self.assertEqual(uploads, 2)
        self.assertEqual(len(re.findall(r'^\s+name:\s*build-logs-', self.workflow, re.M)), uploads)

    def test_package_checkout_is_a_full_clone_of_its_own(self):
        # Never the workspace clone that the other jobs check out one commit deep.
        first = {name: normalized(job['steps']).split('\n- ', 1)[0]
                 for name, job in self.jobs.items() if CHECKOUT in job['steps']}
        self.assertEqual(set(first), {'plan', 'tests', 'os_builds', 'packages'})
        for name, step in first.items():
            with self.subTest(job=name):
                self.assertTrue(step.startswith(f'- uses: {CHECKOUT}'))
                options = re.findall(r'^\s+(path|fetch-depth): (.*)$', step, re.M)
                self.assertEqual(options, [('fetch-depth', '0'), ('path', 'packages-src')]
                                 if name == 'packages' else [])

    def test_build_job_is_bounded_and_build_only(self):
        job = self.jobs['os_builds']
        strategy = mapping_blocks(job['strategy'], 6)
        self.assertEqual(set(strategy), {'fail-fast', 'max-parallel', 'matrix'})
        self.assert_block(strategy['fail-fast'], 'false')
        self.assert_block(strategy['max-parallel'], '4')
        self.assert_block(strategy['matrix'], '${{ fromJSON(needs.plan.outputs.build_matrix) }}')
        self.assert_block(job['defaults'], 'run:\n  shell: bash')
        self.assert_block(job['env'], "PYTHONDONTWRITEBYTECODE: '1'\nBUILD_JOBS: '4'")
        self.assert_block(job['steps'], normalized("""
            - uses: actions/checkout@PINNED
              with:
                ref: ${{ needs.plan.outputs.ref }}
                persist-credentials: false
            - name: Build distribution kernel module only
              env:
                MATRIX_OS: ${{ matrix.os }}
                MATRIX_FALLBACK: ${{ matrix.fallback }}
              run: bash tests/ci/build.sh "$MATRIX_OS" "$MATRIX_FALLBACK"
        """) + '\n' + normalized(upload_logs('${{ matrix.fallback }}')))

    def result_script(self):
        job = self.jobs['result']
        self.assert_block(job['needs'], '[plan, tests, os_builds, packages]')
        prefix, script = job['steps'].split('        run: |\n', 1)
        self.assert_block(prefix, """
            - name: Require every selected job to succeed
              env:
                PLAN_RESULT: ${{ needs.plan.result }}
                TESTS_REQUIRED: ${{ needs.plan.outputs.tests }}
                BUILDS_REQUIRED: ${{ needs.plan.outputs.builds }}
                TESTS_RESULT: ${{ needs.tests.result }}
                BUILDS_RESULT: ${{ needs.os_builds.result }}
                PACKAGES_REQUIRED: ${{ needs.plan.outputs.packages }}
                PACKAGES_RESULT: ${{ needs.packages.result }}
        """)
        script = textwrap.dedent(script)
        # Authorize only this tiny builtin-only program before executing it.
        self.assert_block(script, RESULT_SHELL)
        return script

    def run_result(self, script, plan, **jobs):
        # Match Linux Actions' default bash -e behavior (no caller BASH_ENV,
        # exported functions, credentials, or shell options are inherited).
        env = {'PATH': os.defpath, 'PLAN_RESULT': plan}
        for name, (required, result) in jobs.items():
            env[f'{name}_REQUIRED'], env[f'{name}_RESULT'] = required, result
        return subprocess.run(['bash', '--noprofile', '--norc', '-e', '-o', 'pipefail', '-c', script],
                              env=env, capture_output=True, text=True, timeout=5)

    def test_aggregate_shell_over_each_job_result_and_selection(self):
        script = self.result_script()
        passing = {'TESTS': ('true', 'success'), 'BUILDS': ('true', 'success'),
                   'PACKAGES': ('true', 'success')}
        selections = {'TESTS': ('true', 'false'), 'BUILDS': ('true', 'false'),
                      'PACKAGES': ('true', 'false')}
        for plan, (name, choices) in itertools.product(STATUSES, selections.items()):
            for required, result in itertools.product(choices, STATUSES):
                with self.subTest(plan=plan, job=name, required=required, result=result):
                    jobs = dict(passing, **{name: (required, result)})
                    outcome = self.run_result(script, plan, **jobs)
                    expected = plan == 'success' and (required == 'false' or result == 'success')
                    self.assertEqual(outcome.returncode == 0, expected, outcome.stdout + outcome.stderr)
                    self.assertEqual('Selected checks passed' in outcome.stdout, expected)

    def test_aggregate_missing_outputs_cannot_turn_skipped_jobs_into_success(self):
        script = self.result_script()
        skipped = {name: ('false', 'skipped') for name in ('TESTS', 'BUILDS', 'PACKAGES')}
        self.assertEqual(self.run_result(script, 'success', **skipped).returncode, 0)
        for name, value in itertools.product(skipped, ('', 'invalid', 'true ')):
            with self.subTest(job=name, required=value):
                outcome = self.run_result(script, 'success', **dict(skipped, **{name: (value, 'skipped')}))
                self.assertNotEqual(outcome.returncode, 0)
                self.assertNotIn('Selected checks passed', outcome.stdout)
        outcome = self.run_result(script, '', **skipped)
        self.assertNotEqual(outcome.returncode, 0)

    def test_actions_are_pinned_to_full_commit_ids(self):
        refs = re.findall(r"^\s*-?\s*uses:\s*(\S+)", self.workflow, re.M)
        self.assertTrue(refs, "No actions found")
        for ref in refs:
            with self.subTest(ref=ref):
                self.assertRegex(ref, r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
        self.assertEqual({r.split('@')[0] for r in refs},
                         {'actions/checkout', 'actions/upload-artifact'})

    def test_pinned_actions_carry_a_version_comment_for_update_bots(self):
        for line in re.findall(r"^\s*-?\s*uses:\s*\S+.*$", self.workflow, re.M):
            with self.subTest(line=line):
                self.assertRegex(line, r"@[0-9a-f]{40} # v\d+(\.\d+)*$")

    def test_dependabot_updates_only_github_actions(self):
        text = (ROOT / '.github/dependabot.yml').read_text()
        self.assertEqual(re.findall(r'package-ecosystem:\s*(\S+)', text), ['github-actions'])

    def test_ci_matrices_come_from_the_planner_and_cover_every_os_row(self):
        expected = ('rhel9', 'rhel10', 'ubuntu2404', 'ubuntu2604', 'sles16', 'sles161',
                    'debian13', 'amazonlinux2023', 'fedora44', 'fedora45', 'azurelinux30')
        source = (ROOT / 'packaging/targets.sh').read_text()
        rows = re.search(r'^rows=\(\n(.*?)^\)', source, re.M | re.S)
        self.assertIsNotNone(rows)
        self.assertEqual(tuple(re.findall(r'^\s*"([\w]+)\|', rows.group(1), re.M)), expected)
        spec = importlib.util.spec_from_file_location('ci_changes_rows', ROOT / 'tests/ci/changes.py')
        planner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(planner)
        self.assertEqual(planner.ROWS, expected)
        full = planner.outputs(True, True, False, '0' * 40, full=True)
        self.assertEqual(json.loads(full['build_matrix']),
                         {'include': [{'os': row, 'fallback': 1} for row in expected]})
        self.assertEqual(json.loads(full['package_matrix']), {'os': list(expected)})
        for job, output in (('os_builds', 'build_matrix'), ('packages', 'package_matrix')):
            strategy = mapping_blocks(self.jobs[job]['strategy'], 6)
            self.assert_block(strategy['matrix'], f'${{{{ fromJSON(needs.plan.outputs.{output}) }}}}')

    def test_workflow_has_no_machine_paths_or_secret_inputs(self):
        workflow = self.workflow
        self.assertNotRegex(workflow, r'/(?:home|Users|root|lib/modules)/')
        allowed = 'GH_TOKEN: ${{ github.token }}'
        self.assertEqual(workflow.count(allowed), 1)
        self.assertEqual(self.jobs['plan']['steps'].count(allowed), 1)
        self.assertNotRegex(workflow.replace(allowed, ''),
                            r'(?i)\bsecrets\b|password:|token:|ssh-key:|BEGIN .*PRIVATE KEY|github\.token')
        for name in ('tests', 'os_builds', 'packages', 'result'):
            self.assertNotRegex(self.jobs[name]['steps'], r'(?i)\btoken\b|GH_TOKEN')
        self.assertNotIn('vars.RESCTRL_BUILD_CI_LINUX', workflow)

    def test_tracked_scripts_have_valid_syntax(self):
        paths = subprocess.check_output(
            ["git", "ls-files", "-z", "--", "*.sh", "*.py"], cwd=ROOT).split(b"\0")
        self.assertTrue(any(paths), "No tracked scripts found")
        # Include the planner and these tests even before they are staged.
        paths = set(filter(None, paths)) | {b'tests/ci/changes.py', b'tests/unit/test_ci_policy.py',
                                           b'tests/unit/test_ci_changes.py', b'tests/unit/test_packaging.py',
                                           *(os.fsencode(p.relative_to(ROOT))
                                             for p in (ROOT / 'packaging').glob('*.sh'))}
        for name in sorted(paths):
            relative = os.fsdecode(name)
            path = ROOT / relative
            with self.subTest(path=relative):
                if path.suffix == ".sh":
                    # bash -n accepts multiple arguments but checks only the
                    # first script, so invoke it once per tracked shell file.
                    result = subprocess.run(["bash", "-n", "--", str(path)],
                                            capture_output=True, text=True, cwd=ROOT)
                    self.assertEqual(result.returncode, 0, result.stderr)
                else:
                    # Parsing bytes respects encoding cookies, writes no
                    # bytecode, and never imports or executes the script.
                    ast.parse(path.read_bytes(), filename=relative)


ANALYSIS = ROOT / '.github/workflows/analysis.yml'


class AnalysisPolicyTests(unittest.TestCase):
    """docs/ci.md#static-analysis: CodeQL (Python, Actions) and ShellCheck, read-only, never a privileged trigger."""

    def setUp(self):
        self.workflow = ANALYSIS.read_text()
        policy = '\n'.join(PIN.sub('@PINNED', line.rstrip()) for line in self.workflow.splitlines()
                           if line.strip() and not line.lstrip().startswith('#'))
        self.top = mapping_blocks(policy, 0)
        self.jobs = {name: mapping_blocks(body, 4)
                     for name, body in mapping_blocks(self.top['jobs'], 2).items()}

    def assert_block(self, actual, expected):
        self.assertEqual(normalized(actual), normalized(expected))

    def test_triggers_and_read_only_permissions(self):
        self.assertEqual(set(self.top), {'name', 'on', 'permissions', 'concurrency', 'jobs'})
        self.assert_block(self.top['on'], """
            pull_request:
              branches: [main]
            push:
              branches: [main]
              tags: ['v[0-9]+.[0-9]+.[0-9]+', 'v[0-9]+.[0-9]+.[0-9]+-rc[1-9]', 'v[0-9]+.[0-9]+.[0-9]+-rc[1-9][0-9]+']
            workflow_dispatch:
        """)
        self.assert_block(self.top['permissions'], 'contents: read')
        policy = '\n'.join(line for line in self.workflow.splitlines() if not line.lstrip().startswith('#'))
        self.assertNotRegex(policy, r'(?i)pull_request_target|self-hosted|\bsecrets\b')
        # Only the CodeQL job writes, and only its security events (Code Scanning).
        self.assertEqual(re.findall(r'\bwrite\b', policy), ['write'])
        self.assertNotIn('permissions', self.jobs['shellcheck'])
        self.assert_block(self.jobs['codeql']['permissions'],
                          'actions: read\ncontents: read\nsecurity-events: write')

    def test_only_reviewed_jobs_on_hosted_images(self):
        self.assertEqual(set(self.jobs), {'shellcheck', 'codeql'})
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertRegex(normalized(job['runs-on']), r'^ubuntu-\d\d\.\d\d$')

    def test_shellcheck_runs_the_tracked_script_check_on_the_checked_out_revision(self):
        self.assert_block(self.jobs['shellcheck']['steps'], """
            - uses: actions/checkout@PINNED
              with:
                persist-credentials: false
            - name: ShellCheck every tracked shell script
              run: bash tests/ci/shellcheck.sh
        """)

    def test_codeql_analyzes_python_and_actions_and_uploads_to_code_scanning(self):
        job = self.jobs['codeql']
        self.assert_block(mapping_blocks(job['strategy'], 6)['matrix'], 'language: [python, actions]')
        # No query cache is restored (docs/ci.md#static-analysis), and the results upload.
        self.assert_block(job['steps'], """
            - uses: actions/checkout@PINNED
              with:
                persist-credentials: false
            - uses: github/codeql-action/init@PINNED
              with:
                languages: ${{ matrix.language }}
                build-mode: none
                queries: security-extended
                dependency-caching: false
                trap-caching: false
            - uses: github/codeql-action/analyze@PINNED
              with:
                category: /language:${{ matrix.language }}
        """)
        self.assertNotIn('c-cpp', self.workflow)

    def test_every_action_is_pinned_with_a_version_comment(self):
        for path in sorted((ROOT / '.github/workflows').iterdir()):
            for line in re.findall(r'^\s*-?\s*uses:\s*\S+.*$', path.read_text(), re.M):
                with self.subTest(path=path.name, line=line):
                    self.assertRegex(line, r'@[0-9a-f]{40} # v\d+(\.\d+)*$')

    def test_no_workflow_restores_a_cache(self):
        # The integration workflow's pull_request_target jobs run PR code; a cache
        # written there would reach the default branch's jobs.
        for path in sorted((ROOT / '.github/workflows').iterdir()):
            with self.subTest(path=path.name):
                code = '\n'.join(line for line in path.read_text().splitlines()
                                 if not line.lstrip().startswith('#'))
                self.assertNotRegex(code, r'actions/(?:cache|download-artifact)')


if __name__ == "__main__":
    unittest.main()
