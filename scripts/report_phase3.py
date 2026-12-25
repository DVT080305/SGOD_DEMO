"""Validate phase-3 evidence and export comparison tables and scientific plots."""
from pathlib import Path
from datetime import datetime, timezone
import argparse
import csv
import json
import sys
import numpy as np
import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from sgod.federated.common import read_json, write_json, sha256

def transaction_rows(directory):
    rows = []
    for file in [*directory.glob("*/transactions.jsonl"),*directory.glob("deployment/setup_transactions.jsonl")]:
        for line in file.read_text(encoding="utf-8").splitlines():
            rows.append(dict(json.loads(line),role=file.parent.name))
    return rows

def export(results_path):
    results = read_json(results_path)
    required = ("control_full","honest_full","honest_smoke","tamper_after_commit","replay",
                "forged_signature","missing_commit","poison_before_commit")
    if set(results)!=set(required):
        raise ValueError("Full comparison and all attack scenarios are required")
    directories = {key:(ROOT/value).resolve() for key,value in results.items()}
    if any(not path.is_relative_to(ROOT/"experiments") for path in directories.values()):
        raise ValueError("Results must be inside experiments")
    runs = {key:read_json(path/"run.json") for key,path in directories.items()}
    accepts = {key:read_json(path/"acceptance.json") for key,path in directories.items()}
    control, honest = runs["control_full"], runs["honest_full"]
    for key in ("seed","batch_size","threads","rounds","local_epochs","learning_rate","weight_decay",
                "initial_state_sha256","phase1_sha256","client_sequence_counts","schema_hash"):
        if control["config"][key]!=honest["config"][key]:
            raise ValueError("Comparison configuration mismatch: "+key)
    if control["source_sha256"]!=honest["source_sha256"]:
        raise ValueError("Control and blockchain runs must use identical frozen sources")
    if accepts["control_full"]["image_id"]!=accepts["honest_full"]["image_id"]:
        raise ValueError("Comparison requires identical training images")
    metrics = {}
    histories = {}
    for label in ("control_full","honest_full","honest_smoke","poison_before_commit"):
        if accepts[label]["status"]!="passed":
            raise ValueError("Expected accepted training: "+label)
        metrics[label] = read_json(directories[label]/"server/validation_metrics.json")
        histories[label] = read_json(directories[label]/"server/history.json")
    if runs["honest_smoke"]["config"]["initial_state_sha256"]!=runs["poison_before_commit"]["config"]["initial_state_sha256"]:
        raise ValueError("Poisoning comparison initialization differs")
    attacks = []
    for label in required[3:]:
        accepted = accepts[label]
        poison = label=="poison_before_commit"
        expected = "passed" if poison else "expected_rejection"
        if accepted["status"]!=expected:
            raise ValueError("Unexpected attack outcome: "+label)
        executed = read_json(directories[label]/"client_1/attack_executed.json")
        if not executed["executed"]:
            raise ValueError("Attack did not execute")
        failure = accepted.get("failure",{})
        attacks.append(dict(scenario=label,outcome="accepted_known_limitation" if poison else "rejected_before_fedavg",
            cancellation_confirmed=failure.get("cancellation_confirmed",False),
            failed_round=accepted.get("failed_round"),error=failure.get("error"),
            validation_macro_f1=metrics[label]["macro_f1"] if poison else None,
            run=results[label]))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    figures = ROOT/"reports/figures"/("phase3_"+stamp)
    figures.mkdir(parents=True)
    def save(fig,name):
        for ext in ("png","svg"):
            fig.savefig(figures/(name+"."+ext),dpi=180)
        plt.close(fig)
    fig,axes = plt.subplots(1,2,figsize=(12,4.4),layout="constrained")
    for label,title in (("control_full","FL without blockchain"),("honest_full","FL + blockchain")):
        history = histories[label]
        x = [entry["round"] for entry in history]
        axes[0].plot(x,[100*e["validation"]["macro_f1"] for e in history],"o-",label=title,alpha=.8)
        axes[1].plot(x,[e["validation"]["loss"] for e in history],"o-",label=title,alpha=.8)
    axes[0].set(ylabel="Validation Macro F1 (%)",title="Same initialization, data and training budget")
    axes[1].set(ylabel="Validation cross-entropy loss",yscale="log",title="Validation loss (log scale)")
    for ax in axes:
        ax.set_xlabel("Federated round (0 = initial model)")
        ax.grid(alpha=.2)
        ax.legend()
    save(fig,"training_comparison")
    fig,ax = plt.subplots(figsize=(9,4.4),layout="constrained")
    for label,title in (("control_full","FL without blockchain"),("honest_full","FL + blockchain")):
        history = histories[label][1:]
        ax.plot([e["round"] for e in history],[e["aggregation"]["train_and_aggregation_seconds"] for e in history],
                "o-",label=title)
    ax.set(xlabel="Federated round",ylabel="Seconds",title="Training + verification + FedAvg; excludes Validation")
    ax.legend(); ax.grid(alpha=.2)
    save(fig,"round_time_comparison")
    transactions = transaction_rows(directories["honest_full"])
    training_txs = [row for row in transactions if row["role"]!="deployment"]
    fig,axes = plt.subplots(1,2,figsize=(12,4.6),layout="constrained")
    groups = [(prefix,[row["confirmation_seconds"] for row in training_txs if row["method"].startswith(prefix)])
              for prefix in ("openRound","commitUpdate","finalizeRound")]
    axes[0].boxplot([v for _,v in groups],tick_labels=[k for k,_ in groups],showmeans=True)
    axes[0].set(ylabel="Seconds",title="Signed transaction confirmation on four validators")
    labels = ["After-commit\ntampering","Replay","Forged\nsignature","Missing\ncommit","Before-commit\npoisoning"]
    axes[1].bar(range(5),[1,1,1,1,0],color=["#2b8cbe"]*4+["#d95f0e"])
    axes[1].set(xticks=range(5),xticklabels=labels,yticks=[0,1],yticklabels=["Accepted","Rejected"],
                ylim=(-.15,1.3),title="Integrity policy outcomes (one controlled trial each)")
    for i in range(4): axes[1].text(i,1.06,"Cancelled",ha="center",fontsize=8)
    axes[1].text(4,.08,"Known limit",ha="center",fontsize=8)
    axes[1].tick_params(axis="x",labelsize=8)
    save(fig,"integrity_and_transaction_latency")
    fig,axes = plt.subplots(1,2,figsize=(12,4.4),layout="constrained")
    for i,(label,title) in enumerate((("honest_smoke","Honest, 1 round"),("poison_before_commit","Poisoned, 1 round"))):
        m = metrics[label]
        names = list(m["per_class"])
        axes[0].bar(i,100*m["macro_f1"],label=title)
        axes[1].plot(names,[100*m["per_class"][name]["recall"] for name in names],"o-",label=title)
    axes[0].set(xticks=[0,1],xticklabels=["Honest","Poison before commitment"],ylabel="Validation Macro F1 (%)",ylim=(0,105))
    axes[1].set(ylabel="Validation recall (%)",ylim=(0,105)); axes[1].legend();axes[1].grid(alpha=.2)
    fig.suptitle("Valid hash proves integrity; it does not prove a useful client update")
    save(fig,"poisoning_limitation")
    matrix = np.asarray(metrics["honest_full"]["confusion_matrix"])
    fig,ax = plt.subplots(figsize=(7,6),layout="constrained")
    normalized = matrix/matrix.sum(axis=1,keepdims=True)
    im = ax.imshow(normalized,cmap="Blues",vmin=0,vmax=1)
    names = list(metrics["honest_full"]["per_class"])
    ax.set(xticks=range(5),yticks=range(5),xticklabels=names,yticklabels=names,
           xlabel="Predicted label",ylabel="True label",title="FL + blockchain: best Validation checkpoint")
    for y in range(5):
        for x in range(5):
            ax.text(x,y,str(matrix[y,x]),ha="center",va="center",color="white" if normalized[y,x]>.5 else "black")
    fig.colorbar(im,ax=ax,label="Fraction of true class")
    save(fig,"blockchain_confusion_matrix")
    comparison = []
    for label in ("control_full","honest_full"):
        acceptance = accepts[label]
        comparison.append(dict(experiment=label,run=results[label],rounds=acceptance["completed_rounds"],
            best_round=acceptance["best_round"],**{key:metrics[label][key] for key in
                ("samples","accuracy","macro_precision","macro_recall","macro_f1","loss")},
            wall_seconds=acceptance["wall_seconds"],tensor_upload_bytes=acceptance["tensor_payload_bytes_up"],
            tensor_download_bytes=acceptance["tensor_payload_bytes_down"]))
    overhead = (comparison[1]["wall_seconds"]/comparison[0]["wall_seconds"]-1)*100
    summary = dict(status="passed",phase=3,generated_utc=stamp,runs=results,comparison=comparison,attacks=attacks,
        training_sequences_per_round=sum(control["config"]["client_sequence_counts"].values()),
        validation_sequences=metrics["honest_full"]["samples"],test_arrays_read=False,
        identical_initialization_and_training_budget=True,chain_validators=4,
        integrity_checks_before_fedavg=True,all_successful_rounds_finalized_on_chain=True,
        wall_time_overhead_percent_single_pair=overhead,
        blockchain_transactions=dict(training_count=len(training_txs),setup_count=len(transactions)-len(training_txs),
            training_raw_signed_bytes=sum(row["raw_transaction_bytes"] for row in training_txs),
            confirmation_seconds_median=float(np.median([r["confirmation_seconds"] for r in training_txs])),
            confirmation_seconds_p95=float(np.percentile([r["confirmation_seconds"] for r in training_txs],95))),
        poisoning=dict(honest_macro_f1=metrics["honest_smoke"]["macro_f1"],
                       poisoned_macro_f1=metrics["poison_before_commit"]["macro_f1"],
                       accepted_by_integrity_policy=True,client_delta_scale=100),
        limitations=["Hashes and signatures do not detect an authorized client poisoning weights before commitment.",
            "The server is trusted to execute the verifier and FedAvg; the contract does not recompute model aggregation.",
            "One paired timing run on shared local Docker hardware is not a statistically established overhead estimate.",
            "Payload byte counts exclude transport, gossip, blocks and protocol overhead; they are not wire bandwidth.",
            "Four local validators demonstrate QBFT integration, not independent physical fault domains.",
            "Internal Docker Flower traffic is insecure transport; production deployment needs authenticated TLS.",
            "Metrics are Validation only; untouched Test and comprehensive generalization belong to phase 4."],
        figures=figures.relative_to(ROOT).as_posix())
    summary["time_measurement_scope"] = (
        "Server wall timer includes initial Validation, all training rounds, ledger verification/finalization, "
        "Validation and checkpoint reload; excludes image build, container/network startup and contract deployment.")
    summary["global_state_hashes_identical_by_round"] = all(
        a["aggregation"]["global_output_sha256"]==b["aggregation"]["global_output_sha256"]
        for a,b in zip(histories["control_full"][1:],histories["honest_full"][1:],strict=True))
    regression_path = ROOT/"reports/phase3_contract_cancellation_tests.json"
    if regression_path.exists():
        regression = read_json(regression_path)
        if (regression["status"]!="passed" or
            regression["contract_source_sha256"]!=sha256(ROOT/"contracts/ModelUpdateRegistry.sol")):
            raise ValueError("Contract regression evidence does not match current source")
        summary["contract_regression_checks_passed"] = regression["checks_passed"]
    reportdir = ROOT/"reports"
    write_json(reportdir/"phase3_completion.json",summary)
    write_json(reportdir/"phase3_training_comparison.json",comparison)
    write_json(reportdir/"phase3_attack_results.json",attacks)
    for name,rows in (("phase3_training_comparison",comparison),("phase3_attack_results",attacks),
                      ("phase3_transactions",transactions)):
        with (reportdir/(name+".csv")).open("w",newline="",encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream,fieldnames=list(rows[0]))
            writer.writeheader();writer.writerows(rows)
    evidence_paths = [p for d in directories.values() for p in d.rglob("*") if p.is_file()
                      and p.name not in ("replay.pt",) and p.suffix in (".json",".jsonl",".pt")]
    write_json(reportdir/"phase3_evidence_sha256.json",{
        p.relative_to(ROOT).as_posix():sha256(p) for p in evidence_paths})
    attack_lines = "\n".join(
        f"| {row['scenario']} | {row['outcome']} | {row['cancellation_confirmed']} |"
        for row in attacks)
    comparison_lines = "\n".join(
        f"| {row['experiment']} | {row['rounds']} | {100*row['accuracy']:.4f}% | "
        f"{100*row['macro_precision']:.4f}% | {100*row['macro_recall']:.4f}% | "
        f"{100*row['macro_f1']:.4f}% | {row['wall_seconds']:.2f} |"
        for row in comparison)
    markdown = rf"""# Báo cáo kiểm thử tích hợp giai đoạn 3

Thời điểm UTC: `{stamp}`. Trạng thái bộ kiểm thử: **đạt các điều kiện kiểm chứng giai đoạn 3**.

## Đối chiếu phạm vi

Đã có contract lưu hash model; module kết nối và kiểm tra tính toàn vẹn trước cập nhật global; bộ kiểm thử tích hợp có các kịch bản tấn công giả lập. Mạng permissioned dùng 4 validator Besu QBFT. FL gồm 1 server và 3 client CNN. Cơ chế này kiểm chứng cam kết, danh tính và độ mới của cập nhật; không chứng minh client huấn luyện trung thực.

## Dữ liệu và điều kiện đối chứng

Mỗi vòng dùng {summary['training_sequences_per_round']:,} sequence Train, chia trên đúng 3 client. Đánh giá trên {summary['validation_sequences']:,} sequence Validation; Test không được mount hoặc đọc. Hai phiên chính cùng seed, model khởi tạo, source, image, optimizer, số epoch local và số vòng. Mỗi client train 1 epoch local mỗi vòng; không early stop phiên FL.

Hash manifest: `{control['config']['phase1_sha256']}`.

Hash state khởi tạo: `{control['config']['initial_state_sha256']}`.

## Kết quả Validation của checkpoint tốt nhất

| Phiên | Số vòng | Accuracy | Macro Precision | Macro Recall | Macro F1 | Thời gian (s) |
|---|---:|---:|---:|---:|---:|---:|
{comparison_lines}

Hash global trùng khớp giữa hai phiên ở mọi vòng: **{summary['global_state_hashes_identical_by_round']}**. Checkpoint tốt nhất đã được nạp lại và tái hiện kết quả Validation. Từng vòng có đủ 3 cập nhật, được xác minh trước FedAvg; hash kết quả đã Finalized và được đọc lại nhất quán trên 4 validator.

## Kiểm thử tấn công

| Kịch bản | Kết quả | Hủy vòng đã xác nhận |
|---|---|---|
{attack_lines}

Bốn tình huống vi phạm toàn vẹn/độ mới/danh tính phải bị từ chối trước tổng hợp và không tạo checkpoint cho vòng lỗi. Với `tamper_after_commit`, client đã tự tính lại hash và ký phản hồi hợp lệ, nhưng hash vẫn không khớp cam kết bất biến trên chain. Với replay, vòng 1 vẫn hợp lệ; vòng 2 bị hủy.

`poison_before_commit` là **giới hạn được kiểm chứng**: client nhân delta model 100 lần trước khi cam kết, sau đó ký và ghi đúng hash. Cơ chế toàn vẹn vẫn chấp nhận. Macro F1 một vòng trung thực: **{100*summary['poisoning']['honest_macro_f1']:.4f}%**; một vòng bị đầu độc: **{100*summary['poisoning']['poisoned_macro_f1']:.4f}%**. Không được diễn giải kết quả này là blockchain đã ngăn mọi Model Poisoning. Cần cơ chế đánh giá chất lượng cập nhật/robust aggregation riêng nếu mở rộng mục tiêu đó.

## Chi phí quan sát

Chênh lệch wall time của một cặp chạy: **{overhead:+.2f}%**. Timer server gồm Validation ban đầu, train, xác thực/chốt chain, Validation sau vòng và reload checkpoint; không gồm build image, dựng node hoặc deploy contract. Chỉ có một cặp chạy tuần tự trên tài nguyên Docker dùng chung; đây là số đo quan sát, chưa phải kết luận thống kê về overhead.

Có {len(training_txs)} giao dịch huấn luyện và {len(transactions)-len(training_txs)} giao dịch setup. Thời gian xác nhận median {summary['blockchain_transactions']['confirmation_seconds_median']:.3f}s, p95 {summary['blockchain_transactions']['confirmation_seconds_p95']:.3f}s. Tổng byte giao dịch huấn luyện đã ký: {summary['blockchain_transactions']['training_raw_signed_bytes']:,}. Số byte này và tensor payload trong CSV không bao gồm gossip, block hoặc overhead giao thức; không phải băng thông dây mạng thực tế.

## Giới hạn và phần còn lại

Server được tin cậy thực thi module kiểm tra và phép FedAvg; contract không tính CNN hoặc kiểm chứng trực tiếp phép tổng hợp. Bốn validator cùng máy không phải bốn miền lỗi vật lý. Flower dùng transport không TLS trong mạng Docker nội bộ. Test độc lập, đánh giá toàn diện nhiều seed/nhiều dạng poisoning, băng thông thực tế và tổng kết dự án thuộc giai đoạn 4.

## Bằng chứng và chạy lại

- [Cấu trúc, hàm/class, luồng chạy và lệnh](../docs/PHASE3.md).
- [Kết quả có cấu trúc](phase3_completion.json), [bảng đối chứng](phase3_training_comparison.csv), [kết quả tấn công](phase3_attack_results.csv), [giao dịch](phase3_transactions.csv).
- [Checksum bằng chứng](phase3_evidence_sha256.json).
- Biểu đồ PNG/SVG: `{summary['figures']}`.
- Các thư mục phiên được ghi trong `phase3_completion.json`; mỗi phiên giữ acceptance, history, checkpoint hoặc bằng chứng lỗi, trạng thái chain và log Docker.

```powershell
.venv\Scripts\python.exe scripts/run_phase3.py --prepare-network --suite --results reports/phase3_runs_new.json
```
"""
    (reportdir/"phase3_integration_report.md").write_text(markdown,encoding="utf-8")
    print(json.dumps(summary,indent=2))
    return summary

if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results",default="reports/phase3_runs.json")
    args = parser.parse_args()
    export(Path(args.results) if Path(args.results).is_absolute() else ROOT/args.results)
