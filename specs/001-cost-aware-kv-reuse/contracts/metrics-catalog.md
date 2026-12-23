
# Danh mục metric Cost-Aware V1

**Nguồn** `V` = vLLM `GET /metrics`, `M` = LMCache MP HTTP `GET /metrics`, `J` = Java chat trace/benchmark samples, `T` = telemetry chi tiết qua endpoint MP nội bộ đề xuất. `V` và `M` là địa chỉ cấu hình của Backend, thường là WSL2 loopback 8000/8080. `GET /metrics/system` trong bảng API luôn có prefix Java `/api/v1`. Đã kiểm kê qua source checkout và tài liệu vLLM 0.29.0. Cần scrape runtime để xác nhận tên xuất thực tế, label và độ phủ. [vLLM production metrics](https://docs.vllm.ai/en/v0.29.0/usage/metrics/) · [LMCache MP metrics](../../../docs/design/v1/mp_observability/METRICS.md) · [LMCache MP event contracts](../../../docs/design/v1/mp_observability/EVENTS.md).

## Metric aggregate hiện có

| Endpoint | Family Prometheus hoặc field | Loại / đơn vị tại nguồn | Scope và cách dùng |
| --- | --- | --- | --- |
| V | `vllm:kv_cache_usage_perc`; `vllm:num_requests_running`; `vllm:num_requests_waiting` | Gauge / ratio 0–1; request | Gauge theo engine. Giao diện đổi ratio sang % khi hiển thị. KV capacity usage khác GPU SM utilization. Java collector đã có alias legacy KV; chọn một series hợp lệ cho mỗi engine, không cộng cả hai tên. |
| V | `vllm:time_to_first_token_seconds`; `vllm:e2e_request_latency_seconds`; `vllm:request_queue_time_seconds`; `vllm:request_prefill_time_seconds` | Histogram / s | Dùng _bucket, _count, _sum để tổng hợp theo window. TTFT/E2E engine khác Java client. Prefill = lần schedule đầu → token đầu theo scope đã xác minh; có thể gồm preemption. Java hiện chỉ allowlist _sum/_count của TTFT/E2E, cần thêm bộ histogram và prefill. |
| V | `vllm:lmcache_mp_lookup_duration_seconds` | Histogram / s | Connector submit → status, có thể gồm prefetch và poll. Chỉ hiển thị là connector lookup; không dùng thay lookup-to-plan hoặc probe. Nguồn [LMCache connector metrics](../../../lmcache/integration/vllm/lmcache_mp_metrics.py). |
| V | `vllm:prompt_tokens_total`; `vllm:generation_tokens_total`; `vllm:request_success_total`; `vllm:prompt_tokens_by_source_total` | Counter / token hoặc request | Rate từ delta của cùng instance. Giữ source token theo giá trị hữu hạn exporter thực tế. Source accounting của engine không tự chứng minh reuse theo từng request. |
| V | `vllm:prefix_cache_hits_total`; `vllm:prefix_cache_queries_total`; `vllm:external_prefix_cache_hits_total`; `vllm:external_prefix_cache_queries_total` | Counter / token | Tỷ lệ APC, external theo đúng mẫu số của engine trong cùng window. Ratio nghiên cứu external thực dùng trên số prompt token ngoài APC là metric khác và chỉ tính khi có tương quan đủ. |
| V | `vllm:request_prefill_kv_computed_tokens` | Histogram / token | Token prefill theo engine accounting, gồm cold miss. Không quy toàn bộ thành Cost-Aware recompute. |
| M | `lmcache_mp_active_prefetch_jobs`; `lmcache_mp_l1_memory_usage_bytes`; `lmcache_mp_l1_staging_bytes` | Gauge / job hoặc byte | State lúc scrape. `staging_bytes` là subset của L1 usage; không cộng vào tổng dung lượng sử dụng. |
| M | `lmcache_mp_lookups_requests_total`; `lmcache_mp_lookup_early_exit_requests_total`; `lmcache_mp_lookup_requested_tokens_total`; `lmcache_mp_lookup_hit_tokens_total`; `lmcache_mp_lookup_hit_l1_tokens_total`; `lmcache_mp_lookup_hit_l2_tokens_total` | Counter / lookup hoặc token | Sự kiện lookup kết thúc, hit trả về theo tier; không tương đương candidate found hay engine served. Early exit của policy cũ không tự là quyết định kinh tế của V1. |
| M | `lmcache_mp_l2_prefetch_lookup_requests_total`; `lmcache_mp_l2_prefetch_load_submitted_requests_total`; `lmcache_mp_l2_load_completed_requests_total` | Counter / event hoặc adapter task | Evidence có probe/payload ở mức aggregate. Đếm multi-adapter đúng scope; không xem là số request riêng khi family đếm task. |
| M | `lmcache_mp_num_submitted_retrieves_total`; `lmcache_mp_num_finished_retrieves_total`; `lmcache_mp_num_chunks_loaded_total` | Counter / transfer hoặc object chunk | Evidence retrieve phía MP. Chunks theo object/group/rank không phải token engine thực dùng. |
| M | `lmcache_mp_l2_load_throughput_GBs`; `lmcache_mp_l0_l1_load_throughput_GB_per_second`; `lmcache_mp_transfer_phase_bytes_total`; `lmcache_mp_transfer_phase_elapsed_seconds_total` | Histogram / GB/s; counter / byte hoặc s | Throughput hoặc thời gian stage đã cộng dồn. Không đổi GB/s thành latency nếu không có cặp bytes/duration cùng scope. L2 histogram dùng submitted bytes. |
| J | `timeToFirstTokenMs`, `endToEndLatencyMs` của trace và `ttftMs`, `latencyMs` của sample benchmark | Giá trị finite / ms | Tính từ Java bằng monotonic clock. Benchmark đo tới SSE output đầu và tới `[DONE]`. Dùng mẫu request raw để tính p50/p95/p99; báo lỗi/timeout riêng. |
| Java system API | `DCGM_FI_DEV_GPU_UTIL`, `DCGM_FI_DEV_FB_USED`, nếu có HTTP exporter | Gauge / % hoặc MiB theo exporter | Tái sử dụng cấu hình GPU collector hiện có, hiển thị `MISSING` nếu môi trường WSL2 không cấp phép đo. Redis cache stats tiếp tục qua collector hiện có khi bật. |

### Kết quả đối chiếu HTTP trên WSL2

Canary cold/warm dùng vLLM 0.29.0, build LMCache `ge5872b6ce`, L1 DRAM và Redis RESP với `skip_l1`. Hai request đều có 257 prompt tokens. MP ghi hai lookup, một L2 load hoàn tất, một retrieve hoàn tất và 256 L2 hit tokens. L1 hit có mẫu mang giá trị 0 trong cửa sổ này. `lookup_early_exit` vắng vì canary không chạy nhánh early exit.

Build MP đã cài xuất `lmcache_mp_l2_load_throughput_GB_per_second` với `l2_name=resp`. Tên `lmcache_mp_l2_load_throughput_GBs` trong thiết kế checkout không xuất từ build này. Giữ cả kết quả quan sát và tên theo nguồn. Histogram vLLM connector lookup có hai mẫu trong tổng 16,788 ms và bucket nguồn tính bằng giây. MP throughput có bucket GB/s, còn counter transfer phase elapsed đo giây theo phase. Không dùng throughput để suy latency.

Inventory per-family ghi type, label, bucket bounds và các family vắng tại `build/cost-aware-phase2/mp-traffic.dsgHCK/catalog-comparison.json`. Scope submit tới status đã thấy qua histogram connector. Lookup tới plan ứng viên, staging tới L1-ready và KV engine-ready còn cần mốc per-request ở các task sau. Canary phục vụ việc đối chiếu metric và được giữ riêng khỏi raw prefill APC-only.

## Metric aggregate cần bổ sung

Tên dưới đây là **đề xuất wire contract** cho MP `GET /metrics`. Histogram đặt đơn vị giây theo Prometheus, Java đổi sang ms ở API. Họ metric dùng prefix `lmcache_mp_cost_aware_`. Instrumentation cost-aware chỉ được bật theo feature. Instrumentation hiệu chuẩn riêng phải có cấu hình đo riêng, ngoài lần kiểm tra OFF parity.

| Family đầy đủ | Loại / đơn vị | Producer và mốc |
| --- | --- | --- |
| `lmcache_mp_cost_aware_lookup_to_plan_seconds` | Histogram / s | `LookupModule.lookup` nhận đến baseline plan ready, gồm queue, lookup và probe đã phát sinh. Early exit ghi vào nhánh outcome riêng khi có context được đo. |
| `lmcache_mp_cost_aware_probe_seconds` | Histogram / s | Bắt đầu lấy lock/probe đến khi kết quả L1/L2 cần thiết sẵn sàng. Dùng elapsed hợp thành thay vì cộng các probe song song. Scope là một phần của lookup-to-plan. |
| `lmcache_mp_cost_aware_l2_load_to_l1_ready_seconds` | Histogram / s | Sau decision: staging/reserve tới khi settle thành L1 ready cho attempt có payload thành công. Failure theo outcome riêng. |
| `lmcache_mp_cost_aware_gpu_restore_mp_seconds` | Histogram / s | Retrieve submit → completion MP quan sát được, theo transfer. Engine KV-ready có scope riêng, chỉ thêm phép đo khi có mốc engine và liên kết xác thực. |
| `lmcache_mp_cost_aware_decision_overhead_seconds` | Histogram / s | Summary/estimate/chọn action tại lần plan đầu. Benchmark đo riêng phần thu/serialize/export và tổng overhead để nghiệm thu SC-005. |
| `lmcache_mp_cost_aware_attempts_total` | Counter / attempt | Labels `disposition` và `reason` từ enum đóng. Một mẫu/attempt. Phân biệt `load`, `recompute`, `fallback`, `miss`, `out_of_scope` theo contract. |
| `lmcache_mp_cost_aware_outcomes_total` | Counter / attempt | Label `outcome` enum bounded cho settled/failure/abandon; kết quả dùng thực ở engine qua telemetry đã nối. |
| `lmcache_mp_cost_aware_prefix_tokens_total` | Counter / external token | Label `stage=found\|selected\|published`, chỉ khi stage có quan sát. `found` là external prefix ứng viên liên tục từ probe, `selected` sau policy, `published` sau settle/status. Mỗi stage tối đa một lần/attempt. Engine `served` không phát từ phía MP khi chưa biết: Java tổng hợp từ mẫu đã ghép và cung cấp coverage. |
| `lmcache_mp_cost_aware_telemetry_dropped_total` | Counter / event | Background exporter, label `reason` enum đóng; theo dõi drop/backpressure và coverage. |

Các family mới chỉ dùng label bounded đã ghi ở catalog, chẳng hạn tier enum khi có lý do chính đáng. Không dùng request ID, trace/span ID, transfer key, attempt ID, prompt, cache key/salt tự do hoặc profile ID làm label mới. Engine/scrape target và module vẫn có thể cung cấp labels hệ thống hiện hành; BFF giữ allowlist và stream theo deployment. Java tính tỷ lệ và percentile từ bucket delta cùng phạm vi hoặc từ raw records, không trung bình các p95. Một lần restart/reset hoặc đổi profile chia window; hai snapshot không đủ provenance thì đánh dấu missing/stale, không suy delta.

## Per-request telemetry và nguồn đo

| Field cho UI | Kiểu / đơn vị | Nguồn và điều kiện |
| --- | --- | --- |
| `clientTtftMs`, `clientE2eMs` | number / ms | J, xác minh token đầu có output và terminal SSE; một request lỗi có thể chỉ có TTFT. |
| `lookupToPlanMs`, `probeMs`, `l2LoadToL1ReadyMs` | number / ms | T, dùng mốc như bảng aggregate. L2 payload bỏ qua ghi `NOT_APPLICABLE` nếu có outcome xác nhận. Missing span là `MISSING` hoặc `UNVERIFIED` theo bằng chứng. |
| `gpuRestoreMpMs`, `gpuRestoreEngineReadyMs` | number / ms | T cung cấp MP completion theo transfer; ready tại scheduler cần vLLM trace hoặc marker đã xác nhận. Chỉ hiện ready nếu clock/domain hoặc ranh giới instrument cho phép đo hợp lệ. |
| `prefillMs`, `prefillScope` | number / ms, enum | vLLM chat SSE `metrics` với `--enable-per-request-metrics` và usage cuối hoặc vLLM OTLP request span. Xác minh semantics `time_to_first_token_ms` trên runtime trước khi gán scope first-scheduled → first-token. Histogram vLLM là aggregate; Java không gán số trung bình vào request. Engine patch chỉ khi nguồn hiện có thiếu yêu cầu bắt buộc và được phê duyệt. |
| `foundExternalTokens`, `selectedExternalTokens`, `publishedExternalTokens`, `servedExternalTokens`, `apcTokens`, `locallyComputedTokens` | integer / token | T theo đúng attempt và vLLM per-request evidence. Prefix boundary tuyệt đối giữ trường riêng. Chỉ ghi served theo engine khi có evidence external usage; cộng chunks/worker ranks không cho ra token. |
| `avoidedPrefillMs`, `incrementalRetrievalMs`, `l2EstimateMs`, `restoreEstimateMs`, `netBenefitMs` | number / ms | T mang estimate, profile ID, tuổi và scope. Kết quả actual lưu field stage riêng. Không tạo actual cho nhánh không chạy. |
| `action`, `disposition`, `reason`, `fallback`, `decisionOverheadMs` | enum, enum, code, boolean, number/ms | T từ decision event. Miss tự nhiên, skip có sẵn, OFF và fallback khác V1 chọn Recompute. Policy margin là configured và lưu độc lập. |

[Hợp đồng transport và REST/SSE](metrics-api.md).
