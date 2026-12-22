# Smoke test tương thích runtime LMCache MP

Mục tiêu là xác nhận baseline của [Cost-Aware External KV Cache Reuse](../../specs/001-cost-aware-kv-reuse/spec.md) trước khi thiết kế tính năng. Chạy LMCache `fef9a37198774da752a54878ca817af5877ecf53` với vLLM `0.29.0`, Ubuntu 24.04 WSL2, RTX 5050 8 GB, CUDA 13.0 và Python 3.12 trong virtual environment riêng. Dùng một MP server, gRPC, transfer `lmcache_driven`, L1 DRAM và L2 Redis qua RESP. Cấu hình inference ban đầu là vLLM V1, Model Runner V2, TP=1, full attention, block 16 token và chunk đầy đủ 64 token. Lưu cấu hình runner thực tế từ startup log, kể cả khi engine fallback. [Constitution](../../.specify/memory/constitution.md), [Phân tích hiện trạng](as-is-analysis.md), [Hợp đồng dữ liệu](data-contracts.md), [Điểm tích hợp](integration-points.md), [Kiến trúc](architecture.md), [vLLM 0.29.0](https://github.com/vllm-project/vllm/releases/tag/v0.29.0).

Model smoke mặc định là `Qwen/Qwen2.5-0.5B-Instruct`, FP16, max context 512, greedy, 4 token output. Dùng cùng snapshot model/tokenizer trong mọi pha và lưu revision snapshot. Kết quả chỉ áp dụng cho cấu hình đã chạy. Đánh giá hiệu năng trên model khác cần benchmark riêng. [Model card](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct).

## 1. Chuẩn bị WSL2 và cài từ checkout

Trong PowerShell trên Windows, xác minh distro và driver.

```powershell
wsl --list --verbose
nvidia-smi
```

Trong Ubuntu 24.04, dùng cùng checkout chứa tài liệu và scripts này. Để build ổn định và giảm I/O qua NTFS, có thể đặt bản checkout trong filesystem Linux và chép thư mục smoke vào đó. Có thể dùng fork cá nhân để lấy đúng commit. Xác minh commit trước khi cài và giữ thay đổi source, native build config và dependency của checkout ở trạng thái sạch. Dùng driver NVIDIA phía Windows và CUDA Toolkit 13.0 phía WSL. [NVIDIA CUDA on WSL](https://docs.nvidia.com/cuda/wsl-user-guide/index.html).

```bash
git status --short
git rev-parse HEAD
uname -r
cat /etc/os-release
df -h /dev/shm
nvidia-smi
nvcc --version

sudo apt-get update
sudo apt-get install build-essential python3.12-venv redis-server redis-tools curl
export SMOKE_ARTIFACTS="$(mktemp -d)"
python3.12 -m venv "$SMOKE_ARTIFACTS/venv"
export SMOKE_PYTHON="$SMOKE_ARTIFACTS/venv/bin/python"
export VLLM_USE_V2_MODEL_RUNNER=1
"$SMOKE_PYTHON" -m pip install --upgrade pip
"$SMOKE_PYTHON" -m pip install 'vllm==0.29.0'
"$SMOKE_PYTHON" -m pip install -r requirements/build.txt
"$SMOKE_PYTHON" -c 'import torch; print("torch==" + torch.__version__)' > "$SMOKE_ARTIFACTS/torch-constraint.txt"
export ENABLE_CXX11_ABI="$("$SMOKE_PYTHON" -c 'import torch; print(int(torch.compiled_with_cxx11_abi()))')"
TORCH_CUDA_ARCH_LIST=12.0 MAX_JOBS=2 NVCC_THREADS=1 \
  "$SMOKE_PYTHON" -m pip install -e . --no-build-isolation \
  -c "$SMOKE_ARTIFACTS/torch-constraint.txt"
"$SMOKE_PYTHON" -m pip check
"$SMOKE_PYTHON" -m pip freeze > "$SMOKE_ARTIFACTS/pip-freeze.txt"
```

Nếu `nvcc` chưa ở PATH, thêm `bin` của CUDA Toolkit 13.0 đang dùng và đặt `CUDA_HOME` theo nơi cài toolkit. Nếu build báo lỗi version discovery do shallow clone hoặc tag thiếu, dùng tag phù hợp hoặc chạy lại đúng lệnh editable ở trên với `SETUPTOOLS_SCM_PRETEND_VERSION_FOR_LMCACHE=0.0.0` chỉ trong build local và ghi lựa chọn đó vào kết quả. Version metadata có thể khác release khi cài editable. Nếu import báo thiếu gRPC stubs, chạy `"$SMOKE_PYTHON" lmcache/v1/transport/grpc/_proto_gen/_generate.py` sau khi cài build requirements. Các lệnh dùng interpreter riêng và không gỡ package trong môi trường Python đang hoạt động. [Build requirements](../../requirements/build.txt), [setup.py](../../setup.py#L64), [Build CUDA](../../setup_extensions/build_profiles/cuda.py), [Sinh gRPC bindings](../../lmcache/v1/transport/grpc/_proto_gen/_generate.py).

Pin model snapshot với CLI `hf` của venv. Lưu đường dẫn thực do CLI trả về, bao gồm thư mục `snapshots/<commit>`.

```bash
"$SMOKE_ARTIFACTS/venv/bin/hf" download Qwen/Qwen2.5-0.5B-Instruct
export SMOKE_MODEL='<đường dẫn snapshot mà hf in ra>'
printf '%s\n' "$SMOKE_MODEL" > "$SMOKE_ARTIFACTS/model-snapshot.txt"
printf '%s\n' "$SMOKE_ARTIFACTS"
```

Mọi terminal sau dùng cùng repo và các biến `SMOKE_ARTIFACTS`, `SMOKE_PYTHON`, `SMOKE_MODEL`, `VLLM_USE_V2_MODEL_RUNNER`. Cùng chỉnh các biến port nếu cần tránh cổng đang dùng. Mặc định là `SMOKE_REDIS_PORT=16379`, `SMOKE_MP_PORT=6555`, `SMOKE_MP_HTTP_PORT=8080`, `SMOKE_VLLM_PORT=8000`, `SMOKE_L1_GB=1`, `SMOKE_GPU_UTIL=0.65`, `SMOKE_READ_TTL=30`, `SMOKE_CHUNK_SIZE=64`. Không có client khác dùng các service smoke khi đo deltas.

## 2. Khởi động và chạy các pha

Trong terminal Redis dành riêng, chạy `redis` foreground, bind loopback, dữ liệu nằm trong thư mục riêng của run. Nếu cổng bận, chọn một cổng trống cho toàn bộ run. Không cần flush Redis.

```bash
set -o pipefail
bash scripts/cost-aware/start_runtime.sh redis 2>&1 | tee "$SMOKE_ARTIFACTS/redis.log"
```

Trong terminal điều khiển, lấy preflight, CLI help thực tế và Redis PING. Preflight kiểm tra Git và đường dẫn import bằng chính interpreter dùng để khởi động, xác định class do `KVConnectorFactory` resolve, import native/CUDA/Redis extensions, chạy một PyTorch CUDA kernel, lưu CXX11 ABI, GPU, driver, toolkit và vLLM version. Việc cả hai tiến trình dùng cùng revision được kiểm bằng `provenance-*.json`, `/commit_id` nếu có, và `/version` của vLLM. Registration và transfer trong các ca bên dưới mới xác minh đường CUDA IPC qua hai tiến trình. [Script preflight](../../scripts/cost-aware/check_environment.sh), [MP version endpoints](../../lmcache/v1/multiprocess/http_apis/info_api.py#L74), [vLLM connector factory](https://docs.vllm.ai/en/v0.29.0/api/vllm/distributed/kv_transfer/kv_connector/factory/).

```bash
set -o pipefail
bash scripts/cost-aware/check_environment.sh | tee "$SMOKE_ARTIFACTS/environment.json"
"$SMOKE_PYTHON" -I -c 'from lmcache.cli.main import main; main()' server --help > "$SMOKE_ARTIFACTS/lmcache-server-help.txt"
"$SMOKE_PYTHON" -I -c 'from vllm.entrypoints.cli.main import main; main()' serve --help > "$SMOKE_ARTIFACTS/vllm-serve-help.txt"
redis-cli -p "${SMOKE_REDIS_PORT:-16379}" PING
```

Mỗi dòng `start_runtime.sh` dưới đây là service foreground. Chạy mỗi service trên một terminal, lưu log, đợi endpoint sẵn sàng rồi chạy runner từ terminal điều khiển. Dừng bằng Ctrl-C trước khi chuyển pha theo bảng. Đợi vLLM nhả VRAM trước khi khởi động vLLM kế tiếp. Các pha dùng cùng thư mục artifact. Nếu cần chạy lại, dùng thư mục artifact mới và chạy lại từ baseline để giữ bằng chứng cũ.

| Pha | Tiến trình MP | Tiến trình vLLM | Điều kiện chuyển pha |
| --- | --- | --- | --- |
| `baseline` | Chưa cần | `start_runtime.sh baseline` | Có `fixture.json`, dừng vLLM. |
| `l1` | `start_runtime.sh mp-l1` | `start_runtime.sh l1` | Giữ MP L1 và dữ liệu đã warm. Dừng vLLM. Kiểm tra `/status` xem worker cũ đã unregister trước khi dùng worker APC mới. |
| `apc` | Giữ đúng MP của `l1` | `start_runtime.sh apc` | Sau pha này, dừng cả vLLM và MP L1. |
| `l2` | `start_runtime.sh mp-l2` | `start_runtime.sh l2` | Giữ Redis riêng của run. Dừng dịch vụ sau khi đã lấy bằng chứng. |
| `report` | Không cần | Không cần | Tổng hợp từ các artifact lưu trên đĩa. |

Ví dụ lệnh với pha `l1`. Thay `l1` và `mp-l1` bằng mode tương ứng ở bảng khi chuyển pha.

```bash
# Terminal MP
set -o pipefail
bash scripts/cost-aware/start_runtime.sh mp-l1 2>&1 | tee "$SMOKE_ARTIFACTS/mp-l1.log"

# Terminal vLLM
set -o pipefail
bash scripts/cost-aware/start_runtime.sh l1 2>&1 | tee "$SMOKE_ARTIFACTS/vllm-l1.log"

# Terminal điều khiển
curl -fsS "http://127.0.0.1:${SMOKE_MP_HTTP_PORT:-8080}/healthcheck"
curl -fsS "http://127.0.0.1:${SMOKE_VLLM_PORT:-8000}/v1/models"
"$SMOKE_PYTHON" -I scripts/cost-aware/run_smoke_tests.py l1
```

Chạy `"$SMOKE_PYTHON" -I scripts/cost-aware/run_smoke_tests.py report` sau 4 pha. Exit `0` khi mọi ca trong pha đạt, `1` khi có Fail, `2` khi có Not Run. Runner lưu từng ca nên vẫn đọc được kết quả khi một ca thất bại. Với `ST-010`, xem riêng bằng chứng trước và sau TTL rồi tiếp tục các pha độc lập nếu server đã về trạng thái nghỉ. Kiểm tra các log startup để ghi runner thực tế và transport/registration errors. Runner đọc hai endpoint `/metrics` trong từng pha khi áp dụng, cùng `/status` của MP. [Startup helper](../../scripts/cost-aware/start_runtime.sh), [Runner](../../scripts/cost-aware/run_smoke_tests.py), [vLLM CLI](https://docs.vllm.ai/en/v0.29.0/cli/serve/), [Runner env](https://docs.vllm.ai/en/v0.29.0/configuration/env_vars/).

Nếu worker L1 cũ còn trong `/status` sau khi vLLM dừng, chờ unregister hoặc stale worker reap rồi xác nhận chỉ có registration của worker APC trước khi chạy pha `apc`. Timeout reap mặc định là 120 giây cho worker đã heartbeat. [Worker reap](../../lmcache/v1/multiprocess/modules/lmcache_driven_transfer.py#L607), [Worker timeouts](../../lmcache/v1/multiprocess/config.py#L602).

MP L2 dùng `--l2-adapter '{"type":"resp","host":"127.0.0.1","port":16379}'`, `--l2-store-policy skip_l1`, `--l2-prefetch-policy skip_l1`. Store policy cho phép L1 nhả bản resident sau khi persist thành công. Prefetch policy dùng staging L1 cho dữ liệu L2. Connector được cấu hình bằng `kv_connector_module_path=lmcache.integration.vllm.lmcache_mp_connector`, `kv_role=kv_both`, `lmcache.mp.host`, `lmcache.mp.port`. APC tắt trong `baseline`, `l1` và `l2`. Eager prefetch, unfull chunk và store decode tắt ở mọi pha MP. Chạy cả hai tiến trình trong cùng distro WSL để dùng chung `/dev/shm` theo cấu hình IPC mặc định. Ghi lỗi CUDA IPC riêng nếu kernel CUDA đơn lẻ qua preflight mà registration hoặc restore thất bại. [MP CLI config](../../lmcache/v1/multiprocess/config.py#L439), [L1/L2 CLI](../../lmcache/v1/distributed/config.py#L1077), [RESP adapter](../source/mp/l2_storage/resp.rst), [Connector options](../../lmcache/integration/vllm/lmcache_mp_connector.py#L645), [CUDA IPC deployment](../source/mp/deployment.rst#L63).

## 3. Ma trận ca kiểm thử

`C` là chunk size, mặc định 64. `warm` có `2C+1` token, `full` là prefix dài `2C`, `partial` khác `warm` ngay tại vị trí `C` (đếm từ 0), và `prime` có `C+1` token. Pha baseline tạo `fixture.json`. Các pha sau phát chính xác token ID và dùng salt theo kịch bản. Bảng kết quả có cột Actual behavior và Pass/Fail/Not Run cho từng ca. [Kết quả smoke test](smoke-test-results.md).

| Ca | Preconditions | Setup và lệnh | Expected behavior | Required evidence |
| --- | --- | --- | --- | --- |
| ST-001, vLLM độc lập | Preflight hợp lệ, vLLM sẵn sàng | `baseline` với cả bốn prompt | Bốn SSE stream hoàn tất, mỗi prompt trả 4 token ID reference và usage đúng | `baseline/*.json`, `fixture.json`, log startup không bật connector |
| ST-002, MP và GPU registration | Hai tiến trình chung revision, một GPU và TP=1 | `l1`, đọc `/status` sau khi vLLM sẵn sàng | MP khỏe, một GPU context, `world_size=1`, KV group có shape/dtype phù hợp, chunk `C` | `l1/registration.json`, hai startup manifests, log runner/registration/gRPC |
| ST-003, external miss | ST-002 đạt, salt mới, APC tắt | `l1`, request `cold` với `warm` | Probe `2C`, L1/L2 hit và restore đều 0, output trùng reference. Store đủ để warm cho ca sau | `cold*.json`, scrapes trước/sau, `cold-after-store.json` |
| ST-004, L1 hit | ST-003 đã store, cùng MP L1 | `l1`, request `l1-hit`, cùng prompt/salt | Hit L1 `2C`, hit L2/APC 0, external `2C`, một restore, output trùng | `l1-hit*.json` và scrapes. Xác nhận không có L2 adapter |
| ST-005, L2 Redis hit | Redis riêng PONG, MP có một adapter RESP, APC tắt | `l2`, seed vào Redis, đợi L1 sạch, gọi lại cùng prompt/salt | Hit L2 `2C`, hit L1/APC 0, Redis có GET payload, restore thành công, staging và read lock về 0 | `redis-placement.json`, `redis-commandstats.json`, `redis-hit*.json`, `redis-after.json`, MP log khởi tạo RESP |
| ST-006, partial hit | ST-004 đã warm `warm`, APC tắt | `l1`, request `partial` với cùng salt | Hit liên tục đến `C`, external và L1 `C`, restore đúng prefix và output trùng baseline của prompt biến thể | `partial*.json`, hit/query deltas và scrapes |
| ST-007, APC overlap | MP L1 từ pha `l1` còn chạy. vLLM mới bật APC | `apc`, prime `C+1`, RPC probe từ `C`, HTTP `warm` | RPC trả biên tuyệt đối `2C`. HTTP hit GPU APC `C`, L1 `C`, external thêm `C`, một restore, output trùng | `apc-range-rpc.json`, `apc-overlap*.json`, vLLM/MP counters và log |
| ST-008, full hit và token cuối | Hai full chunk của `warm` đã nằm ở L1, APC tắt | `l1`, RPC probe `full`, rồi gọi HTTP chính prompt `full` | Status bằng `P=2C`, connector đường full attention có thể báo `P` external, restore thành công và vẫn sinh đúng 4 token | `full-range-rpc.json`, `full-hit*.json`, connector log. Xem ghi chú replay bên dưới |
| ST-009, abort trước consume | L1 warm, server rảnh | `l1`, LOOKUP ACK rồi END_SESSION, không gọi QUERY/FREE | Snapshot trước hủy có job và read lock. Job, session và read lock được dọn ngay | `abort-unconsumed-rpc.json`, dấu vết gRPC/MP |
| ST-010, abort sau consume | L1 warm, server rảnh | `l1`, LOOKUP ACK → QUERY thành công → END_SESSION. Thử đúng ca không RETRIEVE và không FREE | Ghi lock ngay sau END_SESSION. Nếu còn lock, đánh Fail cho tiêu chí cleanup ngay và quan sát riêng TTL. Giữ bằng chứng cho cả hai thời điểm | `abort-consumed-rpc.json`, log, TTL đang dùng. Một HTTP disconnect riêng cần dấu vết đúng phase để kết luận |
| ST-011, đồng thời cùng prefix | L1 warm, server rảnh | `l1`, giữ A và B trên cùng key qua RPC, giải phóng A rồi B. Sau đó gửi đồng thời hai HTTP request | A không tháo lock của B. Sau B về mức ban đầu. Hai request đều reuse L1 và trả output trùng reference | `shared-rpc.json`, `concurrent-*.json`, scrapes, log request/cleanup |
| ST-012, metrics | Đã có các pha baseline, L1, L2, APC | `report`, đọc inventory và đối chiếu dòng research metrics trong kết quả | Có metric family và delta của các tín hiệu được assert. Các metric chưa đủ semantics, thiếu mốc hoặc ngoài baseline có nhãn tương ứng | `metric-inventory.json`, `metric-verification.json`, `summary.json`, raw vLLM/MP scrapes |

## 4. Đối chiếu ranh giới và vòng đời

- **Boundary và restore.** `LookupModule._consume_prefetch_result` ghi nhận prefix theo các KV row thực sự giữ được và trả status theo biên token tuyệt đối. Dùng `get_num_new_matched_tokens` của connector để đối chiếu lượng external bổ sung sau APC. L1/L2 hit counters đo prefix mà lookup công bố. Runner ghép hit với GPU retrieve completions, số KV object đã load theo group/rank và output. `request_prefill_kv_computed_tokens` của vLLM được lấy làm thống kê accounting của lần lập lịch prefill đầu. Với full async hit, `Scheduler._update_waiting_for_remote_kv` lùi một token cho bước sampling. Runner xác nhận hành vi quan sát được từ boundary, restore và output. Số token replay thực thi trên GPU cần trace riêng. [Lookup](../../lmcache/v1/multiprocess/modules/lookup.py#L958), [Connector](../../lmcache/integration/vllm/lmcache_mp_connector.py#L1682), [GPU restore completion](../../lmcache/v1/multiprocess/modules/lmcache_driven_transfer.py#L231), [Retrieve object counter](../../lmcache/v1/mp_observability/subscribers/metrics/engine.py#L52), [vLLM Scheduler](https://docs.vllm.ai/en/v0.29.0/api/vllm/v1/core/sched/scheduler/#vllm.v1.core.sched.scheduler.Scheduler._update_waiting_for_remote_kv).
- **KV group và rank.** Trong `registration.json`, đối chiếu `registered_gpu_ids`, `cache_context_meta[*].world_size`, `kernel_groups[*]` với log worker và TP=1. Ghi `engine_group_idx`, `object_group_idx`, dtype, block size và layout đang phục vụ. Smoke này kiểm tra group thực đăng ký của model nhỏ ở một rank. Ca nhiều rank hoặc một group bị thiếu cần cấu hình riêng để kiểm chứng. [Registration](../../lmcache/v1/multiprocess/modules/lmcache_driven_transfer.py#L678), [Group report](../../lmcache/v1/platform/base/cache_context.py#L539).
- **Read lock, pin và transport.** Dùng RPC snapshots và `/status` để xác nhận đường job → session → FREE hoặc retrieve hoàn tất. `read_locked_count` là số object có read lock, không phải tổng số reader. Ca đồng thời xác nhận bằng thứ tự hai lần FREE. Với Redis, `NativeConnectorL2Adapter` giữ refcount pin trong tiến trình MP và `submit_unlock` giảm refcount. Redis `CMDSTAT GET`, counter L2 và staging về 0 chứng minh đường I/O và staging. Trạng thái công khai chưa xuất refcount pin RESP trực tiếp. Ghi “Not Run” cho kiểm tra refcount pin trực tiếp khi log/trace hiện có không đủ. Kiểm tra log hai phía cho registration thất bại, lỗi gRPC, retrieve failure và timeout. [FREE](../../lmcache/v1/multiprocess/modules/lookup.py#L684), [L1 status](../../lmcache/v1/distributed/l1_manager/base.py#L1156), [Native RESP pin](../../lmcache/v1/distributed/l2_adapters/native_connector_l2_adapter.py#L280), [Redis GET](../../csrc/storage_backends/redis/connector.cpp#L248).
- **Abort.** `LookupModule._release_unconsumed_lookup` dọn job chưa được consume. Sau consume, cleanup bình thường thuộc retrieve hoặc FREE. `END_SESSION` thô bỏ hai đường này để xác định baseline trong trường hợp thiếu thông báo. Một lock chỉ biến mất sau TTL vẫn là kết quả Fail của tiêu chí cleanup ngay trong ST-010. Điều đó không xác nhận cancellation của connector. [End session](../../lmcache/v1/multiprocess/modules/lookup.py#L817), [Cleanup](../../lmcache/v1/multiprocess/modules/lookup.py#L1179), [Read lock TTL](../../lmcache/v1/distributed/l1_manager/base.py#L325), [Connector request finish](../../lmcache/integration/vllm/lmcache_mp_connector.py#L1936).

Để kiểm tra thêm HTTP disconnect qua connector, thực hiện khi pha L1 còn chạy. Lấy request đã lưu, đặt ID mới rồi chủ động ngắt bằng timeout phía client. Thử một ca riêng trên pha Redis nếu cần cửa sổ lookup/preload dài hơn. Lưu MP status trước/sau và đối chiếu log/traces theo ID request. Chỉ gán nhãn trước hoặc sau consume khi dấu vết có thứ tự LOOKUP, status, RETRIEVE/FREE và END_SESSION đủ để xác định phase. Nếu request đã hoàn tất, bị ngắt trước khi được scheduler nhận, hoặc trace thiếu, ghi Not Run cho biến thể phase đó.

```bash
export SMOKE_ABORT_ID="smoke-abort-$(date +%s%N)"
export SMOKE_ABORT_SECONDS=0.05  # thay đổi giữa các lần thử để tái hiện phase
mp_http="http://127.0.0.1:${SMOKE_MP_HTTP_PORT:-8080}"
curl -fsS "$mp_http/status" > "$SMOKE_ARTIFACTS/$SMOKE_ABORT_ID-before.json"
"$SMOKE_PYTHON" -I -c '
import json, os, sys
with open(sys.argv[1]) as handle:
    data = json.load(handle)["request"]
data.update(request_id=os.environ["SMOKE_ABORT_ID"], max_tokens=32)
print(json.dumps(data))
' "$SMOKE_ARTIFACTS/l1/l1-hit.json" > "$SMOKE_ARTIFACTS/$SMOKE_ABORT_ID-request.json"
curl -sS -N --max-time "$SMOKE_ABORT_SECONDS" -H 'Content-Type: application/json' \
  --data-binary "@$SMOKE_ARTIFACTS/$SMOKE_ABORT_ID-request.json" \
  "http://127.0.0.1:${SMOKE_VLLM_PORT:-8000}/v1/completions" \
  > "$SMOKE_ARTIFACTS/$SMOKE_ABORT_ID.sse"
printf '%s\n' "$?" > "$SMOKE_ARTIFACTS/$SMOKE_ABORT_ID-curl-exit.txt"
curl -fsS "$mp_http/status" > "$SMOKE_ARTIFACTS/$SMOKE_ABORT_ID-after.json"
```

Nếu shell dùng `set -e`, bọc `curl --max-time` trong `if` để lưu mã thoát. Có thể bật timing theo request của vLLM cho đối chiếu với prefill histogram. Dùng metric vLLM `prompt_tokens_by_source` và các delta của fixture cùng raw scrapes để đánh giá scope. Giữ tách metric throughput của transfer khỏi latency theo request. Báo thêm runner thực tế, revision/model, file log, output token IDs, boundary, delta và trạng thái cuối của từng ca trong [bảng kết quả](smoke-test-results.md). [vLLM metrics](https://docs.vllm.ai/en/v0.29.0/usage/metrics/#general-metrics), [LMCache MP metrics](../source/mp/observability/metrics.rst).
