# Mô hình dữ liệu Cost-Aware KV Reuse V1

Mô hình dưới đây dùng cho triển khai và test. Đơn vị nội bộ của cost là ms, cỡ payload theo byte, token và chunk là số nguyên. Duration dùng đồng hồ monotonic tại nơi đo; timestamp đủ cho provenance và hết hạn dùng UTC.

## Đầu vào của lượt lookup

| Thực thể | Trường và cách kiểm tra |
| --- | --- |
| Lookup attempt | `server_run_id`, `prefetch_request_id` do controller cấp, `external_request_id` để tương quan, `lookup_started_ns` (trước prefetch), `input_tokens`, `apc_tokens`, `start_token`, `end_token`, `chunk_size`, model namespace và profile key. Một external request có thể sinh nhiều attempt. Một attempt giữ một quyết định. |
| Điều kiện dùng profile | Packed-token path, hint APC hợp lệ (0 khác thiếu), `0 ≤ A ≤ input_tokens`, range hợp lệ và căn chunk, group full-attention, profile khớp runtime. Với lần prefill đầu, input tokens = prompt tokens. Lookup resume dùng sequence tracker có thể chứa token đã sinh và cần profile hợp lệ cho đúng scope mới được đánh giá. |
| Candidate mặc định | Biên tuyệt đối `H`, `effective_cached_tokens = A + E`, `E` là token prefill tránh được sau quy tắc replay, danh sách hoặc bitmap cell theo tier/group/rank, bytes logic L2 và restore, key mô tả đường transfer. Lấy từ baseline plan và layout. H phải nằm trong lookup range, có đủ các row, và không vượt input; `E` không âm và không vượt `input_tokens - A`. |
| Tài nguyên | Locked map L1 giữ theo manager và readers từng row. Locked map L2 giữ theo adapter. Staging thuộc write tag của request. Estimator nhận summary read-only và không sở hữu lock. |

`H` là cận từ plan. Boundary công bố dựa trên cell thực sự giữ được, phần APC và quy tắc hiện có. Match/retrieve thực tế ghi qua outcome, không suy ra từ `H`. Phần APC skip có thể giảm vùng ghi, còn logical bytes phản ánh object đọc; khi có hardware bytes có scope tương đương thì ghi trường riêng.

## Snapshot hiệu chuẩn

| Thành phần | Khóa và dữ liệu |
| --- | --- |
| Manifest | `schema_version`, `profile_id`, thời điểm thu, `valid_until_utc`, nguồn mẫu, checksum/đường dẫn artifact profile, thuật toán tổng hợp và điều kiện phù hợp. Định danh model/revision, dtype/KV dtype, runner, LMCache/vLLM build, GPU, topology, block/chunk, transfer path, tier/adapter, lớp tải và policy prefill. |
| Bảng prefill | Nhóm theo `prompt_tokens`, `cached_prefix_tokens` đúng với prefill còn lại, lớp tải và profile key. Mỗi ô gồm `elapsed_ms` tổng hợp, count, dispersion, source và measurement scope. Vùng nội suy phải có đối chứng đã đo; phiên bản đầu dùng một snapshot chỉ đọc cho tiến trình. |
| Bảng retrieval | Nhóm theo đường transfer, tier/adapter, byte bucket, layout và lớp tải, phân biệt L2 ready với L1 → GPU ready và scope của queue/staging đã bao gồm. Với plan hỗn hợp, thành phần overlap được đo hoặc có mô hình đã kiểm chứng. |
| Quy tắc | Thời điểm lấy mẫu và thời hạn có thứ tự hợp lệ. Các giá trị cost hữu hạn, không âm; samples/tier/units có nguồn. Profile sai schema, không phù hợp, hết hạn hoặc thiếu ô trả fallback. Số liệu test tổng hợp chỉ thuộc fixture. |

## Quyết định và kết quả

- `Decision` giữ action `load` hoặc `recompute` khi có estimate hợp lệ, disposition `fallback`, `miss` hoặc `out_of_scope` khi phù hợp, mã reason, profile id/tuổi, margin, overhead và các estimate theo component. Cost thiếu biểu diễn bằng trường rỗng kèm lý do.
- `Outcome` giữ found → planned → published → restored, boundary tuyệt đối, số external tokens nếu có bằng chứng engine, owners theo hợp đồng runtime, result/failure/abandon và actual duration đã đối chiếu. `external_reuse_declined` là chỉ dấu nội bộ để đường consume không mở lại unfull tail. Kiểm tra trace/replay khi thêm trường; wire status vẫn là boundary.
- Trình tự có context là **probe → baseline plan → quyết định → áp plan → settle → consume hoặc abandon**. Load/fallback giữ baseline plan trước khi áp dụng. Recompute dùng plan rỗng, vẫn giữ dữ liệu found. Replan do lỗi chỉ dùng tập còn giữ; sau publish mọi lỗi phục vụ đi theo retrieve failure hiện có.
- Chỉ đếm action một lần mỗi attempt. Restore có thể có nhiều transfer theo rank/device. Correlation theo transfer key, range và attempt đã khớp. Nếu không ghép được duy nhất, outcome vẫn có thể dùng ở mức aggregate, còn per-request join đánh dấu Unverified.

## Benchmark run

`BenchmarkRun` lưu mode, run ID, seed/manifest, dataset và revision, GPU, runner, flags, model/revision, trạng thái cache/APC, workload/pha tải, samples và scope. Mỗi record theo request giữ pair ID, request ID engine, attempt nếu ghép được, path thực tế, decision/outcome, TTFT/E2E (ms), tokens, bytes và lỗi. Dữ liệu có nhãn `measured`, `estimated`, `configured`, `missing` hoặc `not_applicable`. Đại lượng đếm bằng 0 phải có phép quan sát cho thấy 0. [Contract](contracts/runtime-and-evaluation.md).



## Dữ liệu cho Backend và Frontend

| Thực thể | Trường và quy tắc |
| --- | --- |
| `MetricDefinition` | `metricKey`, family/field gốc, `source`, endpoint, kiểu `gauge/counter/histogram` hoặc field định kiểu, unit gốc/canonical, scope/stage, phiên bản, tên label được phép và phép tổng hợp. Chi tiết ở [catalog](contracts/metrics-catalog.md). |
| `MetricSnapshot` | `deploymentId`, source instance/generation, `sampledAt`, window, list số đo hữu hạn và trạng thái nguồn. Counter/histogram lưu fingerprint của label được hỗ trợ và bucket edges cần thiết. Delta/window không trộn lần restart hoặc hai cấu hình benchmark. |
| `Observation<T>` | `value: T \| null`, `unit`, `availability`, `kind`, `source`, `reason`, `observedAt`, `window` hoặc measurement scope và sample count khi áp dụng. `kind` thuộc `MEASURED/DERIVED/ESTIMATED/CONFIGURED` khi có giá trị. `availability` theo [Metrics API](contracts/metrics-api.md). Một số 0 được phép nếu nguồn chứng minh giá trị 0. |
| `RequestCorrelation` | `deploymentId`, `javaRequestId`, `traceId` (nếu có), `upstreamSubmissionId`, `vllmResponseId`, `vllmEngineRequestId`, source/evidence, status `VERIFIED/UNVERIFIED/AMBIGUOUS`. Một request Java có thể gửi lại upstream bằng submission ID mới. Không join các trace khác chỉ vì trùng timestamp. |
| `AttemptTelemetry` | Khóa `(deploymentId,mpRunId,lookupAttemptId)`, engine request ID thực tế, optional controller prefetch ID sau khi submit, candidate range, successful-publish range, decision/outcome, chi phí và stage timings. Early exit có thể thiếu prefetch ID. Replan hoặc status poll không tạo attempt mới. |
| `TransferTelemetry` | Khóa `(deploymentId,mpRunId,transferKey)`; begin/completion, device/rank và range, logical bytes/actual bytes tách riêng, verified attempt ref hoặc trạng thái thiếu. Nhiều transfer có thể thuộc cùng attempt; một transfer không được quy cho nhiều attempt trong báo cáo. |
| `TelemetryEvent` | `schemaVersion`, `mpRunId`, sequence, kind, IDs, scope, stage, nguồn và payload typed. Dedup bằng `deploymentId + mpRunId + sequence`. Sequence/cursor của Backend SSE độc lập với sequence nguồn. Server-local duration dùng monotonic; UTC để sắp thứ tự hiển thị, không trừ trực tiếp giữa process. |
| `PolicyConfigurationView`, `ProfileView` | Version/configuration ID đang áp dụng, enabled, margin ms, profile ID/status, source, tuổi/hạn, fingerprint và coverage. Cấu hình dự định chờ áp dụng phân biệt với runtime đã xác nhận. |
| `BenchmarkArmResult` | `benchmarkId`, run/arm/test-case/pair IDs, `configurationId`, `profileId` nếu có, sample count, raw records hoặc reference, percentile và readiness. Arm `LMCACHE_OFF/LMCACHE_DEFAULT/LMCACHE_COST_AWARE`; tier lưu thuộc tính riêng. |

Khoá history decision là attempt, mở rộng bảng trace/read model đã có của Java khi cần query theo thời gian. Upsert late events theo source key và monotonic version của record, không ghi đè dữ liệu verified bằng suy đoán. Benchmark giữ artifacts và metadata kể cả khi telemetry realtime đã hết retention. UI dùng DTO từ Backend, với stage vắng vẫn giữ lý do và label rõ ràng. Outcome `served` theo attempt cần bằng chứng engine thực dùng external KV. Restore success chỉ xác nhận copy/settle theo mốc đã đo.
