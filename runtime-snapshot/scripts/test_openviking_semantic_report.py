import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('report', Path(__file__).with_name('openviking-semantic-report.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class ReportTest(unittest.TestCase):
    def test_verified_artifact(self):
        x = {'status': 'processed', 'acceptance': {'semantic_artifact_verified': True, 'semantic_generated': 1, 'semantic_sha256': 'abc'}}
        self.assertIn('成功 1，失败 0', m.batch_lines({'results': [x]}))

    def test_completed_alone_not_success(self):
        self.assertIn('成功 0，失败 0，未验收 1', m.batch_lines({'results': [{'status': 'processed', 'acceptance': {'task_status': 'completed'}}]}))

    def test_failure(self):
        self.assertIn('失败 1', m.batch_lines({'results': [{'status': 'failed'}]}))

    def test_no_work_and_dry_run(self):
        self.assertIn('无已验收摘要', m.batch_lines({'reason': 'not_run'}))
        self.assertIn('未执行真实摘要', m.batch_lines({'dry_run': True}))

    def test_missing_data_is_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIn('不可用', m.current_report(Path(d)/'absent', Path(d)))

    def test_real_run_selected_over_newer_dry_run(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root/'ledger').write_text(json.dumps({'candidates': [{'status': 'pending'}, {'status': 'failed'}]}))
            for date, mode in [('2026-09-09', 'scheduled-drain'), ('2026-09-10', 'dry-run')]:
                folder = root/f'{date}-openviking-semantic-maintenance'
                folder.mkdir()
                (folder/'summary.md').write_text(f'模式：{mode}\n- Semantic refresh candidate result：{{"reason":"not_run"}}。')
            text = m.current_report(root/'ledger', root)
            self.assertIn('2026-09-09', text)
            self.assertNotIn('2026-09-10', text)
            self.assertIn('待处理 1；历史失败记录 1', text)
            self.assertIn('候选分层：自动待处理 0，待批准 0，已批准待处理 0', text)


if __name__ == '__main__':
    unittest.main()
