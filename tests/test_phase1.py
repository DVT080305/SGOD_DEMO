"""Stage-one causal feature, scaler, sequence, partition and full synthetic integration tests."""
from pathlib import Path
import csv, importlib.util, json, shutil, sys, tempfile, unittest
import numpy as np
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from sgod.preprocessing.features import FEATURE_NAMES, STANDARDIZE, Moments, causal_features, transform
from sgod.preprocessing.phase1 import (
    assign_clients, build_phase1, verify_phase1, sequence_ends, cluster_coverage,
)
from sgod.preprocessing.interim import HEADER, LABELS, file_sha256
spec=importlib.util.spec_from_file_location("phase1_temporal", ROOT/"scripts/analyze_temporal_distribution.py")
temporal=importlib.util.module_from_spec(spec);spec.loader.exec_module(temporal)

class FeatureTests(unittest.TestCase):
    def test_counts_delta_bits_and_prefix_causality(self):
        t=np.array([0,30_000,70_000,100_000,160_000,400_000],dtype=np.int64)
        ids=np.array([1,2,1,1,2,1]);dlc=np.full(6,8);data=np.arange(48).reshape(6,8)
        x=causal_features(t,ids,dlc,data)
        self.assertEqual(x.shape,(6,24))
        self.assertEqual(x[:,21].tolist(),[1,2,3,4,3,1])
        self.assertEqual(x[:,22].tolist(),[1,1,2,3,1,1])
        self.assertEqual(x[:,20].tolist(),[0,30,40,30,60,100])
        self.assertEqual(x[:,23].tolist(),[100,100,70,30,100,100])
        self.assertTrue(np.array_equal(x[:4],causal_features(t[:4],ids[:4],dlc[:4],data[:4])))
        for i in range(len(t)):
            self.assertEqual(int(sum(x[i,b]*(1<<b) for b in range(11))),ids[i])

    def test_mergeable_scaler_matches_direct_train_statistics(self):
        rng=np.random.default_rng(7)
        x=rng.normal(size=(200,24)).astype(np.float32)
        x[:,:11]=(x[:,:11]>0).astype(np.float32)
        m1,m2=Moments(),Moments()
        m1.update(x[:70]);m2.update(x[70:])
        m1.merge(m2.n,m2.mean,m2.m2)
        scaler=m1.scaler()
        self.assertTrue(np.allclose(scaler["observed_train_mean"],x.mean(axis=0,dtype=np.float64)))
        self.assertTrue(np.allclose(scaler["observed_train_variance"],x.var(axis=0,dtype=np.float64)))
        z=transform(x,scaler)
        self.assertTrue(np.array_equal(z[:,:11],x[:,:11]))
        self.assertLess(float(np.max(np.abs(z[:,11:].mean(axis=0)))),1e-6)
        old=json.dumps(scaler,sort_keys=True)
        transform(x*1000+42,scaler)
        self.assertEqual(old,json.dumps(scaler,sort_keys=True))

    def test_sequence_context_warmup_and_long_gap_filter(self):
        us=np.arange(300,dtype=np.int64)*1000
        ends,_=sequence_ends(us,64,32,100,250)
        self.assertTrue(np.all(us[ends-63]>=100_000))
        self.assertEqual(ends.tolist(),[163,195,227,259,291])
        us[150:]+=300_000
        shorter,_=sequence_ends(us,64,32,100,250)
        self.assertNotIn(163,shorter)
        self.assertIn(227,shorter)

    def test_temporal_block_assignment_is_deterministic_and_balanced(self):
        blocks=[]
        for cls in range(1,5):
            for i in range(3):
                cc=[90,0,0,0,0];cc[cls]=10
                blocks.append({"frame_count":100,"class_counts":cc})
        copy=json.loads(json.dumps(blocks))
        c=assign_clients(blocks,3,2026)
        assign_clients(copy,3,2026)
        self.assertTrue(np.all(c>0))
        self.assertEqual([b["client_id"] for b in blocks],[b["client_id"] for b in copy])

class FullPipelineTest(unittest.TestCase):
    def test_complete_synthetic_pipeline_and_verifier(self):
        root=Path(tempfile.mkdtemp(prefix="sgod_phase1_test_")).resolve()
        for name in ("data/raw","data/interim/input","data/processed","data/clients",
                     "data/scalers","data/manifests","reports/data_quality","configs"):
            (root/name).mkdir(parents=True)
        interim={"status":"verified","label_mapping":LABELS,"recordings":[],"raw_file_sha256":{}}
        proposal={"parameters":{"guard_seconds_each_side_of_boundary":0.5},
                  "recording_intervals":[],"aggregate_counts":{}}
        candidates=[]
        for code,cls in enumerate((1,2,3,4,0)):
            rng=np.random.default_rng(200+code)
            n=20_001;t=1000.0+code*1000+np.arange(n)/1000
            local=np.arange(n)/1000
            y=np.zeros(n,dtype=np.int64)
            if cls:
                for a,b in ((1,2),(5,6),(10,11),(15,16),(18,19)):
                    y[(local>=a)&(local<=b)]=cls
            payload=rng.integers(0,256,size=(n,8))
            filename=f"source_{code}.csv"
            (root/"data/raw"/filename).write_text("synthetic fixture source\n")
            interim["raw_file_sha256"][filename]=file_sha256(root/"data/raw"/filename)
            recording={"recording_id":f"recording_{code}","source_file":filename,
                       "source_start_line_1based":1,"source_end_line_1based_inclusive":n,
                       "frame_count":n,"class_counts":np.bincount(y,minlength=5).tolist()}
            path=root/"data/interim/input"/(recording["recording_id"]+".csv")
            with path.open("x",encoding="utf-8",newline="") as f:
                w=csv.writer(f,lineterminator="\n");w.writerow(HEADER)
                for i in range(n):
                    w.writerow([t[i],1+i%31,8,*payload[i],"T" if y[i] else "R",
                                int(y[i]),filename,i+1,recording["recording_id"]])
            recording["path"]=path.relative_to(root).as_posix()
            recording["sha256"]=file_sha256(path)
            interim["recordings"].append(recording)
            _,_,_,result=temporal.analyze_arrays(recording,t,y,guard=0.5,max_shift_fraction=0.1)
            candidate=result["proposed_normal_gap_boundaries_with_guard"]
            candidates.append(candidate);proposal["recording_intervals"].append(candidate)
        proposal["aggregate_counts"]=temporal.aggregate_candidate(candidates)
        input_path=root/"data/manifests/interim.json"
        input_path.write_text(json.dumps(interim),encoding="utf-8")
        proposal["input_manifest_sha256"]=file_sha256(input_path)
        proposal_path=root/"reports/data_quality/proposal.json"
        proposal_path.write_text(json.dumps(proposal),encoding="utf-8")
        cfg=json.loads((ROOT/"configs/phase1.json").read_text())
        cfg.update(input_manifest="data/manifests/interim.json",
                   split_proposal="reports/data_quality/proposal.json",
                   guard_seconds_each_side=0.5,train_block_seconds=3,
                   minimum_sequences_per_class=1)
        config_path=root/"configs/test.json";config_path.write_text(json.dumps(cfg))
        manifest=build_phase1(root,config_path,run_id="synthetic_phase1")
        self.assertEqual(manifest["feature_count"],24)
        self.assertTrue(all(manifest["acceptance"]["checks"].values()))
        self.assertEqual(sum(x["inferred_clusters"] for x in manifest["attack_cluster_coverage"].values()),20)
        self.assertEqual(verify_phase1(root,root/"data/manifests/synthetic_phase1.json")["status"],"passed")
        # A deliberately modified processed value must be rejected by artifact hashes.
        path=root/"data/processed/synthetic_phase1/train/X.npy"
        x=np.load(path,mmap_mode="r+");x[0,0]=1-x[0,0];x.flush();del x
        with self.assertRaisesRegex(ValueError,"Artifact hash mismatch"):
            verify_phase1(root,root/"data/manifests/synthetic_phase1.json")

if __name__=="__main__":
    unittest.main()
