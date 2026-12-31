# SGOD IDS

Dự án phát hiện xâm nhập CAN dùng CNN 1D và Federated Learning với Flower: một server và ba client trên Docker. Blockchain dùng mạng Besu bốn validator; giai đoạn 3 tích hợp kiểm chứng hash và chữ ký cập nhật vào luồng FL qua smart contract.

## Giao diện theo dõi cục bộ

Cài thêm Streamlit trong môi trường dự án và mở dashboard trên máy hiện tại:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dashboard.txt
.\.venv\Scripts\python.exe -m streamlit run dashboard/app.py --server.address 127.0.0.1
```

Mở địa chỉ localhost do Streamlit in ra. Trang Tổng quan, Bảo mật và Lịch sử đọc kết quả đã lưu trong `experiments/`; Bảo mật và Lịch sử cho phép chọn phiên để xem. Trang Huấn luyện cho phép chọn phiên bình thường ở chế độ Smoke (1 vòng) hoặc Full (10 vòng), chọn baseline full đã nghiệm thu tương thích, và đặt ngưỡng L2. Kịch bản giả lập poisoning chạy smoke một vòng. Baseline được chọn cung cấp trọng số khởi tạo của lần FL, không dùng checkpoint tốt nhất của một phiên FL trước. Cần bật Docker Desktop và chuẩn bị dữ liệu, baseline, mạng blockchain như phần hướng dẫn bên dưới. Các chỉ số là Validation, không phải Test.

Giao diện kiểm tra container theo đúng project Docker của phiên được chọn; nếu không truy cập được Docker thì báo trạng thái không xác định. Phiên đã kết thúc thường không còn container vì launcher tự dọn. Nhật ký và kết quả phiên mới nằm trong `experiments/`; log khởi chạy từ dashboard nằm trong `experiments/dashboard_logs/`. Giữ tiến trình Streamlit hoạt động trong khi phiên chạy. Tắt Streamlit bằng `Ctrl+C` sau khi phiên kết thúc; dashboard hiện không có nút dừng an toàn hoặc tự nối lại tiến trình sau khi khởi động lại ứng dụng.

Ngưỡng kiểm tra là thử nghiệm và không đảm bảo phát hiện mọi kiểu poisoning. Không mở giao diện này ra mạng công cộng: đây là công cụ demo cục bộ có thể khởi chạy Docker, chưa có hệ thống đăng nhập.

## Lệnh nhanh theo giai đoạn

Chạy các lệnh từ thư mục gốc trong PowerShell. Trước tiên cài môi trường, đặt đủ năm file dữ liệu gốc vào `data/raw/` (hoặc dùng bộ dữ liệu đã chuẩn bị đúng cấu trúc), rồi bật Docker Desktop. Các lệnh FL cần dữ liệu và baseline phù hợp; blockchain độc lập không cần chạy FL trước.

### Chuẩn bị dữ liệu và baseline

```powershell
python scripts/project.py setup
python scripts/project.py data
python scripts/project.py baseline --mode smoke
python scripts/project.py baseline --mode full
```

### Giai đoạn 2: Federated Learning

Chạy thử một vòng trước; khi đạt yêu cầu mới chạy đủ 10 vòng:

```powershell
python scripts/project.py train --mode smoke
python scripts/project.py train --mode full
```

### Blockchain độc lập

Tạo mạng một lần, sau đó dùng `up` để bật lại mạng đã chuẩn bị. `verify` kiểm tra mạng; `down` dừng node mà vẫn giữ dữ liệu và khóa cục bộ.

```powershell
python scripts/project.py blockchain prepare
python scripts/project.py blockchain up
python scripts/project.py blockchain verify
python scripts/project.py blockchain down
```

### Giai đoạn 3: Federated Learning kết hợp blockchain

Sau khi đã có baseline full đạt yêu cầu, lệnh đầu chuẩn bị mạng và chạy thử một vòng; suite chạy các phiên đối chứng, phiên FL + blockchain và kịch bản kiểm chứng:

```powershell
.\.venv\Scripts\python.exe scripts/run_phase3.py --prepare-network --mode smoke
.\.venv\Scripts\python.exe scripts/run_phase3.py --suite
```

Để thử cơ chế phát hiện cập nhật có độ lớn bất thường trước FedAvg và kịch bản model poisoning, xem [hướng dẫn bộ kiểm tra thử nghiệm](docs/PHASE3.md#thử-nghiệm-phát-hiện-cập-nhật-có-độ-lớn-bất-thường). Tính năng được bật riêng bằng `--update-norm-ratio` và chưa chứng minh khả năng chặn mọi kiểu poisoning.

Xem [hướng dẫn giai đoạn 3](docs/PHASE3.md) để biết các lệnh chạy riêng một phiên, chạy đối chứng FL không blockchain, tạo báo cáo và xử lý suite bị gián đoạn. Blockchain ở giai đoạn 2 là mạng độc lập; chạy `blockchain up` không tự tích hợp mạng đó vào FL.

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

Sau khi một lần `full` được nghiệm thu, chương trình tự tạo hai biểu đồ mới từ tập Validation trong `reports/figures/<ten_run>/`:

- `federated_training.png`: loss và Macro F1 theo từng vòng.
- `federated_confusion_matrix.png`: ma trận nhầm lẫn của mô hình FL được chọn.

Chế độ `smoke` chỉ kiểm tra một vòng và không tự tạo biểu đồ. Nếu tạo ảnh gặp lỗi sau khi train đã thành công, console báo lỗi và hướng dẫn lệnh chạy lại; kết quả huấn luyện vẫn nằm trong `experiments/<ten_run>/`.

Nếu muốn so sánh thêm với baseline, dùng `scripts/report_federated.py --run experiments/<ten_run>`. Báo cáo so sánh chỉ chạy khi các điều kiện công bằng được đáp ứng, bao gồm cùng số lượt học; baseline có thể dừng sớm. Biểu đồ FL tự động không phụ thuộc điều kiện này.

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

## Giai đoạn 3: FL + blockchain

Hướng dẫn cấu trúc, luồng chạy, lệnh Docker tự động và kết quả: [docs/PHASE3.md](docs/PHASE3.md).

```powershell
.venv\Scripts\python.exe scripts/run_phase3.py --prepare-network --mode smoke
.venv\Scripts\python.exe scripts/run_phase3.py --suite
```

Suite tạo kết quả mới trong `experiments/`, xuất báo cáo `reports/phase3_completion.json` và biểu đồ trong `reports/figures/phase3_<thời điểm>/`. Các phiên trung thực chạy đủ 10 vòng với 1 server + 3 client; Besu chạy thêm 4 validator. Khóa được tạo tự động và chỉ mount vào đúng vai trò.
Kết quả giai đoạn 3: [Báo cáo kiểm thử tích hợp](reports/phase3_integration_report.md), [số liệu JSON](reports/phase3_completion.json), [bảng so sánh CSV](reports/phase3_training_comparison.csv). Đường dẫn bộ biểu đồ mới nằm trong trường `figures` của JSON. Báo cáo nêu rõ giới hạn: hash/chữ ký hợp lệ không tự phát hiện model bị đầu độc trước khi client cam kết.
