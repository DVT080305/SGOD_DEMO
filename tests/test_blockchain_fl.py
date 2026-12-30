"""Behavioral tests for commitment checks before the actual Flower aggregator."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sys
import unittest
import torch
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from eth_account import Account
from sgod.blockchain.coordinator import (proof_payload, sign_proof, check_signature, schema_digest,
                                         Coordinator, canonical)
from sgod.federated.strategy import StrictFedAvg
from flwr.serverapp.strategy import FedAvg

class SignatureTests(unittest.TestCase):
    def setUp(self):
        self.account = Account.create()
        self.deployment = dict(chain_id=20261126,contract_address="0x"+"12"*20,
                               run_key="34"*32,schema_hash="56"*32)
        self.payload = proof_payload(self.deployment,1,1,123,"78"*32,"90"*32,107800,"0x"+"ab"*32)
        self.signature = sign_proof(self.account,self.payload)

    def test_valid_proof(self):
        check_signature(self.payload,self.signature,self.account.address)

    def test_identity_substitution_rejected(self):
        with self.assertRaises(ValueError):
            check_signature(self.payload,self.signature,Account.create().address)

    def test_all_replay_domains_are_bound(self):
        for field in ("chain_id","contract","run_key","schema_hash","client_id","round","node_id",
                      "input_hash","output_hash","num_examples","transaction_hash"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                changed = dict(self.payload)
                changed[field] = str(changed[field])+"1"
                check_signature(changed,self.signature,self.account.address)

    def test_schema_binds_features_order_dtype_and_shape(self):
        state = dict(weight=torch.ones(2))
        original = schema_digest(state,dict(feature_names=["a","b"]))
        self.assertNotEqual(original,schema_digest(state,dict(feature_names=["b","a"])))
        self.assertNotEqual(original,schema_digest(dict(weight=torch.ones(3)),dict(feature_names=["a","b"])))
        self.assertNotEqual(original,schema_digest(dict(weight=torch.ones(2,dtype=torch.float64)),
                                                  dict(feature_names=["a","b"])))

class AggregationGateTests(unittest.TestCase):
    def setUp(self):
        from test_federated import AggregationTests
        self.helper = AggregationTests()
        self.helper.setUp()
        self.strategy = self.helper.strategy
        self.events = []
        self.ledger = SimpleNamespace(open_round=lambda *args:self.events.append("open"),
            verify=lambda *args:self.events.append("verify") or {},
            finalize=lambda *args:self.events.append("finalize"),
            abort=lambda *args:self.events.append("abort"),aggregation_started=False)
        self.strategy.ledger = self.ledger

    def test_three_verifications_precede_aggregation_and_finalization(self):
        original = FedAvg.aggregate_train
        def aggregate(*args):
            self.events.append("aggregate")
            self.assertTrue(self.ledger.aggregation_started)
            return original(*args)
        with patch.object(FedAvg,"aggregate_train",aggregate):
            self.strategy.aggregate_train(1,self.helper.replies())
        self.assertEqual(self.events,["verify","verify","verify","aggregate","finalize"])

    def test_invalid_commitment_never_calls_aggregator(self):
        def invalid(*args):
            raise ValueError("immutable commitment mismatch")
        self.ledger.verify = invalid
        with patch.object(FedAvg,"aggregate_train") as aggregate:
            with self.assertRaisesRegex(ValueError,"commitment"):
                self.strategy.aggregate_train(1,self.helper.replies())
            aggregate.assert_not_called()
        self.assertFalse(self.ledger.aggregation_started)
        self.assertEqual(self.events,["abort"])

    def test_ledger_unavailable_never_calls_aggregator(self):
        self.ledger.verify = lambda *args: (_ for _ in ()).throw(TimeoutError("RPC unavailable"))
        with patch.object(FedAvg,"aggregate_train") as aggregate:
            with self.assertRaises(TimeoutError):
                self.strategy.aggregate_train(1,self.helper.replies())
            aggregate.assert_not_called()

    def test_failed_finalization_never_publishes_round_audit(self):
        self.ledger.finalize = lambda *args: (_ for _ in ()).throw(TimeoutError("finalize unavailable"))
        with self.assertRaises(TimeoutError):
            self.strategy.aggregate_train(1,self.helper.replies())
        self.assertTrue(self.ledger.aggregation_started)
        self.assertEqual(self.strategy.round_audits,{})

    def test_missing_reply_cancels_before_aggregation(self):
        with patch.object(FedAvg,"aggregate_train") as aggregate:
            with self.assertRaises(ValueError):
                self.strategy.aggregate_train(1,self.helper.replies()[:2])
            aggregate.assert_not_called()
        self.assertEqual(self.events,["abort"])

    def test_guard_accepts_comparable_updates(self):
        self.strategy.update_norm_ratio = 10
        self.strategy.aggregate_train(1, self.helper.replies())
        evidence = self.strategy.round_audits[1]["update_guard"]
        self.assertEqual(evidence["status"], "passed")
        self.assertEqual(evidence["rejected_clients"], [])
        self.assertEqual(self.events, ["verify", "verify", "verify", "finalize"])

    def test_guard_rejects_large_committed_update_before_fedavg(self):
        from flwr.app import ArrayRecord
        from sgod.federated.common import state_digest, read_json
        import tempfile
        self.strategy.update_norm_ratio = 10
        with tempfile.TemporaryDirectory() as directory:
            self.strategy.guard_output = Path(directory)
            def poison(cid, payload):
                if cid == 1:
                    state = {"weight": torch.tensor([1000.0])}
                    payload["arrays"] = ArrayRecord(state)
                    payload["audit"]["output-hash"] = state_digest(state)
            with patch.object(FedAvg, "aggregate_train") as aggregate:
                with self.assertRaisesRegex(ValueError, "Suspicious update norm"):
                    self.strategy.aggregate_train(1, self.helper.replies(poison))
                aggregate.assert_not_called()
            evidence = read_json(Path(directory)/"update_guard_round_001.json")
            self.assertEqual(evidence["rejected_clients"], [1])
            self.assertEqual(self.events, ["verify", "verify", "verify", "abort"])
            self.assertFalse(self.ledger.aggregation_started)

class AbortTests(unittest.TestCase):
    def test_repeated_abort_preserves_confirmed_cancellation(self):
        import tempfile
        from sgod.federated.common import read_json
        with tempfile.TemporaryDirectory() as temporary:
            calls = []
            ledger = Coordinator.__new__(Coordinator)
            ledger.output = Path(temporary)
            ledger.active_round, ledger.aggregation_started = 1, False
            ledger.key = bytes(32)
            def transact(*args):
                calls.append(args)
                return {"transactionHash":"0x123"}
            ledger.gateway = SimpleNamespace(round=lambda n:(1 if not calls else 3,None,None),transact=transact)
            ledger.abort(ValueError("bad update"))
            before = read_json(ledger.output/"integrity_failure.json")
            ledger.abort(ValueError("server propagated error"))
            self.assertEqual(read_json(ledger.output/"integrity_failure.json"),before)
            self.assertTrue(before["cancellation_confirmed"])
            self.assertEqual(len(calls),1)

if __name__=="__main__":
    unittest.main()
