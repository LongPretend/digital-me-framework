#!/usr/bin/env python3
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name('digital-me-recall-hook.py')
CONTEXT = Path(__file__).with_name('digital-me-context-pack.py')
DISTILL = Path(__file__).with_name('digital-me-session-distill.py')

class HookBehaviorTest(unittest.TestCase):
    def run_hook(self, root, kind, payload, audit_dir, extra_env=None):
        env = os.environ.copy()
        env['DIGITAL_ME_RECALL_AUDIT_DIR'] = str(audit_dir)
        env['DIGITAL_ME_HOOK_RECALL'] = 'off'
        env.pop('CODEX_THREAD_ID', None)
        env.pop('CODEX_TURN_ID', None)
        env.update(extra_env or {})
        return subprocess.run(
            [sys.executable, str(SCRIPT), kind], input=json.dumps({**payload, 'cwd': str(root)}),
            text=True, capture_output=True, env=env, check=True,
        )

    def run_distill(self, root, audit_dir, *args):
        env = os.environ.copy()
        env['DIGITAL_ME_RECALL_AUDIT_DIR'] = str(audit_dir)
        env['DIGITAL_ME_WORKSPACE'] = str(root)
        return subprocess.run(
            [sys.executable, str(DISTILL), *args],
            cwd=root,
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )

    def test_cross_turn_isolation_simple_skip_and_automatic_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'workspace'; root.mkdir(); (root / 'AGENTS.md').write_text('<!-- BEGIN DIGITAL ME ACTIVATION -->\n')
            audit = Path(td) / 'audit'
            base = {'session_id': 'session-a', 'task_key': 'task'}
            self.run_hook(root, 'prompt', {**base, 'turn_id': 'turn-1', 'prompt': '分析项目'}, audit)
            first = self.run_hook(root, 'stop', {**base, 'turn_id': 'turn-1', 'stop_hook_active': False}, audit)
            self.assertEqual(first.stdout, '')
            self.assertEqual(first.stderr, '')
            self.assertEqual(first.returncode, 0)
            simple = self.run_hook(root, 'prompt', {**base, 'turn_id': 'turn-2', 'prompt': '翻译 hello'}, audit)
            self.assertEqual(simple.stdout, '')
            self.assertEqual(self.run_hook(root, 'stop', {**base, 'turn_id': 'turn-2', 'stop_hook_active': False}, audit).stdout, '')
            for active in (False, False, True):
                repeated = self.run_hook(root, 'stop', {**base, 'turn_id': 'turn-1', 'stop_hook_active': active}, audit)
                self.assertEqual(repeated.stdout, '')
                self.assertEqual(repeated.returncode, 0)
            cx = sqlite3.connect(audit / 'recall-audit.sqlite3')
            try:
                rows = cx.execute('select turn_id,simple from turns order by turn_id').fetchall()
                self.assertEqual(rows, [('turn-1', 0), ('turn-2', 1)])
                receipts = cx.execute(
                    'select receipt_id,thread_id,turn_id,outcome,evidence from distillations'
                ).fetchall()
                self.assertEqual(receipts, [
                    ('missed:session-a:turn-1', 'session-a', 'turn-1', 'deferred', 'missed_distillation')
                ])
            finally:
                cx.close()

    def test_existing_real_receipt_is_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'workspace'; root.mkdir(); (root / 'AGENTS.md').write_text('<!-- BEGIN DIGITAL ME ACTIVATION -->\n')
            audit = Path(td) / 'audit'
            payload = {'session_id': 'session-real', 'turn_id': 'turn-real', 'prompt': '分析项目'}
            self.run_hook(root, 'prompt', payload, audit)
            self.run_distill(
                root, audit, 'record', '--thread-id', 'session-real',
                '--turn-id', 'turn-real', '--outcome', 'no_change',
            )
            stopped = self.run_hook(
                root, 'stop', {**payload, 'stop_hook_active': False}, audit
            )
            self.assertEqual(stopped.stdout, '')
            cx = sqlite3.connect(audit / 'recall-audit.sqlite3')
            try:
                rows = cx.execute(
                    'select receipt_id,outcome,evidence from distillations'
                ).fetchall()
                self.assertEqual(len(rows), 1)
                self.assertNotEqual(rows[0][0], 'missed:session-real:turn-real')
                self.assertEqual(rows[0][1], 'no_change')
                self.assertNotEqual(rows[0][2], 'missed_distillation')
            finally:
                cx.close()

    def test_later_manual_receipt_supersedes_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'workspace'; root.mkdir(); (root / 'AGENTS.md').write_text('<!-- BEGIN DIGITAL ME ACTIVATION -->\n')
            audit = Path(td) / 'audit'
            payload = {'session_id': 'session-later', 'turn_id': 'turn-later', 'prompt': '分析项目'}
            self.run_hook(root, 'prompt', payload, audit)
            first = self.run_hook(
                root, 'stop', {**payload, 'stop_hook_active': False}, audit
            )
            self.assertEqual(first.stdout, '')
            self.run_distill(
                root, audit, 'record', '--thread-id', 'session-later',
                '--turn-id', 'turn-later', '--outcome', 'no_change',
            )
            repeated = self.run_hook(
                root, 'stop', {**payload, 'stop_hook_active': False}, audit
            )
            self.assertEqual(repeated.stdout, '')
            cx = sqlite3.connect(audit / 'recall-audit.sqlite3')
            try:
                rows = cx.execute(
                    'select outcome,evidence,created_at from distillations order by created_at'
                ).fetchall()
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[0][:2], ('deferred', 'missed_distillation'))
                self.assertEqual(rows[1][0], 'no_change')
                self.assertGreater(rows[1][2], rows[0][2])
            finally:
                cx.close()
            display = self.run_distill(
                root, audit, 'display', '--thread-id', 'session-later',
                '--turn-id', 'turn-later',
            )
            self.assertEqual(display.stdout.strip(), 'Digital Me 更新建议：无新增')

    def test_non_activated_workspace_has_zero_write(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'plain'; root.mkdir(); audit = Path(td) / 'audit'
            payload = {'session_id': 's', 'turn_id': 't', 'prompt': '分析项目', 'stop_hook_active': False}
            for kind in ('prompt', 'stop', 'end'):
                self.assertEqual(self.run_hook(root, kind, payload, audit).stdout, '')
            self.assertFalse((audit / 'recall-audit.sqlite3').exists())

    def test_prompt_context_pack_distill_stop_share_official_turn(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'workspace'; root.mkdir(); (root / 'AGENTS.md').write_text('<!-- BEGIN DIGITAL ME ACTIVATION -->\n')
            audit = Path(td) / 'audit'; env = os.environ.copy(); env['DIGITAL_ME_RECALL_AUDIT_DIR'] = str(audit); env['DIGITAL_ME_WORKSPACE'] = str(root); env['CODEX_THREAD_ID'] = 'session-s'; env.pop('CODEX_TURN_ID', None); env['DIGITAL_ME_HOOK_RECALL'] = 'off'
            for turn in ('turn-1', 'turn-2'):
                payload={'session_id':'session-s','turn_id':turn,'prompt':'分析项目','cwd':str(root)}
                prompted=subprocess.run([sys.executable,str(SCRIPT),'prompt'],input=json.dumps(payload),text=True,env=env,capture_output=True,check=True)
                output=json.loads(prompted.stdout)
                self.assertEqual(set(output), {'hookSpecificOutput'})
                context=output['hookSpecificOutput']
                self.assertEqual(context['hookEventName'], 'UserPromptSubmit')
                reminder=context['additionalContext']
                self.assertIn('--thread-id session-s', reminder)
                self.assertIn('--turn-id '+turn, reminder)
                self.assertIn('actual-outcome', reminder)
                self.assertIn(' display ', reminder)
                subprocess.run([sys.executable,str(CONTEXT),'--simple','--task-key','shared-task','分析项目'],cwd=root,text=True,env=env,capture_output=True,check=True)
                subprocess.run([sys.executable,str(DISTILL),'record','--outcome','no_change'],cwd=root,text=True,env=env,capture_output=True,check=True)
                stopped=subprocess.run([sys.executable,str(SCRIPT),'stop'],input=json.dumps({**payload,'stop_hook_active':False}),text=True,env=env,capture_output=True,check=True)
                self.assertEqual(stopped.stdout,'')
            cx=sqlite3.connect(audit/'recall-audit.sqlite3')
            try:
                self.assertEqual(cx.execute('select turn_id from recalls order by created_at').fetchall(),[('turn-1',),('turn-2',)])
                self.assertEqual(cx.execute("select count(*) from turns where turn_id like 'session-s:%'").fetchone()[0],0)
                states=cx.execute("select turn_id,status from turns where source='hook' order by turn_id").fetchall()
                self.assertEqual(states,[('turn-1','closed'),('turn-2','active')])
            finally: cx.close()

    def test_wire_and_simple_contract(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('hook_contract', SCRIPT)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        self.assertEqual(module.wire({'session_id': 's', 'turn_id': 't'}), ('s', 't'))
        self.assertTrue(module.SIMPLE.search('翻译 hello'))
        self.assertFalse(module.SIMPLE.search('分析项目'))

    def test_audit_failure_is_nonblocking_and_logs_short_diagnostic(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'workspace'; root.mkdir()
            (root / 'AGENTS.md').write_text('<!-- BEGIN DIGITAL ME ACTIVATION -->\n')
            broken = Path(td) / 'audit-file'
            broken.write_text('not a directory')
            payload = {
                'session_id': 'session-failure',
                'task_key': 'task-failure',
                'prompt': '分析项目',
            }
            self.assertEqual(self.run_hook(root, 'prompt', payload, broken).stdout, '')
            for active in (False, True):
                result = self.run_hook(
                    root, 'stop', {**payload, 'stop_hook_active': active}, broken
                )
                self.assertEqual(result.stdout, '')
                self.assertEqual(result.returncode, 0)
                self.assertIn(
                    'Digital Me receipt fallback unavailable:', result.stderr
                )
                self.assertTrue(result.stderr.endswith('\n'))
            self.assertEqual(broken.read_text(), 'not a directory')

    def _stub_pack(self, td, body):
        stub = Path(td) / 'stub_pack.py'
        stub.write_text('import sys, time, json\n' + body)
        return stub

    def _context(self, result):
        return json.loads(result.stdout)['hookSpecificOutput']['additionalContext']

    def test_hook_recall_injects_pack_with_turn_ids(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'workspace'; root.mkdir(); (root / 'AGENTS.md').write_text('<!-- BEGIN DIGITAL ME ACTIVATION -->\n')
            stub = self._stub_pack(td, 'print("# Digital Me Lightweight OpenViking Context"); print("ARGS=" + json.dumps(sys.argv[1:]))\n')
            result = self.run_hook(
                root, 'prompt', {'session_id': 's-rec', 'turn_id': 't-rec', 'prompt': '分析项目进度'},
                Path(td) / 'audit', {'DIGITAL_ME_HOOK_RECALL': 'on', 'DIGITAL_ME_CONTEXT_PACK': str(stub)},
            )
            context = self._context(result)
            self.assertIn('# Digital Me Lightweight OpenViking Context', context)
            args = json.loads(context.split('ARGS=', 1)[1].splitlines()[0])
            self.assertEqual(args[:2], ['--scope', 'auto'])
            self.assertIn('--hydrate', args)
            self.assertEqual(args[args.index('--thread-id') + 1], 's-rec')
            self.assertEqual(args[args.index('--turn-id') + 1], 't-rec')
            self.assertEqual(args[-1], '分析项目进度')
            self.assertIn('无需再调用 context-pack', context)
            self.assertIn('digital-me-session-distill.py', context)

    def test_hook_recall_timeout_falls_back_without_blocking(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'workspace'; root.mkdir(); (root / 'AGENTS.md').write_text('<!-- BEGIN DIGITAL ME ACTIVATION -->\n')
            stub = self._stub_pack(td, 'time.sleep(30)\n')
            result = self.run_hook(
                root, 'prompt', {'session_id': 's-slow', 'turn_id': 't-slow', 'prompt': '分析项目进度'},
                Path(td) / 'audit', {'DIGITAL_ME_HOOK_RECALL': 'on', 'DIGITAL_ME_CONTEXT_PACK': str(stub)},
            )
            self.assertEqual(result.returncode, 0)
            context = self._context(result)
            self.assertIn('hook recall 超时', context)
            self.assertIn('digital-me-session-distill.py', context)

    def test_hook_recall_off_and_simple_skip_do_not_run_pack(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'workspace'; root.mkdir(); (root / 'AGENTS.md').write_text('<!-- BEGIN DIGITAL ME ACTIVATION -->\n')
            marker = Path(td) / 'ran'
            stub = self._stub_pack(td, f'open({str(marker)!r}, "w").write("x")\n')
            off = self.run_hook(
                root, 'prompt', {'session_id': 's-off', 'turn_id': 't-off', 'prompt': '分析项目进度'},
                Path(td) / 'audit', {'DIGITAL_ME_HOOK_RECALL': 'off', 'DIGITAL_ME_CONTEXT_PACK': str(stub)},
            )
            self.assertNotIn('Lightweight', self._context(off))
            simple = self.run_hook(
                root, 'prompt', {'session_id': 's-off', 'turn_id': 't-simple', 'prompt': '翻译 hello'},
                Path(td) / 'audit', {'DIGITAL_ME_HOOK_RECALL': 'on', 'DIGITAL_ME_CONTEXT_PACK': str(stub)},
            )
            self.assertEqual(simple.stdout, '')
            self.assertFalse(marker.exists())

if __name__ == '__main__': unittest.main()
