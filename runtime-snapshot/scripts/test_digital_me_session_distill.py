#!/usr/bin/env python3
import importlib.util
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

AUDIT_PATH = Path(__file__).with_name('digital_me_recall_audit.py')
AUDIT_SPEC = importlib.util.spec_from_file_location('audit_for_distill', AUDIT_PATH)
AUDIT = importlib.util.module_from_spec(AUDIT_SPEC)
sys.modules['audit_for_distill'] = AUDIT
sys.modules['digital_me_recall_audit'] = AUDIT
AUDIT_SPEC.loader.exec_module(AUDIT)
DISTILL_PATH = Path(__file__).with_name('digital-me-session-distill.py')
DISTILL_SPEC = importlib.util.spec_from_file_location('distill_under_test', DISTILL_PATH)
DISTILL = importlib.util.module_from_spec(DISTILL_SPEC)
sys.modules['distill_under_test'] = DISTILL
DISTILL_SPEC.loader.exec_module(DISTILL)

class Args:
    def __init__(self, **kwargs):
        self.thread_id = kwargs.pop('thread_id')
        self.turn_id = kwargs.pop('turn_id')
        self.project = kwargs.pop('project', 'P')
        self.topic = kwargs.pop('topic', 'T')
        self.target = kwargs.pop('target', 'context.md')
        self.evidence = kwargs.pop('evidence', 'evidence')
        self.source = kwargs.pop('source', None)
        self.outcome = kwargs.pop('outcome', None)
        self.material = kwargs.pop('material', False)
        self.operator_confirmed = kwargs.pop('operator_confirmed', False)
        self.temporary = kwargs.pop('temporary', False)
        self.canonical_covered = kwargs.pop('canonical_covered', False)
        if kwargs: raise TypeError(kwargs)

class SessionDistillBehaviorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        AUDIT.ROOT = root / 'audit'; AUDIT.DB = AUDIT.ROOT / 'recall-audit.sqlite3'
        DISTILL.ROOT = root / 'workspace'; DISTILL.ROOT.mkdir(parents=True)
        self.sync = mock.patch.object(DISTILL.subprocess, 'run', return_value=type('R', (), {'returncode': 0, 'stdout': '', 'stderr': ''})())
        self.sync.start()

    def tearDown(self):
        self.sync.stop(); self.tmp.cleanup()

    def record(self, args):
        with mock.patch.object(DISTILL.subprocess, 'run', return_value=type('R', (), {'returncode': 0, 'stdout': '', 'stderr': ''})()):
            DISTILL.record(args)

    def proposal_rows(self):
        cx = AUDIT.connect()
        try: return cx.execute('select * from proposals').fetchall()
        finally: cx.close()

    def distill_rows(self):
        cx = AUDIT.connect()
        try: return cx.execute('select * from distillations order by created_at').fetchall()
        finally: cx.close()

    def test_no_change_deferred_and_implemented_artifact_are_receipt_only(self):
        for index, outcome in enumerate(('no_change', 'deferred', 'implemented_artifact'), 1):
            self.record(Args(thread_id='s', turn_id=f't-{index}', outcome=outcome, evidence=''))
        self.assertEqual(len(self.proposal_rows()), 0)
        self.assertEqual([row['outcome'] for row in self.distill_rows()], ['no_change', 'deferred', 'implemented_artifact'])
        for row in self.distill_rows(): self.assertIsNone(row['proposal_path'])

    def test_same_source_candidate_update_and_independent_source_promotion(self):
        self.record(Args(thread_id='s1', turn_id='t1', source='same'))
        self.record(Args(thread_id='s1', turn_id='t2', source='same', evidence='updated'))
        row = self.proposal_rows()[0]
        self.assertEqual(row['stage'], 'observed'); self.assertEqual(row['source_count'], 1)
        self.assertEqual([r['outcome'] for r in self.distill_rows()], ['candidate_created', 'candidate_updated'])
        self.record(Args(thread_id='s2', turn_id='t3', source='independent', evidence='independent'))
        row = self.proposal_rows()[0]
        self.assertEqual(row['stage'], 'pending'); self.assertEqual(row['source_count'], 2)
        self.assertEqual(self.distill_rows()[-1]['outcome'], 'pending_updated')

    def test_pending_never_downgrades(self):
        self.record(Args(thread_id='s1', turn_id='t1', source='a'))
        self.record(Args(thread_id='s2', turn_id='t2', source='b'))
        self.record(Args(thread_id='s3', turn_id='t3', source='a', outcome='candidate_updated'))
        self.assertEqual(self.proposal_rows()[0]['stage'], 'pending')
        self.assertEqual(self.distill_rows()[-1]['outcome'], 'pending_updated')
        cx=AUDIT.connect()
        try:
            payload=DISTILL.verify_data(cx,'s3','t3')
        finally: cx.close()
        self.assertTrue(payload['valid']); self.assertTrue(payload['stage_consistent'])

    def test_broken_artifact_verify_is_invalid(self):
        self.record(Args(thread_id='s1', turn_id='t1', source='a'))
        row = self.distill_rows()[0]; path = Path(row['proposal_path']); self.assertTrue(path.is_file()); path.unlink()
        cx = AUDIT.connect()
        try:
            payload = DISTILL.verify_data(cx, 's1', 't1')
        finally:
            cx.close()
        self.assertFalse(payload['valid']); self.assertFalse(payload['artifact_exists']); self.assertTrue(payload['db_link'])

    def test_display_mapping_covers_all_outcomes(self):
        self.assertEqual(DISTILL.display_line('no_change'), 'Digital Me 更新建议：无新增')
        self.assertEqual(
            DISTILL.display_line('candidate_created', '/tmp/candidate.md'),
            'Digital Me 更新建议：candidate - candidate.md',
        )
        self.assertEqual(
            DISTILL.display_line('pending_updated', '/tmp/pending.md'),
            'Digital Me 更新建议：pending - pending.md',
        )
        self.assertEqual(
            DISTILL.display_line('implemented_artifact'),
            'Digital Me 更新建议：implemented',
        )
        self.assertEqual(DISTILL.display_line('deferred'), 'Digital Me 更新建议：deferred')

    def test_record_and_query_use_active_hook_turn_and_preserve_explicit_turn_id(self):
        AUDIT.register_turn(
            str(DISTILL.ROOT),
            'active-task',
            'active prompt',
            False,
            thread_id='session',
            turn_id='active-turn',
            source='hook',
        )
        self.record(Args(thread_id='session', turn_id=None, outcome='no_change', evidence=''))
        self.assertEqual(self.distill_rows()[0]['turn_id'], 'active-turn')

        output = io.StringIO()
        with mock.patch.object(
            sys, 'argv', ['digital-me-session-distill.py', 'verify', '--thread-id', 'session']
        ), contextlib.redirect_stdout(output):
            self.assertEqual(DISTILL.main(), 0)
        self.assertEqual(json.loads(output.getvalue())['turn_id'], 'active-turn')

        self.record(
            Args(thread_id='session', turn_id='explicit-turn', outcome='no_change', evidence='')
        )
        output = io.StringIO()
        with mock.patch.object(
            sys,
            'argv',
            [
                'digital-me-session-distill.py',
                'verify',
                '--thread-id',
                'session',
                '--turn-id',
                'explicit-turn',
            ],
        ), contextlib.redirect_stdout(output):
            self.assertEqual(DISTILL.main(), 0)
        self.assertEqual(json.loads(output.getvalue())['turn_id'], 'explicit-turn')

if __name__ == '__main__': unittest.main()
