# Hợp đồng runtime, profile và benchmark

Các tên cấu hình mới dưới đây là đề xuất cho review trước test-first. [Plan](../plan.md) · [Data model](../data-model.md).

## Cấu hình LMCache MP

| Tùy chọn đề xuất | Hành vi |
| --- | --- |
| `--cost-aware-kv-reuse` | Opt-in, mặc định OFF. Phạm vi một deployment MP dành riêng cho cấu hình V1 đã xác minh. OFF bỏ qua profile, đánh giá và telemetry cost-aware. |
| `--cost-aware-safety-margin-ms` | Số ms hữu hạn, không âm, mặc định `1.0`. Sai cú pháp hoặc miền giá trị là lỗi cấu hình khi parse. |
| `--cost-aware-profile <path>` | Snapshot JSON versioned nạp ngoài lookup handler. Đường dẫn hoặc profile không dùng được khi feature bật dẫn đến baseline fallback và diagnostic có lý do. OFF không đọc profile. |

Ví dụ sau dành cho bản đã triển khai, bổ sung vào lệnh MP đang dùng, giữ nguyên các flags base:

```bash
lmcache server --chunk-size 64 --supported-transfer-mode lmcache_driven \
  --cost-aware-kv-reuse --cost-aware-safety-margin-ms 1 \
  --cost-aware-profile "$PROFILE_JSON"
```

`DEFAULT` và `lmcache.skip_load` giữ ưu tiên ở gate trước probe. Context typed qua ranh giới storage thuộc riêng attempt và giữ ngoài cache key. Trước test cần duyệt cú pháp CLI và model profile, kể cả danh sách reason bounded.

## RPC và kết quả serving

| Điểm vào | Hợp đồng |
| --- | --- |
| Lookup | ACK rỗng của Lookup gRPC, semantics request chưa đổi. Một submit hợp lệ sinh một attempt. |
| Query/Wait | Pending hoặc timeout của wait dùng `None`, completion giữ semantics consume hiện hành. Boundary tuyệt đối `H` theo token, `0` theo miss/job không còn hiện hành. Recompute sau probe thường trả `S` đã được APC cover và mang ý nghĩa zero external. |
| Retrieve/FREE/EndSession | Range và group/rank đã cam kết từ session. Duy trì APC skip, điều chỉnh full hit, ownership và read locks. Consumed result đưa trách nhiệm release cho Retrieve/FREE; abandon dọn attempt chưa consume theo controller. |
| Outcome/telemetry | Bounded action/reason/tier, per-attempt ID chỉ trong trace/log có bật sampling. Giá trị quyết định được ghi trước mutation; trạng thái phục vụ có thể là shortened/failed/abandoned dù đã chọn Load. |

Reason đề xuất gồm `benefit_above_margin`, `benefit_at_or_below_margin`, `no_external_candidate`, `no_avoided_prefill`, `unsupported_lookup`, `missing_signal`, `profile_incompatible`, `profile_expired`, `estimate_invalid` và `estimator_error`. Đếm fallback/miss riêng với quyết định kinh tế. Khi estimator lỗi đã dự kiến trước mutation, giữ baseline plan và tài nguyên tương ứng. Lỗi storage/transport tiếp tục theo cơ chế hiện có.

## Profile offline

File JSON schema versioned có manifest và hai bảng đều có nguồn đo. [Trường và điều kiện](../data-model.md).

- Profiling thu theo cấu hình đo cụ thể, kèm artifact raw/holdout. Profile phải ghi ms/bytes, thời điểm thu và hạn hiệu lực. Cấm dùng dữ liệu synthetic cho quyết định benchmark production.
- Loader kiểm tra schema, count, finite values, coverage và tính khớp fingerprint. Không lấy số liệu của một tier hoặc lớp tải áp vào tier/lớp khác khi chưa hiệu chuẩn. Thiếu dữ liệu trả reason và ưu tiên baseline.
- Xuất trường stage theo phạm vi, gồm lookup/probe đã phát sinh, staging/L2 ready, restore stream, ready của engine, avoided prefill và estimator overhead. Trường bắt buộc/điều kiện theo FR-009/010. Cùng actual và estimate chỉ so khi scope và unit khớp.

### Giao diện Phase 2 đã duyệt

Chủ đề tài duyệt CLI và loader dưới đây và cho phép chạy TDD với fixture khi bằng chứng Phase 1 còn thiếu. Fixture phải mang nhãn `fixture`. Chỉ run thực nghiệm mới mang nhãn `measured`.

| Entrypoint | Hợp đồng |
| --- | --- |
| `profile_prefill.py --model --revision --prompt-lengths --apc-ratios --warmup --iterations --concurrency --output-dir` | Danh sách độ dài và tỷ lệ phân cách bằng dấu phẩy. Revision model cố định. vLLM 0.29.0 chạy riêng trên loopback và không cấu hình external KV. Mặc định lengths 256,512, ratios 0,0.25,0.5, warmup 2, iterations 10, concurrency 1. Thư mục đầu ra mới giữ raw CSV/JSON, holdout, scrape và startup log. |
| `build_cost_profile.py --raw --holdout --valid-until-utc --output-dir` | Xuất `profile.json` và `validation.json`. Exit 0 khi đủ coverage đã yêu cầu, 1 nếu dữ liệu lỗi, 2 nếu thiếu coverage. Khi thiếu coverage, chỉ xuất báo cáo validation. |
| `load_profile(path, *, fingerprint, now_utc=None)` | Trả `ProfileLoadResult(snapshot, reason)`. Lỗi trả fallback `profile_incompatible` hoặc `profile_expired`. Snapshot bất biến có `prefill(prompt_tokens, cached_prefix_tokens)`, trả `PrefillLookupResult(elapsed_ms, reason)`. Điểm thiếu trả `missing_signal`. Phase 2 luôn có `enforce_eligible=false` khi retrieval trống. |

Raw và holdout JSON dùng schema 1, chung run ID, fingerprint từ cấu hình runtime, danh sách ô yêu cầu và ứng viên holdout. Mỗi sample giữ request ID, thời điểm UTC, pha, prompt/APC kỳ vọng và quan sát, computed tokens theo accounting, client TTFT, prefill elapsed và tham chiếu bằng chứng nguồn. Prefill đo first scheduled tới first output token, đối chiếu với histogram. Client TTFT đo từ gửi đến nhận token đầu. Warmup và mẫu có preemption hoặc sai bucket không được đưa vào bảng.

Mỗi ô profile lấy median, ghi count, stdev mẫu, p50/p95/p99. Có thể nội suy song tuyến tính trong hình chữ nhật có bốn ô đo và ít nhất một holdout độc lập nằm trong vùng với sai số tương đối không quá 50%. Báo cáo riêng lỗi holdout và vùng không đạt. Giữ ô đo trực tiếp khi hợp lệ. Thiếu ô yêu cầu hoặc holdout bắt buộc trả thiếu coverage.

### Giao diện Phase 3–4 đã duyệt

Chủ đề tài duyệt phần T003 cho hai API Python thuần.
`estimate_cost(candidate, prefill, retrieval, *, now_utc, allow_fixture=False)`
trả `CostEstimate`. `candidate=None` biểu diễn natural miss đã xác nhận.
Candidate về hit mang P, A, H, biên tiền tố hiệu dụng sau replay, fingerprint
prefill và khóa retrieval. Biên hiệu dụng phải bằng `min(H, P - 1)` trong
phạm vi full-attention V1 và không nhỏ hơn A. Estimator dùng E bằng biên
hiệu dụng trừ A. `ProfileLoadResult` từ `load_profile()` được tái sử dụng.
Snapshot giữ fingerprint, loại dữ liệu, thời điểm thu và hạn UTC chỉ đọc.

Ô retrieval khớp khóa tier L1/L2/mixed, transfer path, tập adapter L2, layout,
lớp tải và hai byte bucket L2 payload/GPU restore. Ô gắn với profile prefill
và có hạn UTC. `l2_ready_ms` là span từ staging đến L1-ready đã gồm các khoản
chờ thuộc span. `gpu_ready_ms` là span restore tới KV-ready đã hiệu chuẩn cho
cùng candidate. `overlap_ms` là thời gian thuộc cả hai span, hữu hạn và nằm
trong khoảng 0 đến span ngắn hơn. L1 chỉ có span GPU-ready. Retrieval tăng
thêm bằng tổng hai span trừ overlap. Probe đã phát sinh nằm ngoài đầu vào
chi phí. Thiếu ô khớp trả `missing_signal`. Fixture trong prefill hoặc retrieval
chỉ dùng khi test truyền rõ `allow_fixture=True`.

`decide(estimate, *, safety_margin_ms=1.0)` trả `Decision` với disposition
`LOAD`, `RECOMPUTE`, `FALLBACK` hoặc `MISS`, reason, margin và estimate.
Net benefit là prefill tránh được trừ retrieval tăng thêm. Margin hữu hạn,
không âm. Chọn Load khi lợi ích vượt margin, kể cả khi chỉ vượt một lượng nhỏ
có thể biểu diễn, và Recompute khi bằng hoặc thấp hơn. Dữ liệu hoặc margin
không hợp lệ trả fallback. Hai API chỉ tính toán offline. Áp decision lên
serving, xử lý exception ở điểm tích hợp và đo overhead để dành cho Phase 5.

### Hợp đồng tích hợp Phase 5 đã duyệt

Chủ đề tài đã duyệt phần LMCache của T003 cho Phase 5, gồm ba flag, context
theo attempt, snapshot startup, vị trí gate và quy tắc cleanup. Phê duyệt
này cho phép test-first qua MP/CLI. Enforce thực nghiệm vẫn cần T028.

| Bề mặt | Hợp đồng đề xuất |
| --- | --- |
| CLI và startup | Thêm ba flag đã nêu ở đầu tài liệu vào `MPServerConfig`, `add_mp_server_args` và `parse_args_to_mp_server_config`. Mặc định OFF. Margin hữu hạn, không âm, mặc định 1 ms. Khi OFF không đọc profile, tạo context hoặc gọi estimator. Khi bật, `server.py` chuyển cấu hình vào `MPCacheServerContext`. Context nạp snapshot một lần, giữ shared read-only và chuyển evaluator xuống `StorageManager` khi dựng controller. Thiếu hoặc sai profile vẫn khởi động baseline và ghi reason. Phase 5 không có profile production đủ retrieval coverage. |
| Context lookup | `LookupModule.lookup` giữ gate `DEFAULT`/`lmcache.skip_load` hiện tại. Sau gate, tạo context bất biến tùy chọn trong `PrefetchTaskSpec`, mang model/layout namespace, request ID, lookup start monotonic, prompt count P, APC A, start/end, chunk và thông tin đủ điều kiện đã được chứng minh. `StorageManager.submit_prefetch_task` chuyển nguyên spec. Context nằm ngoài cache key/RPC. Controller gắn ID của `InFlightPrefetchRequest` để phân biệt các attempt cùng request ID. |
| Eligibility | Packed tokens, prefix mode, lock mode `LOCK`, full-attention, đủ group/rank, range chunk hợp lệ và hint APC có nguồn. Kiểm tra A và mốc S căn chunk, giữ A thiếu khác 0. Từ locked candidate tính H trên đủ các row, rồi lấy cached prefix hiệu dụng sau APC/replay và byte bucket theo các cell thực sự chọn. Thiếu chứng cứ first-prefill, resume, APC shrink, replay, layout, unfull tail hoặc eager path thì giữ baseline. Hint engine-computed hiện tại không tự xác nhận first-prefill. |
| Gate và lifecycle | Đặt trong `PrefetchController._plan_load`, ngay sau `PrefetchPolicy.plan_load` trả plan mặc định và trước `l1_dropped`/`l2_dropped`. Đây là điểm chung cho L1 đồng bộ ở `submit_prefetch_request`, L1 ở daemon và L2 sau probe ở `_transition_to_load_phase`. Dựng `Candidate` chỉ đọc từ plan, gọi `estimate_cost(..., now_utc=..., allow_fixture=False)` rồi `decide(..., safety_margin_ms=...)`. Trường terminal trên attempt phân biệt chưa đánh giá với LOAD/RECOMPUTE/FALLBACK/MISS. Replan khi reserve/load thiếu hoặc finalize dùng map còn giữ. Poll/wait không gọi lại policy. |
| Load, fallback và miss | LOAD dùng đúng plan mặc định. Thiếu tín hiệu, profile expired/incompatible, retrieval chưa có, hoặc lỗi evaluator trước mutation trả FALLBACK và giữ plan hợp lệ. Lỗi I/O/transport tiếp tục theo cơ chế hiện tại. Natural MISS giữ hành vi baseline kể cả xử lý tail hợp lệ. Trường hợp unsupported giữ plan baseline và ghi reason riêng. |
| Recompute và ownership | RECOMPUTE thay plan bằng hai map rỗng trước lock diff. Dùng đường trả L1 theo manager, group/rank và reader count hiện có. Dùng `submit_unlock` trên L2 pin theo adapter. Không reserve/submit payload cho plan rỗng. `PrefetchResult.external_reuse_declined` mặc định false và chỉ true cho RECOMPUTE; giữ found attribution riêng. `LookupModule._consume_prefetch_result` bỏ probe unfull tail của attempt đã decline, ghi session không có owners external và trả biên tuyệt đối S của phần APC được bảo chứng (0 khi S=0). Vì S ≤ A, connector thấy 0 external tokens cần restore. ACK, pending, scalar status, Store và RPC giữ contract hiện hành. Không giải phóng tài nguyên của attempt khác. |
| Hủy, lỗi và cleanup | Trước consume dùng `_release_unconsumed_lookup`/abandon và settle kế hoạch còn giữ theo owner/tag. Sau consume dùng retrieve completion hoặc `free_lookup_locks` theo owner và range đã được publish. Xác minh đường TTL nếu abort không dẫn đến FREE/retrieve, tránh release lần hai qua EndSession. Nếu mất baseline trước publish thì chỉ báo biên còn được bảo chứng, sau publish đi theo retrieve failure hiện hành. |
| Test và kích hoạt | T010–T012 chạy RED qua public MP/CLI sau khi duyệt. Dùng fixture chỉ qua điểm cấp evaluator trong test, ngoài CLI/wire và ngoài runtime thật. Kiểm chứng L1 DRAM trước, rồi RESP và mixed có evidence payload/staging/restore, ownership, abort và greedy output. Snapshot retrieval phù hợp từ T028 và xác nhận vòng đời là điều kiện bật enforce thực nghiệm. |

Điểm source đã đối chiếu gồm [Config](../../../lmcache/v1/multiprocess/config.py#L40),
[startup](../../../lmcache/v1/multiprocess/server.py#L440),
[context](../../../lmcache/v1/multiprocess/engine_context.py#L438),
[LookupModule](../../../lmcache/v1/multiprocess/modules/lookup.py#L349),
[StorageManager](../../../lmcache/v1/distributed/storage_manager.py#L561),
[PrefetchPolicy](../../../lmcache/v1/distributed/storage_controllers/prefetch_policy.py#L118),
[controller](../../../lmcache/v1/distributed/storage_controllers/prefetch_controller.py#L1401),
[PrefetchResult](../../../lmcache/v1/distributed/api.py#L766) và
[status consume](../../../lmcache/v1/multiprocess/modules/lookup.py#L958).

## Hợp đồng benchmark Java

Dùng API benchmark hiện có `POST /api/v1/benchmarks` và `GET /api/v1/benchmarks/{id}/{progress|summary|results|comparison|export}`. Mở rộng additive sau khi chốt contract để mang **arm** bên cạnh scenario cache. Tên arm đề xuất `LMCACHE_OFF`, `LMCACHE_DEFAULT`, `LMCACHE_COST_AWARE`. Tier là trục riêng của hai arm có connector. Các job và API hai-arm hiện hành tiếp tục dùng cấu hình mặc định.

| Arm | Điều kiện xác nhận trước khi đo |
| --- | --- |
| LMCache OFF | vLLM chạy không connector; APC và các cờ inference chung khớp fixture. |
| LMCache mặc định | Có connector, tier đã chọn và policy V1 OFF. Warm-up và trạng thái external dự kiến được xác minh. |
| LMCache Cost-Aware | Cùng tier và engine config của arm mặc định, thêm opt-in/profile/margin. Bản ghi action phải đến từ LMCache. Margin phân loại của Java tiếp tục thuộc bước phân tích. |

Giữ endpoint cũ, xác nhận cấu hình thực qua `/api/v1/runtime/status` và `/health` cùng log/runtime args. Export có raw sample, nguồn metric, phạm vi, trạng thái thiếu, arm id, run id, pair id và version. TTFT client bắt đầu lúc gửi và kết thúc ở output token đầu. E2E kết thúc khi stream hoàn tất. Prefill elapsed của vLLM và client TTFT lưu trường riêng. Với recompute hợp lệ, ghi hit tiềm năng từ baseline plan đã probe, outcome không restore và giữ mẫu trong phân tích đã ghép cặp.

Nguồn code Java tính từ repo bên cạnh `../vLLM`: `runtime/AutomatedBenchmarkController.java`, `runtime/BenchmarkModels.java`, `runtime/BenchmarkEngine.java`, `runtime/AutomatedBenchmarkService.java`, `scripts/runtime_control.py` và `docs/COST_AWARE_BENCHMARK.md`.



## Tích hợp quan sát Spring Boot và Vue

Danh mục endpoint nguồn, metric canonical, từng đơn vị và cách thu nằm trong [Metrics catalog](metrics-catalog.md). Correlation, REST/SSE, lịch sử và contract dashboard nằm trong [Metrics API](metrics-api.md). Cấu hình runtime dùng cùng `configurationId` để nối profile và benchmark. Dashboard gọi Backend hiện có và chọn arm theo runtime đã xác nhận. OFF/Vanilla có thể hiển thị các phép đo baseline đã xuất sẵn với trạng thái coverage tương ứng; chúng không sinh quyết định Cost-Aware giả.
