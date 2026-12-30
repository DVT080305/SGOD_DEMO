# Giai đoạn 3: Federated Learning kết hợp blockchain

## Chạy lại từ máy thành viên

Mở Docker Desktop ở chế độ Linux containers. Dùng Python 3.12 và Node.js/npm (trình biên dịch Solidity 0.8.30 được gọi qua npx). Chuẩn bị 5 file dữ liệu và chạy bước dữ liệu/baseline trong README trước. Không đưa dataset, khóa riêng, `.venv` hoặc thư mục `experiments` lên GitHub.

```powershell
python scripts/project.py setup
.venv\Scripts\python.exe scripts/run_phase3.py --prepare-network --mode smoke
.venv\Scripts\python.exe scripts/run_phase3.py --suite
```

Lệnh đầu xây mạng và thử một vòng. Lệnh `--suite` chạy hai phiên 10 vòng (đối chứng FL và FL + blockchain), một phiên trung thực một vòng và năm kịch bản tấn công. Chương trình tự tạo cấu hình, khóa, contract và các container; không sửa địa chỉ contract hoặc RPC bằng tay. Các phiên chạy tuần tự để phù hợp Docker khoảng 8 GiB RAM. Image và dữ liệu nằm trên máy; lần chạy đầu cần Internet để tải thư viện/image/compiler.

```powershell
# Một phiên FL + blockchain đủ 10 vòng
.venv\Scripts\python.exe scripts/run_phase3.py --mode full
# Chỉ đối chứng FL không blockchain
.venv\Scripts\python.exe scripts/run_phase3.py --control --mode full
# Chỉ thử sửa trọng số sau khi đã ghi hash
.venv\Scripts\python.exe scripts/run_phase3.py --attack tamper_after_commit
# Tạo lại biểu đồ từ các kết quả suite đã chấp nhận
.venv\Scripts\python.exe scripts/report_phase3.py
# Chỉ tạo báo cáo dung lượng raw data và payload tensor FL
.venv\Scripts\python.exe scripts/report_phase3.py --bandwidth-only
# Chạy kiểm thử tự động
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

`reports/phase3_runs.json` ghi các phiên đã hoàn tất để chạy tiếp suite bị ngắt. Muốn làm một bộ thí nghiệm mới, dùng `--suite --results reports/phase3_runs_new.json`; chương trình không ghi đè checkpoint cũ. `--no-build` chỉ dùng khi image hiện tại đã được xây từ đúng source hiện tại. Các container được dừng sau mỗi phiên; volume blockchain và bằng chứng được giữ lại. Nếu lệnh bị dừng cưỡng bức, dùng project name và compose trong chính thư mục phiên đó để `docker compose --project-name <project_name> -f <run>/compose.phase3.json down`, rồi tạo phiên mới; không dùng lại phiên đã bắt đầu.

## Cấu trúc và trách nhiệm

| File | Vai trò |
|---|---|
| `contracts/ModelUpdateRegistry.sol` | Lưu quyền server, 3 địa chỉ client, cấu hình phiên, hash đầu vào/cập nhật/đầu ra và trạng thái vòng. |
| `contracts/compiler.json`, `scripts/compile_contract.py` | Biên dịch Solidity 0.8.30, xuất ABI/bytecode và hash source. |
| `infrastructure/blockchain/` | Dựng 4 validator Besu QBFT, genesis, danh sách tài khoản/node được phép và khóa cục bộ. |
| `src/sgod/blockchain/gateway.py` | `Gateway.rpc/view/transact/round`: đọc RPC, mã hóa ABI, ký giao dịch bằng eth-account, chờ receipt và đối chiếu 4 validator. Không ghi khóa vào log. |
| `src/sgod/blockchain/coordinator.py` | `schema_digest`: định danh cấu trúc model và thứ tự đặc trưng. `proof_payload/sign_proof/check_signature`: ký và xác nhận bằng chứng cập nhật. `Coordinator.open_round/check_input/commit/verify/finalize/abort`: nối contract với luồng FL. |
| `src/sgod/blockchain/deploy.py` | Tác vụ riêng dùng admin triển khai contract, server đăng ký phiên thật; xuất manifest công khai, không chứa khóa. |
| `src/sgod/blockchain/verify_run.py` | Đọc lại trạng thái các vòng từ cả 4 validator sau khi FL kết thúc. |
| `src/sgod/federated/client_app.py` | Train trên phân vùng riêng; kiểm tra đầu vào trên chain; ghi hash cập nhật; trả trọng số cùng chữ ký và mã giao dịch. Có các nhánh mô phỏng tấn công qua cấu hình. |
| `src/sgod/federated/strategy.py` | Kiểm tra đủ 3 client, số mẫu, tensor, chữ ký, giao dịch và hash chain trước FedAvg. Kiểm tra phép cộng trọng số độc lập rồi chốt hash global lên chain. |
| `src/sgod/federated/server_app.py` | Điều phối Flower, đánh giá Validation, chỉ lưu checkpoint sau khi vòng đã được chốt hợp lệ. |
| `scripts/run_phase3.py` | Chuẩn bị cấu hình và Docker Compose cho từng phiên; kiểm tra mount, khóa đúng vai trò, kết quả và hash source/dữ liệu; xuất acceptance. |
| `scripts/report_phase3.py` | Đối chiếu ngân sách huấn luyện, tổng hợp kết quả, giao dịch, tấn công và xuất PNG/SVG/CSV/JSON. |
| `tests/test_blockchain_fl.py` | Kiểm tra chữ ký theo domain/vòng/node, thứ tự xác thực trước FedAvg và xử lý lỗi theo nguyên tắc dừng. |

## Luồng chạy

1. Lấy cùng `initial_weights.pt` chưa huấn luyện của baseline, cùng seed, manifest, 323.088 mẫu Train và 67.160 mẫu Validation của giai đoạn 2. Không mount Test.
2. Tạo 4 validator và triển khai contract. Đăng ký phiên: tổng số vòng, hash model đầu, hash schema, hash manifest, 3 địa chỉ và số mẫu client.
3. Server mở vòng trên chain và gửi global model. Client kiểm tra đúng vòng mở và hash đầu vào rồi huấn luyện CNN trên phân vùng Train riêng.
4. Mỗi client tự ký giao dịch ghi hash model sau train. Chữ ký phản hồi gắn với chain, contract, run, schema, vòng, node Flower, địa chỉ client, số mẫu, hash đầu/vào và giao dịch.
5. Server tính lại hash trọng số nhận, kiểm tra chữ ký, đọc bản ghi bất biến và kiểm tra receipt/giao dịch. Chỉ khi cả ba client đạt yêu cầu mới gọi FedAvg có trọng số theo số mẫu.
6. Server kiểm tra kết quả FedAvg độc lập, chốt hash global trên chain, sau đó đánh giá Validation và lưu checkpoint/history.
7. Nếu thiếu/sai cập nhật: không tổng hợp vòng đó, gửi giao dịch hủy và giữ bằng chứng. Nếu chain không truy cập được: dừng, ghi lỗi; không tự bỏ qua kiểm tra blockchain.
8. Đọc lại trạng thái chain trên 4 validator, kiểm tra checkpoint/history, dừng container và tạo báo cáo.

## Kịch bản kiểm chứng

### Thử nghiệm phát hiện cập nhật có độ lớn bất thường

Có thể bật bộ kiểm tra thử nghiệm cho từng phiên FL + blockchain bằng ngưỡng tỷ lệ so với trung vị độ lớn cập nhật L2 của ba client:

```powershell
.\.venv\Scripts\python.exe scripts/run_phase3.py --mode smoke --update-norm-ratio 10
.\.venv\Scripts\python.exe scripts/run_phase3.py --mode smoke --attack poison_before_commit --update-norm-ratio 10 --no-build
```

Lệnh thứ nhất chạy ba client bình thường; lệnh thứ hai dùng client giả lập nhân delta 100 lần. Mỗi vòng ghi `server/update_guard_round_001.json` (theo số vòng), gồm L2 của từng client, trung vị, ngưỡng và danh sách bị đánh dấu. Nếu bất kỳ client vượt ngưỡng, server dừng trước FedAvg và yêu cầu hủy vòng trên chain; trạng thái hủy thực tế được ghi trong `server/integrity_failure.json`. Nếu blockchain không xác nhận được hủy, lỗi và trạng thái chưa xác nhận vẫn được ghi lại.

Bộ kiểm tra mặc định tắt để giữ khả năng tái hiện các thí nghiệm cũ; `--update-norm-ratio` chỉ áp dụng cho lần chạy riêng, không áp dụng cho `--suite` cũ. Giá trị 10 là ngưỡng thử nghiệm, không phải ngưỡng đã tối ưu. Ba client là quá ít để suy ra phân phối đáng tin cậy; dữ liệu không đồng nhất có thể gây báo động nhầm. Một client độc hại với delta nhỏ, tấn công có mục tiêu/backdoor, hoặc nhiều client phối hợp vẫn có thể vượt qua. Cần kiểm thử nhiều seed, phân phối dữ liệu và mức tấn công trước khi đánh giá khả năng phòng thủ; không dùng tập Test để chọn ngưỡng.

- `tamper_after_commit`: sửa tensor sau khi đã ghi hash; client vẫn tự tính lại hash và ký phản hồi mới. Phải bị từ chối vì khác bản ghi chain.
- `replay`: trả lại cập nhật vòng 1 ở vòng 2. Phải bị từ chối vì cũ vòng/đầu vào.
- `forged_signature`: chữ ký đúng định dạng nhưng do khóa khác tạo. Phải bị từ chối vì sai danh tính.
- `missing_commit`: có trọng số nhưng chưa ghi giao dịch. Phải bị từ chối.
- `poison_before_commit`: client nhân delta trọng số 100 lần rồi ghi hash và ký hợp lệ. Cơ chế toàn vẹn **vẫn chấp nhận**; biểu đồ đối chiếu với một vòng trung thực cho thấy ảnh hưởng chất lượng.

### Giới hạn chống Model Poisoning

Blockchain và chữ ký chỉ giúp xác minh danh tính, tính toàn vẹn và khả năng đối chiếu của hash/nhật ký cập nhật đã cam kết. Chúng không chứng minh trọng số có chất lượng hoặc client huấn luyện trung thực. Nếu client tạo trọng số độc hại trước rồi ghi đúng hash và ký giao dịch, dữ liệu vẫn toàn vẹn về mặt mật mã nên có thể được chấp nhận. Kịch bản `poison_before_commit` minh họa đúng giới hạn này; `poisoning_limitation.png` cho thấy ảnh hưởng lên Validation.

Đây là giới hạn đã được kiểm chứng, không phải tuyên bố blockchain ngăn được Model Poisoning. Các hướng có thể đánh giá ở giai đoạn 4:

- Thử robust aggregation như Krum hoặc Trimmed Mean với nhiều client hơn và các kịch bản Byzantine được kiểm soát. Cấu hình hiện có chỉ 3 client; không đủ cơ sở để khẳng định các phương pháp này chống được client độc hại. Cần đáp ứng giả định/số client của thuật toán và đo cả chi phí lẫn độ chính xác.
- Chấm điểm từng cập nhật trước khi aggregate bằng một validation set tin cậy do server kiểm soát (ví dụ so sánh metric của model sau cập nhật với global model). Không dựa riêng vào accuracy do client tự báo cáo; validation gate cũng cần kiểm tra các tấn công có mục tiêu/backdoor và cân nhắc rò rỉ dữ liệu.
- Kết hợp các biện pháp với kiểm tra norm/update bounds, thử nhiều seed và báo cáo false positive/false negative; không xem riêng một metric accuracy là bằng chứng cập nhật an toàn.

## Xem kết quả

- `reports/phase3_completion.json`: kết luận, metric, thời gian, giới hạn.
- `reports/phase3_training_comparison.csv`: đối chứng FL / FL + blockchain cùng 10 vòng.
- `reports/phase3_attack_results.csv`: kết quả các kịch bản.
- `reports/phase3_transactions.csv`: giao dịch, gas, thời gian xác nhận và số byte giao dịch đã ký.
- `reports/figures/phase3_<thời điểm>/`: biểu đồ train, thời gian vòng, xác nhận giao dịch, tấn công, poisoning và confusion matrix.
- `reports/phase3_bandwidth_comparison.csv` và `.json`: so sánh kích thước năm file dữ liệu raw (giả định tải tập trung một lần) với payload tensor upload/download mỗi round và tổng phiên FL.
- Khi chạy `--bandwidth-only`, biểu đồ nằm trong `reports/figures/phase3_bandwidth_<thời điểm>/`; khi chạy báo cáo suite đầy đủ, biểu đồ nằm cùng thư mục `reports/figures/phase3_<thời điểm>/` với các hình còn lại.
- `experiments/<run>/server/`: `best.pt`, `last.pt`, `history.json`, `validation_metrics.json`, `ledger_state.json`; phiên bị từ chối có `integrity_failure.json`.
- `experiments/<run>/client_1..3/`: log từng vòng và giao dịch riêng. `deployment/deployment.json` chứa địa chỉ contract/hash công khai; khóa nằm riêng trong network run và không lên GitHub.

Báo cáo bandwidth đối chiếu số byte tensor đã ghi trong acceptance của phiên FL + blockchain full với tổng `size_bytes` từ raw-data audit có hash khớp manifest giai đoạn 1. Bảng tách uplink, downlink, mỗi round và tổng phiên. Phần raw là kịch bản giả định gửi toàn bộ raw dataset tới một máy chủ một lần; repo không gửi raw dataset qua mạng để đo thực nghiệm. Đây là so sánh dung lượng payload, không phải throughput hoặc lưu lượng trên dây: không tính Flower/serialization, TCP/IP, TLS, Docker hay gossip blockchain. Byte giao dịch blockchain được báo cáo riêng.

Với bằng chứng hiện có, năm file raw là **945,853,601 bytes (902.04 MiB)**. Mỗi round trao đổi **390,588 bytes upload** và **390,588 bytes download**; sau 10 rounds là **3,905,880 bytes mỗi chiều**, tổng hai chiều **7,811,760 bytes (7.45 MiB)**. Theo phép so sánh dung lượng này, raw dataset một lần lớn hơn khoảng **121 lần** tổng payload FL hai chiều trong 10 rounds. Đây là ước lượng workload cụ thể, không phải kết luận về throughput hoặc băng thông thực tế trên một mạng triển khai.

## Phạm vi kết luận

Blockchain bảo vệ khả năng đối chiếu nguồn gốc và toàn vẹn cập nhật đã cam kết; nó không chứng minh client huấn luyện trung thực hoặc tự phát hiện Model Poisoning được cam kết hợp lệ. Hướng phát triển cho giai đoạn 4 gồm đánh giá robust aggregation (Krum/Trimmed Mean) với quy mô client phù hợp và kiểm tra từng cập nhật trên validation set tin cậy trước FedAvg. Contract không chạy CNN hoặc tự tính FedAvg, vì vậy server phải thực thi module kiểm tra đúng. Chưa có robust aggregation, zero-knowledge proof hoặc bộ phát hiện poisoning. Bốn validator trên cùng máy là mô hình thử nghiệm, không phải bốn miền lỗi vật lý độc lập. Flower đang dùng mạng Docker nội bộ không TLS; triển khai thật cần TLS/xác thực. Số byte tensor/giao dịch không phải băng thông thực tế. Thời gian từ một cặp chạy trên cùng máy chỉ là số đo thực nghiệm, chưa đủ kết luận thống kê. Đánh giá trên tập Test và tổng kết toàn dự án để giai đoạn 4.
## Đầu vào, đầu ra và nơi gọi các hàm chính

| Hàm/class | Đầu vào | Đầu ra | Được gọi từ |
|---|---|---|---|
| `Gateway(deployment, key_path, log_path)` | Manifest chain, đường dẫn khóa của một vai trò, đường dẫn log | Đối tượng RPC, chỉ khởi tạo khi chain ID và code contract hợp lệ | `Coordinator`, tác vụ deploy, tác vụ đọc lại chain |
| `Gateway.rpc(method, params, url)` | Tên RPC, tham số, validator đích | JSON kết quả; lỗi làm dừng luồng | Các hàm gateway và kiểm chứng |
| `Gateway.view(signature, types, values, returns)` | Chữ ký hàm Solidity, kiểu và giá trị ABI | Tuple đã giải mã; không ghi chain | Coordinator và verify job |
| `Gateway.transact(...)` | Hàm contract và giá trị ABI; hoặc bytecode deploy | Receipt thành công sau xác nhận 4 validator; ghi log transaction | Deploy, mở/ghi/chốt/hủy vòng |
| `schema_digest(state, dataset)` | Tên/kiểu/shape tensor và thứ tự features/labels | Chuỗi SHA-256 schema | Chuẩn bị phiên, kiểm tra từng node |
| `proof_payload(...)` | Domain chain/contract/run, client, vòng, node, hash, số mẫu, tx hash | Dictionary chỉ chứa metadata công khai | Client tạo phản hồi, server dựng nội dung kỳ vọng |
| `sign_proof(account, payload)` | Tài khoản của client, metadata chuẩn hóa | Chữ ký EIP-191 bằng eth-account | Client sau commit và nhánh mô phỏng tấn công |
| `check_signature(payload, signature, expected)` | Metadata, chữ ký, địa chỉ được phép | Không trả dữ liệu khi hợp lệ; ném lỗi khi sai | Server kiểm tra phản hồi; unit tests |
| `Coordinator(config, output, state)` | Cấu hình vai trò, thư mục output, schema model | Đối tượng chỉ dùng khóa vai trò đó; kiểm tra cấu hình đã đăng ký trên chain | Server/client app |
| `open_round(number, input_hash)` | Số vòng, hash global đầu vào | Giao dịch Open đã xác nhận | `StrictFedAvg.configure_train` |
| `check_input(number, input_hash)` | Số vòng, hash model nhận được | Cho đi tiếp nếu trạng thái Open và hash khớp | Client trước train/commit, server trước xác minh |
| `commit(number, node_id, input_hash, output_hash, count)` | Metadata cập nhật local | Chuỗi proof và chữ ký gắn với giao dịch | `client_app.train` sau train |
| `verify(number, node_id, input_hash, output_hash, count, client_id, audit)` | Metadata và hash do server tự tính, proof từ client | Bằng chứng signer/tx đã xác nhận; sai thì ném lỗi | `StrictFedAvg._aggregate_checked`, trước FedAvg |
| `finalize(number, output_hash)` | Số vòng và hash FedAvg đã kiểm tra | Vòng Finalized và hash global đã khớp | Strategy sau kiểm tra phép tổng hợp độc lập |
| `abort(error)` | Lỗi của vòng đang mở | File lỗi, giao dịch Cancelled nếu chain truy cập được; gọi lặp không ghi đè bằng chứng | Strategy và server khi bắt lỗi |
| `deploy.main()` | Các file config/public/ABI và hai khóa admin/server trong job riêng | `deployment.json` và log setup transaction | Container deploy do launcher gọi trước FL |
| `verify_run.main()` | Deployment manifest | `server/ledger_state.json`, các vòng được đối chiếu 4 validator | Launcher sau khi Flower dừng train |
| `run_phase3.execute(...)` | Network đã chuẩn bị, chế độ, kịch bản, bật/tắt chain | Thư mục phiên và acceptance hoặc FAILED | CLI đơn lẻ hoặc vòng lặp suite |
| `report_phase3.export(results_path)` | Bản đồ các phiên trong suite | Summary dictionary và các file báo cáo/biểu đồ | Sau suite hoặc CLI tạo lại biểu đồ |

Các hàm `client_app.train`, `server_app.main` và callback strategy do **Flower gọi**; chúng không phải HTTP controller tự viết. Có thể hiểu `Coordinator` tương đương service xử lý nghiệp vụ, `Gateway` tương đương adapter gọi dịch vụ bên ngoài, contract tương đương nơi lưu trạng thái có ràng buộc quyền và vòng đời. Model tensor vẫn truyền qua Flower; blockchain chỉ giữ hash và metadata.

```mermaid
sequenceDiagram
    participant L as Launcher
    participant S as Server / Strategy
    participant C as 3 Client
    participant B as Contract / 4 Besu validator
    L->>B: Deploy + createRun
    L->>S: Chạy Flower
    S->>B: openRound(input hash)
    S->>C: Global weights
    C->>B: Kiểm tra input / vòng Open
    C->>C: Train CNN trên Train riêng
    C->>B: commitUpdate(hash local)
    C->>S: Weights + proof + signature + tx hash
    S->>B: Đối chiếu commitment và receipt
    alt Cả 3 cập nhật hợp lệ
        S->>S: FedAvg + kiểm tra độc lập
        S->>B: finalizeRound(global hash)
        S->>S: Validation + checkpoint
    else Có cập nhật sai hoặc thiếu
        S->>B: cancelRound(reason hash)
        S->>S: Ghi lỗi và dừng vòng
    end
```
Trong các kịch bản phải bị chặn, `server/FAILED.json` là lỗi được cố ý kích hoạt. Kết luận của bộ kiểm thử nằm ở `<run>/acceptance.json`: `expected_rejection` nghĩa là tấn công đã thực sự chạy, bị chặn trước FedAvg, vòng đã hủy trên chain và không có checkpoint cho vòng lỗi. `passed` dùng cho phiên huấn luyện hoàn tất. Nếu sai nguyên nhân từ chối hoặc không hủy được vòng, launcher sẽ coi đó là lỗi thí nghiệm, không ghi nhận tấn công đã được xử lý thành công.
## Cách hiểu so sánh giữa hai phiên

`global_state_hashes_identical_by_round` chỉ là quan sát so sánh byte giữa phiên đối chứng và phiên blockchain. Cùng seed/cấu hình không được dùng để mặc định kết quả mọi lần chạy phải trùng từng byte. Nếu trường này là `false`, xem metric thực tế và các checkpoint; không tự quy nguyên nhân cho blockchain từ một cặp chạy. Kiểm tra toàn vẹn bắt buộc là hash trọng số nhận được phải khớp cam kết **trong chính phiên/vòng/client tương ứng**, và hash FedAvg phải khớp hash global đã chốt. Vi phạm đối chiếu trong phiên sẽ làm dừng và hủy vòng; khác biệt giữa hai phiên độc lập được báo cáo riêng.
