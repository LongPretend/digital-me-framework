"""An active native task must prevent config rollback or service restart."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('deploy',Path(__file__).with_name('ov-v05-deploy.py'))
deploy=importlib.util.module_from_spec(spec);spec.loader.exec_module(deploy)

class Tests(unittest.TestCase):
    def test_busy_task_does_not_restore_or_restart_server(self):
        with tempfile.TemporaryDirectory(dir='/private/tmp') as directory:
            marker=Path(directory)/'mode.json';marker.write_text(json.dumps({'mode':'v05'}))
            with patch.object(deploy,'MARKER',marker),patch.object(deploy,'stop') as stop,patch.object(deploy,'start') as start,patch.object(deploy,'loaded',return_value=False),patch.object(deploy,'native_idle',side_effect=RuntimeError('native_task_active')),patch.object(deploy,'_restore_native_files') as restore:
                with self.assertRaisesRegex(RuntimeError,'native_task_active'):deploy.restore_native()
                stop.assert_called_once_with(deploy.CONTROLLER)
                start.assert_called_once_with(deploy.CONTROLLER)
                restore.assert_not_called()

if __name__=='__main__':unittest.main(verbosity=2)
