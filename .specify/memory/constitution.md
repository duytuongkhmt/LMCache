<!--
Sync Impact Report
- Tăng từ 1.0.0 lên 1.1.0 để bổ sung nguyên tắc và cụ thể hóa yêu cầu hiện có.
- Cập nhật I, II, IV–IX, XII và XIII. Nguyên tắc II đổi từ “Phạm vi thay đổi
  vLLM” thành “Tích hợp với phạm vi thay đổi tối thiểu”. Nguyên tắc VIII mở
  rộng thành “Quyết định dựa trên chi phí và tính trung thực thực nghiệm”.
- Bổ sung XV về fallback an toàn và XVI về thứ tự triển khai.
- Cập nhật mục tiêu nghiên cứu và quy trình kiểm chứng. Không loại bỏ mục.
- Đã đọc bốn tài liệu trong docs/cost-aware/ và đối chiếu checkout fef9a371.
  KVLoadPolicy.should_load nhận cận trên trước prefetch. LookupState căn
  biên chung xuống chunk đầy đủ khi các server trả biên khác nhau.
  PrefetchController có thể lập lại kế hoạch sau lỗi cấp phát và lúc chốt
  kết quả. Nhánh chỉ có L1 có thể hoàn thành trên luồng submit.
- TODO(RATIFICATION_DATE) chờ xác nhận ngày phê chuẩn đầu tiên.
- Báo cáo tạm thời dành cho rà soát và được gỡ trước khi commit.
-->

# Adaptive Cost-Aware KV Cache Management Constitution

## Core Principles

### I. Tương thích khi tắt Cost-Aware

Khi Cost-Aware bị tắt, LMCache PHẢI giữ hành vi hiện có với cùng cấu hình và
đầu vào, gồm cache hit/miss, Lookup/Retrieve/Store, quyền sở hữu tài nguyên,
lỗi và cấu hình theo request. Ví dụ, load policy `DEFAULT` tiếp tục tôn trọng
`lmcache.skip_load`. Đường tắt PHẢI bỏ qua đánh giá và thu thập tín hiệu
dành riêng cho Cost-Aware. [Load policy hiện có](../../lmcache/v1/multiprocess/kv_load_policy.py)

### II. Tích hợp với phạm vi thay đổi tối thiểu

Thiết kế PHẢI ưu tiên extension point và policy interface của LMCache. Với
Load/Recompute toàn lượt trong MP prefix, đánh giá `KVLoadPolicy.should_load`
trước. Hook này trả boolean và chỉ nhận cận trên của lượt lookup, gồm số
token căn chunk và metadata có sẵn. Với quyết định cần dữ liệu hit theo tier,
đánh giá `PrefetchPolicy.plan_load` cùng các đường L1-only và replan.

Thay đổi vLLM, gồm Core, Scheduler, Prefill và Decode, hoặc
`LMCacheMPConnector` PHẢI có bằng chứng rằng các phương án trong LMCache
không đáp ứng hợp đồng hay mục tiêu đã chốt. Đề xuất PHẢI nêu thành phần
chịu ảnh hưởng, bằng chứng về giới hạn và cách kiểm chứng, rồi được phê duyệt
trước khi triển khai. [Load hook](../../lmcache/v1/multiprocess/kv_load_policy.py),
[Prefetch policy](../../lmcache/v1/distributed/storage_controllers/prefetch_policy.py),
[Prefetch controller](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py)

### III. Chính sách trong LMCache

Việc tính chi phí và lựa chọn hành động Cost-Aware PHẢI ưu tiên thực hiện
trong LMCache. Tín hiệu hoặc chi tiết riêng của Inference Engine PHẢI đi qua
lớp tích hợp và hợp đồng của LMCache để phần chính sách dùng chung có thể
hoạt động với các engine cung cấp cùng tín hiệu.

### IV. Phân tích mã nguồn trước thiết kế

Trước khi chọn điểm can thiệp, nhóm triển khai PHẢI đọc bộ tài liệu
`docs/cost-aware/` và tài liệu thiết kế liên quan, rồi đối chiếu với mã nguồn
tại revision sẽ dùng. Phân tích PHẢI lần từ điểm vào của bên gọi đến thao tác
cache, dẫn đường dẫn và tên hàm hoặc lớp, mô tả dữ liệu, vòng đời tài nguyên
và các bất biến. Khi source và tài liệu khác nhau, PHẢI ghi rõ chênh lệch
và phạm vi đã xác minh. Phân tích tĩnh chỉ là bằng chứng về đường mã đã đọc.

### V. Tái sử dụng cơ chế cache

Chính sách PHẢI tận dụng Cache Key, Hashing, Lookup, Retrieve, Store và
Storage Manager hiện có trên đường thực thi liên quan. Metadata chi phí PHẢI
giữ vai trò đầu vào quyết định, ngoài định danh KV Cache. Nếu cần mở rộng,
tài liệu thiết kế PHẢI giải thích giới hạn của cơ chế hiện tại và tác động
của phần mở rộng đối với bên gọi và dữ liệu cache đã tồn tại.

### VI. Tính đúng đắn và an toàn đồng thời

Mọi quyết định Cost-Aware PHẢI bảo toàn định danh, tính tương thích và tính
toàn vẹn của KV Cache. Trước khi công bố biên, LMCache PHẢI xác nhận prefix
liên tục về mặt logic và đủ đối tượng KV theo group, rank, layout và cửa sổ
attention tại biên đó. Phần APC được tính vào prefix theo hợp đồng của
connector. Hit bitmap lúc probe chỉ thể hiện các ứng viên. Nếu hạ biên,
PHẢI tính lại tập đối tượng cần giữ cho biên mới, kể cả sliding window,
recurrent state và unfull chunk trong phạm vi hỗ trợ.

Mọi tài nguyên chính sách tác động PHẢI có đường chuyển giao hoặc giải phóng
theo owner, số reader, tag giao dịch và thời điểm I/O hoàn tất tương ứng.
PHẢI xử lý phần bị loại sau probe, thành công, lỗi một phần, hủy, timeout,
preemption và retry. Cleanup PHẢI tránh giải phóng lặp, nhả khóa của request
khác hoặc giữ lại read lock, pin hay staging ngoài vòng đời hợp lệ. Đường
đã công bố hit PHẢI giữ cam kết phục vụ hoặc dùng hợp đồng báo lỗi retrieve
hiện có. [Lookup và cleanup](../../lmcache/v1/multiprocess/modules/lookup.py),
[Prefetch locks](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py),
[Hoàn tất read](../../lmcache/v1/distributed/storage_manager.py)

### VII. Giải thích và truy vết quyết định

Mỗi quyết định PHẢI có hành động, mã lý do và các tín hiệu hoặc ước lượng
chi phí đã dùng. Metrics PHẢI đếm hành động, lý do, fallback và kết quả phục
vụ phù hợp với giai đoạn quyết định. Logging chẩn đoán có cấu trúc PHẢI cho
phép tương quan quyết định với lượt lookup hoặc transfer, ghi nguồn và độ mới
của tín hiệu khi có. PHẢI phân biệt KV được tìm thấy, được giữ, được công bố
và được retrieve thành công. Với lượt bị từ chối trước probe, kết quả tồn tại
của KV là chưa quan sát được. [Lookup events](../../docs/design/v1/mp_observability/EVENTS.md)

### VIII. Quyết định dựa trên chi phí và tính trung thực thực nghiệm

Mọi quyết định Load/Recompute của Cost-Aware PHẢI dùng mô hình có thể giải
thích và kiểm chứng từ phép đo. Đặc tả PHẢI định nghĩa mục tiêu, đơn vị,
ngưỡng và giả định, rồi so sánh chi phí load tăng thêm với chi phí prefill
tránh được sau khi tính phần APC và phần công việc còn lại. PHẢI tính các
stage và phần chồng lấp có ảnh hưởng, gồm queue, I/O, copy và đồng bộ, theo
điểm ra quyết định. Quyết định do fallback tuân theo nguyên tắc XV.

Tài liệu và báo cáo PHẢI phân biệt giá trị đo trực tiếp, giá trị ước lượng
và giá trị cấu hình. Với số đo hoặc ước lượng, PHẢI ghi nguồn, đơn vị, điều
kiện đo và phương pháp suy ra nếu có. Kết quả thực nghiệm PHẢI lấy từ
benchmark đã chạy. Số giả định chỉ dùng cho minh họa, mô phỏng hoặc giả
thuyết có nhãn rõ ràng.

### IX. Kiểm thử và benchmark

Mỗi module Cost-Aware PHẢI có unit test theo hợp đồng và được bao phủ bởi
integration test phù hợp. PHẢI theo trình tự test-first của LMCache.
Integration test PHẢI kiểm tra từ điểm vào công khai, bao gồm hành vi bật,
tắt, fallback, kết quả lookup/retrieve và vòng đời tài nguyên mà module tác
động. Mỗi tính năng PHẢI có benchmark phù hợp so với LMCache khi tắt
Cost-Aware trong điều kiện có thể tái lập. [Chuẩn test-first](../../docs/coding_standards.md#52-testing)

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

PHẢI phân định trách nhiệm qua hợp đồng có thể kiểm thử. Runtime Metrics thu
và cung cấp tín hiệu cùng nguồn và độ mới. Cost Estimator ước lượng chi phí.
Decision Engine chọn giữa các hành động hợp lệ và trả lý do. Policy
Integration dùng extension point để áp dụng quyết định, đồng thời giữ hợp
đồng cache và vòng đời tài nguyên. Việc chia trách nhiệm tuân theo nhu cầu
thực tế của từng module và tận dụng các lớp hiện có.

### XIII. Hợp đồng với Inference Engine

PHẢI bảo toàn chữ ký, kiểu dữ liệu, đơn vị, thời điểm công bố và cách diễn
giải kết quả trên toàn đường Lookup → Status → Schedule → Retrieve.
Trên đường MP prefix của checkout đối chiếu, Lookup trả ACK. Query status
trả `None` khi đang chờ. Wait status cũng dùng `None` khi hết thời hạn chờ.
Kết quả hoàn tất được tiêu thụ một lần và dùng biên prefix tuyệt đối theo
token. `0` biểu thị kết quả không có prefix phục vụ được hoặc job không còn.
Connector tính phần external cached tokens sau khi loại phần APC và áp dụng
quy tắc căn biên, full hit hoặc replay của engine. Khi các server trả biên
khác nhau, PHẢI bảo toàn quy tắc lấy min rồi căn xuống chunk đầy đủ của
connector. Retrieve PHẢI khớp token range, GPU block IDs và KV group của
kế hoạch đã được chấp nhận, đồng thời bảo vệ phần APC đã có.
[Status](../../lmcache/v1/multiprocess/modules/lookup.py),
[Gộp biên](../../lmcache/integration/vllm/mp_lookup_state.py),
[External tokens](../../lmcache/integration/vllm/lmcache_mp_connector.py),
[Retrieve metadata](../../lmcache/integration/vllm/lmcache_mp_metadata.py)

Mọi thay đổi giao diện LMCache–Inference Engine, gồm chữ ký, định dạng dữ
liệu và ngữ nghĩa trao đổi, PHẢI được phê duyệt trước khi triển khai.
Đề xuất PHẢI ghi ảnh hưởng tương thích và cách kiểm chứng hợp đồng với
các bên gọi chịu ảnh hưởng.

### XIV. Ngôn ngữ tài liệu và mã nguồn

Tài liệu phân tích và đặc tả của dự án PHẢI viết bằng tiếng Việt. Mã nguồn,
tên lớp, phương thức, biến và chú thích trong mã PHẢI viết bằng tiếng Anh.

### XV. Fallback an toàn khi thiếu hoặc lỗi ước lượng

Đặc tả PHẢI định nghĩa đầu vào tối thiểu, tuổi tín hiệu hợp lệ và cách xử lý
khi signal thiếu, quá cũ, bất hợp lệ hoặc estimator lỗi. Trước khi có cam kết
phục vụ, fallback mặc định PHẢI dùng hành vi LMCache theo cấu hình hiện tại
khi đường đó còn hợp lệ. Chỉ dùng profile tĩnh thay thế khi đã kiểm chứng
phù hợp với cấu hình và workload được hỗ trợ. Nếu đã thay đổi tập tài nguyên
và không thể phục vụ prefix, PHẢI dọn phần đã giữ rồi trả kết quả theo hợp
đồng lookup hiện có. Nếu đã công bố hit, PHẢI dùng đường lỗi retrieve hiện
có khi việc phục vụ thất bại. PHẢI ghi lý do fallback và kiểm thử lỗi tại
đúng giai đoạn ra quyết định. Lỗi của estimator được xử lý tại ranh giới
Cost-Aware, còn lỗi cache hay transport đi theo đường xử lý hiện hành.

### XVI. Triển khai theo từng giai đoạn

Giai đoạn đầu PHẢI tập trung vào Cost-Aware Load cho quyết định tái sử dụng
external KV Cache hay recompute. PHẢI xác nhận tính đúng đắn trên phạm vi
được hỗ trợ và có benchmark đối chứng với cấu hình tắt trước khi mở rộng
sang Admission hoặc Eviction. Các giai đoạn sau PHẢI đánh giá riêng hiệu
quả admission và eviction để quy được thay đổi hiệu năng cho từng chính
sách. Placement được đánh giá ở giai đoạn có thay đổi đường lưu hoặc tải.

## Mục tiêu nghiên cứu và phạm vi áp dụng

- Giảm độ trễ và chi phí tính toán phục vụ LLM bằng cách chọn khi nào tái
  sử dụng external KV Cache và khi nào recompute. Đo cả chi phí phát sinh
  lên tầng cache và tác động của việc giảm truyền hoặc lưu KV khi phù hợp.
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
3. Kế hoạch benchmark PHẢI ghi revision phần mềm, model và revision, phần
   cứng, cấu hình engine và cache, workload kèm lịch gửi hoặc seed, cách
   warm-up, trạng thái cache ban đầu, lệnh chạy, cách tổng hợp và đơn vị đo.
   Cấu hình bật và tắt PHẢI dùng cùng điều kiện so sánh. Chọn chỉ số phù hợp
   với mục tiêu từ TTFT, độ trễ đầu cuối, lượng tính toán hoặc thời gian
   tính lại, số thao tác và byte truyền hoặc lưu, cùng overhead của policy.
   Ghi rõ các phép đo chưa thực hiện và giới hạn của kết luận.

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

**Version**: 1.1.0 | **Ratified**: TODO(RATIFICATION_DATE): Xác nhận ngày phê chuẩn đầu tiên. | **Last Amended**: 2026-12-22
