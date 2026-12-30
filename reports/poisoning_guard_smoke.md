# Thử nghiệm bộ kiểm tra độ lớn cập nhật

Ngày chạy: 29/12/2026. Hai phiên smoke dùng cùng cấu hình, dữ liệu Phase 1, khởi tạo baseline và image; mỗi phiên chạy tối đa một vòng với ba client và blockchain Besu bốn validator. Bộ kiểm tra bật với tỷ lệ 10 lần trung vị L2 của ba delta. Tập Test không được mount hoặc đọc. Các dữ liệu và thư mục `experiments/` là dữ liệu cục bộ, không nằm trong Git.

| Phiên | L2 client 1 | L2 client 2 | L2 client 3 | Ngưỡng | Kết quả |
|---|---:|---:|---:|---:|---|
| Bình thường | 6.846 | 6.917 | 6.926 | 69.168 | Chấp nhận cả ba; tổng hợp, chốt trên chain và đánh giá thành công |
| `poison_before_commit` | 684.146 | 6.911 | 6.938 | 69.384 | Từ chối client 1 trước FedAvg; hủy vòng được xác nhận trên chain |

Client tấn công nhân delta sau huấn luyện 100 lần, sau đó ghi hash và ký hợp lệ. Do đó chữ ký/hash hợp lệ không đủ để đánh giá chất lượng cập nhật; trong thử nghiệm này bộ kiểm tra độ lớn bổ sung phát hiện được cập nhật đó. Phiên bị từ chối không tạo checkpoint cho vòng bị hủy. Flower ghi lỗi ServerApp vì vòng cố ý bị hủy; `acceptance.json` của launcher ghi `expected_rejection` sau khi xác minh trạng thái chain.

- Bằng chứng bình thường: `experiments/federated_smoke_20261229T142500_730312Z/acceptance.json` và `server/update_guard_round_001.json`.
- Bằng chứng tấn công: `experiments/federated_smoke_20261229T143103_599320Z/acceptance.json`, `server/update_guard_round_001.json`, `server/integrity_failure.json` và `server/ledger_state.json`.

Đây là hai phiên trên một cấu hình và một kịch bản tấn công, không đủ để ước lượng tỷ lệ phát hiện hoặc báo động nhầm. Ngưỡng 10 chưa được hiệu chỉnh có hệ thống. Một client hợp lệ với dữ liệu khác biệt có thể bị từ chối; cập nhật độc hại nhỏ, backdoor hoặc nhiều client phối hợp có thể không bị phát hiện. Bộ kiểm tra tắt mặc định; hướng dẫn chạy tại `docs/PHASE3.md`.
