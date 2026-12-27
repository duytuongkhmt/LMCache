# Cost-Aware KV Reuse trên prefetch prefix

[Đặc tả](../../../../../specs/001-cost-aware-kv-reuse/spec.md) · [Kế hoạch tám giai đoạn](../../../../../specs/001-cost-aware-kv-reuse/plan.md) · [Hợp đồng](../../../../../specs/001-cost-aware-kv-reuse/contracts/runtime-and-evaluation.md)

## Luồng và quyền sở hữu

1. `LookupModule.lookup` vẫn xử lý layout, key, APC và `KVLoadPolicy.should_load`. Khi cấu hình opt-in và thuộc caller chuẩn, truyền context typed vào `StorageManager.submit_prefetch_task` dưới dạng keyword-only runtime hoặc hợp đồng nội bộ tương đương. Giữ `PrefetchTaskSpec` vốn được trace-codec sử dụng. Nếu truyền arg riêng, audit `@enable_tracing` và codec: trace replay baseline không tái hiện profile/decision trừ khi snapshot và context tương ứng được tái tạo chủ đích.
2. Tạo state theo `PrefetchRequestId`. L1 probe dùng `_lock_l1_keys`. Nếu L2 cần thiết, `_poll_lookup_results` nhập bitmap khóa được theo adapter. Có ba đường đầu: submit L1-only đồng bộ, daemon không cần L2, và transition sau probe L2. Cả ba đánh dấu lần lập kế hoạch đầu.
3. Dựng baseline qua `PrefetchPolicy.plan_load`. Khi context đủ điều kiện, fold các cell đã chọn theo mọi group/rank và tính summary từ đúng layout. So chi phí một lần trước khi `_plan_load` thay locked maps. Nếu báo Load hoặc fallback, áp baseline plan hiện tại. Nếu báo Recompute, chọn `PrefetchPlan(MapState(), MapState())` và giữ found bitmap.
4. Controller dùng lock diff hiện có để hoàn trả L1 theo manager/reader và L2 theo adapter. Sau decline, bỏ reserve/payload và hoàn thành request zero external. L2 adapter `submit_unlock` là API fire-and-forget; theo dõi việc settle qua fixture/telemetry của adapter. Estimator không quản lý tài nguyên và chỉ xử lý lỗi đầu vào/estimate ở ranh giới quyết định.
5. `_finish_request` và replan do reserve failure tiếp tục gọi planner mặc định trên trạng thái thực tế. Publish ghi hit và owners sau khi settle. Khi attempt đã decline, chuyển outcome nội bộ đến `_consume_prefetch_result` để bỏ tail extension. Trả biên tuyệt đối `S = start_chunk × chunk_size`, hoặc biên theo hợp đồng miss của nhánh hiện có. APC vẫn thuộc engine.
6. Query/Wait, FREE, retrieve completion, abandon và TTL giữ quyền sở hữu hiện hành. Sau consume, hai nguồn release bình thường là Retrieve/FREE. EndSession dọn unconsumed attempt, tránh giải phóng lại reader đã chuyển giao. Sau báo hit dùng đường retrieve failure hiện có.

[Controller](prefetch_controller.md) · [Lookup gate](../../multiprocess/kv_load_policy.md) · [Luồng hiện tại](../../../../cost-aware/as-is-analysis.md).

## Định nghĩa quyết định

Gọi `P` là token đầu vào prefill đã nhận diện đúng scope, `A` là APC theo scheduler hint, `E` là phần prefill tránh được của candidate sau giới hạn full hit/replay đã xác minh. Với profile hợp lệ:

```text
avoided_prefill_ms = prefill(P, A) - prefill(P, A + E)
net_ms             = avoided_prefill_ms - incremental_retrieval_ms
Load khi net_ms > safety_margin_ms; Recompute khi net_ms <= safety_margin_ms
```

`incremental_retrieval_ms` là phần tăng thêm từ mốc plan ready của đường tới token đầu. L1-only có phần staging/load L2 bằng 0. L2/mixed dùng byte cho các cell được chọn ở L2 cộng phần restore cho prefix đủ điều kiện và readiness tăng thêm. Tính stage song song theo span critical path đã hiệu chuẩn. Prefetch probe đã phát sinh trước phép so và vẫn nằm trong TTFT đầu-cuối. Estimator overhead ghi riêng và được tính vào lợi ích ròng khi đánh giá thực nghiệm.

Byte logic theo row dùng `get_size_bytes(layout.shapes, layout.dtypes)` với cell đúng group/rank. Byte thực phụ thuộc cả range và APC skip, nên ghi riêng nếu đo được. Candidate, accepted/published và engine-consumed tokens có scope riêng. Profile read-only, được nạp trước lookup và không truy cập vLLM, metrics endpoint hoặc đĩa trong estimator.

## Điều kiện để ra quyết định trên deployment thật

Một lookup chỉ nhận `load` hoặc `recompute` khi đủ cả ba điều kiện. Thiếu điều kiện nào thì dùng kế hoạch mặc định với `fallback` và lý do tương ứng.

| Điều kiện | Nguồn | Lý do khi thiếu |
| --- | --- | --- |
| Prefill đầu tiên của prompt chỉ có text | Connector vLLM gửi `lmcache.hint.first_prefill`, kết hợp với lookup đầu của session tại MP. Request bị preempt, streaming input, đa phương thức, prompt embedding hoặc LoRA nhận `false`. Giá trị do client gửi bị bỏ. | `unsupported_lookup` |
| Đúng model đã đo | `CostAwareRuntime.supports_model` so tên model, coi đường dẫn snapshot Hugging Face là ID của repo | `profile_incompatible` |
| Ô chi phí nằm trong vùng đã đo và kiểm chứng holdout | `profile.json` | `missing_signal` |

**Prefill.** Lưới (token cần tính, token đã cache) được chia thành tam giác. Lưới chữ nhật theo (prompt, cached) không phủ được prompt dài gần như đã cache hết, vốn là ca phổ biến nhất của chat nhiều lượt.

**Retrieval.** `scripts/cost-aware/profile_retrieval.py` ghép cặp hai request cùng độ dài và cùng prefix: một lượt hit external và một lượt hit APC ngay sau đó.

```text
retrieval_ms = TTFT(external) - TTFT(APC) - lookup_to_plan
engine_ms    = retrieval_ms - staging_ms
```

Hiệu TTFT đã gồm thời gian engine chờ KV sẵn sàng, phần mà telemetry MP không thấy. Thời gian đến plan bị loại vì đã tiêu tốn trước khi quyết định. `staging_ms` nội suy theo byte L2, `engine_ms` theo byte restore, đều chỉ trong khoảng đã đo. Hit mixed dùng đường cong L2 với ít byte staging hơn, và chỉ được bật khi holdout mixed riêng đạt.

Chi phí được đo với một request tại một thời điểm (`isolated_same_cell_bursts`). Khi nhiều request chạy đồng thời, ước tính có thể lệch.

## Phạm vi và điều kiện mở rộng

Chọn toàn prefix hoặc từ chối toàn external, giữ full attention và full chunks của lookup chuẩn. Blend, P2P, warm prefetch và unfull probe tiếp tục không mang cost context. Eager missing hint, hash-only, layout không hỗ trợ hoặc môi trường không khớp profile đi theo baseline. Engine identity, một MP server, replay preset và transfer mode được xác định từ deployment/registration có bằng chứng. Hint APC không đủ để nhận diện engine. Nếu scope không xác minh được ở một lookup, dùng baseline.

Giữ metrics và trace theo hợp đồng hiện có, với correlation theo server run, attempt, range và transfer key/device. Đo mốc đầu lookup trước lời gọi controller vì `PrefetchHandle.submit_time` được tạo sau lời gọi, có thể sau cả toàn bộ fast path. Chi tiết về prefill vLLM, instrumentation bổ sung có điều kiện và cách hiệu chuẩn nằm trong [Research](../../../../../specs/001-cost-aware-kv-reuse/research.md).

## Đo lại chi phí retrieval khi server đang chạy

`GET /cost-aware/profile` mô tả profile đang dùng. `POST /cost-aware/profile/refresh` đo lại retrieval ở nền rồi
thay profile mà không khởi động lại. Hai route chỉ có khi HTTP API ở loopback, và `vllm_url` cũng phải là loopback.

- Prefill không phụ thuộc mạng, nên capture cũ được dùng lại sau khi đối chiếu SHA-256. Hạn của profile giữ nguyên;
  hết hạn thì phải chạy `scripts/cost-aware/calibrate.sh`.
- Trong lúc đo, evaluator không có chi phí nên mọi hit đi theo kế hoạch mặc định. Nếu giữ profile cũ, nó có thể chọn
  `recompute` và không còn lần nạp nào để đo.
- File `profile.json` và evaluator chỉ được thay khi profile mới qua holdout và còn đủ các tier cũ. Nếu không,
  evaluator cũ được khôi phục. Bản trước nằm ở `profile.previous.json`.
- Lượt đo xóa prefix cache của vLLM và L1. Object do lượt đo ghi vào L2 được xóa theo key tính lại từ salt.
- Script đo nằm trong `scripts/cost-aware`, nên chức năng này cần chạy LMCache từ source checkout.
