import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('router',Path(__file__).with_name('ov_v05_router.py'))
router=importlib.util.module_from_spec(spec);spec.loader.exec_module(router)

class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir='/private/tmp');self.root=Path(self.temp.name)
        self.parent='viking://resources/digital-me/v2/context/runs/test';self.uri=self.parent+'/summary.md'
        (self.root/'materials-semantic-state.json').write_text(json.dumps({'items':{'run':{'status':'completed','verified':True,'reindex_uri':self.parent,'sha256':'sha','sibling_hashes':{self.uri:'sha'}}}}))
        self.state={'items':{'runs/test/summary.md':{'status':'active','content_uri':self.uri,'sha256':'sha'}}}
        self.p=patch.object(router,'NEW',self.root);self.p.start();self.mode=patch.object(router,'mode',return_value='v05');self.mode.start()
    def tearDown(self):self.p.stop();self.mode.stop();self.temp.cleanup()
    def test_verified_single_file_directory_resolves_canonical(self):
        self.assertEqual(router.native_parent_mappings(self.state)[self.parent],'runs/test/summary.md')
    def test_added_sibling_makes_parent_ambiguous(self):
        self.state['items']['other']={'status':'active','content_uri':self.parent+'/other.md','sha256':'other'}
        self.assertEqual(router.native_parent_mappings(self.state),{})
    def test_changed_source_does_not_use_stale_summary_mapping(self):
        self.state['items']['runs/test/summary.md']['sha256']='changed'
        self.assertEqual(router.native_parent_mappings(self.state),{})
    def test_legacy_mode_ignores_v05_receipts(self):
        with patch.object(router,'mode',return_value='legacy'):self.assertEqual(router.native_parent_mappings(self.state),{})

if __name__=='__main__':unittest.main(verbosity=2)
