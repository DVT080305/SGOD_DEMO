# Báo cáo kiểm thử tích hợp giai đoạn 3

Thời điểm UTC: `20261220T075853_116912Z`. Trạng thái bộ kiểm thử: **đạt các điều kiện kiểm chứng giai đoạn 3**.

## Đối chiếu phạm vi

Đã có contract lưu hash model; module kết nối và kiểm tra tính toàn vẹn trước cập nhật global; bộ kiểm thử tích hợp có các kịch bản tấn công giả lập. Mạng permissioned dùng 4 validator Besu QBFT. FL gồm 1 server và 3 client CNN. Cơ chế này kiểm chứng cam kết, danh tính và độ mới của cập nhật; không chứng minh client huấn luyện trung thực.

## Dữ liệu và điều kiện đối chứng

Mỗi vòng dùng 323,088 sequence Train, chia trên đúng 3 client. Đánh giá trên 67,160 sequence Validation; Test không được mount hoặc đọc. Hai phiên chính cùng seed, model khởi tạo, source, image, optimizer, số epoch local và số vòng. Mỗi client train 1 epoch local mỗi vòng; không early stop phiên FL.

Hash manifest: `3bd1adda90177267574c7c2f94756a10567b717c191963ad2f7234344fe2fb78`.

Hash state khởi tạo: `19f76dfa02a7b792f5db8f9b1e3630a9cfec6e4669fbfd921784423c5ae99bdb`.

## Kết quả Validation của checkpoint tốt nhất

| Phiên | Số vòng | Accuracy | Macro Precision | Macro Recall | Macro F1 | Thời gian (s) |
|---|---:|---:|---:|---:|---:|---:|
| control_full | 10 | 99.9672% | 99.8460% | 99.9383% | 99.8920% | 774.26 |
| honest_full | 10 | 99.9762% | 99.9047% | 99.9404% | 99.9225% | 916.59 |

Hash global trùng khớp giữa hai phiên ở mọi vòng: **False**. Checkpoint tốt nhất đã được nạp lại và tái hiện kết quả Validation. Từng vòng có đủ 3 cập nhật, được xác minh trước FedAvg; hash kết quả đã Finalized và được đọc lại nhất quán trên 4 validator.

## Kiểm thử tấn công

| Kịch bản | Kết quả | Hủy vòng đã xác nhận |
|---|---|---|
| tamper_after_commit | rejected_before_fedavg | True |
| replay | rejected_before_fedavg | True |
| forged_signature | rejected_before_fedavg | True |
| missing_commit | rejected_before_fedavg | True |
| poison_before_commit | accepted_known_limitation | False |

Bốn tình huống vi phạm toàn vẹn/độ mới/danh tính phải bị từ chối trước tổng hợp và không tạo checkpoint cho vòng lỗi. Với `tamper_after_commit`, client đã tự tính lại hash và ký phản hồi hợp lệ, nhưng hash vẫn không khớp cam kết bất biến trên chain. Với replay, vòng 1 vẫn hợp lệ; vòng 2 bị hủy.

`poison_before_commit` là **giới hạn được kiểm chứng**: client nhân delta model 100 lần trước khi cam kết, sau đó ký và ghi đúng hash. Cơ chế toàn vẹn vẫn chấp nhận. Macro F1 một vòng trung thực: **98.1753%**; một vòng bị đầu độc: **19.5692%**. Không được diễn giải kết quả này là blockchain đã ngăn mọi Model Poisoning. Cần cơ chế đánh giá chất lượng cập nhật/robust aggregation riêng nếu mở rộng mục tiêu đó.

## Chi phí quan sát

Chênh lệch wall time của một cặp chạy: **+18.38%**. Timer server gồm Validation ban đầu, train, xác thực/chốt chain, Validation sau vòng và reload checkpoint; không gồm build image, dựng node hoặc deploy contract. Chỉ có một cặp chạy tuần tự trên tài nguyên Docker dùng chung; đây là số đo quan sát, chưa phải kết luận thống kê về overhead.

Có 50 giao dịch huấn luyện và 2 giao dịch setup. Thời gian xác nhận median 1.300s, p95 2.069s. Tổng byte giao dịch huấn luyện đã ký: 13,059. Số byte này và tensor payload trong CSV không bao gồm gossip, block hoặc overhead giao thức; không phải băng thông dây mạng thực tế.

## Giới hạn và phần còn lại

Server được tin cậy thực thi module kiểm tra và phép FedAvg; contract không tính CNN hoặc kiểm chứng trực tiếp phép tổng hợp. Bốn validator cùng máy không phải bốn miền lỗi vật lý. Flower dùng transport không TLS trong mạng Docker nội bộ. Test độc lập, đánh giá toàn diện nhiều seed/nhiều dạng poisoning, băng thông thực tế và tổng kết dự án thuộc giai đoạn 4.

## Bằng chứng và chạy lại

- [Cấu trúc, hàm/class, luồng chạy và lệnh](../docs/PHASE3.md).
- [Kết quả có cấu trúc](phase3_completion.json), [bảng đối chứng](phase3_training_comparison.csv), [kết quả tấn công](phase3_attack_results.csv), [giao dịch](phase3_transactions.csv).
- [Checksum bằng chứng](phase3_evidence_sha256.json).
- Biểu đồ PNG/SVG: `reports/figures/phase3_20261220T075853_116912Z`.
- Các thư mục phiên được ghi trong `phase3_completion.json`; mỗi phiên giữ acceptance, history, checkpoint hoặc bằng chứng lỗi, trạng thái chain và log Docker.

```powershell
.venv\Scripts\python.exe scripts/run_phase3.py --prepare-network --suite --results reports/phase3_runs_new.json
```

## Kiểm tra cuối trên bộ kết quả này

76 kiểm thử Python đã đạt; 100 kiểm tra contract có source hash trùng với contract hiện tại. Đã kiểm tra 247 checksum bằng chứng, đọc trực tiếp state trong checkpoint để đối chiếu với history và hash chain, xác nhận không có checkpoint cho vòng bị hủy và dữ liệu giai đoạn 1 giữ nguyên. Các container thí nghiệm đã được dừng; checkpoint, log và volume blockchain được giữ lại.

Bằng chứng: [kiểm thử Python](phase3_unit_tests.json), [kiểm tra artifact](phase3_artifact_audit.json), [kiểm thử contract](phase3_contract_cancellation_tests.json).

Cách đọc khác biệt hash giữa hai phiên độc lập và kiểm chứng hash trong từng phiên: xem mục cuối của [hướng dẫn giai đoạn 3](../docs/PHASE3.md).