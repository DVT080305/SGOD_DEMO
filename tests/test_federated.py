"""Fail-closed FedAvg checks with real Flower records and weighted aggregation."""
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
import numpy as np
import torch
from flwr.app import ArrayRecord, ConfigRecord, Error, Message, MetricRecord, RecordDict
from flwr.supercore.task_identity import TaskIdentity
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"src"))
from sgod.federated.strategy import StrictFedAvg
from sgod.federated.common import state_digest, load_data, sha256, write_json, validate_state
from sgod.federated.launch import check_mounts
from sgod.preprocessing.features import FEATURE_NAMES


class AggregationTests(unittest.TestCase):
    def setUp(self):
        TaskIdentity.run_id, TaskIdentity.task_id, TaskIdentity.node_id = 1, 1, 0
        self.strategy = StrictFedAvg({1:1,2:2,3:3}, connection_timeout=0)
        self.initial = {"weight":torch.tensor([0.0])}
        self.requests = self.strategy.configure_train(
            1, ArrayRecord(self.initial), ConfigRecord(),
            SimpleNamespace(get_node_ids=lambda:[10,20,30]))
        self.requests = sorted(self.requests,key=lambda message:message.metadata.dst_node_id)

    def replies(self, override=None):
        replies = []
        for cid, request in enumerate(self.requests,1):
            state = {"weight":torch.tensor([float(cid*10)])}
            payload = {
                "arrays":ArrayRecord(state),
                "metrics":MetricRecord({"num-examples":cid, "train-loss":1.0,
                                       "train-objective-loss":2.0, "train-seconds":3.0}),
                "audit":ConfigRecord({"client-id":cid, "round":1,
                    "input-hash":state_digest(self.initial), "output-hash":state_digest(state)})}
            if override:
                override(cid, payload)
            TaskIdentity.node_id = request.metadata.dst_node_id
            replies.append(Message(content=RecordDict(payload), reply_to=request))
        TaskIdentity.node_id = 0
        return replies

    def test_weighted_fedavg_is_not_uniform_average(self):
        arrays, metrics = self.strategy.aggregate_train(1, self.replies())
        result = arrays.to_torch_state_dict()["weight"].item()
        self.assertAlmostEqual(result, (10+40+90)/6, places=5)
        self.assertNotAlmostEqual(result, 20.0)
        audit = self.strategy.round_audits[1]
        self.assertEqual(audit["total_sequences"],6)
        self.assertTrue(audit["aggregation_verified"])
        self.assertEqual(audit["upload_tensor_payload_bytes"],12)

    def test_missing_client_aborts(self):
        with self.assertRaisesRegex(ValueError,"three successful"):
            self.strategy.aggregate_train(1,self.replies()[:2])

    def test_error_reply_aborts(self):
        replies = self.replies()
        TaskIdentity.node_id = self.requests[2].metadata.dst_node_id
        replies[2] = Message(error=Error(code=1,reason="failed"), reply_to=self.requests[2])
        with self.assertRaisesRegex(ValueError,"three successful"):
            self.strategy.aggregate_train(1,replies)

    def test_duplicate_client_id_aborts(self):
        def override(cid,payload):
            if cid == 3:
                payload["audit"]["client-id"] = 2
        with self.assertRaisesRegex(ValueError,"Duplicate"):
            self.strategy.aggregate_train(1,self.replies(override))

    def test_forged_sample_count_aborts(self):
        def override(cid,payload):
            if cid == 1:
                payload["metrics"]["num-examples"] = 9999
        with self.assertRaisesRegex(ValueError,"sample count"):
            self.strategy.aggregate_train(1,self.replies(override))

    def test_stale_round_aborts(self):
        with self.assertRaisesRegex(ValueError,"Stale round"):
            self.strategy.aggregate_train(2,self.replies())

    def test_incorrect_global_input_aborts(self):
        def override(cid,payload):
            payload["audit"]["input-hash"] = "wrong"
        with self.assertRaisesRegex(ValueError,"incorrect input"):
            self.strategy.aggregate_train(1,self.replies(override))

    def test_nan_update_aborts(self):
        def override(cid,payload):
            payload["arrays"] = ArrayRecord({"weight":torch.tensor([float("nan")])})
        with self.assertRaisesRegex(ValueError,"Non-finite"):
            self.strategy.aggregate_train(1,self.replies(override))

    def test_wrong_model_shape_aborts(self):
        def override(cid,payload):
            payload["arrays"] = ArrayRecord({"weight":torch.tensor([1.,2.])})
        with self.assertRaisesRegex(ValueError,"schema"):
            self.strategy.aggregate_train(1,self.replies(override))

    def test_unchanged_update_aborts(self):
        def override(cid,payload):
            payload["arrays"] = ArrayRecord(self.initial)
            payload["audit"]["output-hash"] = state_digest(self.initial)
        with self.assertRaisesRegex(ValueError,"unchanged weights"):
            self.strategy.aggregate_train(1,self.replies(override))

    def test_unexpected_fourth_node_aborts_before_dispatch(self):
        with self.assertRaisesRegex(ValueError,"number of connected"):
            self.strategy.configure_train(1,ArrayRecord(self.initial),ConfigRecord(),
                SimpleNamespace(get_node_ids=lambda:[10,20,30,40]))

    def test_wait_for_missing_nodes_is_bounded(self):
        with self.assertRaises(TimeoutError):
            self.strategy.configure_train(1,ArrayRecord(self.initial),ConfigRecord(),
                SimpleNamespace(get_node_ids=lambda:[10,20]))


class RoleDataTests(unittest.TestCase):
    def test_local_dataset_hash_and_label_counts_are_verified(self):
        with tempfile.TemporaryDirectory(prefix="sgod_fl_test_") as temporary:
            directory = Path(temporary)
            x = np.zeros((640,24),dtype=np.float32)
            y = np.zeros(640,dtype=np.int64)
            ends = np.arange(63,640,64,dtype=np.int64)
            y[ends] = np.arange(10)%5
            names = ["Normal","DoS","Fuzzy","Gear","RPM"]
            metadata = dict(window_size=64,feature_names=list(FEATURE_NAMES),scope="train_client",
                            label_mapping={name:i for i,name in enumerate(names)},sequence_count=10,
                            sequence_class_counts={name:2 for name in names})
            write_json(directory/"dataset.json",metadata)
            for name,value in (("X.npy",x),("y.npy",y),("sequence_ends.npy",ends)):
                np.save(directory/name,value)
            cfg = dict(dataset_directory=str(directory),dataset_metadata=metadata,class_names=names,
                       artifacts={p.name:{"sha256":sha256(p),"size_bytes":p.stat().st_size}
                                  for p in directory.iterdir()})
            self.assertEqual(len(load_data(cfg)),10)
            with (directory/"X.npy").open("ab") as stream:
                stream.write(b"altered")
            with self.assertRaisesRegex(ValueError,"integrity"):
                load_data(cfg)

    def test_model_hash_is_order_independent_and_schema_checked(self):
        state = {"a":torch.tensor([1.]),"b":torch.tensor([2.])}
        self.assertEqual(state_digest(state),state_digest(dict(reversed(list(state.items())))))
        with self.assertRaisesRegex(ValueError,"keys"):
            validate_state({"other":torch.tensor([1.])},state)


class EvaluationProcessTests(unittest.TestCase):
    def test_child_evaluation_matches_direct_engine(self):
        import json
        import os
        import subprocess
        from sgod.models.cnn_1d import CANConv1D
        from sgod.training.engine import seed_everything, make_loader, run_epoch
        with tempfile.TemporaryDirectory(prefix="sgod_eval_job_test_") as temporary:
            directory = Path(temporary)
            names = ["Normal","DoS","Fuzzy","Gear","RPM"]
            x = np.random.default_rng(8).normal(size=(640,24)).astype(np.float32)
            y = np.zeros(640,dtype=np.int64)
            ends = np.arange(63,640,64,dtype=np.int64)
            y[ends] = np.arange(10)%5
            metadata = dict(window_size=64,feature_names=list(FEATURE_NAMES),scope="validation",
                            label_mapping={name:i for i,name in enumerate(names)},sequence_count=10,
                            sequence_class_counts={name:2 for name in names})
            write_json(directory/"dataset.json",metadata)
            for name,value in (("X.npy",x),("y.npy",y),("sequence_ends.npy",ends)):
                np.save(directory/name,value)
            config = dict(role="server",dataset_directory=str(directory),dataset_metadata=metadata,
                          class_names=names,class_weights=[1.]*5,seed=2026,batch_size=4,threads=2,
                          artifacts={p.name:{"sha256":sha256(p),"size_bytes":p.stat().st_size}
                                     for p in directory.iterdir()})
            write_json(directory/"node.json",config)
            seed_everything(2026,2)
            model = CANConv1D()
            torch.save(model.state_dict(),directory/"weights.pt")
            expected = run_epoch(model,make_loader(load_data(config),4,False,2026),
                                 "cpu",torch.ones(5),names)
            env = dict(os.environ,PYTHONPATH=str(ROOT/"src"),
                       SGOD_NODE_CONFIG=str(directory/"node.json"))
            process = subprocess.run(
                [sys.executable,"-m","sgod.federated.evaluate_job","--weights",str(directory/"weights.pt"),
                 "--output",str(directory/"metrics.json")],
                env=env,capture_output=True,timeout=90)
            self.assertEqual(process.returncode,0,process.stderr.decode(errors="replace"))
            actual = json.loads((directory/"metrics.json").read_text())
            self.assertEqual(actual["confusion_matrix"],expected["confusion_matrix"])
            self.assertAlmostEqual(actual["objective_loss"],expected["objective_loss"],places=7)


if __name__ == "__main__":
    unittest.main()
