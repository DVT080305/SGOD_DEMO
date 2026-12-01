# CNN: train/evaluate và chạy thử

Chạy từ thư mục SGOD_data, dùng Python 3.12 trong .venv.
Đây là bước đầu giai đoạn 2: baseline CNN tập trung. Docker/Flower chưa được triển khai.

## Mã nguồn

- src/sgod/models/cnn_1d.py: ba convolution nhân quả, kênh 32/64/64, đầu vào [B,64,24], đầu ra [B,5].
- src/sgod/training/engine.py: seed, DataLoader, trọng số lớp, train/evaluate dùng chung.
- src/sgod/training/baseline.py: kiểm tra manifest/hash, chạy thí nghiệm, chọn checkpoint bằng Validation.
- src/sgod/evaluation/metrics.py: Accuracy, Precision/Recall/F1 từng lớp, Macro F1, confusion matrix.
- configs/baseline.json: cấu hình, mặc định CPU.

CNN ghép biểu diễn frame cuối, trung bình biểu diễn cả cửa sổ và đặc trưng frame cuối.
Nhãn là nhãn frame cuối, đúng quy tắc tiền xử lý. Không dùng BatchNorm.
CrossEntropy nhận logits. Trọng số bằng nghịch đảo căn số sequence mỗi lớp trong toàn Train,
chuẩn hóa trung bình bằng 1; không suy từ Validation hoặc tập con smoke.
Loss báo cáo gồm CE thường và objective_loss có trọng số, cộng theo tổng trọng số mẫu.
Gradient được kiểm tra hữu hạn và clip norm 5. Optimizer AdamW.

## Cài và chạy thử

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-training.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_training.py -v
.\.venv\Scripts\python.exe scripts/train_baseline.py --mode smoke
```

Smoke chọn có seed 64 sequence/lớp từ Train (320 mẫu) và 32 sequence/lớp từ Validation
(160 mẫu), batch 128: 3 batch train và 2 batch evaluate. Chạy evaluate lại sau khi nạp
checkpoint, tổng cộng 2 lượt Validation. Tập con cân bằng chỉ để kiểm tra code:
điểm số không đại diện cho phân bố thật hoặc chất lượng mô hình.

Mỗi lần chạy tạo experiments/baseline_smoke_<UTC timestamp>/ riêng, gồm config.json,
provenance.json, history.json, acceptance.json, validation_metrics.json, confusion matrix CSV,
train_indices.npy, validation_indices.npy, initial_weights.pt, best.pt và last.pt.
Checkpoint lưu model/optimizer, cấu hình, thứ tự nhãn, trọng số, chỉ số tập con và manifest giai đoạn 1.
Nạp bằng weights_only=True, map_location CPU, state_dict strict.
Dữ liệu Train/Validation được đọc mmap và đối chiếu hash; không ghi vào dữ liệu giai đoạn 1.

## Đánh giá checkpoint

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_baseline.py --checkpoint experiments/<run>/best.pt --split validation --output experiments/<run>/reevaluation.json
```

Checkpoint smoke tự dùng lại đúng tập con Validation. Checkpoint full dùng toàn bộ Validation.
Test chỉ có thể được yêu cầu rõ qua --split test với checkpoint full; chưa chạy Test ở bước này.

## Huấn luyện đầy đủ sau khi duyệt bước chạy thử

```powershell
.\.venv\Scripts\python.exe scripts/train_baseline.py --mode full
```

Tối đa 10 epoch, dừng nếu Macro F1 Validation không tăng trong 3 epoch.
best.pt chọn theo Macro F1 Validation; last.pt là epoch cuối đã chạy.
Chưa hỗ trợ resume qua CLI; mỗi lệnh tạo một thí nghiệm mới.
Cấu hình khởi đầu chưa được tối ưu. Kết quả cần được so sánh theo cùng ngân sách huấn luyện
với FL ở bước sau. Các bài kiểm thử hiện tại chạy CPU; bản CUDA cần cài PyTorch tương ứng.
requirements-training-lock.txt ghi môi trường đã dùng, không thay đổi lock giai đoạn 1.

Tham khảo API: [CrossEntropyLoss](https://docs.pytorch.org/docs/2.15/generated/torch.nn.CrossEntropyLoss.html),
[torch.load](https://docs.pytorch.org/docs/2.15/generated/torch.load.html).

## Xuất biểu đồ sau lần train full

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-plots.txt -c requirements-training-lock.txt
.\.venv\Scripts\python.exe scripts/report_baseline.py --run experiments/<baseline_full_run>
```

Lệnh chỉ đọc kết quả đã lưu của run có acceptance.json đạt passed; không train lại và không mở Test.
Xuất history.csv, per_class_metrics.csv, baseline_summary.json trong thư mục run và hai ảnh
learning_curves.png, validation_confusion_matrix.png trong reports/figures/<run>/.
Bản tóm tắt của lần xuất gần nhất ở reports/phase2_baseline_completion.json.
Train metrics được đo trong lúc optimizer cập nhật trọng số; Validation được đo sau mỗi epoch.


## Federated Learning trên Docker: 1 server + 3 client

Cấu hình ở configs/federated.json; mã nguồn ở src/sgod/federated/; Dockerfile ở
infrastructure/docker/Dockerfile và Compose ở compose.yaml. Dùng Docker Desktop Linux containers.

Chạy thử một round thật, mỗi client train toàn bộ dữ liệu riêng trong 1 local epoch:

```powershell
.\.venv\Scripts\python.exe scripts/run_federated.py --mode smoke
```

Lệnh tạo experiments/federated_smoke_<UTC timestamp>/, kiểm tra hash dữ liệu, build image
sgod-fl:0.1.0, bật bốn container, chờ healthy, gửi lệnh train Flower, kiểm tra kết quả,
rồi dừng bốn container của run đó. Image và mọi kết quả trên máy được giữ lại.
Chỉ bật Docker/Compose sẽ khởi động hạ tầng; training bắt đầu khi gửi lệnh flwr run.
Các lần chạy tạo thư mục và tên Compose project mới; không hỗ trợ resume một run đã bắt đầu.

Chuẩn bị input mà chưa bật container/train:

```powershell
.\.venv\Scripts\python.exe scripts/run_federated.py --mode smoke --prepare-only
.\.venv\Scripts\python.exe scripts/run_federated.py --run experiments/<prepared_run>
```

Giữ container sau khi chạy để xem Docker Desktop: thêm --keep-running.
Tên project nằm trong run.json; file compose.env dùng được với --env-file của Docker Compose.
Chạy full 10 round chỉ khi hoàn tất kiểm tra một round:

```powershell
.\.venv\Scripts\python.exe scripts/run_federated.py --mode full
```

Client chỉ mount Train của mình ở /dataset, read-only; server chỉ mount Validation và
initial_weights.pt của baseline, read-only. Không mount Test hoặc dữ liệu gốc.
Bốn container dùng mạng Docker nội bộ, không publish cổng ra host.
Mỗi client giới hạn 2 CPU và 1536 MB RAM; server 2 CPU và 2560 MB RAM.
Docker hiện được cấp khoảng 8 GB RAM. Evaluate CNN chạy trong process riêng để giữ heartbeat của Flower.
Flower 1.44.0 dùng subprocess mode để giữ đúng bốn container. Runtime không tự cài thêm dependency.
Base image Python 3.12.14 được chốt theo digest; phiên bản thư viện thực tế nằm trong
container_requirements.log của từng run. requirements-federated-lock.txt ghi môi trường host.

FedAvg dùng trọng số số sequence từng client: 107800 / 107685 / 107603.
Mỗi round phải có đủ ba cập nhật đúng ID, round, số mẫu, schema và không NaN/Inf.
Kết quả tổng hợp của Flower được đối chiếu bằng phép tính float64 độc lập.
CNN, dữ liệu, class weights, learning rate, weight decay và initial weights khớp baseline.
AdamW được khởi tạo lại ở từng client mỗi round; baseline giữ optimizer qua các epoch.
Vì thế đây là cùng mô hình/dữ liệu/ngân sách local epochs, có khác biệt chính sách optimizer.
Cấu hình full 10 round x 1 local epoch cho mỗi mẫu Train được học 10 lần, giống baseline 10 epoch.
Số batch optimizer có thể chênh nhẹ do mỗi client có batch cuối riêng.

Kết quả:
- run.json: cấu hình, hash source, nguồn dữ liệu và trọng số khởi tạo.
- image.json, container_inspect.log, mount_acceptance.json: image/container và kiểm tra mount.
- build.log, startup.log, training.log, container_logs.log, shutdown.log: log vận hành.
- client_1..3/round_001.json: số mẫu, loss và hash model vào/ra của client.
- server/history.json: metrics Validation round 0 và sau mỗi round, kiểm tra FedAvg.
- server/best.pt, server/last.pt: checkpoint toàn cục.
- server/validation_metrics.json và validation_confusion_matrix.csv: kết quả checkpoint tốt nhất.
- acceptance.json: nghiệm thu chỉ ghi passed khi chạy đủ round và mọi kiểm tra đạt.
- reports/federated_current.json: trỏ đến run hoàn tất gần nhất.

Round 0 chỉ đo mô hình chưa train, không tham gia chọn best.pt.
Một round smoke dùng đủ Train/Validation nhưng chỉ nhằm kiểm tra luồng FL;
không so trực tiếp chất lượng với baseline đã học 10 epoch.
Byte truyền được ghi là dung lượng tensor model, chưa bao gồm overhead mạng.
Tham khảo kiến trúc: https://flower.ai/docs/framework/docker/run-as-subprocess.html


## So sánh baseline và FL đầy đủ

Chỉ chạy trên run full đã có acceptance.json trạng thái passed:

```powershell
.\.venv\Scripts\python.exe scripts/report_federated.py --run experiments/<federated_full_run>
```

Lệnh đối chiếu source, cùng phiên bản dữ liệu, ngân sách lượt học và log client/server;
xuất comparison.csv, per_class_comparison.csv, round_metrics.csv, comparison_summary.json.
Biểu đồ PNG/SVG nằm trong reports/figures/<run>/. Bản tổng hợp hiện tại:
reports/phase2_training_comparison.json và reports/phase2_completion.json.

Benchmark CPU dùng cùng 160 input Validation, warm-up 50 lần/model rồi đo 500 cặp
baseline/FL với thứ tự luân phiên, Torch 2 thread; báo median/p95 cho batch 1 và 128.
Đây là thời gian model tính logits trên input đã nằm trong RAM; chưa bao gồm thu nhận CAN,
tạo đặc trưng, đọc đĩa, argmax, serialize hoặc mạng. Không dùng Test.
CPU inference được đo trên cùng máy host, không nên suy ra lợi thế tốc độ của thuật toán FL
chỉ từ khác biệt nhỏ giữa hai checkpoint có cùng kiến trúc.

Ngân sách 10 epoch/10 round được đối chiếu theo cùng Train pool. Baseline giữ trạng thái
AdamW giữa các epoch; client FL reset AdamW mỗi round. Đây là một seed và một temporal
Validation split, chưa phải kết luận về các xe hoặc cuộc tấn công ngoài dataset.
