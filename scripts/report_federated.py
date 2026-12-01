"""Compare accepted baseline/FL runs and benchmark cached CPU model inference."""
from pathlib import Path
from datetime import datetime, timezone, timedelta
import argparse
import csv
import hashlib
import json
import os
import platform
import sys
import time
import numpy as np
import torch
import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from sgod.models.cnn_1d import CANConv1D
from sgod.training.baseline import load_manifest, load_split
from sgod.training.engine import seed_everything, stratified_indices
from sgod.federated.common import state_digest


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(4*1024*1024),b""):
            digest.update(chunk)
    return digest.hexdigest()


def write(path,value):
    Path(path).write_text(json.dumps(value,indent=2,allow_nan=False)+"\n",encoding="utf-8")


def verify_metrics(metrics):
    matrix=np.array(metrics["confusion_matrix"],dtype=np.int64)
    support,predicted=matrix.sum(1),matrix.sum(0)
    tp=matrix.diagonal()
    f1=np.divide(2*tp,support+predicted,out=np.zeros(5),where=support+predicted!=0)
    if (matrix.shape!=(5,5) or matrix.sum()!=metrics["samples"] or
        not np.isclose(tp.sum()/matrix.sum(),metrics["accuracy"],atol=1e-12,rtol=0) or
        not np.isclose(f1.mean(),metrics["macro_f1"],atol=1e-12,rtol=0)):
        raise ValueError("Saved confusion counts do not reproduce metrics")
    return matrix


def benchmark(root,run,baseline,manifest,iterations):
    if iterations<100:
        raise ValueError("Use at least 100 timed calls")
    seed_everything(2026,2)
    data,names,_=load_split(root,manifest,"validation")
    indices=stratified_indices(data,32,5,2026)
    np.save(run/"inference_validation_indices.npy",indices)
    pool=torch.from_numpy(np.stack([data[int(i)][0] for i in indices]))
    models={}
    initial_hash={}
    for name,path in (("baseline",baseline/"best.pt"),("federated",run/"server/best.pt")):
        checkpoint=torch.load(path,map_location="cpu",weights_only=True)
        model=CANConv1D(**checkpoint["model_config"])
        model.load_state_dict(checkpoint["model_state_dict"],strict=True)
        model.eval()
        models[name]=model
        initial_hash[name]=state_digest(model.state_dict())
    results={}
    with torch.inference_mode():
        for batch_size in (1,128):
            # Pair identical cached inputs and alternate which model runs first.
            for warm in range(50):
                x=pool[warm%len(pool):warm%len(pool)+1] if batch_size==1 else pool[:128]
                for model in models.values():
                    model(x)
            elapsed={name:[] for name in models}
            for index in range(iterations):
                x=pool[index%len(pool):index%len(pool)+1] if batch_size==1 else pool[:128]
                order=("baseline","federated") if index%2==0 else ("federated","baseline")
                for name in order:
                    started=time.perf_counter_ns()
                    models[name](x)
                    elapsed[name].append((time.perf_counter_ns()-started)/1e6)
            for name,values in elapsed.items():
                results[f"{name}_batch_{batch_size}"]=dict(
                    batch_size=batch_size,iterations=iterations,warmup_calls=50,
                    measurement_order="paired alternating model order",
                    mean_ms_per_batch=float(np.mean(values)),
                    median_ms_per_batch=float(np.median(values)),
                    p95_ms_per_batch=float(np.percentile(values,95)),
                    median_ms_per_sequence=float(np.median(values)/batch_size))
    assert all(state_digest(model.state_dict())==initial_hash[name] for name,model in models.items())
    result=dict(device="cpu",threads=2,logical_cpu_count=os.cpu_count(),
        platform=platform.platform(),python_version=platform.python_version(),
        torch_version=str(torch.__version__),numpy_version=str(np.__version__),
        input_shape_per_sequence=[64,24],validation_indices_file="inference_validation_indices.npy",
        models_unchanged=True,results=results,
        scope="Warm cached CPU logits inference only; excludes CAN acquisition, feature extraction, "
              "disk IO, argmax, serialization and network. Descriptive timings on this host, not deployment latency.")
    write(run/"cpu_inference_benchmark.json",result)
    return result


def export(run,iterations=500):
    run=Path(run).resolve()
    if not run.is_relative_to(ROOT/"experiments"):
        raise ValueError("Run must be inside experiments")
    accepted=read(run/"acceptance.json")
    config=read(run/"run.json")
    server=read(run/"server/acceptance.json")
    if accepted["status"]!="passed" or config["config"]["mode"]!="full":
        raise ValueError("Only an accepted full FL run can be compared")
    if any(sha(ROOT/name)!=digest for name,digest in config["source_sha256"].items()):
        raise ValueError("Run source/configuration changed")
    baseline=ROOT/config["baseline_run"]
    base_accept=read(baseline/"acceptance.json")
    base_provenance=read(baseline/"provenance.json")
    if base_accept["status"]!="passed" or base_accept["mode"]!="full":
        raise ValueError("Expected accepted full baseline")
    if config["config"]["phase1_sha256"]!=base_provenance["phase1_manifest_sha256"]:
        raise ValueError("Baseline/FL dataset versions differ")
    manifest=load_manifest(ROOT,config["config"]["phase1_manifest"],config["config"]["phase1_sha256"])
    base_history=read(baseline/"history.json")
    history=read(run/"server/history.json")
    trained=[row for row in history if row["round"]>0]
    if [row["round"] for row in trained]!=list(range(1,config["config"]["rounds"]+1)):
        raise ValueError("FL round history is incomplete")
    if len(trained)*config["config"]["local_epochs"]!=len(base_history):
        raise ValueError("Training pass budgets differ")
    for row in trained:
        audit=row["aggregation"]
        if not audit["aggregation_verified"] or audit["total_sequences"]!=base_provenance["train_samples"]:
            raise ValueError("FL did not use the same complete Train pool")
        for client in audit["clients"]:
            local=read(run/f"client_{client['client_id']}"/f"round_{row['round']:03d}.json")
            if (local["sequences"]!=client["sequences"] or
                local["input_state_sha256"]!=client["input_state_sha256"] or
                local["output_state_sha256"]!=client["output_state_sha256"]):
                raise ValueError("Client/server model audit mismatch")
    metrics=read(run/"server/validation_metrics.json")
    base_metrics=read(baseline/"validation_metrics.json")
    matrix=verify_metrics(metrics)
    verify_metrics(base_metrics)
    if sha(run/"server/best.pt")!=server["best_checkpoint_sha256"]:
        raise ValueError("FL checkpoint hash mismatch")
    if sha(baseline/"best.pt")!=base_metrics["checkpoint_sha256"]:
        raise ValueError("Baseline checkpoint hash mismatch")
    names=config["config"]["class_names"]
    if any(metrics["per_class"][name]["support"]!=base_metrics["per_class"][name]["support"] for name in names):
        raise ValueError("Validation class supports differ")
    with (run/"comparison.csv").open("w",newline="",encoding="utf-8") as stream:
        writer=csv.writer(stream)
        writer.writerow(["metric","baseline","federated","federated_minus_baseline_percentage_points"])
        for key in ("accuracy","macro_precision","macro_recall","macro_f1","weighted_f1"):
            writer.writerow([key,base_metrics[key],metrics[key],100*(metrics[key]-base_metrics[key])])
    with (run/"per_class_comparison.csv").open("w",newline="",encoding="utf-8") as stream:
        writer=csv.writer(stream)
        writer.writerow(["class","support","baseline_precision","baseline_recall","baseline_f1",
                         "fl_precision","fl_recall","fl_f1"])
        for name in names:
            b,f=base_metrics["per_class"][name],metrics["per_class"][name]
            writer.writerow([name,f["support"],b["precision"],b["recall"],b["f1"],f["precision"],f["recall"],f["f1"]])
    with (run/"round_metrics.csv").open("w",newline="",encoding="utf-8") as stream:
        writer=csv.writer(stream)
        writer.writerow(["round","validation_loss","validation_accuracy","validation_macro_f1",
                         "train_and_aggregation_seconds","tensor_payload_up_bytes","tensor_payload_down_bytes"])
        for row in trained:
            v,a=row["validation"],row["aggregation"]
            writer.writerow([row["round"],v["loss"],v["accuracy"],v["macro_f1"],
                             a["train_and_aggregation_seconds"],a["upload_tensor_payload_bytes"],
                             a["download_tensor_payload_bytes"]])
    figures=ROOT/"reports/figures"/run.name
    figures.mkdir(parents=True,exist_ok=True)
    fig,axes=plt.subplots(1,2,figsize=(12,4.5),layout="constrained")
    for rows,key,label,color in ((base_history,"epoch","Baseline","#D97706"),(trained,"round","FedAvg","#2563EB")):
        x=[row[key] for row in rows]
        axes[0].plot(x,[row["validation"]["loss"] for row in rows],"o-",label=label,color=color)
        axes[1].plot(x,[100*row["validation"]["macro_f1"] for row in rows],"o-",label=label,color=color)
    axes[0].set(title="Validation cross-entropy",ylabel="Unweighted loss")
    axes[1].set(title="Validation Macro F1",ylabel="Macro F1 (%)")
    for ax in axes:
        ax.set_xlabel("Train data passes (baseline epoch / FL round)")
        ax.set_xticks(range(1,len(trained)+1))
        ax.grid(alpha=.2)
        ax.legend()
    fig.suptitle("CNN baseline vs three-client FedAvg\nSame Train pool and pass budget; AdamW reset each FL round")
    for suffix in ("png","svg"):
        fig.savefig(figures/f"baseline_vs_federated.{suffix}",dpi=180)
    plt.close(fig)
    fig,ax=plt.subplots(figsize=(7.5,6),layout="constrained")
    percentages=matrix/matrix.sum(1)[:,None]*100
    image=ax.imshow(percentages,cmap="Blues",vmin=0,vmax=100)
    for i in range(5):
        for j in range(5):
            ax.text(j,i,f"{matrix[i,j]:,}\n{percentages[i,j]:.2f}%",ha="center",va="center",
                    color="white" if percentages[i,j]>50 else "black",fontsize=9)
    ax.set_xticks(range(5),names)
    ax.set_yticks(range(5),names)
    ax.set(xlabel="Predicted class",ylabel="True class",
           title=f"FedAvg Validation - selected round {server['best_round']}")
    fig.colorbar(image,ax=ax,label="Percentage of true class (%)")
    fig.savefig(figures/"federated_confusion_matrix.png",dpi=180)
    plt.close(fig)
    timings=benchmark(ROOT,run,baseline,manifest,iterations)
    result=dict(status="passed",completed_at=datetime.now(timezone(timedelta(hours=7))).isoformat(),
        run=run.relative_to(ROOT).as_posix(),baseline_run=baseline.relative_to(ROOT).as_posix(),
        train_sequences=base_provenance["train_samples"],validation_sequences=metrics["samples"],
        baseline_epochs=len(base_history),federated_rounds=len(trained),local_epochs=config["config"]["local_epochs"],
        selected_baseline_epoch=base_accept["best_epoch"],selected_federated_round=server["best_round"],
        baseline={key:base_metrics[key] for key in ("accuracy","macro_f1","macro_precision","macro_recall")},
        federated={key:metrics[key] for key in ("accuracy","macro_f1","macro_precision","macro_recall")},
        per_class_federated=metrics["per_class"],
        macro_f1_difference_percentage_points=100*(metrics["macro_f1"]-base_metrics["macro_f1"]),
        misclassified_validation_sequences=int(matrix.sum()-matrix.diagonal().sum()),
        wall_seconds=server["wall_seconds"],tensor_payload_bytes_up=server["tensor_payload_bytes_up"],
        tensor_payload_bytes_down=server["tensor_payload_bytes_down"],
        communication_measurement="Model tensor payload only; excludes Flower/HTTP/TCP overhead.",
        cpu_inference_benchmark=timings,figures=figures.relative_to(ROOT).as_posix(),
        same_initial_weights=True,same_train_pool=True,same_data_pass_budget=True,
        optimizer_policy="Baseline keeps AdamW state between epochs; FL resets AdamW on clients each round.",
        test_arrays_read=False,report_script_sha256=sha(__file__),
        interpretation="One seed and this temporal Validation split. Model selection used Validation. "
                       "Independent Test evaluation and generalization to other vehicles are not established.")
    write(run/"comparison_summary.json",result)
    write(ROOT/"reports/phase2_training_comparison.json",result)
    print(json.dumps({k:result[k] for k in ("status","run","selected_federated_round","baseline",
                                          "federated","macro_f1_difference_percentage_points")},indent=2))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run",required=True)
    parser.add_argument("--benchmark-iterations",type=int,default=500)
    args=parser.parse_args()
    path=Path(args.run)
    export(path if path.is_absolute() else ROOT/path,args.benchmark_iterations)
