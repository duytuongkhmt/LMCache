<!--
Sync Impact Report
- Phiên bản: mẫu khởi tạo (chưa có phiên bản) → 1.0.0.
- Nguyên tắc bổ sung: I. Tương thích khi tắt Cost-Aware, II. Phạm vi thay đổi
  vLLM, III. Chính sách trong LMCache, IV. Phân tích mã nguồn trước thiết kế,
  V. Tái sử dụng cơ chế cache, VI. Tính đúng đắn và an toàn đồng thời,
  VII. Giải thích và truy vết quyết định, VIII. Kết quả dựa trên phép đo,
  IX. Kiểm thử và benchmark, X. Cấu hình bật/tắt độc lập, XI. Chi phí phát sinh
  của chính sách, XII. Kiến trúc và chuẩn mã LMCache, XIII. Hợp đồng với
  Inference Engine, XIV. Ngôn ngữ tài liệu và mã nguồn.
- Mục bổ sung: Mục tiêu nghiên cứu và phạm vi áp dụng, Tài liệu dự án và quy
  trình kiểm chứng. Hoàn thiện mục Governance từ mẫu.
- Mục bị loại bỏ: không có.
- Việc cần xác nhận: TODO(RATIFICATION_DATE) ghi ngày phê chuẩn đầu tiên.
  Gỡ báo cáo rà soát tạm thời này trước khi commit.
-->

# Adaptive Cost-Aware KV Cache Management Constitution

## Core Principles

### I. Tương thích khi tắt Cost-Aware

Khi Cost-Aware bị tắt, LMCache PHẢI giữ hành vi hiện có với cùng cấu hình và
đầu vào, gồm ngữ nghĩa cache hit/miss, đường Lookup/Retrieve/Store và hợp đồng
với bên gọi. Đường thực thi khi tắt PHẢI bỏ qua đánh giá chính sách và việc
thu thập tín hiệu dành riêng cho chính sách.

### II. Phạm vi thay đổi vLLM

Mọi thay đổi đối với vLLM Core, Scheduler, Prefill hoặc Decode PHẢI được
phê duyệt trước khi triển khai. Đề xuất thay đổi PHẢI ghi rõ lý do, thành phần
bị ảnh hưởng và bằng chứng về giới hạn của các phương án trong LMCache.

### III. Chính sách trong LMCache

Việc tính chi phí và lựa chọn hành động Cost-Aware PHẢI ưu tiên thực hiện
trong LMCache. Tín hiệu hoặc chi tiết riêng của Inference Engine PHẢI đi qua
lớp tích hợp và hợp đồng của LMCache để phần chính sách dùng chung có thể
hoạt động với các engine cung cấp cùng tín hiệu.

### IV. Phân tích mã nguồn trước thiết kế

Trước khi chọn điểm can thiệp, nhóm triển khai PHẢI đọc tài liệu thiết kế liên
quan và lần theo mã nguồn hiện tại từ điểm vào của bên gọi đến thao tác cache.
Tài liệu phân tích PHẢI dẫn đường dẫn và tên hàm hoặc lớp, mô tả dữ liệu đi qua,
vòng đời tài nguyên và các bất biến tại điểm đề xuất.

### V. Tái sử dụng cơ chế cache

Chính sách PHẢI tận dụng Cache Key, Hashing, Lookup, Retrieve, Store và
Storage Manager hiện có trên đường thực thi liên quan. Nếu cần mở rộng,
tài liệu thiết kế PHẢI giải thích giới hạn của cơ chế hiện tại và tác động
của phần mở rộng đối với bên gọi và dữ liệu cache đã tồn tại.

### VI. Tính đúng đắn và an toàn đồng thời

Mọi quyết định Cost-Aware PHẢI bảo toàn định danh, tính tương thích và
tính toàn vẹn của KV Cache. Với luồng phục vụ theo prefix, phần được báo
có thể tái sử dụng PHẢI liên tục theo hợp đồng hiện hành và đủ các đối tượng
KV cần thiết. Các thao tác đồng thời PHẢI tuân thủ quyền sở hữu, khóa và
vòng đời tài nguyên hiện có, kể cả khi hủy hoặc thất bại một phần.

### VII. Giải thích và truy vết quyết định

Mỗi quyết định PHẢI có hành động được chọn, mã lý do và các tín hiệu hoặc
ước lượng chi phí dùng để ra quyết định. Cơ chế quan sát PHẢI cho phép
truy vết các thông tin này theo quyết định khi bật chẩn đoán và theo dõi
tần suất hành động, lý do bằng số liệu tổng hợp.

### VIII. Kết quả dựa trên phép đo

Chính sách PHẢI dựa trên chi phí quan sát được hoặc ước lượng có nguồn gốc
từ phép đo thực tế. Tài liệu PHẢI ghi nguồn dữ liệu, đơn vị, điều kiện đo
và phân biệt giá trị đo trực tiếp với giá trị ước lượng. Kết quả thực nghiệm
PHẢI lấy từ benchmark đã chạy. Số giả định chỉ được dùng cho minh họa,
mô phỏng hoặc giả thuyết được ghi rõ.

### IX. Kiểm thử và benchmark

Mỗi tính năng PHẢI có unit test, integration test và benchmark phù hợp.
Unit test PHẢI kiểm tra hợp đồng ra quyết định và các biên liên quan.
Integration test PHẢI kiểm tra luồng từ điểm vào công khai, hành vi khi
bật và tắt, cùng các bất biến KV Cache chịu ảnh hưởng. Benchmark PHẢI so
sánh với LMCache khi tắt Cost-Aware trong điều kiện có thể tái lập.

### X. Cấu hình bật/tắt độc lập

Mỗi tính năng Cost-Aware mới PHẢI có cấu hình bật/tắt riêng, mặc định tắt.
Tài liệu cấu hình PHẢI ghi giá trị mặc định, phạm vi tác dụng và phụ thuộc
thực tế giữa các tính năng nếu có.

### XI. Chi phí phát sinh của chính sách

Thiết kế PHẢI xác định trước ngân sách chi phí phát sinh cho đường xử lý
yêu cầu. Benchmark PHẢI đo chi phí ra quyết định và thu thập tín hiệu ở
cấu hình được đánh giá. Việc bật tính năng PHẢI được đánh giá theo ngân sách
đã xác định, đồng thời tính chi phí phát sinh vào lợi ích ròng của hệ thống.

### XII. Kiến trúc và chuẩn mã LMCache

Mã triển khai PHẢI tuân thủ `AGENTS.md` và `docs/coding_standards.md`.
Phần điều phối dùng chung PHẢI dùng hợp đồng LMCache cho Inference Engine,
thiết bị, backend lưu trữ và transport. Chi tiết chuyên biệt PHẢI thuộc
lớp tích hợp hoặc adapter tương ứng.

### XIII. Hợp đồng với Inference Engine

Mọi thay đổi giao diện LMCache–Inference Engine, gồm chữ ký, định dạng dữ
liệu và ngữ nghĩa trao đổi, PHẢI được phê duyệt trước khi triển khai.
Đề xuất PHẢI ghi ảnh hưởng tương thích và cách kiểm chứng hợp đồng với
các bên gọi chịu ảnh hưởng.

### XIV. Ngôn ngữ tài liệu và mã nguồn

Tài liệu phân tích và đặc tả của dự án PHẢI viết bằng tiếng Việt. Mã nguồn,
tên lớp, phương thức, biến và chú thích trong mã PHẢI viết bằng tiếng Anh.

## Mục tiêu nghiên cứu và phạm vi áp dụng

- Giảm độ trễ phản hồi và chi phí tính toán phục vụ LLM, đồng thời giảm
  truyền và lưu KV Cache khi lợi ích tái sử dụng dự kiến thấp hơn chi phí.
- So sánh chi phí và lợi ích của các hành động hợp lệ theo cùng đơn vị hoặc
  theo mục tiêu và ràng buộc đã nêu trong đặc tả. Các yếu tố đánh giá gồm
  chi phí tính lại, truyền, ghi và lưu giữ KV Cache khi có liên quan.
- Hướng tới chính sách thích nghi khi tải thay đổi. Với tính năng thích nghi,
  đặc tả PHẢI nêu tín hiệu tải, điều kiện cập nhật chính sách và hành vi
  khi tín hiệu thiếu hoặc quá cũ. Kế hoạch đo PHẢI bao gồm tải ổn định và
  tải thay đổi trong lúc hệ thống hoạt động.
- Giả định nghiên cứu ban đầu là có thể đo hoặc ước lượng từ phép đo chi phí
  đủ để hỗ trợ quyết định trên luồng được chọn. Tính sẵn có, độ phân giải và
  độ ổn định của tín hiệu PHẢI được kiểm chứng cho từng môi trường thử nghiệm.
- Phạm vi kết luận PHẢI phản ánh engine, chế độ tích hợp, phần cứng và tầng
  cache đã kiểm chứng. Mục tiêu giảm phụ thuộc engine được áp dụng khi thiết
  kế chính sách dùng chung. Khả năng hỗ trợ từng engine được xác nhận bằng
  kiểm thử trên tích hợp tương ứng.

## Tài liệu dự án và quy trình kiểm chứng

1. Trước khi triển khai, tài liệu phân tích và đặc tả PHẢI ghi giả định,
   cách kiểm chứng giả định, giới hạn kỹ thuật và phạm vi hỗ trợ. Với mỗi
   quyết định kiến trúc, PHẢI ghi phương án đã xem xét, lý do chọn, hợp đồng
   chịu ảnh hưởng và bằng chứng dùng để kiểm chứng. Đặt tài liệu thiết kế
   theo cấu trúc tương ứng dưới `docs/design/` của LMCache.
2. Áp dụng trình tự test-first của `docs/coding_standards.md` cho thay đổi
   hành vi. Chốt hợp đồng trước khi viết kiểm thử tương ứng, xác nhận kiểm
   thử thất bại đúng lý do trước khi triển khai và ghi kết quả sau khi sửa.
3. Kế hoạch benchmark PHẢI ghi phiên bản phần mềm, phần cứng, cấu hình,
   workload, trạng thái cache ban đầu, cách chạy và đơn vị đo. Hai cấu hình
   bật và tắt PHẢI dùng cùng điều kiện so sánh. Chọn chỉ số phù hợp với mục
   tiêu tính năng từ TTFT, độ trễ đầu cuối, lượng tính toán hoặc thời gian
   tính lại, số thao tác và lượng dữ liệu truyền hoặc lưu, cùng chi phí
   phát sinh của chính sách. Ghi rõ các phép đo chưa thực hiện và giới hạn
   của kết luận.

## Governance

- Bộ nguyên tắc này áp dụng cho mọi đặc tả, thiết kế, triển khai và đánh
  giá của dự án. Khi rà soát, người phụ trách PHẢI đối chiếu thay đổi với
  các nguyên tắc liên quan và kiểm tra bằng chứng kiểm thử, benchmark,
  cũng như phê duyệt về phạm vi hoặc giao diện nếu có.
- Đề xuất sửa đổi PHẢI nêu lý do, phạm vi ảnh hưởng, tài liệu hoặc kế hoạch
  cần cập nhật và lộ trình chuyển đổi nếu ảnh hưởng đến công việc đang
  thực hiện. Người phụ trách dự án PHẢI phê duyệt trước khi áp dụng.
- Dùng phiên bản `MAJOR.MINOR.PATCH`. Tăng `MAJOR` khi bỏ hoặc đổi nghĩa
  nguyên tắc theo cách không tương thích, `MINOR` khi thêm nguyên tắc hoặc
  mục hay mở rộng đáng kể yêu cầu, và `PATCH` khi làm rõ câu chữ hoặc sửa lỗi
  biên tập. Ghi ngày phê chuẩn đầu tiên và cập nhật ngày sửa đổi theo ISO
  `YYYY-MM-DD`.

**Version**: 1.0.0 | **Ratified**: TODO(RATIFICATION_DATE): Xác nhận ngày phê chuẩn đầu tiên. | **Last Amended**: 2026-12-13
