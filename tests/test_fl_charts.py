"""Chart generation validates and plots accepted FL results."""
from pathlib import Path
import importlib.util
import json
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("fl_charts",ROOT/"scripts/report_fl_charts.py")
charts=importlib.util.module_from_spec(spec)
spec.loader.exec_module(charts)

class ChartTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.run=self.root/"experiments"/"federated_full_example"
        (self.run/"server").mkdir(parents=True)
        self.write("acceptance.json",{"status":"passed","mode":"full","completed_rounds":2})
        self.write("server/history.json",[
            {"round":0,"validation":{"loss":2,"macro_f1":.1}},
            {"round":1,"validation":{"loss":1,"macro_f1":.5}},
            {"round":2,"validation":{"loss":.5,"macro_f1":.8}}])
        self.write("server/validation_metrics.json",{"samples":5,
            "confusion_matrix":[[int(i==j) for j in range(5)] for i in range(5)]})

    def write(self,name,value):
        (self.run/name).write_text(json.dumps(value),encoding="utf-8")

    def test_outputs_png_for_accepted_full_run(self):
        path=charts.export(self.run,self.root)
        for name in ("federated_training.png","federated_confusion_matrix.png"):
            self.assertTrue((path/name).read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

    def test_failed_run_is_rejected(self):
        self.write("acceptance.json",{"status":"failed","mode":"full","completed_rounds":2})
        with self.assertRaises(ValueError):
            charts.export(self.run,self.root)

    def test_incomplete_rounds_are_rejected(self):
        self.write("acceptance.json",{"status":"passed","mode":"full","completed_rounds":3})
        with self.assertRaises(ValueError):
            charts.export(self.run,self.root)

if __name__=="__main__":
    unittest.main()
