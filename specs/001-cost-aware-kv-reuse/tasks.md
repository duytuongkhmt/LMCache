---
description: "Checklist triển khai Cost-Aware KV Reuse V1 qua LMCache, Java và Vue"
---

# Tasks: Cost-Aware KV Reuse V1

**Đầu vào** [Spec](spec.md), [plan](plan.md), [data model](data-model.md), [research](research.md), [quickstart](quickstart.md), [runtime và benchmark](contracts/runtime-and-evaluation.md), [metrics catalog](contracts/metrics-catalog.md), [Metrics API](contracts/metrics-api.md), [constitution](../../.specify/memory/constitution.md) và [thiết kế prefetch](../../docs/design/v1/distributed/storage_controllers/cost-aware-kv-reuse.md).

**Đường dẫn** tính từ root LMCache. Đường dẫn thường thuộc **LMCache**. Prefix `../vLLM/` thuộc **Java Spring Boot**, `../llm-cache-ui/` thuộc **Vue**. Python vLLM 0.29.0 là runtime ngoài ba checkout. Đường dẫn ghi “tạo” là tệp dự kiến cho bước triển khai.

**Cách dùng** `[P]` là công việc có thể làm song song sau khi các dependency được liệt kê hoàn thành. `[USn]` gắn với user story trong spec. Các tham chiếu `data-model.md` + `Entity.field` trỏ tới ràng buộc chuẩn. `LookupAttempt`, `BaselineCandidate`, `CostProfileManifest`, `PrefillProfile` và `RetrievalProfile` lần lượt chỉ các dòng **Lookup attempt**, **Candidate mặc định**, **Manifest**, **Bảng prefill** và **Bảng retrieval**. `Observation` chỉ dòng `Observation<T>`. Các tên trường dùng cho metadata mô tả bằng văn xuôi tham chiếu đúng thuộc tính tương ứng trong dòng của thực thể.

**Test-first** theo [chuẩn LMCache](../../docs/coding_standards.md#test-first-order). Chốt bề mặt công khai, viết E2E/contract test qua entrypoint, tạo stub typed khi cần, viết unit test, xác nhận lần fail đúng lý do, rồi mới hoàn thiện hành vi và chạy lại. Fixture kiểm thử có thể dùng dữ liệu tổng hợp có nhãn; profile vận hành và kết quả benchmark lấy từ phép đo thật. Ghi command, revision, config, artifact và kết quả từng ca. Trạng thái ban đầu của các phép kiểm chứng mới là **Not Run**; checkbox ở đây theo dõi công việc, không thay cho bằng chứng kiểm thử.

## Phase 1 — Chuẩn bị trên môi trường hiện có

- [X] T001 [P] LMCache — Kiểm tra nhẹ runtime đã chạy theo `specs/001-cost-aware-kv-reuse/quickstart.md` và `scripts/cost-aware/check_environment.sh`; lưu revision, vLLM 0.29.0/V1 Runner, model, APC, chunk/block, GPU KV 268435456 byte, L1/RESP và HTTP endpoint. Giữ trạng thái từng ca trong `docs/cost-aware/smoke-test-results.md` theo bằng chứng, tận dụng artifact đã có.
- [ ] T002 [P] Java/Vue — Xác định revision sibling và khả năng dùng các entrypoint hiện có qua `../vLLM/docs/COST_AWARE_BENCHMARK.md`, `../vLLM/src/main/java/main/vllm/runtime/RuntimeController.java` và `../llm-cache-ui/package.json`; ghi root, Gradle/Node command và nguồn HTTP đã cấu hình. Xác nhận có thể phân biệt runtime SSH với policy LMCache hiệu lực.
- [ ] T003 LMCache/Java/Vue — Chốt bề mặt CLI, schema profile, reason code, event cursor, REST/SSE DTO và benchmark arm ở `specs/001-cost-aware-kv-reuse/contracts/runtime-and-evaluation.md` và `specs/001-cost-aware-kv-reuse/contracts/metrics-api.md` (sau T001, T002). Ghi xác nhận của chủ đề tài cho CLI/interface mới theo chuẩn repo trước khi viết test cho bề mặt đó. Mọi đề xuất sửa vLLM/connector hoặc wire cần bằng chứng và phê duyệt riêng theo constitution.

**Checkpoint** — Có provenance runtime và hai repo sibling, hợp đồng công khai đã chốt hoặc ghi nguyên nhân còn chờ. Dùng smoke có mục tiêu trên runtime sẵn có.

**Bằng chứng T001 trên checkout đích.** Canary L1 và RESP chạy trực tiếp từ
`feat/tuongtd` tại `fab5689b`, có đường dẫn package và native mapping của
process. Bộ baseline instrumentation/lookup có 77 ca pass. Phase 1 vẫn mở
do T002 và các phần hợp đồng T003 ngoài LMCache. Chủ đề tài đã duyệt
hợp đồng tích hợp LMCache của Phase 5 trước RED MP/CLI. [Runtime và phạm vi bằng chứng](../../docs/cost-aware/smoke-test-results.md#canary-xác-minh-checkout-đích-trước-t003)

## Phase 2 — Nền tảng instrumentation và prefill profiling

- [X] T004 [P] LMCache — Kiểm kê và thu scrape vLLM/MP qua HTTP bằng quy trình `specs/001-cost-aware-kv-reuse/quickstart.md`; đối chiếu từng family với `specs/001-cost-aware-kv-reuse/contracts/metrics-catalog.md`, xác nhận scope/buckets/typing, đổi s→ms ở biên báo cáo, giữ vắng khác 0 và ghi mốc probe còn thiếu (sau T003).
- [X] T005 [P] LMCache — Viết test E2E cho tool hiệu chuẩn offline dự kiến `scripts/cost-aware/build_cost_profile.py` trong tệp mới `tests/v1/distributed/test_cost_aware_profile_cli.py` (sau T003). Dùng raw fixture có APC và transfer scope xác nhận; test xuất profile versioned có provenance và thiếu ô trả coverage thiếu.
- [X] T006 LMCache — Tạo stub typed và unit test loader trong `lmcache/v1/distributed/cost_aware/profile.py` và `tests/v1/distributed/test_cost_aware_profile.py` (sau T005). Bao phủ schema, fingerprint, expiry, ô thiếu, số đo bất hợp lệ, interpolation ngoài vùng và snapshot chỉ đọc.
- [X] T007 LMCache — Chạy lần red của T005–T006 qua `tests/v1/distributed/test_cost_aware_profile_cli.py` và `tests/v1/distributed/test_cost_aware_profile.py`; ghi lỗi đúng hợp đồng phải bổ sung trong artifact, kiểm tra fixture hoạt động trước khi triển khai.
- [X] T008 LMCache — Hoàn thiện `scripts/cost-aware/build_cost_profile.py` và `lmcache/v1/distributed/cost_aware/profile.py` (sau T007), gồm input raw/holdout, kiểm tra lược đồ, snapshot in-memory và fallback khi coverage không phù hợp. Thực thi theo `data-model.md`: `CostProfileManifest.schema_version`, `CostProfileManifest.profile_id`, `CostProfileManifest.valid_until_utc`, `CostProfileManifest` (thời điểm, nguồn, fingerprint, checksum), `PrefillProfile.prompt_tokens`, `PrefillProfile.cached_prefix_tokens`, `PrefillProfile.elapsed_ms`, `PrefillProfile` (count/dispersion/scope), `RetrievalProfile` (path, tier, byte bucket, layout, tải và overlap). Chạy lại test T005–T006.
- [X] T009 LMCache — Hiệu chuẩn prefill trên WSL2 theo `specs/001-cost-aware-kv-reuse/quickstart.md` và `scripts/cost-aware/build_cost_profile.py` (sau T004, T008). Tắt external load trong ca profile, kiểm tra APC thực, tách warm-up/preemption, xác minh timing vLLM SSE hoặc OTLP/histogram delta cô lập. Lưu raw, ít nhất hai bucket APC của cùng prompt và holdout. Ghi phần L1/L2 restore chưa đủ coverage để hoàn thiện ở T028.

**Checkpoint** — Có inventory source, báo cáo tương thích schema và bộ profile prefill có provenance với đường fallback ngoài vùng. T009 cần phép đo thật; thiếu mẫu thật thì phần hiệu chuẩn runtime vẫn Not Run hoặc chưa xác minh. Logic dùng fixture có thể tiếp tục với nhãn test.

## Phase 3 — User Story 1 · Chọn Load hoặc Recompute theo chi phí (P1, MVP)

**Mục tiêu** — Estimator và policy xử lý prefix ứng viên sau probe, trước lock diff và staging/payload L2.

**Kiểm thử độc lập** — Một external hit đủ điều kiện theo L1 hoặc L2 và cùng phạm vi APC. Tạo estimate dưới, bằng và trên margin. Xác nhận action/reason, biên status và số payload/restore của attempt, gồm Recompute có zero payload L2 và zero restore.

### Kiểm thử trước triển khai

- [X] T010 [US1] LMCache — Tạo `tests/integration/vllm/test_mp_cost_aware_kv_reuse.py` cho E2E qua MP lookup/status/retrieve (sau T008 và hợp đồng T003). Bao phủ L1 fast path, L2 Load, L2 Recompute và mặc định OFF với cùng input, cùng dữ liệu cache.
- [X] T011 [US1] LMCache — Chốt stub typed/docstring trong `lmcache/v1/distributed/cost_aware/estimator.py` và `lmcache/v1/distributed/cost_aware/decision.py`; tạo `tests/v1/distributed/test_cost_aware_estimator.py` và `tests/v1/distributed/test_cost_aware_decision.py` (sau T010). Kiểm tra L1/L2/mixed, APC/replay, chi phí probe là sunk cost, margin dưới/bằng/trên, miss và estimate không hợp lệ. Bổ sung ca public CLI OFF/opt-in/profile/margin trong `tests/v1/multiprocess/test_config.py` trước khi chạy red.
- [X] T012 [US1] LMCache — Chạy red E2E T010 và unit/CLI T011, lưu lệnh/lý do fail dự kiến vào evidence của `specs/001-cost-aware-kv-reuse/quickstart.md`; mỗi failure mới xuất phát từ hành vi còn thiếu.

### Triển khai

**Bằng chứng Phase 3–4 offline.** Chủ đề tài đã duyệt phần T003 cho
estimator/decision. T015–T016 hoàn thành trên API Python và fixture có
nhãn. Phần stub/unit và RED offline của T011–T012 đã có log. T003 còn
phần hợp đồng ngoài LMCache, T028 vẫn chờ đo retrieval thực.
[RED/GREEN và lint](quickstart.md#bằng-chứng-estimator-và-decision-offline)

- [X] T013 [P] [US1] LMCache — Nối opt-in/margin/profile nạp lúc startup vào `lmcache/v1/multiprocess/config.py`, `lmcache/v1/multiprocess/engine_context.py` và xác minh hiệu lực qua `tests/v1/multiprocess/test_config.py` (sau T012). OFF giữ DEFAULT/skip_load và bỏ qua profile/context/event riêng. Profile load thất bại quay baseline theo contract.
- [ ] T014 [P] [US1] LMCache — Tạo context lookup chỉ cho flow đủ điều kiện trong `lmcache/v1/multiprocess/modules/lookup.py`, `lmcache/v1/distributed/storage_manager.py` và `lmcache/v1/distributed/api.py` (sau T012). Dùng `data-model.md`: `LookupAttempt.server_run_id`, `LookupAttempt.prefetch_request_id`, `LookupAttempt.external_request_id`, `LookupAttempt.lookup_started_ns`, `LookupAttempt.input_tokens`, `LookupAttempt.apc_tokens`, `LookupAttempt.start_token`, `LookupAttempt.end_token`, `LookupAttempt.chunk_size`, và điều kiện dùng profile của `LookupAttempt`. Kiểm tra packed tokens, full attention/chunk, APC thiếu khác 0, resume, mode/tail và caller khác. Giữ cache key/RPC.
- [X] T015 [P] [US1] LMCache — Hoàn thiện estimator thuần trong `lmcache/v1/distributed/cost_aware/estimator.py` (sau T012, profile T008), tính avoided prefill và truy xuất tăng thêm trên critical path với staging, queue, L2/restore và overlap đã hiệu chuẩn. Dùng `data-model.md`: `BaselineCandidate.H`, `BaselineCandidate.E`, `BaselineCandidate.effective_cached_tokens`, `BaselineCandidate` (bitmap/bytes/layout và transfer scope). Kết quả dùng ms, loại probe khỏi phép so, giữ fallback ngoài coverage.
- [X] T016 [P] [US1] LMCache — Hoàn thiện action/reason và quyết định lặp lại được trong `lmcache/v1/distributed/cost_aware/decision.py` (sau T012, độc lập estimator vì dùng typed result từ T011). Thực thi `data-model.md`: `Decision.action`, `Decision.disposition`, `Decision.reason`, `Decision.margin` và `Decision` (profile ID/tuổi, component estimates, overhead, chi phí thiếu). Chọn Recompute khi lợi ích bằng margin, giữ miss/fallback riêng.
- [X] T017 [US1] LMCache — Áp decision đúng một lần ở `lmcache/v1/distributed/storage_controllers/prefetch_controller.py` sau baseline plan và trước lock diff trên fast path đồng bộ, daemon L1 và post-probe L2 (sau T013–T016). Dùng fold trên mọi group/rank, layout bytes, plan rỗng khi Recompute và baseline sống khi Load/fallback. Replan chỉ settle tài nguyên còn giữ. Thực thi `data-model.md`: `BaselineCandidate.H`, `BaselineCandidate.E`, `BaselineCandidate.effective_cached_tokens`, và mục Tài nguyên của `LookupAttempt`.
- [X] T018 [US1] LMCache — Gắn mốc monotonic lookup nhận, probe, plan-ready và L2 staging→L1-ready tại `lmcache/v1/multiprocess/modules/lookup.py`, `lmcache/v1/distributed/storage_controllers/prefetch_controller.py`, và mốc retrieve submit→MP completion tại `lmcache/v1/multiprocess/modules/lmcache_driven_transfer.py` (sau T017). Đo overhead riêng, stage overlap báo theo span, giữ restore engine-ready chưa xác minh nếu thiếu nguồn engine.
- [ ] T019 [US1] LMCache — Chốt result nội bộ và guard tail trong `lmcache/v1/distributed/api.py` và `lmcache/v1/multiprocess/modules/lookup.py` (sau T018). Bảo toàn ACK/pending/biên tuyệt đối, dùng `S` hoặc miss hợp lệ cho zero external theo APC. Thực thi `data-model.md`: `Outcome.external_reuse_declined`, `Outcome` (found/planned/published/restored, boundary, owners và failure).
- [ ] T020 [US1] LMCache — Chạy lại T010/T011 và test controller trong `tests/v1/distributed/storage_controllers/test_prefetch_controller.py` (sau T019). Lưu margin, action, nguồn và counts probe/payload/restore từng attempt, có control Load và evidence absence cho Recompute.

**Bằng chứng Phase 5.** T010–T013 và T017 đã chạy qua MP/CLI. T014 đã có
context theo lookup, còn định danh run và nguồn xác nhận first prefill
cho runtime. Phase 5 ghi các span debug lookup/probe đến plan, overhead và
staging đến khi plan settle. Mốc submit đến MP completion được kiểm chứng
trong lượt WSL2 bên dưới, còn engine-ready chưa xác minh. T019 đã có guard
cho tail và kiểm chứng zero
external theo APC qua status. T019–T020 còn kiểm chứng đầy đủ Outcome,
payload/restore attribution và lỗi RESP timeout trên runtime. T028 vẫn
mở. [Lệnh chạy và bằng chứng Phase 5](quickstart.md#chạy-phase-5-trên-ubuntu-wsl2)

**Checkpoint** — Cả Load và Recompute khớp FR-002–005/SC-002 trên fixture có external hit. Nghiệm thu độc lập MVP thuật toán tại T020; enforce trên deployment thật dùng profile phù hợp và qua kiểm tra an toàn Phase 4.

## Phase 4 — User Story 2 · Giữ đúng kết quả và phục hồi an toàn (P1)

**Mục tiêu** — OFF/ON parity, hợp đồng prefix, fallback và cleanup đúng owner, đồng thời xuất telemetry MP có phạm vi.

**Kiểm thử độc lập** — Cùng prompt greedy và baseline, so output token IDs, prefix/range và read locks cho full/partial/miss, APC overlap/shrink, missing group, failure hoặc abort. Ca concurrent giữ reader thứ hai độc lập.

### Kiểm thử trước triển khai

- [ ] T021 [US2] LMCache — Tạo `tests/integration/vllm/test_mp_cost_aware_lifecycle.py` cho greedy output, OFF/ON/fallback, retry/preemption, unsupported lookup, cleanup timeout/abort trước/sau consume và multi-reader (sau T020). Giữ fixture unfull/Blend/warm caller đi baseline.
- [ ] T022 [US2] LMCache — Chốt stub contract mới và viết test theo public surface trong `tests/v1/distributed/storage_controllers/test_prefetch_controller.py`, `tests/v1/multiprocess/modules/test_lookup_outcome_attribution.py`, `tests/v1/mp_observability/subscribers/metrics/test_lookup.py` và tệp mới `tests/v1/multiprocess/http_apis/test_cost_aware_telemetry_api.py` (sau T021); bao phủ reserve/load failure, duplicate/readers, collector labels, cursor gap/backpressure, restart và OFF zero sample.
- [ ] T023 [US2] LMCache — Chạy T021–T022 trước khi thêm hành vi còn thiếu. Ghi từng red và baseline regression riêng qua `specs/001-cost-aware-kv-reuse/quickstart.md`; test hành vi cũ có thể pass nhưng không tính là bằng chứng test mới.

### Triển khai

- [ ] T024 [US2] LMCache — Hoàn thiện fallback/cleanup và các nhánh lỗi trong `lmcache/v1/distributed/storage_controllers/prefetch_controller.py`, `lmcache/v1/multiprocess/modules/lookup.py` và `lmcache/v1/mp_observability/trace/codecs.py` (sau T023). Khi còn baseline hợp lệ giữ nguyên trước mutation; khi mất khả năng phục vụ, settle lock/pin/staging đúng owner/tag. Giữ FREE/retrieve sau consume, kiểm chứng abandon/TTL và tương thích trace.
- [ ] T025 [US2] LMCache — Triển khai aggregate observability trong `lmcache/v1/mp_observability/event.py` và tệp mới `lmcache/v1/mp_observability/subscribers/metrics/cost_aware.py` (sau T024, mốc T018); nối subscriber và cập nhật `docs/design/v1/mp_observability/EVENTS.md`, `docs/design/v1/mp_observability/METRICS.md`. Thực thi `data-model.md`: `Decision` và `Outcome` theo attempt. Lưu observed/estimated/config riêng, export family chuẩn, stage không chạy có trạng thái, không dùng IDs làm labels.
- [ ] T026 [US2] LMCache — Đưa handoff attempt→transfer từ `lmcache/v1/multiprocess/session.py`, `lmcache/v1/multiprocess/modules/lookup.py` và `lmcache/v1/multiprocess/modules/lmcache_driven_transfer.py` qua endpoint mới `lmcache/v1/multiprocess/http_apis/cost_aware_telemetry.py`, đăng ký ở `lmcache/v1/multiprocess/http_server.py` (sau T025). Tạo buffer bounded ngoài serving thread, dedup/replay theo epoch/cursor, không xuất prompt/key và để ambiguous khi không có handoff. Thực thi `data-model.md`: `AttemptTelemetry.deploymentId`, `AttemptTelemetry.mpRunId`, `AttemptTelemetry.lookupAttemptId`, `AttemptTelemetry.prefetchRequestId` (controller ID có thể thiếu), `AttemptTelemetry` (range và timing/decision), `TransferTelemetry.deploymentId`, `TransferTelemetry.mpRunId`, `TransferTelemetry.transferKey`, `TransferTelemetry` (rank/device/range/bytes/attempt, cardinality), `TelemetryEvent.schemaVersion`, `TelemetryEvent.mpRunId`, `TelemetryEvent.sequence` và `TelemetryEvent` (payload typed, scope và clocks).
- [ ] T027 [US2] LMCache — Chạy lại test T021–T022, `tests/v1/multiprocess/modules/test_apc_covered_lookup.py`, `tests/v1/multiprocess/modules/test_abandoned_lookup.py`, và ca runtime liên quan với `scripts/cost-aware/run_smoke_tests.py` (sau T026). So output token IDs, range, exact lock/pin owner, zero OFF decision và writer/reader isolation; lưu evidence theo từng ca vào `docs/cost-aware/smoke-test-results.md`.
- [ ] T028 [US2] LMCache — Hiệu chuẩn profile retrieval thật L1/RESP và mixed bằng stage evidence của T018/T025, `scripts/cost-aware/build_cost_profile.py` và `specs/001-cost-aware-kv-reuse/quickstart.md` (sau T027). Đối chiếu holdout, bytes logic với bytes quan sát được, coverage latency/overlap và MP completion với engine-ready. Giữ scope chưa xác minh ngoài profile enforcement.

**Tiến độ LMCache.** T018 đã có mốc monotonic và canary GPU. T025–T026
đã có metrics MP, replay HTTP và handoff cho publication có thể xác minh.
T028 đã thu raw L1, RESP và mixed trên WSL2 với profile prefill thật ở
fallback. Còn thiếu mốc engine-ready, coverage và nguồn xác nhận first
prefill cho CLI. [Kết quả đo](quickstart.md#đo-các-span-retrieval-trên-wsl2)

**Checkpoint** — SC-001/003 qua ma trận phục vụ và tài nguyên. Telemetry có đúng một decision cho mỗi attempt áp dụng. Kiểm chứng Redis, abort và runtime chưa quan sát vẫn ghi Not Run/Unverified theo bằng chứng.

## Phase 5 — User Story 3 · So sánh kết quả nghiên cứu (P2)

**Mục tiêu** — Java chạy ba arm trên cùng manifest, xuất raw results, provenance, outcome và thống kê đã ghép cặp.

**Kiểm thử độc lập** — Gọi benchmark API trên runtime đã xác minh, lấy results/export, đối chiếu TTFT/E2E p50/p95/p99 và throughput tự tính từ raw. Giữ samples Recompute có external candidate trong cohort hợp lệ và mở lại job sau restart.

### Kiểm thử trước triển khai

- [ ] T029 [US3] Java — Mở rộng E2E qua `../vLLM/src/test/java/main/vllm/runtime/RuntimeBenchmarkIntegrationTest.java` cho POST/GET benchmark, ba arm cùng workload, restart/history/export và restore config (sau Phase 2 và contract T003). Test với HTTP/SSH fixture ghi rõ scope; runtime thật ở T036.
- [ ] T030 [US3] Java — Chốt stub typed và bổ sung unit/contract trong `../vLLM/src/test/java/main/vllm/runtime/CostAwareBenchmarkTest.java` và `../vLLM/src/test/java/main/vllm/observability/RequestTraceCollectorTest.java` (sau T029). Kiểm tra pairing, provenance, thiếu arm, retry/duplicate, ID SSE khác engine ID và thiếu evidence của outcome.
- [ ] T031 [US3] Java — Chạy test T029/T030 bằng Gradle wrapper `../vLLM/gradlew`. Ghi failure đúng hợp đồng và xác minh harness hiện tại còn đọc kết quả hai arm từ baseline.

### Triển khai

- [ ] T032 [P] [US3] Java — Tạo join/ingest dùng chung tại `../vLLM/src/main/java/main/vllm/observability/CostAwareTelemetryService.java`, nối `../vLLM/src/main/java/main/vllm/observability/RequestTraceCollector.java` và `../vLLM/src/main/java/main/vllm/runtime/BenchmarkEngine.java` (sau T031 và MP schema T026). Đọc HTTP theo batch cursor, lưu ID thật và linkage có bằng chứng, upsert idempotent vào read model lịch sử, giữ ambiguous/missing và lấy prefill SSE khi xác minh được scope. Thực thi `data-model.md`: `RequestCorrelation.deploymentId`, `RequestCorrelation.javaRequestId`, `RequestCorrelation.traceId`, `RequestCorrelation.upstreamSubmissionId`, `RequestCorrelation.vllmResponseId`, `RequestCorrelation.vllmEngineRequestId`, `RequestCorrelation.status`, `AttemptTelemetry.lookupAttemptId`, `TransferTelemetry.transferKey`, `TelemetryEvent.sequence` và `TelemetryEvent` (dedup và source).
- [ ] T033 [P] [US3] Java — Wire arm policy độc lập với tier trong `../vLLM/src/main/java/main/vllm/runtime/RuntimeModels.java`, `../vLLM/src/main/java/main/vllm/runtime/UbuntuRuntimeService.java`, `../vLLM/scripts/runtime_control.py` và `../vLLM/scripts/ubuntu/cost-aware/runtime-env.sh` (sau T031 và CLI T013). Tái sử dụng `UbuntuSshProperties`/`SshRemoteService` cho apply/rollback, xác minh config/profile hiệu lực qua HTTP/log. Thực thi `data-model.md`: `PolicyConfigurationView.configurationId`, `PolicyConfigurationView.enabled`, `PolicyConfigurationView.margin` (ms), `PolicyConfigurationView` (requested/effective), `ProfileView.profileId`, `ProfileView.status` và `ProfileView` (source, tuổi/hạn, fingerprint/coverage).
- [ ] T034 [US3] Java — Triển khai cùng manifest/seed, workload order, warm-up/reset, APC/tier và positive control trong `../vLLM/src/main/java/main/vllm/runtime/AutomatedBenchmarkService.java` và `../vLLM/src/main/java/main/vllm/runtime/BenchmarkModels.java` (sau T032, T033). Thực thi `data-model.md`: `BenchmarkRun` (mode/run/seed/revisions/cache state/raw request), `BenchmarkArmResult.benchmarkId`, `BenchmarkArmResult.configurationId`, `BenchmarkArmResult.profileId`, `BenchmarkArmResult` (arm/run/test-case/pair, tier và readiness).
- [ ] T035 [US3] Java — Bổ sung evidence, summary và export tương thích trong `../vLLM/src/main/java/main/vllm/runtime/BenchmarkEvidence.java`, `../vLLM/src/main/java/main/vllm/runtime/BenchmarkStatistics.java` và `../vLLM/src/main/java/main/vllm/runtime/AutomatedBenchmarkController.java` (sau T034). Đối chiếu action thực với candidate/outcome, giữ missing/N/A, tính p50/p95/p99 TTFT/E2E từ raw, report throughput/coverage và lưu artifact phục hồi được. Thực thi `data-model.md`: `BenchmarkArmResult` (raw records/reference, percentile, count, readiness), `BenchmarkRun` (units, scope, measured/estimated/configured/missing/not applicable).
- [ ] T036 [US3] Java/LMCache — Chạy lại Gradle tests và đánh giá thật qua benchmark Java theo `../vLLM/docs/COST_AWARE_BENCHMARK.md` và `specs/001-cost-aware-kv-reuse/quickstart.md` (sau T028, T035). Chạy LMCache OFF/Vanilla/Cost-Aware trên workload mixed đã chốt qua ít nhất ba lượt, có steady và đổi tải/chi phí. Lưu report p95 trung vị theo workload, stage provenance, misses/fallback, run không cải thiện và actual/counterfactual theo nguồn. Giữ trạng thái thật của các cấu hình chưa đo.

**Checkpoint** — Java API và export kiểm chứng được ba arm mà không cần Vue. Đối chiếu SC-004 với raw và cấu hình hiệu lực. Hồ sơ chưa chạy ghi rõ thiếu điều kiện nào.

## Phase 6 — User Story 4 · Theo dõi Cost-Aware trên dashboard (P2)

**Mục tiêu** — Java cung cấp metrics REST/SSE và lịch sử có quyền truy cập. Vue hiển thị live, chi tiết request và benchmark OFF/Vanilla/Cost-Aware với trạng thái chính xác.

**Kiểm thử độc lập** — Dùng một fixture Load, Recompute, fallback, hai attempts có transfers, benchmark đã lưu và một nguồn HTTP gián đoạn. Khôi phục SSE, xác minh trạng thái missing/stale/skipped và observed zero tách biệt; dashboard đọc lại run sau restart.

### Kiểm thử trước triển khai

- [ ] T037 [P] [US4] Java — Tạo `../vLLM/src/test/java/main/vllm/observability/CostAwareMetricsApiTest.java` cho REST/SSE qua entrypoint và dữ liệu persisted (sau Phase 2 và T003). Bao phủ system/cost-aware, history, profile/config, owner/operator, auth, reset, replay, nguồn lỗi độc lập và hai client dùng cùng cadence.
- [ ] T038 [P] [US4] Vue/Java — Tạo kịch bản browser E2E và expected observations trong `docs/cost-aware/metrics-dashboard-validation.md` (sau T003). Dùng fixture từ hợp đồng qua Backend, kiểm tra tab realtime/history, chi tiết attempt, benchmark ba arm và run cũ thiếu arm. Ghi bước tái hiện, expected, trường hợp reconnect và bằng chứng cần lưu.
- [ ] T039 [US4] Java/Vue — Chốt stub controller/DTO và viết unit tests parser/collector ở tệp mới `../vLLM/src/test/java/main/vllm/observability/CostAwareMetricsCollectorTest.java`, test state/format tại tệp mới `../llm-cache-ui/tests/costAwareMetrics.test.ts` (sau T037, T038). Kiểm tra buckets/epoch, observed zero khác null, enum, freshness, dedup, reset và hủy stream. Dùng Node/TypeScript setup hiện có cho logic test.
- [ ] T040 [US4] Java/Vue — Chạy red T037/T039 và xác nhận ca browser T038 chưa có hành vi mới, lưu lệnh/kỳ vọng/lý do thực tế trong `docs/cost-aware/metrics-dashboard-validation.md`. Phân biệt missing dependency với test fail đúng hợp đồng.

### Triển khai

- [ ] T041 [P] [US4] Java — Mở rộng `../vLLM/src/main/java/main/vllm/observability/VllmMetricsCollector.java`, `../vLLM/src/main/java/main/vllm/observability/LMCacheMetricsCollector.java`, `../vLLM/src/main/java/main/vllm/observability/SystemMetricsCollector.java` và `../vLLM/src/main/java/main/vllm/observability/PrometheusSamples.java` (sau T040, metric T025). Chia sẻ HTTP scrape có timeout/backoff theo deployment, bucket delta cùng epoch/edges, finite values, ms/rate, source health và age. Thực thi `data-model.md`: `MetricDefinition.metricKey`, `MetricDefinition.source`, `MetricDefinition` (name/type/unit/scope/labels), `MetricSnapshot.deploymentId`, `MetricSnapshot.sampledAt`, `MetricSnapshot` (generation/window/source status/buckets), `Observation.value`, `Observation.unit`, `Observation.availability`, `Observation.kind`, `Observation.source`, `Observation.reason`, `Observation.observedAt`, `Observation.window`.
- [ ] T042 [US4] Java — Hoàn thiện REST metrics/history/profile trong `../vLLM/src/main/java/main/vllm/controller/MetricsController.java`, trace details trong `../vLLM/src/main/java/main/vllm/observability/TraceService.java` và `../vLLM/src/main/java/main/vllm/observability/InferenceTrace.java`, effective config qua `../vLLM/src/main/java/main/vllm/runtime/RuntimeController.java` (sau T032, T033, T041). Dùng read model đã persist, cursor/time/filter bounded và owner/operator scope. Thực thi `data-model.md`: `RequestCorrelation.status`, `AttemptTelemetry.lookupAttemptId`, `TransferTelemetry.transferKey`, `PolicyConfigurationView`, `ProfileView` và `Observation.availability`.
- [ ] T043 [US4] Java — Tạo publisher stream tại `../vLLM/src/main/java/main/vllm/observability/CostAwareMetricsStream.java` và endpoint trong `../vLLM/src/main/java/main/vllm/controller/MetricsController.java` (sau T042). SSE gửi snapshot/status/decision/reset, heartbeat, replay `Last-Event-ID`, visibility theo quyền, queue bounded và shared HTTP polling. Dùng `data-model.md`: `TelemetryEvent.sequence` và cursor Backend độc lập, `MetricSnapshot.sampledAt`, `Observation.availability`.
- [ ] T044 [P] [US4] Vue — Mở rộng `../llm-cache-ui/src/types/observability.ts` và `../llm-cache-ui/src/services/apiService.ts` (sau T040, contract API T003). Typed REST/SSE client dùng Bearer header, dedup/replay/reset, AbortController và status có scope. Thực thi `data-model.md`: `Observation.value`, `Observation.availability`, `Observation.kind`, `Observation.unit`, `MetricSnapshot.sampledAt`, `AttemptTelemetry.lookupAttemptId`, `TransferTelemetry.transferKey`, `BenchmarkArmResult` (arm/readiness).
- [ ] T045 [P] [US4] Vue — Gắn live/decision history và request detail vào `../llm-cache-ui/src/views/DashboardView.vue` và `../llm-cache-ui/src/components/BenchmarkWorkspace.vue` (sau T044). Hiển thị TTFT/E2E, lookup/probe, L2 ready, GPU restore, prefill, tokens found/selected/published/served, chi phí, decision/reason/fallback/overhead, provenance và age. Dùng fixture nếu API chưa nối; giá trị null không render thành 0.
- [ ] T046 [P] [US4] Vue — Mở rộng bảng/biểu đồ lịch sử trong `../llm-cache-ui/src/components/CostAwareBenchmark.vue` (sau T035, T044). Hiển thị ba arm, điều kiện comparable, p50/p95/p99, throughput, sample count và profile/coverage. Run ít hơn ba arm vẫn hiển thị với NOT_RUN cho phần còn thiếu. Thực thi `data-model.md`: `BenchmarkArmResult` (arm, percentile, count, readiness).
- [ ] T047 [US4] Java/Vue — Chạy lại T037/T039, `node --experimental-strip-types --test tests/costAwareMetrics.test.ts` và `npm run type-check` tại Vue và browser E2E theo `docs/cost-aware/metrics-dashboard-validation.md` (sau T043, T045, T046). Đối chiếu render với raw/REST, xác minh reconnect, auth, lịch sử qua restart, mọi availability và số SSH call bằng 0 trên scrape.

**Checkpoint** — SC-006–008 có evidence từ API, dashboard và lịch sử. SSE mất nguồn tạm thời giữ cập nhật nguồn còn lại. Decision history đúng quyền, đúng attempt, không suy đoán từ cache hit.

## Phase 7 — Nghiệm thu và tài liệu vận hành

- [ ] T048 [P] LMCache/Java — Đồng bộ config và runbook hiệu lực ở `docs/source/mp/configuration.rst`, `specs/001-cost-aware-kv-reuse/quickstart.md` và `../vLLM/docs/COST_AWARE_BENCHMARK.md` (sau T036, T047). Dẫn đường thu evidence, giới hạn vLLM/LMCache và cách tái lập từng phase. Kiểm tra docs build khi chỉnh user-facing docs.
- [ ] T049 [P] LMCache/Java/Vue — Đo SC-005 khi dashboard đang mở bằng `specs/001-cost-aware-kv-reuse/quickstart.md` và `docs/cost-aware/metrics-dashboard-validation.md` (sau T036, T047). Giữ cửa sổ so sánh và workload cố định. Báo p99 policy overhead với giới hạn 0,5 ms và mức giảm throughput tối đa 1% cho phần thu tín hiệu riêng. TTFT tổng thể tính probe/collector/policy theo scope quan sát.
- [ ] T050 LMCache — Đối chiếu FR-001–019/SC-001–008, chốt báo cáo với raw references và trạng thái từng ca trong tệp mới `docs/cost-aware/evaluation-v1.md` cùng `docs/cost-aware/smoke-test-results.md` (sau T048, T049). Ghi kết quả thật hoặc Not Run/Unverified, không đưa claim vượt coverage.

**Checkpoint** — Mỗi claim có evidence theo revision và deployment. Phạm vi V1 là retrieval Load/Recompute; giữ nguyên correctness, fallback và OFF parity khi nghiệm thu dashboard.

## Dependency và thứ tự triển khai

| Phase / story | Điều kiện bắt đầu | Điều kiện hoàn tất |
| --- | --- | --- |
| Setup | Có workspace ba repo | T003 xác nhận interface dùng cho test |
| Foundational | T003 | T008 profile tool/loader và T009 evidence hiệu chuẩn khả dụng |
| US1 | T008, contract T003; T009 cấp dữ liệu thật cho runtime | T020 cho cả Load/Recompute trên fixture public entrypoint |
| US2 | T020 | T027 correctness/cleanup; T028 coverage đo cho arm thật |
| US3 | Contract T003 và foundation cho tests; T026 cho join; T013 cho runtime flags | T035 ra kết quả API; T036 đánh giá thật sau T028 |
| US4 | Contract T003 và foundation cho tests; T025/T032/T033 cho API; T035 cho dashboard benchmark | T047 end-to-end |
| Nghiệm thu | T036 và T047 | T050 báo cáo theo chỉ số và phạm vi đã kiểm chứng |

**Chuỗi tích hợp**: Setup → Foundation → US1 → US2 → US3 và US4 → Nghiệm thu. US3 và US4 có thể chuẩn bị test/fixture song song sau foundation. US4 live mở được khi MP/Java endpoints sẵn sàng; dashboard so sánh dùng export US3 sau T035.

### Truy vết tới plan

| Nhóm trong plan | Checklist triển khai |
| --- | --- |
| Instrumentation / MET-01 | T004, T018, T025 |
| Prefill profiling và retrieval calibration | T005–T009, T028 |
| Cost estimation, decision và tích hợp MP | T010–T020 |
| Correctness và observability / MET-02 | T021–T027 |
| BE-01 / BE-02 / API-01 | T041; T032 và T042; T037, T042–T043 |
| BE-03 và Java benchmark evaluation | T029–T036 |
| FE-01 / FE-02 | T038–T040, T044–T045; T046 |
| E2E-01 và tổng kết SC-001–008 | T047–T050 |


### Ví dụ thực thi song song

- **US1**: Sau T012 thực hiện T013, T014, T015, T016 trên các file độc lập rồi tới T017.
- **US2**: Chuẩn bị Redis/concurrent fixture và bộ kiểm tra HTTP cursor bằng fixtures riêng sau khi viết E2E T021. Chạy runtime tests cùng GPU theo thứ tự T027 → T028 để giữ provenance.
- **US3**: Sau T031 và các dependency MP/CLI, T032 (correlation) và T033 (runtime flags) tách file. Ghép tại T034.
- **US4**: T037 Backend API tests và T038 Vue browser scenario độc lập sau contract. T041 collector và T044 Vue client song song sau T040; T045 và T046 làm tiếp trên view/component riêng.

### Chiến lược incremental

1. **MVP thuật toán** — Setup, foundation và US1. Dùng fixture đối chứng để chứng minh 2 action, margin và điểm trước reserve.
2. **Ứng viên bật thử** — US2 xác nhận vòng đời KV, fallback, telemetry và profile đúng scope thực trước khi enforce.
3. **Đánh giá và dashboard** — US3 chạy được qua Java API; US4 bổ sung live/trace và đọc lịch sử. Đo overhead với dashboard mở trước khi chốt SC-005.
