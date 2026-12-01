# Mạng blockchain của bước 2 giai đoạn 3

Mạng này kiểm tra khả năng tạo block, ghi và đọc lại một hash bằng giao dịch có chữ ký. Kết quả nghiệm thu được lưu tại `reports/phase3_blockchain_network.json` sau khi lệnh `verify` thành công.

Bốn validator duy trì cùng một blockchain riêng. Chúng không phải ba FL client và không huấn luyện CNN. Công cụ Python chạy tạm trong Docker để tạo tài khoản và thực hiện kiểm thử; môi trường `.venv` của giai đoạn 2 không cài thêm thư viện.

## Cấu trúc file

| Đường dẫn | Chức năng |
|---|---|
| `configs/blockchain_network.json` | Chain ID, image Besu cố định theo digest, thời gian tạo block và thời gian chờ |
| `infrastructure/blockchain/compose.yaml` | Bốn validator, mạng nội bộ, volume, Docker secret và container công cụ |
| `infrastructure/blockchain/Dockerfile` | Image Python riêng, có eth-account để sinh tài khoản và ký giao dịch |
| `infrastructure/blockchain/requirements.txt` | Thư viện riêng của công cụ blockchain |
| `infrastructure/blockchain/bootstrap.py` | Tạo tài khoản, danh sách cấp quyền và cấu hình từng validator |
| `infrastructure/blockchain/probe.py` | Kiểm thử mạng bằng JSON-RPC và giao dịch hash |
| `scripts/blockchain_network.py` | Điểm chạy từ máy Windows để quản lý mạng |
| `experiments/blockchain_network_<thoi_diem>/` | Genesis, cấu hình đã đóng băng, khóa cục bộ, log và bằng chứng của một mạng |
| `reports/blockchain_current.json` | Đường dẫn tới mạng đã chuẩn bị gần nhất |
| `reports/phase3_blockchain_network.json` | Kết quả kiểm chứng mạng gần nhất thành công |

Trong Compose, `init_data` là container tạm cấp quyền sở hữu đúng cho bốn volume dữ liệu. `tools` là container tạm chạy bài kiểm thử. Chỉ bốn validator chạy lâu dài khi bật mạng.

## Các hàm điều phối chính

| Hàm | Đầu vào và công việc | Đầu ra |
|---|---|---|
| CLI `prepare()` | Đọc cấu hình, kiểm tra Docker/subnet, build công cụ, gọi Besu sinh genesis và khóa validator, gọi bootstrap | Một thư mục mạng mới và pointer |
| Bootstrap `prepare(directory)` | Đọc kết quả Besu, tạo tài khoản và cấu hình quyền | `genesis.json`, `public.json`, `nodes/`, `secrets/` |
| CLI `resolve_run(value)` | Đọc pointer hoặc đường dẫn mạng, kiểm tra các hash đã đóng băng | Thư mục mạng hợp lệ |
| CLI `up(directory)` | Gọi Docker Compose cấp quyền volume rồi bật bốn validator | Container được khởi động; cần verify để khẳng định mạng hoạt động |
| Probe `rpc()` | Gửi yêu cầu JSON-RPC đến một validator | Kết quả RPC hoặc lỗi |
| Probe `verify(public, output)` | Kiểm tra đồng thuận, quyền, giao dịch và bản sao trên bốn node | File bằng chứng JSON |
| CLI `verify(directory)` | Chạy probe trong Docker, đối chiếu hash source giai đoạn 2, xuất báo cáo | `acceptance.json` và báo cáo tổng hợp |
| CLI `main()` | Đọc hành động prepare/up/verify/status/down | Gọi hàm tương ứng; down lưu log, dừng đúng project và giữ volume |

Các hàm tiện ích đọc/ghi JSON, tính hash và gọi subprocess phục vụ các hàm trên. Chương trình trên host dùng thư viện chuẩn Python; eth-account chỉ được cài trong image công cụ.

## Luồng chuẩn bị và chạy

1. Người dùng gọi CLI với hành động `prepare`.
2. CLI kiểm tra Docker dùng Linux và có ít nhất 5 GiB RAM; subnet 172.30.62.0/24 chưa được mạng Docker khác sử dụng.
3. Docker build image công cụ riêng và tải đúng image Besu. Besu operator sinh bốn khóa validator và genesis QBFT.
4. Bootstrap sinh tài khoản ứng dụng admin, server, client 1, client 2, client 3; thêm chúng vào cùng allowlist trên cả bốn node. Một tài khoản khác có tiền thử nhưng không có quyền được tạo để kiểm tra từ chối.
5. CLI lưu bản cấu hình và hash source; khóa riêng chỉ nằm trong thư mục mạng thuộc experiments đã được gitignore.
6. Hành động `up` khởi động bốn validator. Mỗi node có khóa riêng, bản sao dữ liệu riêng và danh sách ba node còn lại để kết nối.
7. Hành động `verify` chạy container công cụ trong cùng mạng nội bộ, truy vấn RPC rồi gửi giao dịch thử.
8. Hành động `down` dừng và gỡ container của đúng project này; dữ liệu chain vẫn nằm trong các named volume để lần up sau sử dụng lại.

Subnet hiện được cố định đồng thời trong Compose và cấu hình; CLI từ chối giá trị không khớp. Không chỉnh riêng một phía.

## Bài kiểm thử giao dịch

Payload mẫu là chuỗi `SGOD phase 3 step 2 blockchain connectivity probe`. Probe tính SHA-256, tạo giao dịch từ tài khoản client 1 gửi về chính nó với hash trong trường dữ liệu, ký cục bộ và gửi bằng `eth_sendRawTransaction`.

Probe chờ biên nhận thành công, đọc lại giao dịch từ cả bốn validator, kiểm tra đúng hash, đúng người gửi và cùng block hash. Sau đó nó thử gửi giao dịch từ tài khoản không được cấp quyền tới từng node; cả bốn phải trả lỗi liên quan tới quyền. Tài khoản thử này đã được cấp số dư trong genesis, giúp phân biệt lỗi quyền với lỗi thiếu tiền.

Bài kiểm thử còn xác nhận đúng chain ID, danh sách bốn validator, ba peer/node, account allowlist, node allowlist và việc block tiếp tục tăng. Node allowlist được đối chiếu qua RPC; bước này chưa có thử nghiệm cho một node P2P lạ xâm nhập.

Hash được ghi trong dữ liệu giao dịch ở bước này. Smart contract quản lý client/run/round được làm ở bước 3; kiểm chứng trước FedAvg được nối vào Flower ở bước 4.

## Lệnh sử dụng

Chạy từ thư mục gốc SGOD_data, với Docker Desktop ở chế độ Linux containers:

```powershell
# Chỉ prepare khi cần tạo một blockchain mới
.\.venv\Scripts\python.exe scripts/blockchain_network.py prepare

# Dùng lại blockchain đã chuẩn bị
.\.venv\Scripts\python.exe scripts/blockchain_network.py up
.\.venv\Scripts\python.exe scripts/blockchain_network.py verify
.\.venv\Scripts\python.exe scripts/blockchain_network.py status
.\.venv\Scripts\python.exe scripts/blockchain_network.py down
```

Các lệnh sau prepare mặc định dùng pointer. Có thể chỉ rõ mạng cũ bằng `--run experiments/blockchain_network_<thoi_diem>`. Lệnh verify sẽ gửi một giao dịch thử mới mỗi lần.

Nếu lệnh thất bại, xem file log được báo trong thông báo lỗi và thư mục mạng đó. Chỉ kết luận bước 2 đạt khi verify thành công; việc container đang chạy chưa đủ chứng minh đồng thuận.

## Tài nguyên và dữ liệu riêng

Mỗi validator giới hạn 1 CPU, 1024 MiB RAM và Java heap 512 MiB. Đây là cấu hình thử nghiệm cục bộ cần đo thực tế. Bốn validator chạy độc lập với Compose FL; ngân sách RAM khi chạy đồng thời FL và blockchain phải được kiểm tra trước bước tích hợp.

Mạng Docker dùng internal network và không publish cổng ra host. RPC được dùng bởi container công cụ cùng mạng. Các tài khoản dùng tiền thử trong genesis của chain cục bộ; không cần mua tiền mã hóa.

Khóa validator và khóa tài khoản sinh mới cho từng mạng, lưu ở `experiments/.../secrets/` hoặc đầu ra sinh khóa của Besu. Compose chỉ cấp khóa validator tương ứng cho từng node; container kiểm thử được cấp khóa client 1 và tài khoản thử bị từ chối. Không sao chép các khóa vào source công khai.

Báo cáo chỉ chứa địa chỉ công khai, hash, kết quả và thời gian. Các file source/dataset của giai đoạn 2 không được dùng làm payload của bài kiểm thử này.

## Tài liệu công nghệ

- [Besu QBFT](https://docs.besu-eth.org/private-networks/tutorials/qbft) hướng dẫn sinh cấu hình và mạng bốn validator.
- [Besu local permissioning](https://github.com/besu-eth/besu-docs/blob/main/docs/private-networks/how-to/use-local-permissioning.md) mô tả cấp quyền node và tài khoản.
- [eth-account](https://pypi.org/project/eth-account/) cung cấp thao tác ký giao dịch bằng khóa riêng.
