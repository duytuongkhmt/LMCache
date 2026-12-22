# Kiến trúc đề xuất cho Adaptive Cost-Aware KV Cache

Kiến trúc dùng đường prefix MP đã truy vết trong [Kiến trúc hiện tại](as-is-analysis.md) và giữ hợp đồng được ghi tại [Hợp đồng dữ liệu](data-contracts.md). Các nút màu vàng và các dòng có chữ “đề xuất” mô tả vai trò thiết kế. Tên lớp/hàm Python hiện hữu được dẫn riêng tại [Điểm can thiệp](integration-points.md).

## Architecture Diagram

```mermaid
flowchart LR
    Client[Client]
    subgraph Engine["vLLM"]
        API[OpenAI API và tokenizer]
        Scheduler[Scheduler và GPU prefix cache APC]
        Runner[GPUModelRunner và paged KV tensors]
        VM[vLLM metrics và profiling]
        API --> Scheduler
        Scheduler --> Runner
        Runner --> Scheduler
        Scheduler --> API
        Scheduler -.-> VM
    end
    subgraph Adapter["LMCache integration trong process vLLM"]
        SC[LMCacheMPConnector và scheduler adapter]
        WC[LMCacheMPConnector và worker adapter]
    end
    subgraph Server["LMCache MP server"]
        RPC[gRPC worker service]
        Lookup[LookupModule và SessionManager]
        Transfer[LMCacheDrivenTransferModule]
        Storage[StorageManager]
        Prefetch[PrefetchController]
        L1[L1 managers]
        L2[L2 adapters và StoreController]
        Evict[Eviction controllers]
        Events[EventBus và metrics]
        RPC --> Lookup
        RPC --> Transfer
        Lookup --> Storage
        Transfer --> Storage
        Storage --> Prefetch
        Storage --> L1
        Prefetch --> L1
        Prefetch --> L2
        L1 <--> L2
        Evict --> L1
        Evict --> L2
        Prefetch -.-> Events
        Transfer -.-> Events
    end
    subgraph Proposed["LMCache Cost-Aware · đề xuất"]
        Profiler[Runtime Profiler]
        Estimator[Cost Estimator và Adaptive Cost Estimator]
        Reuse[Reuse Predictor]
        Retrieval[Retrieval Policy]
        Admission[Admission Policy]
        Placement[Placement Policy]
        Eviction[Eviction Policy]
        Profiler --> Estimator
        Profiler --> Reuse
        Estimator --> Retrieval
        Estimator --> Admission
        Estimator --> Placement
        Reuse --> Admission
        Reuse --> Eviction
    end
    Client <--> API
    Scheduler <--> SC
    Runner <--> WC
    SC <-->|lookup, status, free, end| RPC
    WC <-->|register, retrieve, store| RPC
    Runner <-->|GPU KV bytes qua IPC| Transfer
    VM -.-> Profiler
    Events -.-> Profiler
    Retrieval -.-> Lookup
    Retrieval -.-> Prefetch
    Admission -.-> Transfer
    Placement -.-> Storage
    Placement -.-> Prefetch
    Eviction -.-> Evict
    classDef proposed fill:#fff3cd,color:#292000,stroke:#9a7411
    class Profiler,Estimator,Reuse,Retrieval,Admission,Placement,Eviction proposed
```

Nguồn đường hiện tại gồm [server assembly](../../lmcache/v1/multiprocess/server.py), [connector](../../lmcache/integration/vllm/lmcache_mp_connector.py), [transfer](../../lmcache/v1/multiprocess/modules/lmcache_driven_transfer.py) và [storage](../../lmcache/v1/distributed/storage_manager.py). Đường nét đứt vào module hiện tại biểu diễn tương tác policy đề xuất hoặc luồng telemetry như được ghi trên từng nút.

## Sequence Diagram

```mermaid
sequenceDiagram
    participant U as Client
    participant API as vLLM API và tokenizer
    participant S as vLLM Scheduler và APC
    participant C as LMCache connector phía scheduler
    participant L as LMCache LookupModule
    participant P as LMCache StorageManager và PrefetchController
    participant X as LMCache Cost-Aware đề xuất
    participant W as vLLM GPU runner
    participant K as LMCache connector phía worker
    participant T as LMCache server transfer
    U->>API: POST /v1/completions với prompt
    API->>API: Render, tokenize, tạo EngineCoreRequest
    API->>S: Đưa request vào hàng đợi
    S->>S: get_computed_blocks, lấy local hit A
    S->>C: get_num_new_matched_tokens(request, A)
    C->>L: Lookup với range token và metadata
    opt Retrieval Policy trước prefetch, khi bật
        L->>X: Đánh giá chi phí theo request và snapshot
        X-->>L: Load hoặc Recompute toàn lượt
    end
    alt Chính sách từ chối sớm
        L->>L: Đăng ký empty job
    else Tiếp tục lookup
        L->>P: submit_prefetch_task
    end
    L-->>C: Lookup ACK
    par Prefetch khi có task
        P->>P: Giữ L1 resident, probe và pin L2
        opt Retrieval Policy sau probe, khi bật
            P->>X: Đánh giá tier, bytes và prefix khả dụng
            X-->>P: Chọn biên prefix và nguồn hợp lệ
        end
        P->>P: Trả lock dư, load L2 vào L1 theo plan
    and Poll status sau ACK
        loop Poll theo LookupState
            C->>L: QueryPrefetchStatus(request_id)
            L->>P: Đọc trạng thái hoặc kết quả prefetch
            L-->>C: Pending, miss hoặc biên H theo token
        end
    end
    C-->>S: Số external tokens E và async flag
    alt E lớn hơn 0
        S->>S: Allocate GPU slots và WAITING_FOR_REMOTE_KVS
        S->>C: update_state_after_alloc và build_connector_meta
        C-->>S: Retrieve metadata và block IDs
        S->>W: SchedulerOutput với metadata
        W->>K: bind_connector_metadata và start_load_kv
        K->>T: RETRIEVE cho range đã được chấp nhận
        T->>P: Đọc object đang được giữ ở L1
        T->>W: Copy vào GPU, bỏ ghi phần APC
        T->>P: Kết thúc read theo owner sau copy
        T-->>K: Completion event và trạng thái
        K-->>W: finished_recving và invalid blocks nếu có
        W-->>S: KVConnectorOutput
        S->>S: Cập nhật tiến độ, xử lý lỗi hoặc lên lịch prefill tiếp
    else Không có external tokens
        S->>S: Lên lịch từ prefix local A và cấp GPU slots
        S->>C: update_state_after_alloc
    end
    S->>W: Prefill phần còn thiếu theo token budget
    W->>W: Forward và ghi K/V mới vào paged GPU cache
    opt Step tạo được KV đủ điều kiện offload
        W->>K: wait_for_save sau forward
        K->>T: STORE với source block IDs và IPC event
        opt Admission Policy trước reserve, khi bật
            T->>X: Đánh giá giá trị reuse và chi phí ghi
            X-->>T: Store hoặc Skip theo chunk
        end
        T->>P: Reserve, copy và commit các object được chọn
        T-->>K: Completion event và trạng thái store
    end
    W-->>S: Token đầu hoặc kết quả step
    S-->>API: EngineCoreOutputs khi có token đầu
    API-->>U: SSE delta đầu tiên nếu streaming
    loop Decode tới điều kiện dừng
        S->>W: Schedule token kế
        W-->>S: Token đã sample
        S-->>API: EngineCoreOutputs
        API-->>U: SSE delta nếu streaming
    end
    S->>C: request_finished
    C->>L: EndSession theo vòng đời request và store
    API-->>U: Kết thúc SSE hoặc trả JSON đã gom
```

Sequence rút gọn đường thành công của một request. `FREE_LOOKUP_LOCKS`, preemption, timeout và unfull tails có vòng đời riêng đã nêu trong [Kiến trúc hiện tại](as-is-analysis.md) và [Điểm can thiệp](integration-points.md). Store được gửi sau forward khi step tạo đủ dữ liệu; việc commit hoặc đẩy L2 có thể chạy đồng thời với sampling, decode và các request khác. Các mốc gọi được đối chiếu với [vLLM scheduler](https://github.com/vllm-project/vllm/blob/v0.25.1/vllm/v1/core/sched/scheduler.py), [vLLM worker lifecycle](https://github.com/vllm-project/vllm/blob/v0.25.1/vllm/v1/worker/kv_connector_model_runner_mixin.py) và [LMCache connector](../../lmcache/integration/vllm/lmcache_mp_connector.py).

## Hợp đồng nội bộ cần thiết kế

| Dữ liệu đề xuất | Nội dung và đơn vị | Lúc tạo và mục đích |
| --- | --- | --- |
| Context quyết định | ID tương quan và lần lookup/transfer, model/layout/device ở mức LMCache, kích thước chunk/group, local hit nếu có, request range, snapshot version và tuổi tính bằng ms. | Tạo bên LMCache theo dữ liệu đã có. Dùng `request_id` cho trace, với scope server/worker khi cần. Nếu cần attempt mới thì quản lý nội bộ trước; key persisted và proto hiện tại vẫn phục vụ đường prefix. |
| Candidate sau probe | Biên khả dụng tối đa theo token, bitmap và owners theo group/rank/tier, số bytes logic hoặc ước lượng bytes thực, nguồn adapter và tải I/O hiện quan sát được. | Tái sử dụng `GroupedObjectKeys`, locked maps và `PrefetchPlan` khi chọn; dùng `PrefetchResult` để ghi outcome. Chỉ controller sở hữu và nhả lock. |
| Snapshot profile | Latency theo ms, throughput theo bytes/s hoặc GB/s ghi rõ hệ số, GPU busy theo % và khoảng lấy mẫu, độ sâu queue theo request/task, reuse probability theo horizon thời gian, số mẫu và nguồn. | Thu nền và công bố snapshot nhất quán. Tránh dùng timestamp giữa các process/host như cùng một clock domain. So latency theo đồng hồ monotonic tại nguồn hoặc theo trace đã tương quan. |
| Kết quả quyết định | Hành động, reason, biên đã chọn và tier, cost của từng lựa chọn hợp lệ, nguồn/tuổi các ước lượng, độ trễ ra quyết định, outcome sau commit/retrieve. | Nội bộ LMCache và telemetry khi bật. Theo dõi counts theo action/reason ở cardinality thấp. Retention, Store và Retrieve có outcome riêng. |

## Mô hình chi phí và thứ tự triển khai

Với một biên ứng viên `H`, so phần prefill tiết kiệm được giữa chạy với `A` và chạy với prefix đã phục vụ, kể cả quy tắc phải replay token cuối. Ước lượng từ mẫu cùng batch/context/model, vì chi phí theo token thay đổi theo chiều dài attention và batching. So với thời gian tăng thêm trên đường tới token đầu gồm lookup còn lại, queue L2, I/O L2→L1, queue/copy L1→GPU, đồng bộ và chi phí policy. Tính phần các stage có thể chồng lấp từ trace. Ở hook sau probe, thời gian probe đã phát sinh là chi phí chìm của quyết định hiện tại, nhưng vẫn tính vào TTFT khi đánh giá tính năng. Các đại lượng đem so ở đây đều theo ms.

Với Store, so lợi ích kỳ vọng trong thời gian lưu giữ với copy, ghi và chi phí cơ hội của dung lượng. Nếu mục tiêu là latency, quy đổi lợi ích/chi phí sang ms theo workload hoặc dùng dung lượng, byte I/O và queue pressure làm ràng buộc tách biệt. Nếu mục tiêu là tiền, cần đơn giá GPU/storage/network theo môi trường và phạm vi tính rõ. Predictor cần nhận biết giá trị của các chunk đầu prefix. Khi tín hiệu mới quá ít hoặc bị cũ, dùng profile tĩnh đã đo hoặc baseline. Cập nhật theo cửa sổ thời gian với ngưỡng ổn định để quyết định không dao động theo một mẫu; giữ lựa chọn ổn định trong mỗi lookup.

| Giai đoạn | Lựa chọn và phương án đã xem xét | Hợp đồng và bằng chứng cần kiểm tra |
| --- | --- | --- |
| 1. Shadow và pilot Load/Recompute | Dùng hook hiện có trước prefetch. Thu profile nền và ghi quyết định giả lập trước; sau đó mới áp dụng all-or-nothing. So với lọc muộn, vị trí này tiết kiệm cả probe/copy/locks khi từ chối, đổi lại chỉ dùng upper bound và model prior. | `KVLoadPolicy.should_load`, ACK/status và hint APC hiện có. Đối chiếu `test_lookup_load_policy.py` và `test_apc_covered_lookup.py`; chạy ca miss, L1/L2, thiếu hint và workload thay đổi. [Load policy tests](../../tests/v1/multiprocess/modules/test_lookup_load_policy.py), [APC tests](../../tests/v1/multiprocess/modules/test_apc_covered_lookup.py) |
| 2. Retrieval có hit-aware prefix | Chọn tại `PrefetchPolicy.plan_load` trước L2 I/O khi cần tier/bytes. Phương án cắt tại status quan sát hit thực nhưng đã chịu L2 I/O và có cleanup riêng. Bắt đầu với 1 server/full attention, bổ sung SWA, unfull chunk, eager, nhiều server và engine-driven qua validation. | Giữ scalar tuyệt đối, prefix và owner/count, tránh retry nới biên. Đối chiếu test hybrid retention, abandoned lookup và unfull chunk. [Hybrid test](../../tests/v1/multiprocess/modules/test_lookup_hybrid_prefix_retention.py), [Abort test](../../tests/v1/multiprocess/modules/test_abandoned_lookup.py), [Unfull test](../../tests/integration/vllm/test_mp_connector_unfull_chunk.py) |
| 3. Admission rồi placement/eviction | Bắt đầu chặn trước GPU→L1 để đo lượng copy tránh được; so với L2-only skip qua `StorePolicy`. Mở rộng placement và eviction sau khi predictor có dữ liệu đủ để đánh giá reuse và dung lượng. | Giữ completion đúng để trả pin, giữ L1 staging và owner, kiểm chứng partial mask theo group/rank, lỗi write/partial completion, eviction dưới lock và quota. Kiểm tra store sau decline để định lượng ghi lại. [Store](../../lmcache/v1/multiprocess/modules/lmcache_driven_transfer.py), [write policy](../../lmcache/v1/distributed/storage_controllers/write_policy.py), [eviction](../../lmcache/v1/distributed/storage_controllers/eviction_controller.py) |

Mỗi tính năng mới cần bật/tắt độc lập và mặc định tắt, theo [constitution](../../.specify/memory/constitution.md). Đường tắt trả về baseline đã có, kể cả việc bỏ qua thu thập riêng của policy. Thu nền và đọc snapshot trong hot path giúp giữ chi phí đánh giá hữu hạn. Cần chốt ngân sách trước khi triển khai, ví dụ mục tiêu nghiên cứu ban đầu **overhead quyết định p99 ≤ 0,5 ms/lượt và chi phí thu tín hiệu ≤ 1% throughput ở no-op/shadow**. Đây là ngưỡng đề xuất để kiểm chứng, chưa phải kết quả. Thay đổi vLLM core, chữ ký hoặc wire semantics cần phê duyệt theo constitution và nằm ngoài hai pilot giữ scalar trên.

## Kế hoạch kiểm chứng

1. Ghi software pin và connector module path, model/revision/dtype, TP/DCP, GPU/driver, L1 size/backend, L2 adapter, block/chunk size, APC và transfer mode. Chạy baseline tắt, shadow và bật với cùng seed, lịch gửi và trạng thái khởi tạo cache. Dùng workload gồm cold miss, L1 hit, L2 hit, APC overlap, shared prefix có tỷ lệ reuse thay đổi, request length/concurrency khác nhau và chuyển pha tải. [Engine benchmark](../design/cli/commands/bench/engine_bench/bench-engine.md)
2. Đo TTFT và E2E p50/p95/p99, TPOT, throughput, token thực tính, lượng byte hai chiều GPU↔L1/L1↔L2, số store/retrieve, occupancy/eviction, queue wait, lỗi và overhead policy/sampling. Ghi rõ histogram từ profiler hay từ client. Để kiểm chứng lợi ích reuse, dùng cùng replay qua baseline và policy, tách startup, warm-up và steady state.
3. Theo test-first sau khi chốt hợp đồng. Unit test kiểm tra cap/no-op, snapshot stale và lựa chọn nguồn. Integration test kiểm tra output model với greedy sampling, range được retrieve, người sở hữu lock, aborted lookup trước/sau query, APC shrink, hết bộ nhớ, L2 lỗi, multi-server min, unfull và hybrid trước khi mở rộng phạm vi. So hành vi tắt ở cùng config và input. Dùng [chuẩn kiểm thử](../coding_standards.md) và những test hiện có làm điểm xuất phát.

Các kết luận trên là phân tích source tĩnh. Compatibility của môi trường triển khai, profiling GPU, độ tin cậy của tín hiệu và lợi ích hiệu năng cần xác nhận bằng thực nghiệm.
