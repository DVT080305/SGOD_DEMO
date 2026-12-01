"""Orchestrator tests: capture exact output markers and stop on failed steps."""
from pathlib import Path
import importlib.util,tempfile,unittest,os
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("p1_rebuild",ROOT/"scripts/rebuild_phase1.py")
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

class FakeProcess:
    def __init__(self,lines,code):
        self.stdout=iter(lines);self.code=code
    def __enter__(self):return self
    def __exit__(self,*args):return False
    def wait(self):return self.code

class RebuildTests(unittest.TestCase):
    def test_collects_markers_but_not_other_output(self):
        with patch.object(module.subprocess,"Popen",return_value=FakeProcess(
            ["progress\n","MANIFEST C:/some path/manifest.json\n","REPORT C:/report.json\n"],0
        )):
            found=module.run_step(["python","-B","script.py"])
        self.assertEqual(found,{"MANIFEST":"C:/some path/manifest.json","REPORT":"C:/report.json"})

    def test_nonzero_exit_aborts_pipeline(self):
        with patch.object(module.subprocess,"Popen",return_value=FakeProcess(["failed\n"],2)):
            with self.assertRaisesRegex(RuntimeError,"exit code 2"):
                module.run_step(["python","-B","script.py"])

    def test_missing_or_external_marker_is_rejected(self):
        with self.assertRaisesRegex(ValueError,"did not publish"):
            module.marker_path({},"REPORT")
        fd,name=tempfile.mkstemp(prefix="outside_phase1_");os.close(fd);temp=Path(name)
        with self.assertRaisesRegex(ValueError,"outside this project"):
            module.marker_path({"REPORT":str(temp)},"REPORT")

if __name__=="__main__":
    unittest.main()
