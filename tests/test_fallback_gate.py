#!/usr/bin/env python3
"""Offline fallback-gate and workflow regressions (stdlib only)."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github' / 'workflows' / 'daily-update.yml'
GATE = ROOT / 'tools' / 'fallback_gate.py'
BASH = shutil.which('bash')


def workflow_steps():
    """Read the small step subset exercised here, not a general YAML parser."""
    steps = []
    current = None
    in_run = False
    for line in WORKFLOW.read_text(encoding='utf-8').splitlines():
        match = re.match(r'^      - (name|uses): (.+)$', line)
        if match:
            current = {match[1]: match[2].split('  #', 1)[0], 'run': ''}
            steps.append(current)
            in_run = False
        elif current is not None:
            if in_run and (line.startswith('          ') or not line.strip()):
                current['run'] += line[10:] + '\n'
                continue
            in_run = False
            match = re.match(r'^        (id|if|uses): (.+)$', line)
            if match:
                current[match[1]] = match[2].split('  #', 1)[0]
            elif line == '        run: |':
                in_run = True
    return steps


def step_enabled(step, outputs, env):
    """Evaluate only the equality/AND predicates used by these guarded steps."""
    condition = step.get('if', '').removeprefix('${{').removesuffix('}}').strip()
    if not condition:
        return True
    for clause in condition.split('&&'):
        if clause.strip() == 'always()':
            continue
        match = re.fullmatch(r"\s*(steps\.(\w+)\.(?:outputs\.)?(\w+)|env\.(\w+))\s*(==|!=)\s*'([^']*)'\s*", clause)
        if not match:
            raise AssertionError(f'unsupported workflow predicate: {condition}')
        _, step_id, key, env_key, operator, expected = match.groups()
        actual = env.get(env_key, '') if env_key else outputs.get(step_id, {}).get(key, '')
        if (actual == expected) != (operator == '=='):
            return False
    return True


@unittest.skipUnless(BASH, 'workflow shell smoke tests require bash')
class WorkflowGateTests(unittest.TestCase):
    def run_initial_gate(self, page, force='false'):
        gate = next(step for step in workflow_steps() if step.get('id') == 'stale')
        with tempfile.TemporaryDirectory(prefix='fallback-workflow-') as directory:
            root = Path(directory)
            (root / 'docs').mkdir()
            (root / 'docs' / 'index.html').write_text(page, encoding='utf-8', newline='')
            if GATE.is_file():
                (root / 'tools').mkdir()
                shutil.copyfile(GATE, root / 'tools' / GATE.name)
            output = root / 'output'
            summary = root / 'summary'
            env = dict(os.environ, FORCE=force, GITHUB_OUTPUT=str(output),
                       GITHUB_STEP_SUMMARY=str(summary), PYTHONIOENCODING='utf-8',
                       PYTHONUTF8='1')
            result = subprocess.run([BASH, '--noprofile', '--norc', '-e', '-o', 'pipefail', '-c', gate['run']],
                                    cwd=root, env=env, capture_output=True, text=True,
                                    encoding='utf-8', errors='replace')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return dict(line.split('=', 1) for line in output.read_text(encoding='utf-8').splitlines())

    def test_future_page_does_not_silence_fallback(self):
        outputs = self.run_initial_gate('const PICK_BAKED_AT=4102444800;')
        self.assertEqual(outputs['stale'], '1')
        self.assertEqual(outputs['mode'], 'unreadable')

    def test_fresh_page_skips_environment_and_preflight(self):
        outputs = self.run_initial_gate(f'const PICK_BAKED_AT={int(time.time()) - 60};')
        self.assertEqual(outputs['stale'], '0')
        steps = workflow_steps()
        selected = [step for step in steps
                    if step_enabled(step, {'stale': outputs}, {'LINUXDO_ENABLED': '0'})]
        self.assertEqual(len(selected), 2, [step.get('name') for step in selected])
        self.assertTrue(selected[0].get('uses', '').startswith('actions/checkout@'))
        self.assertEqual(selected[1]['id'], 'stale')
        # The gate must produce outputs before any dependent environment step.
        self.assertEqual(steps[:2], selected)

    def test_stale_and_manual_runs_enable_setup_preflight_and_recheck(self):
        for age, force in ((14400, 'false'), (60, 'true')):
            with self.subTest(force=force):
                outputs = self.run_initial_gate(f'const PICK_BAKED_AT={int(time.time()) - age};', force=force)
                guarded = [step for step in workflow_steps()
                           if step.get('uses', '').startswith(('actions/setup-python@', 'actions/setup-node@'))
                           or step.get('name') == 'Guard tests (offline)'
                           or step.get('id') == 'takeover']
                self.assertEqual(len(guarded), 4)
                for step in guarded:
                    self.assertTrue(step_enabled(step, {'stale': outputs}, {'LINUXDO_ENABLED': '0'}))

    def test_partial_fetch_still_fails_after_publication_but_skips_idle_runs(self):
        report = next(step for step in workflow_steps() if step.get('name') == 'Report partial fetch')
        for outcome in ('success', 'failure', 'skipped', ''):
            self.assertEqual(step_enabled(report, {'fetch': {'outcome': outcome}}, {}),
                             outcome in ('success', 'failure'))
        with tempfile.TemporaryDirectory(prefix='fallback-partial-') as directory:
            root = Path(directory)
            (root / 'data').mkdir()
            for partial in (False, True):
                if partial:
                    (root / 'data' / '.fetch_errors').write_text('one source failed\n', encoding='utf-8', newline='')
                result = subprocess.run([BASH, '--noprofile', '--norc', '-e', '-o', 'pipefail', '-c', report['run']],
                                        cwd=root, capture_output=True, text=True,
                                        encoding='utf-8', errors='replace')
                self.assertEqual(result.returncode, 1 if partial else 0, result.stdout + result.stderr)
                self.assertEqual('::error::' in result.stdout, partial)


@unittest.skipUnless(BASH and shutil.which('git'), 'remote recheck smoke tests require bash and git')
class RemoteRecheckTests(unittest.TestCase):
    SNAPSHOTS = ('data/topics.jsonl', 'data/featured.jsonl',
                 'data/featured-report.jsonl', 'docs/index.html')

    def scenario(self, *, recovered, force='false', absent_remote=False):
        """Use local disposable repositories; never fetch or push the real origin."""
        with tempfile.TemporaryDirectory(prefix='fallback-recheck-') as directory:
            root = Path(directory)
            origin, checkout = root / 'origin', root / 'checkout'
            origin.mkdir()
            env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                       GIT_TERMINAL_PROMPT='0', PYTHONIOENCODING='utf-8', PYTHONUTF8='1',
                       FORCE=force, GITHUB_OUTPUT=str(root / 'output'),
                       GITHUB_STEP_SUMMARY=str(root / 'summary'))

            def git(*args, cwd=origin):
                result = subprocess.run([shutil.which('git'), '-c', 'core.autocrlf=false', *args],
                                        cwd=cwd, env=env, capture_output=True, text=True,
                                        encoding='utf-8', errors='replace')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result.stdout.strip()

            def shell(script, *, expected=0):
                result = subprocess.run([BASH, '--noprofile', '--norc', '-e', '-o', 'pipefail', '-c', script],
                                        cwd=checkout, env=env, capture_output=True, text=True,
                                        encoding='utf-8', errors='replace')
                if expected == 0:
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                return result

            git('init', '--initial-branch=main')
            git('config', 'user.name', 'Fallback Test')
            git('config', 'user.email', 'fallback-test@example.invalid')
            stale_page = f'const PICK_BAKED_AT={int(time.time()) - 14400};'
            for path in self.SNAPSHOTS:
                destination = origin / path
                destination.parent.mkdir(exist_ok=True)
                destination.write_text(stale_page if path.endswith('.html') else 'old snapshot\n',
                                       encoding='utf-8', newline='')
            (origin / 'tools').mkdir()
            shutil.copyfile(GATE, origin / 'tools' / GATE.name)
            git('add', '--all')
            git('commit', '--quiet', '-m', 'test baseline')
            git('clone', '--quiet', str(origin), str(checkout))
            previous_remote = git('rev-parse', 'origin/main', cwd=checkout)
            remote_page = f'const PICK_BAKED_AT={int(time.time()) - (60 if recovered else 14500)};'
            for path in self.SNAPSHOTS:
                (origin / path).write_text(remote_page if path.endswith('.html') else 'remote snapshot\n',
                                          encoding='utf-8', newline='')
            git('add', '--all')
            git('commit', '--quiet', '-m', 'test remote publication')
            remote_head = git('rev-parse', 'HEAD')
            self.assertNotEqual(previous_remote, remote_head)
            self.assertEqual(git('rev-parse', 'origin/main', cwd=checkout), previous_remote)
            # Even without a default fetch mapping, the workflow must refresh
            # origin/main explicitly rather than accidentally read the old ref.
            git('config', '--unset-all', 'remote.origin.fetch', cwd=checkout)
            if absent_remote:
                git('remote', 'set-url', 'origin', str(root / 'absent-origin'), cwd=checkout)
            steps = workflow_steps()
            recheck = next(step for step in steps if step.get('id') == 'takeover')
            preflight = next(index for index, step in enumerate(steps)
                             if step.get('name') == 'Guard tests (offline)')
            self.assertLess(preflight, steps.index(recheck))
            shell(recheck['run'], expected=1 if absent_remote else 0)
            if absent_remote:
                self.assertFalse((root / 'output').exists())
                return
            outputs = dict(line.split('=', 1) for line in (root / 'output').read_text(encoding='utf-8').splitlines())
            takeover = not recovered or force == 'true'
            self.assertEqual((outputs['stale'], outputs['mode']),
                             ('1', 'manual' if force == 'true' else 'stale') if takeover else ('0', 'fresh'))
            self.assertEqual(git('rev-parse', 'origin/main', cwd=checkout), remote_head)
            self.assertEqual((checkout / 'docs/index.html').read_text(encoding='utf-8'), stale_page)
            downstream = [step for step in steps if step.get('id') == 'fetch'
                          or step.get('name') in ('Generate static site', 'Commit and push')]
            self.assertEqual(len(downstream), 3)
            for step in downstream:
                self.assertEqual(step_enabled(step, {'stale': {'stale': '1'}, 'takeover': outputs}, {}), takeover)
            if not takeover:
                return
            fetch = next(step for step in downstream if step.get('id') == 'fetch')
            # Only replace the external network boundary, leaving git restore real.
            shell('python3() { [ "$1" = fetch.py ]; }\n' + fetch['run'])
            for path in self.SNAPSHOTS:
                self.assertEqual((checkout / path).read_text(encoding='utf-8'),
                                 remote_page if path.endswith('.html') else 'remote snapshot\n')
            (checkout / 'runner-notes.txt').write_text('not a business snapshot\n', encoding='utf-8')
            commit = next(step for step in downstream if step.get('name') == 'Commit and push')
            self.assertIn('git fetch origin main:refs/remotes/origin/main', commit['run'])
            # Avoid any real commit/push or global git config, but exercise the
            # actual staging and no-change check against this temporary index.
            env['MODE'] = outputs['mode']
            shell('git() {\n'
                  '  case "$1" in config|commit|push) return 0 ;; esac\n'
                  '  command git "$@"\n'
                  '}\n' + commit['run'])
            staged = git('diff', '--cached', '--name-only', cwd=checkout).splitlines()
            self.assertEqual(sorted(staged), sorted(self.SNAPSHOTS))
            self.assertEqual((checkout / 'runner-notes.txt').read_text(encoding='utf-8'), 'not a business snapshot\n')

    def test_recovered_remote_skips_fetch_generate_and_commit(self):
        self.scenario(recovered=True)

    def test_still_stale_remote_restores_latest_snapshots_and_stages_only_them(self):
        self.scenario(recovered=False)

    def test_manual_force_can_take_over_a_recovered_remote(self):
        self.scenario(recovered=True, force='true')

    def test_failed_remote_fetch_stops_before_a_takeover_decision(self):
        self.scenario(recovered=True, absent_remote=True)


class GateDecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT))
        from tools import fallback_gate
        cls.gate = fallback_gate

    def test_age_boundary_and_bad_timestamps(self):
        cases = [
            ('const PICK_BAKED_AT=1799989201;', False, 'fresh'),
            ('const PICK_BAKED_AT=1799989200;', True, 'stale'),
            ('const PICK_BAKED_AT=1799989199;', True, 'stale'),
            ('const PICK_BAKED_AT=1800000001;', True, 'unreadable'),
            ('const PICK_BAKED_AT=0;', True, 'unreadable'),
            ('const PICK_BAKED_AT=-1;', True, 'unreadable'),
            ('const PICK_BAKED_AT=1799989201oops;', True, 'unreadable'),
            ('const PICK_BAKED_AT=1799989201.5;', True, 'unreadable'),
            ('const PICK_BAKED_AT=NaN;', True, 'unreadable'),
            ('const PICK_BAKED_AT="1799989201";', True, 'unreadable'),
            ('const PICK_BAKED_AT=;', True, 'unreadable'),
            ('<html>no marker</html>', True, 'unreadable'),
            (None, True, 'unreadable'),
        ]
        for page, stale, mode in cases:
            with self.subTest(page=page):
                decision = self.gate.evaluate(page, now=1800000000)
                self.assertEqual((decision.stale, decision.mode), (stale, mode))

    def test_manual_force_overrides_fresh_or_unreadable_page(self):
        for page in ('const PICK_BAKED_AT=1799999999;', None):
            with self.subTest(page=page):
                decision = self.gate.evaluate(page, now=1800000000, force=True)
                self.assertEqual((decision.stale, decision.mode), (True, 'manual'))


class GateCliTests(unittest.TestCase):
    def run_gate(self, page, *, force='false', stdin=False, missing=False):
        with tempfile.TemporaryDirectory(prefix='fallback-cli-') as directory:
            root = Path(directory)
            path = root / 'index.html'
            if not missing:
                path.write_bytes(page.encode('utf-8') if isinstance(page, str) else page)
            output, summary = root / 'output', root / 'summary'
            output.write_text('earlier=kept\n', encoding='utf-8', newline='')
            summary.write_text('earlier summary\n', encoding='utf-8', newline='')
            env = dict(os.environ, FORCE=force, GITHUB_OUTPUT=str(output),
                       GITHUB_STEP_SUMMARY=str(summary), PYTHONIOENCODING='utf-8')
            result = subprocess.run([sys.executable, '-I', '-B', str(GATE),
                                     '-' if stdin else str(path), '--now', '1800000000'],
                                    env=env, input=page if stdin else None,
                                    capture_output=True, text=True, encoding='utf-8',
                                    errors='replace')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn(b'\r', output.read_bytes())
            self.assertNotIn(b'\r', summary.read_bytes())
            return (dict(line.split('=', 1) for line in output.read_text(encoding='utf-8').splitlines()),
                    summary.read_text(encoding='utf-8'), result.stdout)

    def test_outputs_warning_and_summary_for_each_mode(self):
        cases = [
            ('const PICK_BAKED_AT=1799999999;', 'false', '0', 'fresh', False),
            ('const PICK_BAKED_AT=1799989200;', 'false', '1', 'stale', True),
            ('<html>missing marker</html>', 'false', '1', 'unreadable', True),
            ('const PICK_BAKED_AT=1800000001;', 'false', '1', 'unreadable', True),
            ('const PICK_BAKED_AT=1799999999;', 'true', '1', 'manual', True),
        ]
        for page, force, stale, mode, warning in cases:
            with self.subTest(mode=mode, page=page):
                outputs, summary, stdout = self.run_gate(page, force=force)
                self.assertEqual(outputs, {'earlier': 'kept', 'stale': stale, 'mode': mode})
                self.assertTrue(summary.startswith('earlier summary\n'))
                self.assertIn(mode, summary)
                self.assertEqual('::warning::' in stdout, warning)

    def test_missing_and_invalid_utf8_pages_fail_open_visibly(self):
        for page, missing in ((b'', True), (b'\xff\xfe', False)):
            with self.subTest(missing=missing):
                outputs, summary, stdout = self.run_gate(page, missing=missing)
                self.assertEqual((outputs['stale'], outputs['mode']), ('1', 'unreadable'))
                self.assertIn('unreadable', summary)
                self.assertIn('::warning::', stdout)

    def test_remote_stdin_uses_the_same_age_boundary(self):
        outputs, _, _ = self.run_gate('const PICK_BAKED_AT=1799989200;', stdin=True)
        self.assertEqual((outputs['stale'], outputs['mode']), ('1', 'stale'))


if __name__ == '__main__':
    unittest.main()
