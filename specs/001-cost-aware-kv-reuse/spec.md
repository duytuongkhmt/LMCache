# Feature Specification: Cost-Aware External KV Cache Reuse for LMCache

**Feature Branch**: `feat/tuongtd` (nhánh workspace hiện tại)

**Created**: 2026-12-22

**Status**: Draft

**Input**: Yêu cầu nghiên cứu lựa chọn Load hoặc Recompute để giảm độ trễ inference khi việc truy xuất external KV có thể tốn hơn phần prefill tiết kiệm được.

## Clarifications

### Session 2026-12-22

- Q: V1 nên dùng phiên bản vLLM nào làm đích nghiệm thu chính khi chạy cùng checkout LMCache `fef9a371`? → A: vLLM `0.29.0` là đích chính cho cả ba chế độ benchmark. Tương thích runtime của cặp này cần được xác nhận bằng smoke test.

**Thời điểm quyết định và điểm tích hợp**

| Điểm trong source `fef9a371` | Dữ liệu và chi phí tại điểm đó | Vai trò trong V1 |
| --- | --- | --- |
| `LookupModule.lookup` gọi `KVLoadPolicy.should_load(KVLoadContext)` | Đã nhận request, kiểm tra key/layout, hash và mở lookup session. Hook chỉ có model, chunk size, cận trên số token căn chunk và request configs. L1/L2 chưa được probe. | Có thể tránh cả probe L2 và load payload khi từ chối sớm theo cận đủ chặt. Một boolean tại đây không phân biệt được L1 hit và L2 hit của lượt hiện tại. V1 giữ hook cho policy hiện hành. Từ chối sớm theo chi phí chỉ là tùy chọn. [Lookup](../../lmcache/v1/multiprocess/modules/lookup.py#L458), [Load policy](../../lmcache/v1/multiprocess/kv_load_policy.py#L32) |
| Lần lập kế hoạch đầu tiên qua `PrefetchController._plan_load` và `PrefetchPolicy.plan_load` | Nhánh có L2 đã hoàn tất probe/pin. Nhánh chỉ dùng L1 đã giữ các object đọc được và có thể chạy ngay trong luồng submit. Bitmaps theo tier, group/rank và layout đủ để dựng prefix ứng viên trước khi reserve staging và submit L2 payload load. | **Điểm quyết định chính của V1** nằm ngay sau khi dựng được plan prefix mặc định từ các cell đang giữ, trước khi áp dụng plan và trước reserve/load payload. Nhánh Recompute bỏ plan external của cả lượt. Controller nhả phần bị loại. Nhánh Load giữ plan hợp lệ và dùng cơ chế xử lý kết quả hiện hành. L2 probe vẫn có thể phát sinh I/O metadata. [L1-only](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L737), [L2 probe](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1294), [Plan](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1401), [L2 transition](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1485), [Policy](../../lmcache/v1/distributed/storage_controllers/prefetch_policy.py#L118) |
| `PrefetchController._finish_request` và `LookupModule._consume_prefetch_result` | `hit_cells` và owners phản ánh dữ liệu giữ được sau prefetch. Nếu đã chạy L2 load thì chi phí đó đã phát sinh. | Chốt tập KV còn phục vụ được và công bố kết quả qua hợp đồng hiện hành. Quyết định kinh tế dùng snapshot tại lần lập plan đầu, không đánh giá lại bằng hit thực tế sau khi tải. Replan do lỗi reserve/load chỉ có thể thu hẹp phần phục vụ. [Kết quả prefetch](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1809), [Công bố status](../../lmcache/v1/multiprocess/modules/lookup.py#L958) |

Một điểm ra quyết định theo chi phí là đủ cho V1. `PrefetchPolicy.plan_load` hiện có các map và descriptor nhưng chữ ký thiếu số token prompt, biên lookup và hồ sơ chi phí theo lượt. `LookupModule` đã có key và hint APC. Có thể bổ sung dữ liệu cần thiết trong hợp đồng nội bộ giữa lookup và prefetch hiện có. Cách truyền cụ thể và việc bố trí lớp được chốt ở giai đoạn thiết kế sau khi kiểm tra các caller khác của prefetch. Phương án phía server giữ được ACK, status, range và retrieve hiện hành, vì vậy thiết kế V1 không yêu cầu sửa vLLM hoặc `LMCacheMPConnector`. Tính khả thi runtime trên đích nghiệm thu còn phụ thuộc ca smoke test bên dưới. [Tạo prefetch spec](../../lmcache/v1/multiprocess/modules/lookup.py#L580), [Dữ liệu policy hiện tại](../../lmcache/v1/distributed/storage_controllers/prefetch_policy.py#L132), [Luồng connector](../../lmcache/integration/vllm/lmcache_mp_connector.py#L1519)

**Mô hình chi phí dùng để nghiệm thu**

- Gọi `P` là tổng token prompt, `A` là APC theo dữ liệu scheduler cung cấp cho lookup, `H_ứng_viên` là biên tuyệt đối của plan đang giữ và `E` là số token external dự kiến tránh tính sau khi áp dụng quy tắc biên và token cuối của engine. Ước lượng phần prefill tránh được bằng chênh lệch chi phí của cùng prompt với độ dài context đã có `A` và `A + E`, theo profile offline đã đo của model, dtype, hardware, runner và lớp tải. Hiệu chuẩn bằng các lượt prefill đối chứng có context APC được kiểm soát và external transfer tắt. Prefill elapsed có thể dùng làm proxy với nhãn rõ và điều kiện đối chứng tương ứng. Chỉ dùng nội suy trong phạm vi đã hiệu chuẩn. Thiếu dữ liệu phù hợp thì fallback. [APC và external tokens](../../lmcache/integration/vllm/lmcache_mp_connector.py#L1682), [Prefill elapsed](https://github.com/vllm-project/vllm/blob/v0.25.1/vllm/v1/metrics/stats.py#L406).
- Tính chi phí truy xuất tăng thêm theo đường tới token đầu, cùng đơn vị ms. Với L1, chi phí load L2→L1 bằng 0 và vẫn có L1→GPU restore, chờ truyền/đồng bộ và phần thời gian bàn giao status/thực thi tăng thêm. Với L2, cộng phần cấp phát staging và load L2→L1 còn lại trên đường tới token đầu. Với plan hỗn hợp, chỉ tính L2 load cho cell được chọn từ L2. Restore tính theo vùng sẽ đọc cho cả hai nguồn, có xét group/rank và phần APC bỏ ghi. Dùng profile latency theo kích thước và tier, hoặc chi phí cố định cộng bytes/bandwidth hiệu dụng từ các lượt đã đo cùng cấu hình. Chỉ tính queue hay đồng bộ thêm nếu chưa nằm trong số đo profile. Các luồng song song tính theo phần ảnh hưởng đến đường tới token đầu. [Ước lượng dung lượng staging](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L102), [Submit L2 load](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1566), [Đọc object và restore](../../lmcache/v1/multiprocess/modules/lmcache_driven_transfer.py#L1600).
- Ở mốc quyết định của V1, phí hash, lookup và probe/pin đã phát sinh. Ghi chúng trong tổng TTFT và số liệu phân rã. Loại chúng khỏi phép so sánh hai hành động từ mốc đó. Đo lookup tới khi đủ dữ liệu dựng plan, L2 load từ công việc staging/load sau quyết định đến khi các object sẵn ở L1, và restore từ bước truyền về GPU đến khi dữ liệu sẵn cho engine. Chỉ ghép các khoảng thời gian tương thích và tính phần chồng lấp một lần. Thời gian từ submit đến nhận status phía connector có thể bao gồm cả lookup, load và poll. Giá trị tổng hợp đó được báo riêng. [Connector lookup timing](../../lmcache/integration/vllm/lmcache_mp_connector.py#L1619), [L2 completion](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1701), [Restore completion](../../lmcache/v1/multiprocess/modules/lmcache_driven_transfer.py#L231).
- Chọn Load khi phần prefill dự kiến tránh được trừ chi phí truy xuất tăng thêm vượt safety margin. **1 ms** là mặc định cấu hình khởi điểm để thử nghiệm. Mẫu đo sau Load của chính lượt chỉ dùng cho outcome, đối chứng hoặc hiệu chuẩn cho lượt sau.

**Dữ liệu tại mốc quyết định**

| Dữ liệu | Có trước quyết định | Chỉ có sau, cần bổ sung hoặc ngoài MVP |
| --- | --- | --- |
| Tổng token prompt | `IPCCacheServerKey.num_tokens` đếm token bytes của prompt đầu vào trên đường MVP. `key.end` và `KVLoadContext.num_lookup_tokens` là biên/cận đã căn chunk. [Key](../../lmcache/v1/common/custom_types.py#L223), [Tạo range](../../lmcache/integration/vllm/vllm_multi_process_adapter.py#L887) | Cần chuyển tổng token prompt từ lookup context tới nơi quyết định. Key chỉ mang hash dùng `end` và không thuộc đường đo MVP. |
| GPU APC tokens | `LMCacheMPConnector._lookup_request_configs` gửi hint scheduler-time. `key.start` là biên APC đã căn. [APC range](../../lmcache/integration/vllm/lmcache_mp_connector.py#L1587), [Hint](../../lmcache/integration/vllm/lmcache_mp_connector.py#L2439) | APC tại lúc cấp phát có thể đổi. Eager lookup không có hint này. Thiếu hint không suy diễn thành APC bằng 0. [Eager lookup](../../lmcache/integration/vllm/lmcache_mp_connector.py#L1726) |
| External reusable tokens | Sau probe có thể suy ra biên ứng viên từ plan prefix trên các row group/rank, mốc bắt đầu và chunk size. [Tạo hàng key](../../lmcache/v1/distributed/api.py#L974), [Prefix fold](../../lmcache/v1/distributed/bitmap_ops/fold.py#L309) | Biên giữ được, số công bố và số engine thực dùng chỉ biết sau khi load/finalize/restore tương ứng. Cần tương quan theo lượt để đo chênh lệch. [Status](../../lmcache/v1/multiprocess/modules/lookup.py#L958) |
| L1/L2 hit metadata | Map read-lock của L1 và kết quả probe/pin của L2 có sẵn khi dựng plan. [Khóa L1](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1350), [Đọc kết quả probe L2](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1443) | `PrefetchResult.l1_hit_cells/l2_hit_cells` là attribution sau khi chốt, không dùng làm input cho lượt hiện tại. Khi probe bị bỏ qua, trạng thái hit của phần chưa probe là chưa biết. [Finalize](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1809) |
| KV size | Suy ra bytes logic theo `MemoryLayoutDesc` và số cell của mỗi group/rank trong plan. [Layout](../../lmcache/v1/common/api.py#L12), [Tính bytes](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L102) | Bytes staging lúc submit và bytes đã đọc lúc retrieve có thể đo phía server. Byte chính xác trên thiết bị/link cho từng lượt chưa được bảo đảm, nhất là với APC chồng lấp. Báo riêng byte logic và byte đo được nếu có. [Load bytes](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1582), [Restore bytes](../../lmcache/v1/multiprocess/modules/lmcache_driven_transfer.py#L1600) |
| Effective bandwidth | Dùng profile hoặc mẫu trước đó theo tier, adapter, hướng truyền và kích thước, còn hiệu lực tại mốc quyết định. [L2 throughput](../../lmcache/v1/mp_observability/subscribers/metrics/l2_throughput.py#L107), [GPU throughput](../../lmcache/v1/mp_observability/subscribers/metrics/l0_l1_throughput.py#L145) | Bytes chia elapsed của chính lượt chỉ biết sau truyền. Bandwidth tức thời riêng của request trên link vật lý ngoài MVP. |
| Lookup latency | Đã phát sinh đến mốc có plan. Controller có thể ghi trực tiếp tại biên đó khi có mốc bắt đầu tương ứng. [Bắt đầu probe](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1294), [Chuyển pha](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1485) | Cần bổ sung mốc hoàn tất probe/decision theo lượt, kể cả L1-only. Metric connector hiện có kết thúc khi nhận status. [Lookup metrics](../../lmcache/integration/vllm/lmcache_mp_metrics.py#L24) |
| Load latency | Ước lượng từ bytes, tier và profile của các lượt trước. | Thực đo sau L2 load. Có mốc submit/complete theo task. Cần tương quan theo lượt để gồm staging và phần chờ chưa được đo. [L2 events](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1566) |
| Restore latency | Ước lượng từ range/bytes được lập kế hoạch và profile L1→GPU trước đó. | Có mốc retrieve phía server sau khi load chạy. Cần tương quan với thời điểm engine sử dụng được KV nếu đo đủ đường restore. [Retrieve](../../lmcache/v1/multiprocess/modules/lmcache_driven_transfer.py#L1391), [Retrieve metrics](../../lmcache/v1/mp_observability/subscribers/metrics/l0_l1_throughput.py#L98) |
| Prefill latency | Proxy từ profile được hiệu chuẩn theo context đã có, chiều dài prompt và lớp tải. | Elapsed của nhánh chạy chỉ biết sau prefill. Thời gian compute-only cho từng request trong batch và thời gian của nhánh đối chứng chưa chạy ngoài nguồn telemetry trực tiếp của MVP. [vLLM prefill metric](https://github.com/vllm-project/vllm/blob/v0.25.1/vllm/v1/metrics/loggers.py#L837) |

**Biên prefix, vòng đời khóa và fallback**

- Với chunk size `C` và mốc lookup đã căn `S`, prefix ứng viên kết thúc tại `S + k × C`, trong đó `k` là số cột chunk liên tiếp có đủ các row KV cần thiết. Tính lại biên cuối trên các cell thực sự được giữ sau replan. Miss ngoại vi hoặc Recompute sau probe có thể báo `S` theo đường status hiện tại và vẫn cho **0 external token**. Recompute trước probe theo hook hiện có báo `0`. Partial hit dùng prefix trước lỗ đầu tiên. Full hit để connector và scheduler xử lý token cuối như hiện hành. Giá trị APC thay đổi trong khi chờ tiếp tục dùng đường re-lookup và FREE range cũ. [Fold và biên](../../lmcache/v1/multiprocess/modules/lookup.py#L976), [Decline trước probe](../../lmcache/v1/multiprocess/modules/lookup.py#L489), [APC shrink và full hit](../../lmcache/integration/vllm/lmcache_mp_connector.py#L1646), [Retrieve metadata](../../lmcache/integration/vllm/lmcache_mp_metadata.py#L626).
- Trước khi reserve và submit payload, `PrefetchController._plan_load` nhả cell bị loại theo L1 owner/số reader hoặc L2 adapter. Khi Load, `Session.record_prefetch_result` ghi biên và owner còn giữ. Retrieve hoàn tất theo owner và `LookupModule.free_lookup_locks` giải phóng range khóa dư theo hợp đồng. Quyết định và cleanup thuộc từng attempt. Key được chia sẻ giữa các request, nên thao tác nhả khóa phải khớp phần attempt đó đã lấy. [Plan và unlock](../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1428), [Session](../../lmcache/v1/multiprocess/session.py#L229), [FREE](../../lmcache/v1/multiprocess/modules/lookup.py#L684), [Retrieve completion](../../lmcache/v1/multiprocess/modules/lmcache_driven_transfer.py#L231).
- `LookupModule._release_unconsumed_lookup` chỉ dọn job chưa được consume. Sau công bố, retrieve/FREE là đường giải phóng bình thường. Nếu abort sau consume mà cả hai thông báo đều không đến, checkout có đường hết hạn read lock. Kiểm thử phải tách hành vi này khỏi tài nguyên do Cost-Aware giữ hoặc bỏ và xác minh đường abort của runtime đã chọn. Giải phóng ngay trong mọi ca abort sau consume chưa được chứng minh. [Cleanup job chưa consume](../../lmcache/v1/multiprocess/modules/lookup.py#L1179), [Read lock](../../lmcache/v1/distributed/l1_manager/base.py#L325).
- Thiếu metadata hoặc estimator lỗi trước khi cắt plan thì dùng nguyên plan mặc định khả dụng và ghi fallback. Nếu tập KV đã thay đổi, chỉ được báo biên còn được bảo chứng sau khi dọn phần dư. Khi đã báo hit, lỗi transfer dùng đường lỗi retrieve hiện hành. OFF giữ đường mặc định, gồm `lmcache.skip_load` và behavior cleanup có sẵn. [Policy mặc định](../../lmcache/v1/multiprocess/kv_load_policy.py#L86), [Read completion](../../lmcache/v1/distributed/storage_manager.py#L1456).

**Tương thích phiên bản**

| Tổ hợp | Bằng chứng và cách dùng |
| --- | --- |
| LMCache checkout `fef9a371` + vLLM `0.29.0` | Đích chính đã chọn. Factory vLLM ưu tiên module được chỉ định và kiểm tra constructor nhận `kv_cache_config`. Scheduler `0.29.0` truyền local hit đã căn block cho connector và xử lý sub-block tail riêng. Release này mặc định Model Runner V2. Đây là các điểm phải đối chiếu ở runtime, gồm giá trị APC thực vào estimator. [Factory vLLM](https://docs.vllm.ai/en/v0.29.0/api/vllm/distributed/kv_transfer/kv_connector/factory/), [Scheduler vLLM](https://github.com/vllm-project/vllm/blob/v0.29.0/vllm/v1/core/sched/scheduler.py), [Release v0.29.0](https://github.com/vllm-project/vllm/releases/tag/v0.29.0) |
| LMCache checkout `fef9a371` + vLLM `0.25.1` | Nguồn tham chiếu trong bộ phân tích trước. CI pin `0.25.1` cho job token-dropping. Job này không cung cấp bằng chứng nghiệm thu Cost-Aware MP. [CI](../../.github/workflows/test.yml#L228), [Scheduler v0.25.1](https://github.com/vllm-project/vllm/blob/v0.25.1/vllm/v1/core/sched/scheduler.py#L679) |
| LMCache `0.5.5` + vLLM `0.29.0` | Môi trường lịch sử. LMCache `0.5.5` ở commit `05a013b`, đối chiếu được qua object Git trong repo. `LookupModule.query_prefetch_status` trả số chunk và scheduler adapter nhân chunk size. `PrefetchPolicy` dùng `select_load_plan`. Request server factory của bản này chỉ bật ZMQ, trong khi checkout hiện tại dựng gRPC. Không ghép connector/server hay chia sẻ profile giữa hai revision nếu chưa có bằng chứng tương thích. [LMCache v0.5.5](https://github.com/LMCache/LMCache/releases/tag/v0.5.5), [Lookup cũ](https://github.com/LMCache/LMCache/blob/05a013b29da78cf2321b9b46ec5039dde2fb0bb0/lmcache/v1/multiprocess/modules/lookup.py#L342), [Đổi đơn vị ở adapter cũ](https://github.com/LMCache/LMCache/blob/05a013b29da78cf2321b9b46ec5039dde2fb0bb0/lmcache/integration/vllm/vllm_multi_process_adapter.py#L989), [Policy cũ](https://github.com/LMCache/LMCache/blob/05a013b29da78cf2321b9b46ec5039dde2fb0bb0/lmcache/v1/distributed/storage_controllers/prefetch_policy.py#L21), [Factory cũ](https://github.com/LMCache/LMCache/blob/05a013b29da78cf2321b9b46ec5039dde2fb0bb0/lmcache/v1/multiprocess/transport/server_factory.py#L33), [Factory hiện tại](../../lmcache/v1/multiprocess/transport/server_factory.py#L17) |

Checkout được định danh bằng commit Git. Workspace không có tag cục bộ và môi trường Python đang kiểm tra chưa có package LMCache/vLLM, nên chưa xác nhận phiên bản build hay khả năng chạy của tổ hợp chính. Trước khi triển khai và benchmark, xác nhận revision/package path thực tế ở server và engine, ABI Python/PyTorch/CUDA, connector external thực sự được chọn, runner, registration GPU KV layout, chunk/block/group và tiến trình lookup → pending/status → retrieve/FREE trên cấu hình đích. Smoke test phải có miss, L1/L2 hit, APC overlap/full hit, hủy khi prefetch và sau status, cùng đối chiếu output và nguồn metric. Các chế độ benchmark dùng cùng runner, config APC và vLLM pin. [Hướng dẫn tương thích](../../docs/source/getting_started/compatibility.rst#L31), [Connector external](../../docs/source/getting_started/compatibility.rst#L106), [Phiên bản từ Git](../../pyproject.toml#L57).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Chọn Load hoặc Recompute theo chi phí (Priority: P1)

Người vận hành bật Cost-Aware để áp dụng quyết định theo từng lượt lookup. Request có external KV dùng được sẽ tải khi phần prefill dự kiến tiết kiệm đủ lớn. Khi chi phí truy xuất cao, engine tận dụng phần GPU prefix cache đang có và tính phần còn thiếu.

**Why this priority**: Đây là hành vi cần đánh giá để xác định việc tái sử dụng có giảm thời gian đến token đầu hay không.

**Independent Test**: Dùng cùng request, GPU prefix và external prefix khả dụng. Thay đổi chi phí đầu vào có kiểm soát để tạo cả hai kết quả, rồi kiểm tra token được sử dụng và đầu ra inference.

**Acceptance Scenarios**:

1. **Given** external prefix đầy đủ cho các nhóm KV cần thiết và lợi ích ròng dự kiến lớn hơn safety margin, **When** Cost-Aware đang bật, **Then** hệ thống chọn Load và engine chỉ tính phần còn cần theo hợp đồng hiện hành.
2. **Given** cùng external hit với chi phí truy xuất lớn hơn chi phí prefill tránh được, **When** chính sách chạy, **Then** hệ thống chọn Recompute, báo không có external token bổ sung, không restore KV của lượt đó và engine vẫn dùng được phần GPU prefix hiện có.
3. **Given** lợi ích ròng bằng hoặc thấp hơn safety margin, **When** chính sách so sánh chi phí, **Then** hệ thống chọn Recompute và ghi rõ lý do. Ca kiểm thử phải bao gồm mức ngay dưới, bằng và ngay trên margin.
4. **Given** cùng số token khả dụng lần lượt nằm ở L1 và L2 và nguồn đã được xác nhận, **When** chênh lệch chi phí làm hai ca nằm hai phía của margin, **Then** chính sách có thể chọn Load cho L1 và Recompute cho L2. Nếu tier chưa xác định, dùng ước lượng không phân tier đã kiểm chứng hoặc fallback.

### User Story 2 - Giữ đúng kết quả và phục hồi an toàn (Priority: P1)

Người vận hành cần cùng hành vi LMCache mặc định khi tắt tính năng và cần request tiếp tục theo đường hợp lệ khi dữ liệu chi phí gặp vấn đề.

**Why this priority**: Lựa chọn chi phí chỉ có giá trị khi bảo toàn kết quả inference, hợp đồng connector và bộ nhớ cache.

**Independent Test**: Chạy cùng workload với cấu hình mặc định và Cost-Aware OFF. Sau đó bật Cost-Aware và chạy miss, full hit, partial hit, thiếu metadata, lỗi estimator và request bị hủy.

**Acceptance Scenarios**:

1. **Given** cùng cấu hình đang phục vụ, **When** Cost-Aware tắt hoặc chưa được bật, **Then** lookup, retrieve, store, cấu hình theo request và đầu ra inference khớp baseline. Bộ đếm đánh giá riêng của Cost-Aware không tăng.
2. **Given** metadata bắt buộc bị thiếu, quá cũ, không hợp lệ hoặc estimator lỗi, **When** còn đường mặc định hợp lệ trước lúc công bố hit, **Then** request đi theo đường đó và có lý do fallback tương ứng.
3. **Given** lookup miss, full hit hoặc partial hit có khoảng trống ở một nhóm KV cần thiết, **When** request được xử lý, **Then** connector thấy kết quả theo đúng hợp đồng. Biên công bố chỉ bao gồm prefix có thể phục vụ, kể cả khi GPU đã giữ một phần hoặc quy tắc full hit yêu cầu tính lại token cuối.
4. **Given** hai request chia sẻ cùng prefix và một request bị từ chối sau khi lấy khóa, bị hủy, timeout hoặc lỗi transfer, **When** các thao tác kết thúc, **Then** phần tài nguyên do policy tác động được giải phóng đúng owner và request còn lại vẫn sử dụng được prefix của nó.

### User Story 3 - So sánh kết quả nghiên cứu (Priority: P2)

Người nghiên cứu chạy lại cùng workload ở ba chế độ **vLLM without LMCache**, **default LMCache** và **Cost-Aware LMCache** để đo hiệu quả ròng và giải thích hành vi của policy.

**Why this priority**: So sánh với cả hai baseline cho biết khi nào external cache hữu ích và Cost-Aware cải thiện thế nào so với cách dùng cache mặc định.

**Independent Test**: Chạy một kịch bản có cache miss, L1 hit và L2 hit trên ba chế độ với cùng lịch gửi, cấu hình engine và cách đo. Đối chiếu báo cáo với chi phí, lý do và kết quả của từng quyết định được ghi nhận.

**Acceptance Scenarios**:

1. **Given** ba chế độ có cùng model, dữ liệu đầu vào và điều kiện chung đã khai báo, **When** chạy benchmark, **Then** báo cáo cho thấy TTFT, E2E latency, throughput và các metric áp dụng được, kèm nguồn, đơn vị, phạm vi và số mẫu.
2. **Given** có Load, Recompute và fallback trong cùng phiên chạy, **When** phân tích kết quả, **Then** người nghiên cứu đối chiếu được hành động, mã lý do, chi phí dự kiến và outcome. Lượt thử chưa probe có trạng thái hit chưa biết.
3. **Given** một nhánh không được thực thi hoặc metric không thể thu thập, **When** xuất báo cáo, **Then** ghi không áp dụng hoặc không có mẫu cùng lý do. Giá trị dự kiến và giá trị cấu hình có nhãn riêng.

### User Story 4 - Theo dõi Cost-Aware trên dashboard (Priority: P2)

Người vận hành dùng Vue để xem trạng thái hệ thống, độ trễ, token theo các giai đoạn và quyết định Load/Recompute của từng lượt. Người nghiên cứu mở lại kết quả benchmark để so sánh LMCache OFF, Vanilla và Cost-Aware trên cùng điều kiện.

**Independent Test**: Đối chiếu một trace Load, một trace Recompute, một trace fallback và benchmark đã lưu với raw samples. Giao diện phân biệt dữ liệu đo được, ước lượng, thiếu và giai đoạn bỏ qua.

**Acceptance Scenarios**:

1. Khi nguồn đổi trạng thái hoặc có sample mới, dashboard cập nhật qua SSE và đồng bộ lại sau reconnect. Nguồn lỗi có trạng thái riêng, phần còn hoạt động vẫn cập nhật.
2. Khi mở request đã trace, người dùng xem riêng từng attempt, transfer và các stage có bằng chứng. Chi tiết gồm lookup/probe/L2 load/GPU restore/prefill, found/selected/published/served tokens, chi phí, action, reason và fallback.
3. Khi xem benchmark đã lưu, dashboard hiển thị arm thực sự đã chạy, provenance và độ phủ. Run cũ ít hơn ba arm vẫn xem được và arm thiếu có trạng thái tương ứng.
4. Khi Cost-Aware tắt, dashboard vẫn hiển thị metric hệ thống hiện có. Cache hit/miss hoặc field trống không mang ý nghĩa quyết định Cost-Aware.

### Edge Cases

- Prompt có 0 external token bổ sung vì miss, nhỏ hơn một chunk đầy đủ hoặc đã được GPU prefix cache đáp ứng. Engine áp dụng quy tắc tính lại token cuối hiện hành khi cần.
- Biên lookup bắt đầu ở phần prefix do APC bao phủ. Khi APC giảm trong lúc lookup hoặc chồng lấp một phần chunk, hệ thống giữ đường hòa giải biên và bảo vệ GPU blocks đã có.
- Một nhóm KV hoặc rank thiếu dữ liệu dù nhóm khác có hit. Khi hạ biên phải xác nhận lại tập dữ liệu cần tại biên mới. Biến thể nào chưa được xác nhận cho Cost-Aware đi theo policy hiện hành.
- I/O thất bại một phần, request bị hủy sau khi probe, có preemption, retry hoặc nhiều request đồng thời cùng chia sẻ prefix. Cần kiểm tra cả trạng thái đã công bố và chưa công bố hit.
- Lượt đo không có giai đoạn load L2 hoặc restore, metric tạm vắng, số ước lượng ngoài miền hợp lệ, profile không khớp cấu hình hoặc snapshot đã quá hạn.

## Requirements *(mandatory)*

### Functional Requirements

#### Bắt buộc

- **FR-001** — Người vận hành PHẢI bật hoặc tắt được Cost-Aware bằng cấu hình độc lập, mặc định OFF. OFF PHẢI duy trì hành vi LMCache hiện hành ở cùng cấu hình và đầu vào, đồng thời bỏ qua đánh giá và thu tín hiệu dành riêng cho Cost-Aware.
- **FR-002** — Hệ thống PHẢI xác định độ dài prompt, số token GPU prefix đang phục vụ và số external token bổ sung có thể tái sử dụng. Trước khi có kết quả probe, số token external dự kiến PHẢI mang trạng thái ước lượng, cận trên hoặc chưa biết. Quyết định Recompute chỉ dựa trên cận được phép khi mọi trường hợp hợp lệ trong cận đều không đạt ngưỡng FR-005. Trường hợp chưa đủ căn cứ phải kiểm tra khả dụng hoặc áp dụng FR-008. Chỉ công bố số token đủ điều kiện sau khi áp dụng biên, APC và quy tắc replay.
- **FR-003** — Cost-Aware PHẢI ghi chi phí lookup đã phát sinh tới lúc có plan prefix và ước lượng bằng ms chi phí load vào tầng phục vụ, restore vào GPU và phần prefill tránh được. Nếu đánh giá tùy chọn trước probe, PHẢI ước lượng phần lookup còn lại riêng. V1 quyết định ở lần lập plan đầu tiên sau probe và trước reserve/load payload L2. Phép so sánh PHẢI dùng cùng phạm vi token, loại phần APC, chi phí đã phát sinh và công việc chung của hai nhánh. Chỉ tính queue, đồng bộ và phần thời gian chồng lấp một lần trên đường tới token đầu.
- **FR-004** — Nếu tier của external KV được xác nhận, hệ thống PHẢI tính riêng chi phí đường L1 và đường L2, kể cả khi prefix có dữ liệu ở cả hai tier. Khi tier chưa biết, hệ thống PHẢI ghi nhận trạng thái đó và dùng profile không phân tier đã kiểm chứng nếu phù hợp hoặc áp dụng FR-008.
- **FR-005** — Với external prefix dùng được và ước lượng hợp lệ, hệ thống PHẢI chọn Load khi chi phí recompute tránh được trừ chi phí truy xuất tăng thêm lớn hơn safety margin. Các trường hợp còn lại chọn Recompute, kể cả bằng margin. Margin PHẢI cấu hình được bằng ms và hữu hạn, không âm. Cùng đầu vào, profile và margin PHẢI cho cùng hành động và mã lý do.
- **FR-006** — Hệ thống PHẢI giữ hợp đồng lookup, status, retrieve và cách tính external tokens của connector. ACK, pending, miss, biên tuyệt đối theo token và external tokens bổ sung giữ ý nghĩa hiện hành. Biên công bố PHẢI biểu diễn prefix liên tục về mặt logic, được bảo chứng bởi APC và đủ đối tượng KV theo group/rank/layout tại biên đó. Range retrieve PHẢI khớp với cam kết cho engine. Token rời sau chỗ thiếu không làm tăng biên.
- **FR-007** — Cost-Aware PHẢI chuyển giao hoặc giải phóng đúng read lock, pin và bộ nhớ staging do lựa chọn của nó tác động, theo owner, số reader và hoàn tất I/O. Tài nguyên PHẢI được xử lý khi thành công, bị từ chối, lỗi một phần, hủy, timeout, preemption hoặc retry, kể cả khi có request cùng dùng prefix. Sau khi công bố hit, dùng đường báo lỗi retrieve hiện có nếu không thể phục vụ.
- **FR-008** — Đầu vào tối thiểu cho quyết định chi phí gồm số token prompt, phần GPU prefix được xác nhận, số token external dùng được hoặc cận trên có thể dùng an toàn, cùng profile phù hợp với model và môi trường. Tín hiệu động PHẢI có nguồn, thời điểm đo, tuổi tối đa và điều kiện áp dụng. Khi thiếu đầu vào, tín hiệu quá hạn, ước lượng bất hợp lệ hoặc estimator lỗi, PHẢI dùng hành vi mặc định theo cấu hình hiện tại nếu còn hợp lệ. Nếu tài nguyên đã thay đổi khiến đường mặc định không còn phục vụ được trước lúc công bố, PHẢI dọn phần đang giữ rồi trả kết quả không có external token bổ sung theo hợp đồng. Lỗi cache và transport tiếp tục đi theo đường xử lý hiện hành.
- **FR-009** — Khi bật Cost-Aware, hệ thống PHẢI ghi hành động, mã lý do, trạng thái fallback, chi phí dự kiến theo thành phần, safety margin và nguồn/độ mới của dữ liệu dùng cho quyết định. Giá trị thiếu PHẢI được đánh dấu. Có bộ đếm riêng cho quyết định Load, quyết định Recompute, fallback và outcome. Retry hoặc poll cùng lượt quyết định không làm đếm lặp.
- **FR-010** — Bộ dữ liệu đánh giá PHẢI thu các metric bắt buộc ở bảng bên dưới và chứng minh được nguồn, phạm vi và đơn vị của chúng. Phải tách dữ liệu tìm thấy khỏi dữ liệu đã công bố và số token thực sự tái sử dụng. Giá trị thiếu, giai đoạn không chạy và giá trị 0 phải phân biệt được.
- **FR-011** — Benchmark PHẢI cho phép tái chạy ba chế độ đối chứng, gồm tải ổn định và ít nhất một ca thay đổi tải hoặc chi phí trong lúc phục vụ. Báo cáo PHẢI ghi revision phần mềm, model và revision, thiết bị, cấu hình APC/cache, workload và seed hoặc lịch gửi, warm-up, trạng thái cache, số lần lặp, đơn vị, phương pháp tổng hợp và overhead riêng của Cost-Aware. Các lựa chọn phần cứng và các biến chung giữa ba chế độ phải giống nhau. Hai chế độ có LMCache dùng cùng trạng thái khởi tạo external cache theo kịch bản.
- **FR-012** — Kiểm chứng PHẢI theo test-first và gồm unit test cho ước lượng, margin và fallback, cùng integration test cho OFF/ON, miss, full hit, partial hit, L1, L2, APC overlap, nhóm KV thiếu, thiếu metadata, estimator failure và vòng đời tài nguyên. Phạm vi hỗ trợ PHẢI dùng hợp đồng hiện tại. Thay đổi vLLM, connector hoặc giao diện chung cần bằng chứng và phê duyệt theo constitution.

- **FR-013** — Hệ thống PHẢI duy trì danh mục metric cho vLLM, LMCache và Java, gồm endpoint, tên family hoặc field, kiểu, đơn vị, scope, mốc đo, nguồn, cách thu và điều kiện có dữ liệu. Prometheus metric labels dùng tập giá trị hữu hạn, không dùng request ID, attempt ID, transfer key hay trace ID.
- **FR-014** — Telemetry theo request PHẢI có correlation kiểm chứng được từ Java request ID đến vLLM response ID và engine request ID, lookup attempt và transfer key. Duy trì quan hệ một-nhiều cho retry/transfer, idempotency khi export và trạng thái chưa xác minh nếu thiếu hoặc mâu thuẫn bằng chứng.
- **FR-015** — Java Backend PHẢI gom aggregate từ endpoint HTTP vLLM/LMCache và đọc telemetry theo lô riêng. Các client dashboard dùng chung kết quả thu. Dùng `UbuntuSshProperties` và `SshRemoteService` cho lifecycle/config runtime WSL2. Scrape metric qua HTTP khi có endpoint phù hợp.
- **FR-016** — Java PHẢI cung cấp REST và SSE có xác thực cho system metrics và Cost-Aware metrics, lịch sử quyết định và dữ liệu chi tiết theo quyền truy cập. Tái sử dụng API trace, config/runtime và benchmark hiện có khi phù hợp. API PHẢI trả metadata profile đang áp dụng, benchmark results và trạng thái/độ mới từng nguồn.
- **FR-017** — Vue PHẢI hiển thị TTFT, E2E, lookup, probe, L2 load, GPU restore, prefill; found/selected/published/served tokens; estimated costs, action, reason, fallback và decision overhead. Phân biệt metric Java và engine, từng attempt và mốc chỉ đo được phía server.
- **FR-018** — Dashboard PHẢI hỗ trợ realtime và lịch sử benchmark của LMCache OFF, Vanilla và Cost-Aware. Chỉ so sánh arm có điều kiện tương đương và provenance hợp lệ. Dữ liệu thiếu, stale, chưa chạy, không áp dụng hoặc chưa xác minh có trạng thái riêng, không thay bằng số 0 hay mẫu giả.
- **FR-019** — Tích hợp observability PHẢI giữ FR-001, FR-006–008, SC-001–005 và phạm vi thuật toán V1. Việc thu, truyền và tổng hợp telemetry không chặn việc quyết định hay phục vụ.

#### Tùy chọn

- **OR-001** — So estimated với actual cho cùng thành phần, request hoặc nhóm mẫu khi có phép đo cùng phạm vi và đơn vị. Chi phí của nhánh không chạy chỉ có thể được ước lượng hoặc đánh giá qua lượt đối chứng. Phép đo compute-only của GPU là tùy chọn nếu môi trường có profiling phù hợp.
- **OR-002** — Shadow benchmark và tự hiệu chỉnh profile từ tín hiệu mới là các phương án đánh giá tùy chọn. Quyết định theo từng request và khả năng phản ánh profile/chi phí đang áp dụng là bắt buộc. Nếu dùng tín hiệu cập nhật trong lúc chạy, giới hạn tuổi mẫu và hành vi fallback của FR-008 vẫn áp dụng.
- **OR-003** — Chủ động chọn biên ngắn hơn vì chi phí giữa các phần của một hit có thể được đánh giá riêng nếu giữ được hợp đồng hiện tại. V1 bắt buộc chọn Load hoặc Recompute cho external prefix khả dụng. Partial hit tự nhiên thuộc phạm vi bắt buộc.

#### Ngoài phạm vi

- Cost-Aware Admission, Eviction, Compression, Request Routing và thay đổi placement lưu trữ. Sau Recompute, hoạt động store thông thường tiếp tục theo cấu hình hiện hành.
- Tái sử dụng KV rời rạc ngoài prefix, thay đổi định danh lưu trữ, thay đổi giao thức giữa server và connector hay thuật toán lập lịch của engine.
- Mở rộng hỗ trợ sang integration, mode transfer, loại attention hoặc cấu hình phân tán ngoài phạm vi xác nhận ban đầu trong phần Assumptions.

### Key Entities

- **External prefix** — Biên prefix tuyệt đối, phần APC chồng lấp và số token bổ sung theo từng lượt. Phân biệt prefix ứng viên, prefix đủ điều kiện, prefix công bố và lượng thực sự dùng.
- **Cost profile** — Tập chi phí theo model/môi trường, số token, nguồn/tier khi biết và workload áp dụng. Có đơn vị, nguồn phép đo, thời điểm lấy mẫu, điều kiện hiệu lực và tuổi tối đa nếu dùng tín hiệu động.
- **Decision và outcome** — Hành động Load/Recompute, mã lý do, fallback nếu có, các thành phần chi phí, margin và kết quả phục vụ hoặc lỗi. ID tương quan gắn được phép đo với lượt quyết định phù hợp.
- **Benchmark run** — Chế độ chạy, revision, model, phần cứng, cấu hình, workload, trạng thái cache, số mẫu và metric trực tiếp hoặc ước lượng.

### Research metrics

| Metric | Phân loại và phạm vi | Nguồn hiện có và instrumentation cần bổ sung |
| --- | --- | --- |
| TTFT | Bắt buộc, ms từ client gửi request đến token đầu | Client benchmark có đo TTFT. Dùng cùng quy tắc xác định token đầu trong ba chế độ. [Client benchmark](../../lmcache/cli/commands/bench/engine_bench/request_sender.py) |
| End-to-End Latency | Bắt buộc, ms từ client gửi đến hoàn tất response | Client benchmark có thời điểm gửi, kết thúc và thời lượng. Báo lỗi/timeout riêng khỏi phân bố request thành công. [Client benchmark](../../lmcache/cli/commands/bench/engine_bench/request_sender.py) |
| Prefill latency | Bắt buộc, ms từ lần được schedule đầu tiên đến token đầu ở engine | vLLM `0.29.0` công bố histogram prefill elapsed. Source `0.25.1` cho thấy khoảng này có thể gồm preemption. Xác minh lại mốc và độ phủ trên runner đích. Cần tương quan theo lượt để so với ước lượng, và profiling riêng nếu đo compute-only. [vLLM 0.29.0 metrics](https://docs.vllm.ai/en/v0.29.0/usage/metrics/#general-metrics), [vLLM 0.25.1 stats](https://github.com/vllm-project/vllm/blob/v0.25.1/vllm/v1/metrics/stats.py#L406) |
| KV lookup latency | Bắt buộc, ms từ lúc lookup được nhận đến lúc có plan prefix ứng viên hoặc quyết định bỏ qua sớm | Có elapsed phía connector đến status, có thể gồm prefetch và polling. **Cần instrumentation** để tách lookup khỏi load theo lượt trong benchmark. [Connector metrics](../../lmcache/integration/vllm/lmcache_mp_metrics.py) |
| KV load latency | Bắt buộc, ms cho giai đoạn lấy KV từ L2 vào L1 khi giai đoạn này chạy | Có event submit/complete theo tác vụ L2. **Cần instrumentation hoặc tương quan bổ sung** để có mốc theo lượt lookup và phân biệt overlap, lỗi hay phần I/O đã thực hiện trước khi bị từ chối. [L2 events](../../lmcache/v1/mp_observability/subscribers/metrics/l2_throughput.py) |
| KV restore latency | Bắt buộc, ms từ khi bắt đầu retrieve đến khi KV sẵn dùng ở GPU | Có mốc retrieve và các quan sát transfer. **Cần instrumentation hoặc tương quan bổ sung** nếu muốn nối đến thời điểm engine có thể sử dụng KV và tách phần chờ khỏi copy. [GPU transfer events](../../lmcache/v1/mp_observability/subscribers/metrics/l0_l1_throughput.py) |
| Reused tokens | Bắt buộc, token prompt đã dùng từ APC và external KV, báo riêng từng nguồn | vLLM có số đếm tổng hợp theo nguồn, hữu ích cho ca thành công. **Cần tương quan theo lượt** với restore thành công, lỗi và nguồn token để đánh giá số thực dùng mà policy tác động. [vLLM counters](https://github.com/vllm-project/vllm/blob/v0.25.1/vllm/v1/metrics/loggers.py#L1068) |
| Recomputed tokens | Bắt buộc, số vị trí prompt được tính cục bộ sau khi bỏ một external hit có thể phục vụ, trong tập mẫu có bằng chứng về hit | vLLM có số token prompt tính cục bộ ở mức tổng hợp. Số đó gồm cả cold miss. **Cần instrumentation theo lượt hoặc workload đối chứng có ground truth** để quy phần recompute cho policy. Báo thêm tổng token prefill tính cục bộ để so ba chế độ. [vLLM prefill metrics](https://github.com/vllm-project/vllm/blob/v0.25.1/vllm/v1/metrics/loggers.py#L854) |
| Cost-Aware Load decisions | Bắt buộc, số lượt chọn Load | **Cần instrumentation** riêng cho lựa chọn của policy. Outcome thực nhận được ghi riêng. [Lookup metrics hiện có](../../lmcache/v1/mp_observability/subscribers/metrics/lookup.py) |
| Cost-Aware Recompute decisions | Bắt buộc, số lượt từ chối external reuse bằng mô hình chi phí | **Cần instrumentation** để phân biệt với miss tự nhiên, skip có sẵn và fallback. [Lookup metrics hiện có](../../lmcache/v1/mp_observability/subscribers/metrics/lookup.py) |
| Cache hit ratio | Bắt buộc, số external token thực dùng chia số prompt token ngoài APC trên tập request áp dụng. Báo GPU APC hit ratio riêng | Có lookup hit metrics, gồm phân bổ L1/L2. **Cần tương quan bổ sung** để đối chiếu hit thấy khi probe với hit thực dùng. Tỷ lệ hit theo lượt probe dùng số lượt có hit chia số lượt có kết quả probe. Báo độ phủ và đánh dấu không áp dụng khi mẫu số bằng 0. [Lookup metrics](../../lmcache/v1/mp_observability/subscribers/metrics/lookup.py) |
| Throughput | Bắt buộc, request thành công/s và output token/s trong cửa sổ đo | Benchmark có số request thành công, thời lượng và throughput token. Tính request/s từ số request và cùng cửa sổ đo ở ba chế độ. [Benchmark stats](../../lmcache/cli/commands/bench/engine_bench/stats.py) |
| Estimated versus actual cost | Tùy chọn, sai lệch theo ms và độ phủ mẫu so sánh | **Cần instrumentation** để ghép estimate với phép đo cùng giai đoạn. Dùng lượt đối chứng cho nhánh không chạy và ghi giả định. |

Chi tiết các family hiện có, family cần thêm và mốc đo xem [danh mục metrics](contracts/metrics-catalog.md). Hợp đồng REST, SSE và correlation xem [Metrics API](contracts/metrics-api.md).

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001** — 100% ca kiểm chứng OFF giữ kết quả inference và hành vi cache tương đương baseline trên cùng cấu hình. Có 0 đánh giá hoặc mẫu telemetry dành riêng cho quyết định Cost-Aware trên đường OFF.
- **SC-002** — 100% ca có chi phí hợp lệ, gồm lợi ích trên, dưới và bằng margin, cho hành động và lý do đã quy định. Cả hai kết quả Load và Recompute được quan sát trên external hit có thể phục vụ. Với L2 hit bị chọn Recompute tại mốc quyết định V1, số lần submit L2 payload load và GPU restore của lượt đó đều bằng 0. Các ca L1/L2, miss và fallback cho outcome tương ứng trong ma trận kiểm thử.
- **SC-003** — Ma trận hợp đồng và lỗi cho 0 prefix công bố vượt khả năng phục vụ, 0 sai khác kết quả greedy inference ở các ca đối chứng đã định, 0 khóa/pin/reservation do Cost-Aware còn tồn đọng sau khi hoàn tất cleanup, và 0 ca giải phóng tài nguyên của request đồng thời khác.
- **SC-004** — Báo cáo benchmark có đủ ba chế độ, cùng tập metric bắt buộc áp dụng và trạng thái rõ ràng cho mẫu thiếu. Báo TTFT và E2E p50/p95/p99 từ mẫu theo request, throughput và lượng token cho từng workload. Mục tiêu nghiên cứu đo được là p95 TTFT trung vị qua ít nhất ba lượt chạy Cost-Aware thấp hơn giá trị tương ứng của baseline cache mặc định trên ít nhất một workload có cả hit rẻ lẫn hit đắt đã định trước. Báo cả kết quả trên workload không có cải thiện.
- **SC-005** — Chi phí đánh giá policy được đo riêng. Ngân sách ban đầu là overhead tại p99 tối đa 0,5 ms mỗi lượt đánh giá và suy giảm throughput do thu tín hiệu tối đa 1% khi đo riêng phần thu thập trên cùng baseline. Đây là ngưỡng kiểm chứng, được ghi cùng phương pháp đo trước khi benchmark.

- **SC-006** — Với fixture có retry, transfer song song, duplicate, restart và sự kiện đến sai thứ tự, các liên kết đã xác minh khớp ground truth và không đếm lặp. Ca mơ hồ hoặc thiếu nguồn giữ trạng thái tương ứng. Kiểm tra exposition xác nhận các family mới không có ID theo request/attempt/transfer trong label.
- **SC-007** — API và Vue hiển thị mẫu thực theo FR-017 với nguồn/đơn vị đúng. Kiểm tra lỗi vLLM hoặc LMCache riêng lẻ, reconnect SSE, lịch sử qua restart Backend, quyền xem trace và OFF có 0 Cost-Aware decision sample. Nhiều client dùng cùng nhịp scrape, không phát sinh SSH call theo metric.
- **SC-008** — Dashboard đọc được benchmark ba arm đã lưu, đối chiếu p50/p95/p99 và số mẫu với raw records. Run lịch sử thiếu arm, stage hoặc metric vẫn đọc được với trạng thái rõ ràng. Đo thêm chi phí collector khi dashboard đang mở và xác minh SC-005 trong cấu hình nghiệm thu.

## Assumptions

- Phạm vi xác nhận ban đầu là vLLM V1 với LMCache MP prefix, một MP server, full attention, transfer do LMCache điều phối và KV chunk đầy đủ. Bộ kiểm chứng có cả L1 và một cấu hình L2 đại diện, với APC bật trong các ca chồng lấp. Eager prefetch, SWA/recurrent, unfull chunk, nhiều MP server và các mode khác dùng hành vi hiện hành cho đến khi được xác nhận riêng. Full hit trong bộ kiểm chứng tuân thủ quy tắc chunk và token cuối có sẵn.
- Giá trị khởi điểm của safety margin là **1 ms**, một giá trị cấu hình để kiểm chứng, có thể thay đổi theo benchmark. Profile phải ghi phạm vi áp dụng và tiêu chí hết hạn. Profile tĩnh phù hợp có thể làm nguồn ước lượng theo từng request. Nếu benchmark dùng tín hiệu động, khai báo tín hiệu, độ mới tối đa và điều kiện đổi profile trước khi chạy. Thiếu profile phù hợp dẫn đến fallback.
- Đích nghiệm thu là checkout LMCache `fef9a371` với vLLM `0.29.0`. Bộ phân tích trước dùng vLLM `0.25.1` để tham chiếu source và metric. Trước khi dùng vLLM `0.29.0` để hiệu chuẩn hoặc benchmark, PHẢI xác nhận lại ý nghĩa, cấu hình xuất và độ phủ của từng metric trong bảng. [Hợp đồng dữ liệu](../../docs/cost-aware/data-contracts.md), [Điểm can thiệp](../../docs/cost-aware/integration-points.md)
- Các yêu cầu dựa trên [Constitution 1.1.0](../../.specify/memory/constitution.md), [Kiến trúc hiện tại](../../docs/cost-aware/as-is-analysis.md) và [Kiến trúc nghiên cứu](../../docs/cost-aware/architecture.md). Các ngưỡng và tình huống mô tả trong đặc tả là điều kiện chấp nhận, chưa có số liệu thực nghiệm.
