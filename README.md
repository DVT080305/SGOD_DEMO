# SGOD IDS

Dự án phát hiện xâm nhập CAN dùng CNN 1D và Federated Learning với Flower: một server và ba client trên Docker. Phần blockchain hiện có mạng Besu bốn validator và bài kiểm thử hash mẫu; smart contract và tích hợp blockchain vào FL chưa được triển khai.

## Chạy sau khi clone

Hướng dẫn chính dùng Windows PowerShell, Python 3.12 và Docker Desktop ở chế độ Linux containers. Các thí nghiệm hiện dùng CPU. Máy đã thử cấp khoảng 8 GiB RAM cho Docker khi chạy FL riêng.

Clone repository, mở terminal tại thư mục gốc rồi chạy:

```powershell
python scripts/project.py setup
```

Lệnh tạo môi trường `.venv` trên máy hiện tại và cài thư viện. Không sao chép `.venv` từ máy khác.

Nhận riêng đúng năm file dữ liệu gốc của team và đặt trong `data/raw/`:

```text
data/raw/
├── DoS_dataset.csv
├── Fuzzy_dataset.csv
├── gear_dataset.csv
├── RPM_dataset.csv
└── normal_run_data.txt
```

Bật Docker Desktop, chờ Docker Engine sẵn sàng, rồi chạy thử FL:

```powershell
python scripts/project.py train --mode smoke
```

Lệnh tự tạo dữ liệu còn thiếu, cập nhật con trỏ dữ liệu, tìm baseline full phù hợp hoặc train baseline full mới, tạo cấu hình mount theo máy hiện tại, build image và chạy một vòng FL với ba client. Sau khi lưu kết quả, script tự dừng container FL của lần chạy đó.

**Lần chạy đầu có thể mất thời gian vì bao gồm tiền xử lý và huấn luyện baseline đầy đủ.** Smoke FL là một vòng trên toàn bộ dữ liệu client; không phải chỉ vài batch. Baseline full là điều kiện của phép so sánh hiện tại.

Sau khi chạy thử thành công:

```powershell
python scripts/project.py train --mode full
```

Lần chạy full dùng 10 vòng, mỗi vòng một local epoch/client. Baseline đã nghiệm thu trên cùng bộ dữ liệu, cùng cấu hình cần thiết và cùng source CNN sẽ được dùng lại. Không cần sửa JSON, Dockerfile hoặc Compose theo đường dẫn máy.

Dataset không nằm trong Git. Clone source mà chưa cung cấp dữ liệu sẽ nhận thông báo nêu rõ các file còn thiếu. Docker cần truy cập mạng khi tải image hoặc thư viện lần đầu.

## Chạy từng bước để học và kiểm tra

```powershell
# Chỉ xem trạng thái cục bộ
python scripts/project.py status

# Tạo dữ liệu nếu chưa có, tự cập nhật pointer sau kiểm chứng
python scripts/project.py data

# Buộc tạo một bộ dữ liệu mới, giữ kết quả cũ
python scripts/project.py data --rebuild

# Kiểm tra CNN trên vài batch rồi train baseline đầy đủ
python scripts/project.py baseline --mode smoke
python scripts/project.py baseline --mode full

# Chuẩn bị FL trên dữ liệu và baseline đã có, không train hoặc bật Docker
python scripts/project.py train --mode smoke --prepare-only
```

Chế độ prepare-only không train baseline ngầm; nếu chưa có baseline phù hợp, chương trình báo lệnh cần chạy. Nó có thể chuẩn bị dữ liệu từ raw nếu dữ liệu chưa có.

Bước dựng dữ liệu trong CLI không tạo PDF, giúp luồng train không phụ thuộc font Windows. Báo cáo PDF giai đoạn 1 vẫn có thể tạo riêng bằng `scripts/build_phase1_report.py` trên môi trường có font phù hợp.

Nếu team cung cấp sẵn gói dữ liệu đã chuẩn bị, cần đặt đúng cấu trúc `data/processed/`, `data/clients/`, `data/scalers/`, các manifest và `data/manifests/phase1_current.json` đi cùng bộ đó. Giữ nguyên nội dung để các hash khớp. Sau đó lệnh train dùng dữ liệu này và vẫn tự chọn hoặc train baseline trên máy mới.

## Chạy các node Docker để huấn luyện FL

Sau khi cài môi trường, đặt dữ liệu trong `data/raw/` và bật Docker Desktop, mở PowerShell tại thư mục gốc dự án:

```powershell
docker info
python scripts/project.py train --mode smoke
```

Lệnh trên tự chuẩn bị dữ liệu, chọn hoặc train baseline phù hợp, build image, bật bốn container `server`, `client_1`, `client_2`, `client_3`, rồi gửi lệnh Flower bắt đầu train **một vòng**. Khi kết thúc hoặc gặp lỗi, script thu log và dừng container của lần chạy. Không cần chạy thêm `docker compose up`.

Chạy đủ 10 vòng:

```powershell
python scripts/project.py train --mode full
```

Trong lúc train, mở terminal PowerShell khác để xem container và log:

```powershell
docker ps
$SgodRun = Get-ChildItem experiments -Directory -Filter 'federated_*' | Sort-Object LastWriteTime -Descending | Select-Object -First 1
Get-Content -LiteralPath (Join-Path $SgodRun.FullName 'training.log') -Wait
```

`training.log` xuất hiện khi bước train bắt đầu; trước đó script có thể đang xử lý dữ liệu, train baseline, build image hoặc bật node. Nhấn `Ctrl+C` trong terminal xem log để dừng xem; terminal chạy huấn luyện vẫn hoạt động.

### Chuẩn bị một run rồi chạy riêng

Cần dữ liệu và baseline full đã nghiệm thu. Nếu chưa có, chạy `python scripts/project.py baseline --mode full` trước.

```powershell
# Tạo run mới; chưa build image, bật node hoặc train
python scripts/project.py train --mode smoke --prepare-only
```

Lệnh in đường dẫn `Prepared: ...\experiments\federated_smoke_<thoi_diem>`. Thay tên thư mục thực tế vào lệnh sau để build image, bật bốn node và train:

```powershell
.\.venv\Scripts\python.exe scripts/run_federated.py --run 'experiments/federated_smoke_<thoi_diem>'
```

Mỗi run chỉ bắt đầu một lần; muốn train lại hãy tạo run mới. Nếu muốn giữ container sau khi chạy để quan sát trong Docker Desktop, dùng `--keep-running` trên một run chưa bắt đầu:

```powershell
.\.venv\Scripts\python.exe scripts/run_federated.py --run 'experiments/federated_smoke_<thoi_diem>' --keep-running
```

Sau khi quan sát, dừng riêng nhóm container đó bằng đúng thư mục run:

```powershell
$SgodRunDir = 'experiments/federated_smoke_<thoi_diem>'
$SgodProject = (Get-Content -Raw -Encoding UTF8 "$SgodRunDir/run.json" | ConvertFrom-Json).project_name
docker compose --project-name $SgodProject --env-file "$SgodRunDir/compose.env" -f compose.yaml down --timeout 20
```

Các validator blockchain được điều khiển riêng bằng nhóm lệnh blockchain bên dưới; chúng chưa tham gia huấn luyện FL.

## Blockchain chạy độc lập

```powershell
python scripts/project.py blockchain prepare
python scripts/project.py blockchain up
python scripts/project.py blockchain verify
python scripts/project.py blockchain down
```

Chỉ prepare khi tạo blockchain mới; các lần bật lại dùng up. Khóa và cấu hình riêng được sinh trên từng máy. Không đưa khóa hoặc thư mục experiments lên GitHub. Với source thay đổi so với mạng từng nghiệm thu, tạo mạng mới để lưu đúng bằng chứng phiên bản.

CLI blockchain hiện dùng subnet cố định 172.30.62.0/24 và kiểm tra trùng subnet. Nếu Docker trên máy có mạng khác chiếm dải này, cần giải quyết xung đột mạng trước khi tạo blockchain.

Xem cấu trúc và luồng: [mạng blockchain](docs/phase3_blockchain_network.md), [thiết kế kiểm chứng](docs/phase3_design.md).

## Cấu hình và trạng thái cục bộ

- `configs/phase1.json`: window 64 frame, stride 32, tạo 3 client. Lệnh rebuild sinh config riêng và tự chọn manifest mới sau khi verify thành công.
- `configs/baseline.json`: thông số CNN tập trung.
- `configs/federated.json`: mặc định `baseline_run: "auto"`. Có thể truyền một đường dẫn cụ thể cho thí nghiệm chủ động; sử dụng mặc định không cần chỉnh.
- `data/manifests/phase1_current.json`: lựa chọn dữ liệu trên máy hiện tại, được tạo tự động và bỏ qua khi Git add.
- `reports/blockchain_current.json`: lựa chọn mạng blockchain cục bộ, không đưa lên Git.
- `experiments/`: dữ liệu vận hành từng lần chạy, trọng số, khóa, cấu hình sinh tự động và log; được gitignore.
- `requirements*.txt`: thư viện cần cài và bản ghi môi trường các giai đoạn. CLI setup dùng các danh sách dependency trực tiếp.
- `.gitattributes`: thống nhất xuống dòng source để giảm sai khác hash giữa các bản checkout.

Script tạo lại manifest và cấu hình trên máy đang chạy; không tái sử dụng compose.env chứa đường dẫn của máy khác. Các file kết quả cũ trong reports là bằng chứng thí nghiệm trước, không có nghĩa máy vừa clone đã train xong.

## Xem kết quả và kiểm thử

Sau FL thành công, `reports/federated_current.json` trỏ tới lần chạy đã nghiệm thu. Trong thư mục lần chạy:

- `server/history.json`: lịch sử từng vòng.
- `server/validation_metrics.json`: đánh giá checkpoint tốt nhất trên Validation.
- `server/best.pt`: trọng số mô hình tốt nhất.
- `client_1/` đến `client_3/`: nhật ký từng client.
- `acceptance.json`: kết quả kiểm chứng lần chạy.

Chạy kiểm thử trên Windows:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Các báo cáo trước đây: [so sánh baseline và FL](reports/phase2_training_comparison.json), [nghiệm thu giai đoạn 2](reports/phase2_completion.json). Các chỉ số trong đó là Validation của thí nghiệm cũ; Test vẫn dành cho đánh giá cuối.

Mã nguồn và luồng chi tiết của giai đoạn 2: [docs/phase2_training.md](docs/phase2_training.md).


### Vẽ biểu đồ kết quả Federated Learning

Sau khi chạy FL thành công, có thể tạo các biểu đồ trực quan từ kết quả huấn luyện và đánh giá Validation mà không cần train lại mô hình.

Sử dụng script `scripts/plot_federated_results.py`:

```powershell
# Ví dụ: vẽ biểu đồ từ một lần chạy Full
$SgodRun = "experiments/federated_full_20261207T133027_161458Z"

.\.venv\Scripts\python.exe scripts/plot_federated_results.py --run $SgodRun
```

Thay đường dẫn `$SgodRun` bằng thư mục run thực tế muốn xem. Có thể sử dụng cả kết quả Smoke và Full.

Script đọc dữ liệu từ hai file trong thư mục run:

- `server/history.json`: lịch sử Accuracy, Macro F1 và Loss qua từng round.
- `server/validation_metrics.json`: kết quả đánh giá Validation, Confusion Matrix và các chỉ số theo từng lớp.

Các biểu đồ được tạo:

| File | Nội dung |
|---|---|
| `01_validation_performance.png` | Accuracy và Macro F1 theo từng round |
| `02_validation_loss.png` | Validation Loss theo từng round |
| `03_confusion_matrix.png` | Confusion Matrix dạng heatmap, chuẩn hóa theo phần trăm |
| `04_per_class_metrics.png` | Precision, Recall và F1-score theo từng lớp |
| `05_overall_metrics.png` | Các chỉ số tổng thể: Accuracy, Macro Precision, Macro Recall, Macro F1 và Weighted F1 |

Kết quả được lưu trong thư mục `plots/` thuộc run tương ứng:

```text
experiments/
└── federated_full_<timestamp>/
    ├── server/
    │   ├── history.json
    │   └── validation_metrics.json
    └── plots/
        ├── 01_validation_performance.png
        ├── 02_validation_loss.png
        ├── 03_confusion_matrix.png
        ├── 04_per_class_metrics.png
        └── 05_overall_metrics.png
```

Mở thư mục biểu đồ trên Windows:

```powershell
Invoke-Item "$SgodRun\plots"
```

**Lưu ý:**

- Script chỉ đọc kết quả đã lưu và tạo hình ảnh, không thực hiện huấn luyện hoặc khởi động Docker.
- Có thể chạy lại script trên cùng một run để tạo lại các biểu đồ.
- Các chỉ số được lấy từ Validation, không phải Test dataset độc lập.
- Smoke chỉ có một round nên không thể hiện đầy đủ xu hướng hội tụ của mô hình. Nên dùng kết quả Full cho phần phân tích quá trình huấn luyện chính.
- `plot_federated_results.py` bổ sung biểu đồ chi tiết riêng cho FL; không thay thế `report_federated.py`, vốn phục vụ so sánh Baseline với FL và xuất báo cáo.

