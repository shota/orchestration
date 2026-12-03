"""実際の project/state を変更せず、一時 git/state で検証する。"""
from datetime import datetime, timedelta
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('guard', SCRIPTS / 'pdm-guard.py')
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)
NOW = datetime(2026, 11, 11, 12, tzinfo=guard.JST)


class GuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / 'sample'
        (self.project / 'tasks').mkdir(parents=True)
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, PDM_STATE_DIR=str(self.root)).start()
        clock = patch.object(guard, 'datetime', wraps=datetime).start()
        clock.now.return_value = NOW

    def event(self, time=NOW, event='dispatch', step=1):
        return dict(time=time.isoformat() if isinstance(time, datetime) else time, event=event, step=step)

    def save(self, events, key='T-1'):
        (self.project / 'tasks' / (key + '.json')).write_text(json.dumps(dict(history=events)))

    def check(self, **kwargs):
        return guard.inspect('sample', **kwargs)

    def test_empty_normal_and_read_only(self):
        self.save([self.event(), dict(event='other'), dict(event='other', time='bad')])
        before = {p: p.read_bytes() for p in self.project.rglob('*') if p.is_file()}
        self.assertTrue(self.check()['ok'])
        self.assertEqual(before, {p: p.read_bytes() for p in self.project.rglob('*') if p.is_file()})

    def test_default_state_root(self):
        scripts = self.root / 'scripts'
        scripts.mkdir()
        shutil.copyfile(SCRIPTS / 'pdm-guard.py', scripts / 'pdm-guard.py')
        state = self.root / 'state/sample'
        state.mkdir(parents=True)
        (state / 'STOP').write_text('既定の state')
        env = {k: v for k, v in os.environ.items() if k != 'PDM_STATE_DIR'}
        result = subprocess.run([sys.executable, str(scripts / 'pdm-guard.py'), 'sample'],
                                env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertIn('既定の state', result.stdout)

    def test_stop_and_questions_boundary(self):
        stop = self.project / 'STOP'
        stop.write_text('人が停止を指定')
        self.assertIn('人が停止を指定', self.check()['reasons'][0])
        stop.unlink()
        questions = self.project / 'questions/open'
        questions.mkdir(parents=True)
        for i, text in enumerate(('', '{', '[]', 'null', '{}', 'bad')):
            (questions / f'{i}.json').write_text(text)
            result = self.check()
            self.assertEqual(result['ok'], i < 5)
            self.assertEqual(result['counts']['open_questions'], i + 1)

    def test_daily_count_has_no_limit_without_key(self):
        for n in (20, 21, 40):
            self.save([dict(event='dispatch', time=NOW.isoformat())] * n + [self.event(event='jira_advanced')])
            result = self.check()
            self.assertEqual(result['counts']['today_dispatches'], n)
            self.assertEqual(result['counts']['recent_dispatches'], 20)
            self.assertEqual(result['counts']['ticket_dispatches'], 0)
            self.assertTrue(result['ok'])

    def test_ticket_boundary_and_scope(self):
        reason = 'T-1 の dispatch が既に 15 回以上です（監査・修正の往復。人に確認する）'
        for n in (14, 15):
            self.save([self.event(step=i) for i in range(n)] + [self.event(event='jira_advanced')])
            self.save([self.event(step=i) for i in range(20)], 'T-2')
            result = self.check(key='T-1', step=99)
            self.assertEqual(result['counts']['ticket_dispatches'], n)
            self.assertEqual(result['ok'], n == 14)
            self.assertEqual(result['reasons'], [] if n == 14 else [reason])
            self.assertEqual(self.check()['counts']['ticket_dispatches'], 0)

    def test_ticket_latest_approval_is_strict_and_order_independent(self):
        earlier = NOW - timedelta(minutes=2)
        latest = NOW - timedelta(minutes=1)
        events = ([self.event(earlier)] * 15 + [self.event(latest)] * 15
                  + [self.event(NOW, step=i) for i in range(14)]
                  + [self.event(latest, 'ticket_loop_approved'),
                     self.event(earlier, 'ticket_loop_approved'),
                     self.event(event='jira_advanced')])
        self.save([self.event(NOW, 'ticket_loop_approved')], 'T-2')
        for history in (events, list(reversed(events))):
            self.save(history)
            result = self.check(key='T-1', step=99)
            self.assertTrue(result['ok'])
            self.assertEqual(result['counts']['ticket_dispatches'], 14)
            # 承認は同一ステップの既存の回数判定をリセットしない。
            self.assertFalse(self.check(key='T-1', step=1)['ok'])

    def test_ticket_approval_invalid_time_fails_for_target_only(self):
        for fields in ({}, {'time': None}, {'time': 'bad'}, {'time': '2026-11-11T99:00:00'}):
            with self.subTest(fields=fields):
                self.save([dict(event='ticket_loop_approved', **fields)])
                self.assertTrue(self.check()['ok'])
                self.assertTrue(self.check(key='T-2', step=1)['ok'])
                result = self.cli('T-1', '1', '--json')
                self.assertEqual(result.returncode, 1)
                self.assertIn('失敗', json.loads(result.stdout)['reasons'][0])

    def test_only_canonical_task_filenames_are_read(self):
        self.save([self.event()] * 21, 'DEMO-25.owner-fix-20261110.ci')
        for name in ('DEMO-25.extra.json', 'demo-25.json', 'DEMO-25.json\n'):
            (self.project / 'tasks' / name).write_text('{')
        self.save([self.event()], 'SAMPLE_APP2-25')
        result = self.check()
        self.assertTrue(result['ok'])
        self.assertEqual(result['counts']['today_dispatches'], 1)
        self.assertEqual(result['counts']['recent_dispatches'], 1)
        self.assertEqual(self.check(key='DEMO-25', step=1)['counts']['same_step_dispatches'], 0)

    def test_same_step_string_conversion_and_ticket_scope(self):
        self.save([self.event(step=1), self.event(step='1'), dict(event='dispatch', time=NOW.isoformat())])
        self.save([self.event(step=1)], 'T-2')
        self.assertTrue(self.check(key='T-1', step=1)['ok'])
        self.assertEqual(self.check(key='T-1', step='None')['counts']['same_step_dispatches'], 0)
        self.save([self.event(step=1)] * 3)
        result = self.check(key='T-1', step='1')
        self.assertFalse(result['ok'])
        self.assertEqual(result['counts']['same_step_dispatches'], 3)
        self.assertTrue(self.check()['ok'])

    def test_recent_sorted_across_tickets_and_inclusive_advance(self):
        events = [dict(event='dispatch', time=(NOW - timedelta(minutes=i)).isoformat()) for i in range(22)]
        self.save(events[::2])
        self.save(events[1::2], 'T-2')
        self.assertFalse(self.check()['ok'])
        for minutes, ok in ((20, False), (19, True), (0, True)):
            self.save([self.event(NOW - timedelta(minutes=minutes), 'jira_advanced')], 'T-3')
            self.assertEqual(self.check()['ok'], ok)
        self.save(events[:19])
        (self.project / 'tasks/T-2.json').unlink()
        (self.project / 'tasks/T-3.json').unlink()
        self.assertTrue(self.check()['ok'])

    def test_jst_date_and_aware_naive(self):
        self.save([self.event(t) for t in ('2026-11-10T15:00:00Z', '2026-11-11T00:00:00',
                                          '2026-11-10T14:59:59+00:00', '2026-11-10T23:59:59',
                                          '2026-11-12T00:00:00+09:00')])
        self.assertEqual(self.check()['counts']['today_dispatches'], 2)

    def test_epoch_excludes_existing_counts_but_not_ticket_count(self):
        self.save([dict(event='dispatch', time=(NOW - timedelta(seconds=1)).isoformat(), **fields)
                   for fields in ({}, {'step': 1}, {'step': '2'}, {'step': None})] * 6 + [self.event(NOW)])
        (self.project / 'guard-epoch').write_text(NOW.isoformat() + '\n人が指定\n')
        result = self.check(key='T-1', step=1)
        self.assertFalse(result['ok'])
        self.assertEqual(result['reasons'], [
            'T-1 の dispatch が既に 15 回以上です（監査・修正の往復。人に確認する）'])
        self.assertEqual(result['counts'], dict(today_dispatches=1, same_step_dispatches=1,
                                                ticket_dispatches=25, recent_dispatches=1, open_questions=0))
        self.save([self.event(NOW)] * 20 + [self.event(NOW - timedelta(seconds=1), 'jira_advanced')])
        self.assertFalse(self.check()['ok'])  # epoch より前の前進は使わない。
        self.save([self.event(NOW)] * 20 + [self.event(NOW, 'jira_advanced')])
        self.assertTrue(self.check()['ok'])

    def cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPTS / 'pdm-guard.py'), 'sample', *args],
                              capture_output=True, text=True, timeout=10)

    def test_cli_outputs_and_invalid_data(self):
        self.assertIn('ok', self.cli().stdout)
        self.assertTrue(json.loads(self.cli('--json').stdout)['ok'])
        (self.project / 'STOP').write_text('停止の理由')
        self.assertEqual(self.cli().returncode, 1)
        self.assertIn('停止の理由', self.cli().stdout)
        (self.project / 'STOP').unlink()
        for data in ('{', '[]', '{"history":{}}', '{"history":[{}]}', '{"history":[null]}',
                     json.dumps(dict(history=[self.event('bad')])),
                     json.dumps(dict(history=[self.event('bad', 'jira_advanced')]))):
            (self.project / 'tasks/T-1.json').write_text(data)
            result = self.cli('--json')
            self.assertEqual(result.returncode, 1, data)
            self.assertIn('失敗', json.loads(result.stdout)['reasons'][0])
        (self.project / 'tasks/T-1.json').unlink()
        (self.project / 'guard-epoch').write_text('bad')
        self.assertEqual(self.cli('--json').returncode, 1)
        self.assertEqual(self.cli('T-1').returncode, 1)


class ScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.wt = self.root / 'work tree'
        self.wt.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Test')
        self.git('commit', '--allow-empty', '-qm', 'base')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        self.base = self.git('rev-parse', 'HEAD').strip()

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.wt), *args], check=True,
                              capture_output=True, text=True, timeout=10).stdout

    def write(self, name, data=b'line\n'):
        path = self.wt / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def scope(self, *args, script=None, env=None):
        environ = {k: v for k, v in os.environ.items() if k != 'PDM_PROJECT'}
        environ.update(env or {})
        result = subprocess.run(['bash', str(script or SCRIPTS / 'scope-check.sh'), str(self.wt), *args],
                                capture_output=True, text=True, timeout=10, env=environ)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_classification_binary_special_names_and_uncommitted(self):
        products = ['src/a.py', 'space tab\tline\n日本語.py', 'blob.bin']
        tests = ['scripts/tests/a.md', 'x/test/a', 'x/__tests__/a', 'fixtures/a', 'e2e/a',
                 'test_a.py', 'a_test.py', 'a.test.js', 'a.spec.ts']
        others = ['.github/a', 'scripts/a', 'tools/a', 'docs/a', 'a.md', 'a.yml', 'a.yaml', 'a.json']
        for name in products + tests + others:
            self.write(name, b'\0binary' if name == 'blob.bin' else b'line\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'files')
        self.write('src/a.py', b'dirty\n')
        self.write('untracked\nname')
        result = self.scope()
        self.assertEqual(result['product'], dict(files=3, added=2, deleted=0))
        self.assertEqual(result['test'], dict(files=len(tests), added=len(tests), deleted=0))
        self.assertEqual(result['other'], dict(files=len(others), added=len(others), deleted=0))
        self.assertEqual(result['uncommitted'], 2)
        self.assertEqual(result['base'], 'origin/main')
        self.assertEqual(self.scope(self.base)['product'], result['product'])

    def test_project_patterns_rename_and_deletion(self):
        copied = self.root / 'scripts'
        copied.mkdir()
        for name in ('scope-check.sh', 'scope_check.py'):
            shutil.copyfile(SCRIPTS / name, copied / name)
        project = self.root / 'projects/sample'
        project.mkdir(parents=True)
        (project / 'project.yaml').write_text('other:\n  test_paths:\n    - src/**\nscope:\n  test_paths:\n    - "auto/**"\n    - custom/\n  other:\n    - ignored/**\n')
        self.write('old.py', b'old\n')
        self.write('delete.py', b'deleted\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'before')
        base = self.git('rev-parse', 'HEAD').strip()
        (self.wt / 'old.py').rename(self.wt / 'new\nname.py')
        (self.wt / 'delete.py').unlink()
        for name in ('auto/a.json', 'custom/a', 'src/a.py', 'ignored/a.py'):
            self.write(name)
        self.git('add', '-A')
        self.git('commit', '-qm', 'after')
        result = self.scope(base, '--project', 'sample', script=copied / 'scope-check.sh')
        self.assertEqual(result['test'], dict(files=2, added=2, deleted=0))
        self.assertEqual(result['product'], dict(files=4, added=2, deleted=1))
        # --project を付け忘れても、PdM のワークスペースの PDM_PROJECT から同じ集計になる
        from_env = self.scope(base, script=copied / 'scope-check.sh', env={'PDM_PROJECT': 'sample'})
        self.assertEqual((from_env['test'], from_env['product'], from_env['project']),
                         (result['test'], result['product'], 'sample'))

    def test_base_defaults_to_project_base_branch(self):
        copied = self.root / 'scripts'
        copied.mkdir()
        for name in ('scope-check.sh', 'scope_check.py'):
            shutil.copyfile(SCRIPTS / name, copied / name)
        project = self.root / 'projects/sample'
        project.mkdir(parents=True)
        (project / 'project.yaml').write_text('base_branch: develop  # コメント\n')
        self.git('update-ref', 'refs/remotes/origin/develop', 'HEAD')
        self.write('src/a.py')
        self.git('add', '.')
        self.git('commit', '-qm', 'change')
        result = self.scope(script=copied / 'scope-check.sh', env={'PDM_PROJECT': 'sample'})
        self.assertEqual(result['base'], 'origin/develop')
        self.assertEqual(result['product'], dict(files=1, added=1, deleted=0))


if __name__ == '__main__':
    unittest.main()
