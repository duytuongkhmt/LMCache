# Kết quả smoke test tương thích runtime LMCache MP

**Ma trận smoke tự động ST-001–012 vẫn ở trạng thái Not Run.** Các phép đo
canary bên dưới dùng checkout đích và workload riêng. Ma trận đầy đủ ở phần
sau giữ bằng chứng và trạng thái theo fixture gốc. [Runbook](smoke-test-plan.md)

## Canary xác minh checkout đích trước T003

Ngày 2026-12-23, chạy Ubuntu WSL2 từ `feat/tuongtd` tại
`fab5689bdcc985619412d92acedaf4250016cf58`. Working tree có thay đổi sẵn ở
spec, tài liệu và các file Cost-Aware từ phase trước. Lưu Git status và commit
trong từng run. MP PID 790 (L1) và 1341 (RESP) log thực thi
`/home/totuong/venvs/lmcache-cost-aware/bin/python` với Python 3.12.3.
`lmcache/__init__.py` và các mapping CUDA/C++/Redis từ `/proc` đều nằm
dưới `/mnt/d/Hangout/Master/Final/llm-cache/LMCache/lmcache`. Bản build
local dùng version override `0.0.0` và HTTP `/commit_id` trả null.
Identity dựa vào git HEAD, đường dẫn import và mapping của process.

Hai run dùng vLLM 0.29.0, V1 Model Runner, Qwen2.5-0.5B-Instruct revision
`7ae557604adf67be50417f59c2c2f167def9a775`, FP16, TP=1, RTX 5050, GPU
KV cap 268435456 byte, APC bật, block 16, chunk 64 và gRPC `lmcache_driven`.
MP HTTP dùng cổng 18110, vLLM dùng 18111, MP gRPC dùng 16560.
L1 là DRAM 256 MiB. Run RESP dùng Redis riêng ở 16384 với `skip_l1`.
Các tiến trình canary đã dừng sau khi thu dữ liệu.

| Phép quan sát baseline | Bằng chứng |
| --- | --- |
| L1 cold → warm | Cold có 257 token tính cục bộ và một Store hoàn tất. Sau reset APC, warm có 256 token external từ L1 và một Retrieve hoàn tất. |
| APC-only tiếp theo | 256 token GPU APC, 0 token external và counter Retrieve đứng ở 1. |
| RESP cold → warm | Redis PONG. Warm có 256 L2 hit tokens, 0 L1 hit tokens, một L2 load và một Retrieve hoàn tất. |
| Output và trạng thái sau request | Cả năm request 257 prompt tokens trả greedy token ID `16`. Snapshot sau mỗi request có 0 read-locked objects, 0 staging bytes và 0 prefetch jobs. |
| Bộ test baseline có sẵn | 77 pass trên WSL2 cho lookup metrics, L2/GPU throughput, attribution, APC-covered lookup và abandoned lookup. |

Artifact local ở `build/cost-aware-phase5/` gồm `runtime-summary.json`,
`l1.Ert387/`, `resp.c4uI8O/`, log build/bindings và
`baseline-pytest.log`. Đây là bằng chứng T001 và trạng thái tài nguyên sau
request thành công. Mixed runtime, replay full-hit, ownership theo reader
trong serving, transfer error và abort hai phía của consume vẫn chờ các ca
tương ứng. T028 vẫn cần hiệu chuẩn latency/overlap và mốc engine-ready.

## Ma trận fixture tự động ban đầu

### Thông tin cần điền khi chạy WSL2

| Mục | Đích | Quan sát thực tế hoặc artifact |
| --- | --- | --- |
| Checkout và build | LMCache `fef9a371`, editable từ checkout | Chưa có build WSL. Lưu `environment.json`, `provenance-*.json`, `pip-freeze.txt` và endpoint identity |
| Engine | vLLM `0.29.0`, V1, Model Runner V2 đề nghị | Not Run. Ghi runner thực tế từ `vllm-*.log`, gồm fallback nếu có |
| Phần cứng và ABI | Ubuntu 24.04 WSL2, RTX 5050 8 GB, CUDA Toolkit 13.0, Python 3.12 | Not Run. Ghi driver, torch CUDA build, CXX11 ABI, GPU capability, native extension paths và kernel probe |
| Model và hình học KV | Qwen2.5-0.5B-Instruct FP16, TP=1, full attention, block 16, chunk 64 mặc định | Not Run. Lưu `model-snapshot.txt`, `fixture.json`, KV group/rank từ `registration.json` |
| Backend | Một MP server, gRPC, L1 CPU và Redis RESP trong pha L2 | Not Run. Ghi Redis PING, endpoint, adapter, mode truyền và `skip_l1` cho pha Redis |
| Log và kết quả | Tách bốn pha runtime và pha báo cáo | Chưa có `summary.json`, raw scrapes, RPC snapshots hoặc runtime logs |

## Kết quả theo ca

Điền Actual behavior với giá trị thực, token/range, delta và lỗi đầu tiên nếu có. Gắn đường dẫn artifact đã lưu. Điền Pass khi bằng chứng đạt tiêu chí của [ma trận ca kiểm thử](smoke-test-plan.md#3-ma-trận-ca-kiểm-thử), Fail khi đã chạy và vi phạm tiêu chí, Not Run khi không thể chạy hoặc thiếu điều kiện quan sát cần thiết. `summary.json` là kết quả của các assertions tự động. Ghi riêng quyết định nghiệm thu khi còn mục thủ công chưa kiểm tra.

| Ca | Actual behavior | Required evidence cần gắn | Status |
| --- | --- | --- | --- |
| ST-001, vLLM độc lập | Chưa có output greedy đối chứng | `fixture.json`, `baseline/*.json`, startup log | Not Run |
| ST-002, MP và GPU registration | Chưa có registration, group/rank hoặc CUDA IPC runtime | `l1/registration.json`, `l1/identity.json`, logs hai tiến trình | Not Run |
| ST-003, external miss | Chưa có delta probe/hit/restore hoặc kết quả store sau miss | `l1/cold*.json`, MP/vLLM scrapes | Not Run |
| ST-004, L1 hit | Chưa xác minh nguồn L1 và output | `l1/l1-hit*.json`, MP/vLLM scrapes | Not Run |
| ST-005, L2 Redis hit | Chưa xác minh Redis GET, source delta, restore và staging cleanup | `l2/redis-*.json`, MP/vLLM scrapes, log RESP | Not Run |
| ST-006, partial hit | Chưa xác minh biên prefix đầu tiên và output | `l1/partial*.json`, MP/vLLM scrapes | Not Run |
| ST-007, APC overlap | Chưa đo APC và external bổ sung. Chưa có biên RPC | `apc/apc-range-rpc.json`, `apc/apc-overlap*.json`, MP/vLLM scrapes | Not Run |
| ST-008, full hit và token cuối | Chưa có biên `P`, restore, output hoặc trace replay | `l1/full-range-rpc.json`, `l1/full-hit*.json`, scrapes, trace nếu có | Not Run |
| ST-009, abort trước consume | Chưa thấy lookup ACK, job/read lock và cleanup | `l1/abort-unconsumed-rpc.json`, MP log | Not Run |
| ST-010, abort sau consume | Chưa quan sát lock ngay sau END_SESSION hoặc sau TTL | `l1/abort-consumed-rpc.json`, TTL, log/trace | Not Run |
| ST-011, đồng thời | Chưa quan sát hai reader và hai output | `l1/shared-rpc.json`, `l1/concurrent-*.json`, log | Not Run |
| ST-012, metrics | Chưa có metric thực xuất | `metric-inventory.json`, `metric-verification.json`, `summary.json`, raw scrapes | Not Run |

Ghi riêng các kiểm tra có giới hạn quan sát nếu runtime đã chạy.

| Kiểm tra bổ sung | Kết quả hiện tại | Bằng chứng cần có |
| --- | --- | --- |
| HTTP disconnect trước consume | Not Run | Thứ tự LOOKUP, disconnect, END_SESSION và không có status đã consume cho cùng request |
| HTTP disconnect sau consume | Not Run | Status đã consume trước disconnect, xác định có RETRIEVE hoặc FREE, snapshot khi kết thúc và sau TTL nếu còn khóa |
| Số token thực replay ở full hit | Not Run | Trace scheduler/runner của chính request. `request_prefill_kv_computed_tokens` phản ánh accounting của scheduler nên báo riêng |
| Refcount pin L2 theo object | Not Run | Event hoặc trace đối chiếu probe/pin và unlock theo object. `/status` của adapter RESP chưa cho refcount trực tiếp |
| Nhiều rank hoặc lỗi riêng một KV group | Not applicable | Profile ban đầu dùng TP=1 và group tự nhiên của model smoke |

## Research metrics

Phân loại ở thời điểm chuẩn bị dựa trên source và tài liệu version đích. `Not run` nghĩa là có nguồn ứng viên và chưa scrape/đo. Sau khi chạy, dùng `Available but semantics unverified` nếu thấy series nhưng chưa xác nhận scope và đơn vị bằng fixture hoặc trace. Dùng `Available and verified` sau khi xác minh cả series và ngữ nghĩa phù hợp. `Missing instrumentation` áp dụng khi metric hiện có chưa bao phủ mốc hoặc granularity yêu cầu. `Not applicable` áp dụng nếu nhánh hay tính năng không chạy. Để trống số đo tới khi có artifact. [Research metrics trong spec](../../specs/001-cost-aware-kv-reuse/spec.md#research-metrics), [vLLM 0.29.0 metrics](https://docs.vllm.ai/en/v0.29.0/usage/metrics/#general-metrics), [LMCache MP metrics](../source/mp/observability/metrics.rst).

| Research metric | Nguồn ứng viên và kiểm chứng cần làm | Phân loại hiện tại |
| --- | --- | --- |
| TTFT | Client đo ms từ gửi request tới SSE đầu có output token ID. `vllm:time_to_first_token_seconds` là histogram engine, nên giữ nguồn và mốc riêng. | Not run |
| End-to-End Latency | Client đo ms tới `[DONE]`. Đối chiếu độ phủ của `vllm:e2e_request_latency_seconds`, giữ scope engine riêng. | Not run |
| Prefill latency | `vllm:request_prefill_time_seconds` và timing theo request nếu trả. Xác minh elapsed của runner đích, đơn vị giây và ảnh hưởng của scheduling/preemption. | Not run |
| KV lookup latency | Xác minh `vllm:lmcache_mp_lookup_duration_seconds` qua scrape. Histogram này đo tới status và có thể chứa prefetch/poll. | Not run cho histogram downstream. Missing instrumentation cho lookup tới plan ứng viên theo request |
| KV load latency | `lmcache_mp_l2_load_throughput_*` và event `L2_LOAD_TASK_*` cho hoạt động L2. Throughput có đơn vị GB/s và không phải latency. Ghép thêm staging, queue và thời gian chồng lấp theo lượt. | Not run cho tín hiệu transfer L2. Missing instrumentation cho latency đầy đủ. Not applicable trong baseline hoặc L1-only |
| KV restore latency | `lmcache_mp_l0_l1_load_throughput_*`, `MP_RETRIEVE_START`, `MP_RETRIEVE_END`, log `Retrieved`. Xác minh restore MP và mốc KV sẵn dùng phía engine riêng. | Not run cho tín hiệu MP. Missing instrumentation cho mốc engine đầy đủ |
| Number of reused tokens | `vllm:prompt_tokens_by_source`, `vllm:prefix_cache_hits`, `vllm:external_prefix_cache_hits` và LMCache hit counters. Đối chiếu APC và external với restore, status và output. | Not run cho delta cô lập. Missing instrumentation để quy token thực dùng theo request qua mọi lỗi/retry |
| Number of recomputed tokens | `vllm:request_prefill_kv_computed_tokens` và source `computed` đếm token tính cục bộ theo accounting, gồm cold miss. | Not run cho token tính cục bộ. Missing instrumentation cho recompute quy riêng cho policy |
| Cost-Aware Load decisions | Baseline chưa có decision engine. Đếm lookup hit không thay cho quyết định. | Missing instrumentation |
| Cost-Aware Recompute decisions | Baseline chưa có decision engine. Cache miss hoặc skip sẵn có không thay cho quyết định. | Missing instrumentation |
| Cache hit ratio | MP có hit/requested theo full chunk và phân tier. vLLM có APC hit/query riêng. Đối chiếu với tỷ lệ trong spec dùng số token thực tái sử dụng chia số prompt token ngoài APC. | Not run cho các lookup ratio. Missing instrumentation cho actual reuse ratio tổng quát |
| Throughput | Có timestamps và token count phía client, `vllm:generation_tokens`, `vllm:request_success`. Cần workload và cửa sổ đo nhất quán để báo request/s và token/s. | Not run cho benchmark throughput |
| Estimated versus actual cost | Baseline chưa chạy estimator. | Not applicable |

Ca ST-012 tự động kiểm sự hiện diện của một tập metric family và bằng chứng attribution từ các ca cô lập. Bảng này ghi kết luận về semantics chi tiết sau khi kiểm tra raw scrapes, request records, log và trace. Nếu metric vắng, ghi rõ vì nhánh không chạy, chưa export, chưa có mẫu, hoặc thiếu instrumentation. Không điền `0` cho phép đo chưa thu được.
