# Thiết kế kiểm chứng cập nhật mô hình bằng blockchain

Ngày thiết kế: 26/11/2026. Trạng thái: hoàn thành thiết kế bước 1; các thành phần blockchain dưới đây là kế hoạch triển khai.

Mục tiêu là kiểm tra bản cập nhật của từng client trước khi server gọi FedAvg. Hệ thống giữ CNN 1D, một FL server và ba FL client của giai đoạn 2. Blockchain lưu bằng chứng đăng ký cập nhật; Flower tiếp tục truyền trọng số.

## Yêu cầu và phạm vi

Tài liệu dự án Nhóm 6 yêu cầu lưu hash trọng số bằng Smart Contract hoặc Chaincode, kiểm chứng tính toàn vẹn trước khi cập nhật mô hình toàn cục và kiểm thử tấn công giả lập. Đầu ra của giai đoạn 3 là contract, module kết nối và báo cáo kiểm thử tích hợp.

Bước 1 xác định thông tin lưu trữ, quyền, luồng và điều kiện chấp nhận. Bước 2 sẽ dựng và kiểm tra mạng permissioned blockchain trên Docker. Besu với QBFT là phương án đã đề xuất; số container và mức sử dụng RAM cần được kiểm tra khi dựng mạng.

## Điểm nối với code hiện tại

| File hoặc hàm hiện có | Công việc hiện tại | Phần dự kiến bổ sung |
|---|---|---|
| `src/sgod/federated/common.py`, `state_digest()` | SHA-256 của tên, kiểu, kích thước và nội dung tensor | Dùng cùng phiên bản quy tắc hash khi đăng ký và đối chiếu |
| `src/sgod/federated/client_app.py`, `train()` | Nhận mô hình, train, tạo trọng số và hash, trả lời Flower | Đăng ký hash trên blockchain, chờ xác nhận, đính kèm bằng chứng giao dịch |
| `src/sgod/federated/strategy.py`, `configure_train()` | Chọn đủ ba node và ghi nhận mô hình đầu vào | Mở vòng trên blockchain trước khi gửi yêu cầu train |
| `src/sgod/federated/strategy.py`, `aggregate_train()` | Kiểm tra ba phản hồi, hash, cấu trúc tensor và số mẫu trước FedAvg | Kiểm tra tài khoản, bản ghi blockchain và bằng chứng gắn với phản hồi trước `super().aggregate_train()` |
| `src/sgod/federated/server_app.py` | Điều phối, đánh giá và lưu mô hình | Lưu kết quả xác minh cùng nhật ký giao dịch |

Hash hiện tại được gửi kèm trọng số trong cùng phản hồi. Blockchain bổ sung bản đăng ký có tài khoản ký giao dịch và được mạng xác nhận trước khi server sử dụng cập nhật.

## Vai trò và quyền

| Vai trò | Quyền dự kiến |
|---|---|
| Quản trị triển khai | Triển khai contract và cấp quyền tạo lần chạy |
| Server | Tạo lần chạy, mở vòng, chốt hoặc hủy vòng thuộc lần chạy của mình |
| Client 1, 2, 3 | Mỗi client dùng tài khoản riêng và chỉ đăng ký cập nhật của chính mình |
| Validator | Duy trì sổ cái và xác nhận giao dịch; không huấn luyện CNN hoặc chạy FedAvg |

Danh sách tài khoản client được cố định khi tạo lần chạy. Contract suy ra client từ tài khoản ký giao dịch, không tin riêng giá trị `client_id` do người gửi tự khai. Quyền tham gia mạng và quyền gọi contract đều cần được cấu hình.

Khóa riêng được cấp riêng cho từng vai trò và nạp bằng secret của Docker. Không đặt khóa riêng trong cấu hình công khai, log, bản ghi blockchain hoặc GitHub.

## Cấu trúc thông tin

### Thông tin của lần chạy

Server tạo một lần chạy có mã duy nhất, danh sách tài khoản client, số mẫu dự kiến của từng client, số vòng, hash mô hình ban đầu, hash schema và hash manifest dữ liệu. Các giá trị này được cố định cho lần chạy.

Với bộ dữ liệu hiện tại, số sequence Train là: client 1 có 107800; client 2 có 107685; client 3 có 107603. Đây là số mẫu mà server đã kiểm tra từ manifest, dùng để xác minh trọng số FedAvg; blockchain không chứng minh client thực sự đã train đủ số mẫu đó.

### Bản đăng ký cập nhật của một client

Khóa tra cứu duy nhất: `(run_key, round, client_id)`. `run_key` là SHA-256 của mã `run_id` UTF-8; chuỗi `run_id` đầy đủ được giữ trong cấu hình và báo cáo để dễ đọc.

| Trường | Ý nghĩa |
|---|---|
| `protocol_version` | Phiên bản quy tắc đóng gói và kiểm chứng, bắt đầu bằng 1 |
| `run_key` | Nhận diện lần chạy |
| `round` | Vòng train, bắt đầu bằng 1 |
| `client_id` | Client 1, 2 hoặc 3, suy ra từ tài khoản giao dịch |
| `sender` | Địa chỉ tài khoản đã ký giao dịch, do blockchain cung cấp |
| `input_hash` | Hash mô hình toàn cục dùng làm đầu vào cho client |
| `output_hash` | Hash toàn bộ trọng số sau khi client train |
| `num_examples` | Số sequence Train, phải khớp cấu hình lần chạy |
| `schema_hash` | Hash cấu trúc tensor và quy ước đầu vào, đầu ra |

`input_hash`, `output_hash`, `schema_hash` và `run_key` dùng giá trị 32 byte; ở file JSON biểu diễn bằng chuỗi hex. Giao dịch thành công cung cấp thêm `tx_hash`, `block_number` và địa chỉ contract để ghi vào nhật ký. Mã giao dịch giúp tra cứu; server vẫn phải đọc bản ghi đúng contract và mạng đã cấu hình.

Schema mô hình mô tả tên tensor theo thứ tự sắp xếp, dtype, shape, thứ tự 24 đặc trưng, window 64 và thứ tự nhãn Normal, DoS, Fuzzy, Gear, RPM. Schema được mã hóa JSON UTF-8 với khóa sắp xếp và dấu phân cách thống nhất trước khi lấy SHA-256. Cần có ví dụ kiểm thử cố định khi triển khai để client và server sinh cùng hash.

Quy tắc hash trọng số phiên bản 1 kế thừa `state_digest()` hiện tại: tensor được đưa về CPU liên tục, sắp xếp theo tên; đưa JSON của tên, dtype và shape rồi byte dữ liệu vào SHA-256. Không dùng hash của file `.pt` để thay thế hash trạng thái mô hình. Bản đầu sử dụng các tensor float32 trên kiến trúc little-endian như môi trường hiện tại; thay đổi quy tắc byte phải tăng phiên bản giao thức.

Blockchain chỉ lưu hash và metadata trên. Dữ liệu CAN, mảng tensor và khóa riêng nằm ngoài sổ cái. Việc hash có khớp chỉ chứng minh khớp byte với bản đăng ký, không chứng minh chất lượng mô hình.

## Luồng của một vòng huấn luyện

1. Server tính hash mô hình đầu vào và mở vòng trên contract. Vòng 1 phải dùng hash ban đầu; các vòng sau phải dùng hash đầu ra của vòng đã chốt trước đó. Server chờ xác nhận rồi gửi mô hình qua Flower.
2. Client kiểm tra đúng lần chạy, vòng và hash đầu vào đã mở; sau đó train CNN trên dữ liệu riêng như giai đoạn 2.
3. Client tính hash trọng số sau train, gửi giao dịch đăng ký cập nhật bằng tài khoản riêng và chờ xác nhận. Một client chỉ được đăng ký một lần trong một vòng; bản ghi đã có không được ghi đè.
4. Client gửi trọng số, metadata, mã giao dịch và bằng chứng chữ ký về server qua Flower. Khi gửi lại giao dịch do mất kết nối, client phải tra cứu giao dịch/bản ghi trước; không đăng ký lại một trọng số mới cho cùng khóa.
5. Server kiểm tra tài khoản đã đăng ký, chữ ký, node gửi, lần chạy, vòng, mô hình đầu vào, schema, số mẫu và trạng thái giao dịch. Server tự tính hash trọng số nhận được để đối chiếu với bản ghi blockchain.
6. Khi đủ ba cập nhật hợp lệ, server gọi FedAvg. Việc đối chiếu trung bình có trọng số bằng tính toán độc lập đang có trong `StrictFedAvg` tiếp tục được giữ.
7. Server tạo mô hình toàn cục ứng viên và chốt hash đầu ra cùng ba bản đăng ký đã sử dụng lên contract. Chỉ khi giao dịch chốt được xác nhận, server mới công bố vòng thành công và cho phép bắt đầu vòng kế tiếp.
8. Server đánh giá trên Validation, lưu checkpoint và nhật ký. Nếu đánh giá/lưu file gặp lỗi sau khi đã chốt blockchain, lần chạy được đánh dấu lỗi để đối soát, không tự tổng hợp hoặc ghi đè vòng đó lần nữa. Phiên bản đầu dùng lần chạy mới khi khởi động lại sau lỗi.

Bằng chứng chữ ký của phản hồi phải ràng buộc phiên bản giao thức, chain ID, địa chỉ contract, run key, round, client ID, Flower node ID, input/output hash, số mẫu, schema hash và tx hash. Server kiểm tra chữ ký thuộc tài khoản đã cấp cho client và Flower node ID khớp nguồn phản hồi. Không chỉ tin một `client_id` hoặc `tx_hash` do phản hồi tự khai.

Khi triển khai, client phải kiểm tra chữ ký/yêu cầu vòng của server được cấp quyền trước khi ký phản hồi. Định dạng ký thống nhất và ví dụ kiểm thử sẽ được bổ sung cùng contract và module kết nối.

## Quy tắc chấp nhận và dừng vòng

| Điều kiện | Xử lý |
|---|---|
| Đúng ba client được cấp quyền, ba phản hồi có đủ bằng chứng hợp lệ | Cho phép FedAvg |
| Hash trọng số nhận được khác bản ghi blockchain | Từ chối cập nhật; dừng vòng |
| Sai lần chạy, vòng, hash đầu vào hoặc schema | Từ chối cập nhật; dừng vòng |
| Tài khoản/chữ ký/node không khớp hoặc client xuất hiện trùng | Từ chối cập nhật; dừng vòng |
| Sai số mẫu, sai cấu trúc tensor, NaN/Inf hoặc trọng số không đổi | Giữ kiểm tra hiện tại; dừng vòng |
| Không có bản ghi, giao dịch thất bại hoặc hết thời gian chờ | Dừng vòng, ghi nguyên nhân |
| Chỉ có hai cập nhật hợp lệ | Dừng vòng; không chuyển sang tổng hợp hai client |
| Không xác nhận được giao dịch chốt mô hình toàn cục | Không công bố vòng thành công hoặc bắt đầu vòng mới |

Contract quản lý các trạng thái vòng mở, đã chốt hoặc đã hủy. Sau khi chốt hoặc hủy, không nhận đăng ký mới và không mở lại cùng số vòng trong cùng lần chạy. Ghi trạng thái hủy có thể thất bại khi blockchain mất kết nối; nhật ký cục bộ phải giữ được lỗi và các mã giao dịch để đối soát sau.

## Phân chia chức năng khi triển khai

Các đường dẫn dưới đây là đề xuất cho các bước sau, chưa được tạo trong bước thiết kế:

| Thành phần dự kiến | Nhiệm vụ |
|---|---|
| `contracts/ModelUpdateRegistry.sol` | Quyền, lần chạy, vòng, đăng ký cập nhật và chốt kết quả |
| `infrastructure/blockchain/` | Cấu hình mạng, validator và Docker |
| `configs/blockchain.json` | Chain ID, địa chỉ RPC/contract, thời gian chờ; không chứa khóa riêng |
| `src/sgod/blockchain/protocol.py` | Quy ước metadata, schema và payload cần ký |
| `src/sgod/blockchain/gateway.py` | Gửi giao dịch, chờ xác nhận và đọc bản ghi; tương tự lớp repository/gateway trong Java |
| `src/sgod/blockchain/verifier.py` | Đối chiếu bản ghi với cập nhật nhận qua Flower; tương tự service kiểm tra nghiệp vụ |

Contract dự kiến có các thao tác tạo lần chạy, mở vòng, đăng ký/đọc cập nhật, chốt vòng và hủy vòng. Chỉ khi triển khai bước tương ứng mới thêm hàm/class vào source.

## Nhật ký và kiểm thử cần có

Mỗi cập nhật lưu client ID, tài khoản, run/round, input/output hash, tx hash, block number, kết quả kiểm chứng, lý do từ chối và thời gian chờ. Mỗi vòng lưu danh sách cập nhật được dùng, hash mô hình toàn cục và mã giao dịch chốt. Thời gian blockchain được ghi tách khỏi thời gian train.

Các kiểm thử bắt buộc gồm: ba client bình thường; sửa tensor sau khi đăng ký; thay cả tensor và hash tự khai nhưng giữ bản ghi cũ; dùng lại cập nhật vòng trước; giả client; đăng ký trùng; sai số mẫu/schema; thiếu client; blockchain không phản hồi; và chốt vòng thất bại. Kiểm thử tích hợp bắt đầu bằng một vòng trước khi chạy đầy đủ.

Cần thêm kịch bản client tạo trọng số độc hại rồi đăng ký đúng hash. Kịch bản này có thể vượt qua kiểm chứng tính toàn vẹn. Muốn phát hiện hoặc giảm tác động phải thiết kế thêm kiểm tra cập nhật hoặc phương pháp tổng hợp chống poisoning và đánh giá riêng.

Thiết kế giả định server thực thi đúng quy tắc kiểm chứng. Ghi hash lên blockchain không buộc một server độc hại thực hiện FedAvg đúng. Các container trên cùng máy cũng không tạo ra những miền quản trị độc lập.

## Điểm dừng sau bước 1

Đầu ra của bước này là bản thiết kế để đọc và đối chiếu trước khi triển khai. Code train, dataset, cấu hình FL và kết quả giai đoạn 2 được giữ nguyên. Bước tiếp theo là dựng mạng blockchain riêng và thử ghi/đọc một bản ghi mẫu trước khi nối vào Flower.
