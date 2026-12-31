"""SGOD local experiment monitor. Run with Streamlit on localhost."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import altair as alt
import pandas as pd
import streamlit as st

from dashboard.services.results import (list_compatible_baselines, list_runs, result_label,
                                        run_path, snapshot)
from dashboard.services.runtime import RunManager, docker_services

st.set_page_config(page_title="SGOD Monitor", page_icon="◈", layout="wide",
                   initial_sidebar_state="expanded")

st.markdown("""
<style>
html,body,[class*="stApp"] {font-family:Arial,sans-serif;}
.stApp {background:#f5f7fb;color:#192b40;}
[data-testid="stSidebar"] {background:#101e32;}
[data-testid="stSidebar"] * {color:#d7e1ef;}
[data-testid="stSidebar"] .stCaption {color:#8fa4bc;}
.block-container {max-width:1440px;padding-top:2rem;padding-bottom:3rem;}
h1,h2,h3 {font-family:Arial,sans-serif;letter-spacing:-.035em;}
h1 {font-size:2.05rem!important;color:#12243b;}
h2 {font-size:1.2rem!important;color:#14263d;margin-top:1.3rem;}
p {color:#53647a;}
.brand {font-family:Arial,sans-serif;font-size:1.5rem;font-weight:700;color:#fff;letter-spacing:-.04em;}
.brand span {color:#55d9bf;}
.brand-sub {font-size:.69rem;letter-spacing:.16em;color:#89a0b8;text-transform:uppercase;margin-top:.1rem;}
.eyebrow {color:#008b79;text-transform:uppercase;font-size:.7rem;font-weight:700;letter-spacing:.14em;margin-bottom:.3rem;}
.hero {background:linear-gradient(112deg,#142a43,#1f4961);border-radius:18px;padding:1.6rem 1.8rem;color:#fff;margin:.6rem 0 1.3rem;}
.hero-title {font-family:Arial,sans-serif;font-size:1.42rem;font-weight:700;color:#fff;}
.hero p {color:#c2d2df;margin:.35rem 0 0;font-size:.91rem;}
.tag {display:inline-block;color:#8cf1d7;background:rgba(75,222,185,.12);border:1px solid rgba(123,238,209,.25);border-radius:30px;padding:.28rem .65rem;font-size:.7rem;font-weight:700;letter-spacing:.06em;margin-bottom:.65rem;}
[data-testid="stMetric"] {background:#fff;border:1px solid #e3eaf1;border-radius:14px;padding:1rem 1.1rem;box-shadow:0 3px 15px rgba(28,49,71,.035);}
[data-testid="stMetricLabel"] {color:#708096;font-size:.78rem;}
[data-testid="stMetricValue"] {color:#172a40;font-family:Arial,sans-serif;font-size:1.45rem;}
.node {border:1px solid #e4ebf1;background:white;border-radius:12px;padding:.8rem .85rem;margin:.25rem 0;min-height:75px;}
.node-name {font-size:.82rem;color:#183149;font-weight:700;}
.node-state {font-size:.74rem;color:#73859a;margin-top:.3rem;}
.dot {display:inline-block;width:8px;height:8px;border-radius:50%;background:#a7b4c3;margin-right:7px;}
.dot.on {background:#00ac8a;box-shadow:0 0 0 3px #dbf7ef;}.dot.bad {background:#df7c37;}
.note {border-left:3px solid #54bea9;background:#eaf7f4;border-radius:0 8px 8px 0;padding:.8rem 1rem;color:#315c58;font-size:.85rem;}
.small-label {font-size:.74rem;color:#8090a2;font-weight:700;letter-spacing:.08em;text-transform:uppercase;}
div.stButton > button[kind="primary"] {background:#087f70;border:0;border-radius:9px;color:white;font-weight:700;}
div.stButton > button {border-radius:9px;}
[data-testid="stDataFrame"] {border-radius:10px;overflow:hidden;}
[data-testid="stSidebar"] [data-testid="stButton"] {width:100%;margin:.18rem 0;}
[data-testid="stSidebar"] [data-testid="stButton"] button {
    width:100%;height:46px;justify-content:flex-start;text-align:left;
    background:transparent!important;border:1px solid rgba(207,220,235,.12)!important;
    color:#d7e1ef!important;border-radius:10px;padding:0 .9rem;
}
[data-testid="stSidebar"] [data-testid="stButton"] button:hover {
    background:rgba(85,217,191,.12)!important;border-color:rgba(85,217,191,.35)!important;
}
[data-testid="stSidebar"] [data-testid="stButton"] button[kind="primary"] {
    background:rgba(85,217,191,.16)!important;border-color:#55d9bf!important;color:#fff!important;
}
</style>
""", unsafe_allow_html=True)


@st.cache_resource
def manager() -> RunManager:
    return RunManager()


def percent(value):
    return f"{value * 100:.2f}%" if isinstance(value, (float, int)) and not isinstance(value, bool) else "—"


def node_card(name: str, service: dict | None, docker_available: bool | None):
    if docker_available is not True:
        text, dot = "Không xác định", ""
    elif not service:
        text, dot = "Không chạy / chưa khởi tạo", ""
    elif service.get("state") == "running":
        text = "Đang chạy"
        status = service.get("status", "").lower()
        if "unhealthy" in status:
            text, dot = "Kiểm tra sức khỏe lỗi", "bad"
        elif "health: starting" in status:
            text, dot = "Đang khởi động", "bad"
        else:
            dot = "on"
    else:
        text, dot = "Đã dừng", ""
    st.markdown(f'<div class="node"><div class="node-name">{name}</div><div class="node-state"><span class="dot {dot}"></span>{text}</div></div>', unsafe_allow_html=True)


def run_summary(data: dict, live: bool):
    history = data["history"]
    metrics = next((h.get("validation", {}) for h in reversed(history)
                    if isinstance(h, dict) and h.get("round", 0) > 0), {})
    completed = sum(1 for h in history if isinstance(h, dict) and h.get("round", 0) > 0)
    status, _ = result_label(data)
    st.markdown('<div class="small-label">Kết quả của phiên đang chọn</div>', unsafe_allow_html=True)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Trạng thái phiên", "Đang chạy" if live else status)
    c2.metric("Vòng đã hoàn thành", str(completed))
    c3.metric("Accuracy · Validation", percent(metrics.get("accuracy")))
    c4.metric("Macro F1 · Validation", percent(metrics.get("macro_f1")))
    st.caption("Chỉ số lấy từ vòng đã hoàn thành; không dùng tập Test. Trạng thái Docker phản ánh thời điểm hiện tại.")
    points = [{"Vòng": h.get("round"), "Accuracy": h["validation"].get("accuracy"),
               "Macro F1": h["validation"].get("macro_f1")}
              for h in history if isinstance(h, dict) and isinstance(h.get("validation"), dict)
              and isinstance(h.get("round"), int)]
    if len(points) > 1:
        with st.expander("Diễn biến đánh giá Validation theo vòng"):
            st.line_chart(pd.DataFrame(points).set_index("Vòng"), height=200, width="stretch")
            st.caption("Vòng 0 là mô hình khởi tạo trước huấn luyện.")


def node_status(data: dict):
    st.markdown("## Trạng thái các thành phần")
    project = data.get("meta", {}).get("project_name")
    docker = docker_services(project)
    if docker["available"] is False:
        st.warning(docker["message"] + " Không thể xác nhận trạng thái các node.")
    elif docker["available"] is True and not docker["services"]:
        st.caption("Không tìm thấy container của phiên này. Các phiên đã kết thúc thường được dọn tự động.")
    roles = [("server", "FL server"), ("client_1", "Client 01"), ("client_2", "Client 02"),
             ("client_3", "Client 03"), ("validator1", "Validator 01"), ("validator2", "Validator 02"),
             ("validator3", "Validator 03"), ("validator4", "Validator 04")]
    cols = st.columns(4)
    for index, (key, label) in enumerate(roles):
        with cols[index % 4]:
            node_card(label, docker["services"].get(key), docker["available"])


def security_details(data: dict):
    guard = data["guard"]
    acceptance = data["acceptance"]
    st.markdown('<div class="note">Kiểm tra L2 chỉ phát hiện một số cập nhật có độ lớn bất thường. Hash và chữ ký kiểm tra tính toàn vẹn, không chứng minh trọng số lành tính.</div>', unsafe_allow_html=True)
    baseline = data["meta"].get("baseline_run") or data["meta"].get("config", {}).get("baseline_run")
    if baseline:
        st.caption("Baseline đầu vào: " + Path(baseline).name)

    left, right = st.columns([1.4, 1], gap="large")
    with left:
        st.markdown("## Kiểm tra cập nhật")
        if guard.get("clients"):
            clients = guard["clients"]
            rejected = set(guard.get("rejected_clients", []))
            table = pd.DataFrame([{"Client": f"Client {c['client_id']}", "Độ lớn L2": c['update_norm'],
                                   "Kết quả": "Bị từ chối" if c['client_id'] in rejected else "Dưới ngưỡng"}
                                  for c in clients])
            bars = alt.Chart(table).mark_bar(cornerRadiusTopLeft=5, cornerRadiusTopRight=5, size=45).encode(
                x=alt.X("Client:N", title=None, sort=None),
                y=alt.Y("Độ lớn L2:Q", title="Độ lớn cập nhật L2"),
                color=alt.Color("Kết quả:N", scale=alt.Scale(domain=["Dưới ngưỡng", "Bị từ chối"], range=["#2c9f95", "#e56859"]), legend=None),
                tooltip=["Client", alt.Tooltip("Độ lớn L2:Q", format=".2f"), "Kết quả"])
            limit = float(guard.get("limit", 0))
            line = alt.Chart(pd.DataFrame({"Ngưỡng": [limit]})).mark_rule(color="#d49a38", strokeDash=[6, 4], strokeWidth=2).encode(y="Ngưỡng:Q", tooltip=[alt.Tooltip("Ngưỡng:Q", format=".2f")])
            st.altair_chart((bars + line).properties(height=240).configure_view(strokeOpacity=0), width="stretch")
            st.caption(f"Đường nét đứt: ngưỡng {limit:.2f} · Vòng {guard.get('round', '—')} · Phương pháp: trung vị L2.")
            if rejected:
                st.error("Phát hiện cập nhật vượt ngưỡng: " + ", ".join(f"client {i}" for i in sorted(rejected)))
            else:
                st.success("Các cập nhật được kiểm tra đều dưới ngưỡng của vòng này.")
        else:
            st.info("Chưa có kết quả kiểm tra độ lớn. Phiên cũ có thể chưa bật chức năng này.")

    with right:
        st.markdown("## Trạng thái blockchain")
        failure = data["failure"]
        ledger = data["ledger"]
        rounds = ledger.get("rounds", [])
        if failure:
            if failure.get("cancellation_confirmed") is True:
                st.success("Đã xác nhận hủy vòng trên blockchain.")
            else:
                st.warning("Chưa có xác nhận hủy vòng trên blockchain.")
            st.write("Bắt đầu FedAvg:", "Có" if failure.get("aggregation_started") else "Chưa")
            st.caption("Lý do: " + str(failure.get("error", "Không có chi tiết")))
        elif rounds:
            chain_status = {1: "Đang mở", 2: "Đã chốt", 3: "Đã hủy"}.get(rounds[-1].get("status"), "Không xác định")
            st.markdown(f'<div class="note">Vòng {rounds[-1].get("round", "—")}: <b>{chain_status}</b></div>', unsafe_allow_html=True)
            st.caption(f"Số validator được đối chiếu: {ledger.get('replicated_validators', '—')}")
        else:
            st.info("Chưa có kết quả đối chiếu blockchain cho phiên này.")
        kind = data["meta"].get("phase3", {}).get("kind") or data["meta"].get("config", {}).get("experiment_kind", "—")
        st.write("Kịch bản:", {"honest": "Bình thường", "poison_before_commit": "Giả lập poisoning", "control": "FL đối chứng"}.get(kind, kind))
        if acceptance.get("status") == "expected_rejection":
            st.caption("Phiên thử tấn công đã bị từ chối theo kết quả nghiệm thu.")


def progress_log(info: dict, data: dict | None):
    st.markdown("## Tiến trình và nhật ký")
    if info["state"] == "running":
        st.info("Phiên được bắt đầu từ giao diện đang chạy. Dữ liệu sẽ tự cập nhật mỗi 4 giây.")
    elif info["state"] == "finished":
        st.success("Lệnh chạy từ giao diện đã kết thúc. Xem trạng thái nghiệm thu của phiên để biết kết quả.")
    elif info["state"] == "failed":
        st.error("Lệnh chạy từ giao diện kết thúc có lỗi. Xem nhật ký bên dưới.")
    if info.get("log"):
        st.text_area("Nhật ký khởi chạy", info["log"], height=180, disabled=True)
    if data and data.get("training_log"):
        st.text_area("Nhật ký Flower", data["training_log"], height=250, disabled=True)
    elif not info.get("log"):
        st.caption("Chưa có nhật ký để hiển thị.")


st.sidebar.markdown('<div class="brand">◈ SGOD</div><div class="brand-sub">Federated security monitor</div>', unsafe_allow_html=True)
st.sidebar.markdown("---")
st.sidebar.caption("SGOD IDS · Nhóm 6")
st.sidebar.caption("Mô phỏng cục bộ · Dữ liệu Validation")
st.markdown('<div class="eyebrow">SGOD / Federated Learning + Blockchain</div>', unsafe_allow_html=True)


@st.fragment(run_every="4s")
def monitor(page: str):
    info = manager().info()
    runs = list_runs()
    names = [p.name for p in runs]
    if info["state"] == "running" and not info.get("run"):
        st.info("Đang chuẩn bị phiên mới. Chờ hệ thống tạo thư mục phiên trước khi hiển thị kết quả.")
        if page == "Huấn luyện":
            progress_log(info, None)
        return
    if info.get("run") and info.get("run") != st.session_state.get("last_launched_run"):
        st.session_state["selected_run"] = info["run"]
        st.session_state["last_launched_run"] = info["run"]
    if not names:
        st.info("Chưa có phiên FL cục bộ. Bạn có thể bắt đầu một phiên trong mục Huấn luyện.")
        if page == "Huấn luyện":
            progress_log(info, None)
        return
    if st.session_state.get("selected_run") not in names:
        st.session_state["selected_run"] = names[0]
    selected = st.session_state["selected_run"]
    if page != "Huấn luyện":
        index = names.index(selected) if selected in names else 0
        selected = st.selectbox(
            "Phiên đang xem",
            names,
            index=index,
            key=f"selected_run_{page}",
        )
        st.session_state["selected_run"] = selected
    path = run_path(selected)
    if not path:
        st.warning("Không tìm thấy thư mục của phiên.")
        return
    data = snapshot(path)
    live = info.get("run") == selected and info["state"] == "running"
    if page != "Huấn luyện":
        if live:
            st.caption("● PHIÊN ĐANG CHẠY TỪ GIAO DIỆN · Cập nhật mỗi 4 giây")
        else:
            st.caption("KẾT QUẢ ĐÃ LƯU / TRẠNG THÁI ĐỘNG ĐƯỢC KIỂM TRA LẠI")
    if page == "Lịch sử":
        rows = []
        for run in runs[:100]:
            item = snapshot(run)
            label, _ = result_label(item)
            rows.append({"Phiên": run.name, "Kịch bản": item["meta"].get("phase3", {}).get("kind", "—"), "Kết quả": label})
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption("Chọn phiên phía trên để xem chi tiết. Các phiên được lưu trên máy hiện tại.")
    if page == "Huấn luyện":
        if info.get("run") and info["run"] != selected:
            st.caption("Nhật ký khởi chạy bên dưới thuộc phiên được bắt đầu từ giao diện; kết quả phía trên thuộc phiên đã chọn.")
        progress_log(info, data)
    elif page == "Bảo mật":
        security_details(data)
    else:
        run_summary(data, live)
        node_status(data)


if "page" not in st.session_state:
    st.session_state["page"] = "Tổng quan"

nav_items = [
    ("Tổng quan", "◫"),
    ("Huấn luyện", "▶"),
    ("Bảo mật", "◆"),
    ("Lịch sử", "◷"),
]
# st.sidebar.markdown("#### KHÔNG GIAN LÀM VIỆC")
for label, icon in nav_items:
    if st.sidebar.button(
        f"{icon}  {label}",
        key=f"nav_{label}",
        type="primary" if st.session_state["page"] == label else "secondary",
        width="stretch",
    ):
        st.session_state["page"] = label
        st.rerun()

page = st.session_state["page"]

if page == "Tổng quan":
    st.title("Tổng quan hệ thống")
    st.markdown('<div class="hero"><div class="tag">HỆ THỐNG MÔ PHỎNG</div><div class="hero-title">Theo dõi một vòng học liên kết, từ client đến blockchain.</div><p>Quan sát huấn luyện CNN, trạng thái các node và kiểm tra cập nhật trước FedAvg trên một màn hình.</p></div>', unsafe_allow_html=True)
    monitor("Tổng quan")

elif page == "Huấn luyện":
    st.title("Điều khiển huấn luyện")
    st.caption("Chọn kịch bản, số vòng và baseline đã nghiệm thu để bắt đầu phiên kiểm thử.")
    scenario = st.selectbox(
        "Kịch bản",
        ["Phiên bình thường", "Giả lập poisoning"],
        help="Poisoning khuếch đại cập nhật của client 1 trước khi ghi hash.",
    )
    run_options = ["Smoke · 1 vòng"] if scenario == "Giả lập poisoning" else [
        "Smoke · 1 vòng", "Full · 10 vòng"
    ]
    run_label = st.selectbox(
        "Chế độ chạy",
        run_options,
        help="Kịch bản poisoning hiện được giữ ở một vòng để kiểm thử hành vi chặn.",
    )
    run_mode = "full" if run_label.startswith("Full") else "smoke"

    baseline_error = None
    try:
        baselines = list_compatible_baselines()
    except (OSError, ValueError, KeyError, TypeError) as error:
        baselines = []
        baseline_error = str(error)
    if baselines:
        baseline_run = st.selectbox(
            "Baseline full đã nghiệm thu",
            baselines,
            format_func=lambda value: Path(value).name,
            help="Chỉ hiển thị baseline tương thích với dữ liệu Phase 1 và cấu hình hiện tại.",
        )
    else:
        baseline_run = None
        st.warning(
            baseline_error
            or "Chưa có baseline full tương thích. Chạy `python scripts/project.py baseline --mode full` trước."
        )

    with st.form("start_run"):
        ratio = st.number_input(
            "Ngưỡng × trung vị L2",
            min_value=1.1,
            max_value=1000.0,
            value=10.0,
            step=0.5,
        )
        submitted = st.form_submit_button(
            "Bắt đầu phiên kiểm thử",
            type="primary",
            width="stretch",
            disabled=baseline_run is None,
        )
    if submitted and baseline_run is not None:
        try:
            manager().start(
                "honest" if scenario == "Phiên bình thường" else "poison_before_commit",
                float(ratio),
                run_mode,
                baseline_run,
            )
            st.success("Đã bắt đầu khởi chạy. Chờ tạo phiên và theo dõi nhật ký bên dưới.")
        except (ValueError, RuntimeError, OSError) as error:
            st.error(str(error))
    if scenario == "Giả lập poisoning":
        st.caption("Kịch bản poisoning chạy một vòng, kể cả khi chọn chế độ Full. Ngưỡng L2 chỉ là thử nghiệm, không bảo đảm phát hiện mọi kiểu poisoning.")
    else:
        st.caption("Không đóng tiến trình Streamlit khi phiên đang chạy.")
    monitor("Huấn luyện")

elif page == "Bảo mật":
    st.title("Giám sát bảo mật")
    monitor("Bảo mật")

else:
    st.title("Lịch sử phiên chạy")
    monitor("Lịch sử")
