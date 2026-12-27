# Quickstart kiểm chứng theo từng giai đoạn

Tài liệu chạy từ runtime WSL2 đã build và Java benchmark đã cấu hình. Ghi lại trạng thái quan sát cho mỗi ca. CLI Cost-Aware đã có trong MP. Arm benchmark thứ ba cần retrieval calibration và các gate runtime. [Plan](plan.md) · [Contracts](contracts/runtime-and-evaluation.md).

## 1. Kiểm tra nhẹ trên runtime hiện hành

Tại Ubuntu WSL2, dùng venv của runtime đã chạy và tải cấu hình thực từ Java hoặc quá trình khởi động. Ghi LMCache/vLLM commit/version, model revision, Model Runner V1, dtype, thiết bị, APC, chunk/block, tier/adapter và GPU KV `268435456` byte. Tham số vLLM `--kv-cache-memory-bytes` tính theo từng GPU. Biến `VLLM_USE_V2_MODEL_RUNNER=0` là cấu hình source hỗ trợ để chọn Model Runner V1. [Tham số GPU KV](https://docs.vllm.ai/en/v0.29.0/configuration/engine_args/#--kv-cache-memory-bytes) · [Runner selection](https://github.com/vllm-project/vllm/blob/v0.29.0/vllm/config/vllm.py#L607-L636).

```bash
export VLLM_URL="${VLLM_URL:-http://127.0.0.1:8000}"
export MP_HTTP_URL="${MP_HTTP_URL:-http://127.0.0.1:8080}"
export COST_AWARE_RUN_DIR="${COST_AWARE_RUN_DIR:-artifacts/cost-aware-canary}"
mkdir -p "$COST_AWARE_RUN_DIR"
curl -fsS "$VLLM_URL/version"
curl -fsS "$VLLM_URL/v1/models"
curl -fsS "$MP_HTTP_URL/healthcheck"
curl -fsS "$MP_HTTP_URL/status" > "$COST_AWARE_RUN_DIR/mp-status.json"
curl -fsS "$VLLM_URL/metrics" > "$COST_AWARE_RUN_DIR/vllm-before.prom"
curl -fsS "$MP_HTTP_URL/metrics" > "$COST_AWARE_RUN_DIR/mp-before.prom"
```

Dùng Java benchmark hiện tại hoặc fixture đã lưu để phát một cặp L1 cold/warm. Lưu raw SSE (sample timing), log của hai tiến trình và scrape sau. Tìm các family đã xuất và kiểm chứng scope từ delta. VLLM SSE cần `--enable-per-request-metrics`, `n=1` và `stream_options.include_usage=true` khi đo streaming. Kiểm tra trường timing thực tế ở usage cuối, đặc biệt `time_to_first_token_ms` của engine có khớp first scheduled → first token hay không. Giữ riêng client TTFT, `queue_time_ms` và timing engine. Khi thiếu trường matching, dùng histogram delta cô lập hoặc OTLP request span nếu đã bật. [vLLM CLI](https://docs.vllm.ai/en/v0.29.0/cli/serve/#--enable-per-request-metrics) · [Prefill stats](https://docs.vllm.ai/en/v0.29.0/api/vllm/v1/metrics/stats/#vllm.v1.metrics.stats.IterationStats.update_from_finished_request).

Qua SSH, dùng cùng cơ chế runtime mà Spring Boot đang điều khiển. Tránh khởi động server WSL thứ hai đè cổng/VRAM. Script smoke LMCache có preset riêng, nên ưu tiên runtime Java để giữ đúng cap 256 MiB.

### Xác minh lại baseline trên checkout đích

Chạy từ checkout LMCache đích trên Ubuntu WSL2 với venv đã có vLLM 0.29.0,
PyTorch CUDA, Ninja và `grpcio-tools`. Build in-place và đặt
`PYTHONPATH` cho process canary để ưu tiên đúng checkout dù venv từng
editable-install từ đường dẫn khác.

```bash
cd /mnt/d/Hangout/Master/Final/llm-cache/LMCache
source ~/venvs/lmcache-cost-aware/bin/activate
export PATH="/usr/local/cuda-13.0/bin:$PATH"
export CUDA_HOME=/usr/local/cuda-13.0 TORCH_CUDA_ARCH_LIST=12.0 MAX_JOBS=3
export SETUPTOOLS_SCM_PRETEND_VERSION_FOR_LMCACHE=0.0.0
export PYTHONPATH="$PWD"
python setup.py build_ext --inplace
python lmcache/v1/transport/grpc/_proto_gen/_generate.py

bash build/cost-aware-phase5/run-baseline.sh l1
bash build/cost-aware-phase5/run-baseline.sh resp

python -m pytest -q --tb=short \
  tests/v1/mp_observability/subscribers/metrics/test_lookup.py \
  tests/v1/mp_observability/subscribers/metrics/test_l0_l1_throughput.py \
  tests/v1/mp_observability/subscribers/metrics/test_l2_throughput.py \
  tests/v1/multiprocess/modules/test_lookup_outcome_attribution.py \
  tests/v1/multiprocess/modules/test_apc_covered_lookup.py \
  tests/v1/multiprocess/modules/test_abandoned_lookup.py
```

`run-baseline.sh` là artifact local trong `build/cost-aware-phase5/`.
Nó lưu lệnh và identity thực tế, khởi động MP/vLLM trên loopback riêng,
thu SSE và scrape cho từng request, rồi dừng các tiến trình do nó mở.
Chạy RESP sau L1 để hai engine dùng GPU tuần tự. Version override chỉ
dùng cho build local. Nếu generator cập nhật các stub `.pyi` được
track, đối chiếu diff trước khi hoàn nguyên riêng phần generator.
[Kết quả canary](../../docs/cost-aware/smoke-test-results.md#canary-xác-minh-checkout-đích-trước-t003)

## 2. Profile và test tập trung

### Hiệu chuẩn prefill trên Ubuntu WSL2

Chạy trong root LMCache với venv đã có vLLM 0.29.0, PyTorch CUDA và Ninja. Ví dụ này dùng model đã cache, FP16, V1 Model Runner, APC bật, block 16, GPU KV 256 MiB và một GPU. Collector mở vLLM trên cổng loopback riêng và tự dừng tiến trình sau khi thu mẫu. Chạy khi GPU rảnh. Chọn thư mục capture mới cho mỗi lượt.

```bash
source ~/venvs/lmcache-cost-aware/bin/activate
export PATH="/usr/local/cuda-13.0/bin:$PATH"
export HF_HUB_OFFLINE=1
revision=7ae557604adf67be50417f59c2c2f167def9a775
model="$HOME/.cache/huggingface/hub/models--Qwen--Qwen2.5-0.5B-Instruct/snapshots/$revision"
mkdir -p build/cost-aware-phase2
run_dir=$(mktemp -d build/cost-aware-phase2/calibration.XXXXXX)

python scripts/cost-aware/profile_prefill.py \
  --model "$model" --revision "$revision" \
  --prompt-lengths 256,512 --apc-ratios 0,0.25,0.5 \
  --warmup 5 --iterations 20 --concurrency 1 --output-dir "$run_dir/capture"

python scripts/cost-aware/build_cost_profile.py \
  --raw "$run_dir/capture/raw.json" --holdout "$run_dir/capture/holdout.json" \
  --valid-until-utc "$(date -u -d '+7 days' +%FT%TZ)" \
  --output-dir "$run_dir/profile"

cat "$run_dir/profile/validation.json"
```

Các APC ratio được làm tròn xuống biên block và chừa ít nhất một token cần tính. Lưới cần hai độ dài có chung hai mức APC đủ xa để đặt holdout căn block giữa chúng. Với lưới mẫu, holdout ở `(384, 64)`, còn vùng được kiểm tra có prompt từ 256 đến 512 và APC từ 0 đến 128. Mỗi concurrency là một lớp tải riêng. Chạy lại với thư mục mới để thay lớp tải.

Mỗi burst dùng cache salt riêng cho từng cặp seed và request đo. Seed hoàn tất trước cửa sổ scrape. Collector đối chiếu prompt IDs, prompt/APC từ SSE, histogram prefill và computed tokens, counter external KV và preemption. Client TTFT dùng đồng hồ monotonic tới output token đầu. Trường SSE `metrics.time_to_first_token_ms` trên vLLM 0.29.0 đo từ lần schedule đầu tới token đầu và được đối chiếu với histogram prefill trước khi dùng làm `prefill_ms`. [Nguồn vLLM 0.29.0](https://docs.vllm.ai/en/v0.29.0/api/vllm/entrypoints/generate/base/serving/) · [Định nghĩa histogram](https://docs.vllm.ai/en/v0.29.0/api/vllm/v1/metrics/stats/).

`capture/` giữ `raw.csv`, `raw.json`, `holdout.json`, log khởi động, SSE, scrape trước/sau và inventory histogram. `profile/profile.json` có manifest schema 1, dấu vân tay runtime, thời hạn UTC, SHA-256 của hai input, median, p95/p99, stdev, count và các vùng nội suy được holdout xác nhận. `profile/validation.json` ghi coverage và sai số holdout. Builder trả 2 nếu thiếu coverage. Snapshot trả `missing_signal` ngoài các ô đo và vùng đã xác minh. `retrieval` trống và `enforce_eligible=false` cho đến khi có hiệu chuẩn retrieval theo T028.

Chạy test offline và test GPU thật bằng cùng venv. Nếu bỏ hai biến model, chỉ integration test GPU được skip.

```bash
export LMCACHE_TEST_PREFILL_MODEL="$model"
export LMCACHE_TEST_PREFILL_REVISION="$revision"
test_dir=$(mktemp -d build/cost-aware-phase2/tests.XXXXXX)
python -m pytest --basetemp "$test_dir/pytest" -q \
  tests/v1/distributed/test_cost_aware_profile.py \
  tests/v1/distributed/test_cost_aware_profile_cli.py
```

#### Bằng chứng Phase 2 ngày 2026-12-23

| Kiểm tra | Kết quả | Artifact local trong repo |
| --- | --- | --- |
| RED offline và GPU | 9 ca offline fail do thiếu builder hoặc loader stub. Integration test GPU fail do thiếu collector. | `build/cost-aware-phase2/pytest-red.log`, `build/cost-aware-phase2/pytest-runtime-red.log` |
| GREEN WSL2 | 10 ca pass, gồm integration test GPU với concurrency 2, warmup 3 và 8 iterations. | `build/cost-aware-phase2/final.uMVzKl/pytest.log` |
| Hiệu chuẩn WSL2 | Checkout `fab5689b`, vLLM 0.29.0, RTX 5050, concurrency 1. 6 ô × 20 mẫu train, 20 mẫu holdout tại `(384, 64)`. Median holdout 16,120 ms, giá trị nội suy 17,239 ms, sai số 6,94%. | `build/cost-aware-phase2/final.uMVzKl/capture/` và `build/cost-aware-phase2/final.uMVzKl/profile/` |
| Inventory HTTP | vLLM độc lập xuất các histogram prefill, computed tokens, TTFT, queue và E2E. LMCache MP đang rảnh xuất gauge L1 bytes, staging bytes và jobs. Catalog comparison giữ family vắng là missing. | `build/cost-aware-phase2/mp-inventory.JUyZ7E/catalog-comparison.json` và các scrape trong cùng thư mục |
| HTTP cold/warm qua MP | Hai request 257 tokens. Quan sát 256 L2 hit tokens, một L2 load và một retrieve hoàn tất. Ghi định nghĩa bucket và tên exporter khác catalog ở [bảng đối chiếu](contracts/metrics-catalog.md#kết-quả-đối-chiếu-http-trên-wsl2). | `build/cost-aware-phase2/mp-traffic.dsgHCK/catalog-comparison.json`, `mp-*.prom`, `vllm-*.prom` và SSE |

Runtime MP cài sẵn dùng build `ge5872b6ce` từ checkout WSL riêng. Kết quả inventory của runtime đó không xác nhận Phase 1 cho checkout `feat/tuongtd`. Mốc lookup đến plan, latency staging đến L1-ready và restore đến engine-ready vẫn cần evidence theo scope của T018/T025/T028.

### Hiệu chuẩn đầy đủ bằng một lệnh

`calibrate.sh` đo prefill, đo retrieval cho L1, RESP và mixed, rồi build profile có thể ra quyết định. Script dùng cổng và Redis riêng, tự dừng những gì nó mở. Cần GPU trống.

```bash
source ~/venvs/lmcache-cost-aware/bin/activate
CAL_QUANTIZATION=awq bash scripts/cost-aware/calibrate.sh \
  Qwen/Qwen2.5-7B-Instruct-AWQ build/cost-aware-7b-awq
```

Truyền `build/cost-aware-7b-awq/profile/profile.json` cho `--cost-aware-profile`. Log khởi động MP phải có `retrieval=calibrated`. `profile/validation.json` ghi sai số holdout của từng tier; tier không đạt bị loại và tiếp tục dùng kế hoạch mặc định. Đo lại khi đổi model, GPU, phiên bản vLLM, chunk size hoặc adapter L2.

### Bằng chứng estimator và decision offline

Chạy ở checkout `fab5689b` cùng thay đổi Phase 3–4, trong venv Python 3.12
trên Ubuntu WSL2. Fixture có nhãn và được cấp riêng qua
`allow_fixture=True`. Phase 1, các ca MP/CLI T010–T012 và hiệu chuẩn
retrieval T028 tiếp tục theo bằng chứng riêng.

```bash
python -m pytest -q --tb=short tests/v1/distributed/test_cost_aware_{estimator,decision}.py
python -m pytest -q --tb=short tests/v1/distributed/test_cost_aware_{estimator,decision,profile,profile_cli}.py
```

| Kiểm tra | Kết quả | Artifact local |
| --- | --- | --- |
| RED hai API | 40 ca fail tại stub `NotImplementedError`. | `build/cost-aware-phase34/pytest-red.log` |
| GREEN offline | 49 pass, gồm 40 ca mới và 9 regression Phase 2. Ca GPU Phase 2 skip do không cấp model cho lượt offline. | `build/cost-aware-phase34/pytest-green.log` |
| Lint | Ruff lint/format, isort và mypy theo `pyproject.toml` đều qua trên 5 tệp Python thay đổi. | `build/cost-aware-phase34/lint.log` |
| Prefill đo thật | Profile Phase 2 đã lưu trả fallback khi thiếu retrieval; tại thời điểm hết hạn trả `profile_expired` dù snapshot đã nạp thành công trước đó. | `build/cost-aware-phase34/measured-prefill-fallback.log` |

### Kiểm chứng khi tích hợp MP

#### Chạy Phase 5 trên Ubuntu WSL2

Dùng checkout và venv đã xác minh ở mục 1. Build in-place theo mục đó nếu
checkout thiếu native extensions hoặc gRPC runtime bindings. Mở hai
terminal trong cùng checkout để kiểm tra start và provenance của MP. Giữ
cờ Cost-Aware bỏ trống để chạy mặc định OFF.

Terminal MP

```bash
source ~/venvs/lmcache-cost-aware/bin/activate
export PYTHONPATH="$PWD"
export PATH="/usr/local/cuda-13.0/bin:$PATH"
python -m lmcache.cli.main server --host 127.0.0.1 --port 16560 \
  --http-host 127.0.0.1 --http-port 18110 --transport grpc \
  --l1-size-gb 0.25 --eviction-policy LRU --chunk-size 64 \
  --supported-transfer-mode lmcache_driven
```

Terminal kiểm chứng

```bash
source ~/venvs/lmcache-cost-aware/bin/activate
export PYTHONPATH="$PWD"
export PATH="/usr/local/cuda-13.0/bin:$PATH"
git status --short --branch
git rev-parse HEAD
python -c 'import sys, lmcache, vllm; print(sys.executable, lmcache.__file__, vllm.__version__, sep="\n")'
curl -fsS http://127.0.0.1:18110/healthcheck
curl -fsS http://127.0.0.1:18110/status
```

Để kiểm tra profile startup và fallback, CLI nhận
`--cost-aware-kv-reuse --cost-aware-safety-margin-ms 1.0 --cost-aware-profile /abs/path/profile.json`.
Dùng profile đo thật cho runtime. Profile Phase 2 thiếu retrieval
calibration nên opt-in vẫn dùng kế hoạch baseline. Ca GPU dưới đây tự
khởi động MP và vLLM bằng các cổng test, dùng fixture chi phí riêng cho
pytest, và cần đủ VRAM trống. Các ca RESP và mixed dùng `redis-server`
và `redis-cli` trong WSL2.

```bash
export LMCACHE_TEST_PREFILL_MODEL="$HOME/.cache/huggingface/hub/models--Qwen--Qwen2.5-0.5B-Instruct/snapshots/7ae557604adf67be50417f59c2c2f167def9a775"
test -d "$LMCACHE_TEST_PREFILL_MODEL"
python -m pytest -q --tb=short \
  tests/integration/vllm/test_mp_cost_aware_{kv_reuse,gpu}.py \
  tests/v1/distributed/test_cost_aware_{estimator,decision,profile,profile_cli}.py \
  tests/v1/multiprocess/test_config.py tests/v1/common/test_token_hasher.py
```

#### Kết quả Phase 5 trên checkout đích

Các lượt dùng `feat/tuongtd` tại `fab5689b` cùng working tree đang triển
khai, Python 3.12 từ `~/venvs/lmcache-cost-aware` và module LMCache trong
checkout WSL2. Từng thư mục run lưu revision, working tree và đường dẫn
package. Artifact dưới đây nằm trong `build/cost-aware-phase5/tdd/`.

Lệnh RED trên working tree chỉ có test trước khi thêm serving changes

```bash
python -m pytest -q --tb=short \
  tests/integration/vllm/test_mp_cost_aware_kv_reuse.py::test_l1_lookup_contract \
  tests/v1/multiprocess/test_config.py -k 'l1_lookup_contract or cost_aware_cli'
```

| Kiểm tra | Kết quả | Artifact |
| --- | --- | --- |
| RED MP/CLI | 13 fail trước serving changes. 8 ca thiếu tham số tích hợp MP, 5 ca thiếu contract CLI. RED riêng cho replay cho thấy full-hit đã gọi calibrator trước khi thêm guard. | `l1-red-final.log`, `replay-red.log` |
| GREEN theo thứ tự | 13 pass L1 đồng bộ/CLI. Mỗi lượt L1 daemon, RESP và mixed có 2 ca Load/Recompute pass. | `l1-green.log`, `l1-daemon-green.log`, `l2-daemon-green.log`, `mixed-daemon-green.log` |
| GREEN tổng hợp | 169 pass, 1 skip ca collector GPU Phase 2. Chạy lại 23 ca MP sau khi thêm kiểm chứng biên APC. | `verified.Izdb10/green.log`, `apc-boundary.qKVZ78/green.log` |
| Regression và lint | 77 baseline pass, 91 controller pass. Ruff lint/format, isort và mypy qua 13 tệp Python thay đổi. | `regression.AC997J/`, `verified.Izdb10/lint.log`, `apc-boundary.qKVZ78/lint.log` |
| GPU canary | vLLM 0.29.0 V1 và RTX 5050. Cold, baseline Load và Recompute cùng token ID 271. Ca Recompute giữ 16 APC tokens, tính thêm 48 tokens, external transfer tăng 0 và số retrieve giữ 2. Read locks về 0. | `verified.Izdb10/pytest/test_greedy_recompute_with_gpu0/` |
| Cleanup MP | Mixed Load với adapter trả lỗi công bố đúng prefix L1. RECOMPUTE giữ lock của reader khác. Abort trước consume và sau consume được kiểm tra. Abort sau publish còn lock đến TTL baseline nếu client chưa FREE. Ca mất payload RESP thật sau probe timeout và chưa chứng minh cleanup. | `apc-boundary.qKVZ78/green.log`, `final.1W6FSW/green.log` |
| Startup CLI | HTTP healthcheck healthy, startup đọc profile prefill thật của Phase 2 và log retrieval calibration unavailable. | `startup.5co9ko/mp.log`, `startup.5co9ko/health.json` |

#### Đo các span retrieval trên WSL2

RTX 5050, vLLM 0.29.0 V1, Qwen2.5-0.5B-Instruct FP16, chunk 64, block 16,
GPU KV 256 MiB và concurrency 1. MP nạp profile prefill đo thật từ
`build/cost-aware-phase2/final.uMVzKl/profile/profile.json` và dùng fallback.
Mỗi lượt reset APC trước request đo. Prompt có 257 token và vLLM ghi nhận
256 token external mỗi lượt warm. Ca mixed bỏ một chunk khỏi L1 của cache
canary riêng sau khi seed, giữ bản RESP của chunk đó. Bỏ warm đầu, lấy
trung vị bốn lần tiếp theo và giữ lần cuối để đối chiếu cùng ô.

| Tier | Byte logic L2 / restore | Staging p50 / lần cuối (ms) | MP completion p50 / lần cuối (ms) | Raw ở `build/cost-aware-phase6-runtime/` |
| --- | ---: | ---: | ---: | --- |
| L1 | 0 / 3.145.728 | — | 3,233 / 2,682 | `l1.smTppi/` |
| RESP | 3.145.728 / 3.145.728 | 2,362 / 2,306 | 2,743 / 3,688 | `resp.nWSMPj/` |
| Mixed | 786.432 / 3.145.728 | 1,618 / 1,446 | 6,450 / 4,653 | `mixed.iGuIFJ/` |

Hai span staging và restore không chồng nhau trong các mẫu RESP/mixed đã
ghép. Byte restore khớp 256 token × 12.288 byte/token theo layout runtime.
Phép đo chưa xác nhận byte trên wire RESP, mốc KV-ready phía engine hoặc
coverage trên các ô byte/lớp tải khác. Scheduler của bản vLLM đã cài
settle remote KV tại `_update_waiting_for_remote_kv`, trong khi trace
prefill hiện có bắt đầu ở `scheduled_ts`. Giữ `engineReady=UNVERIFIED`
và T028 mở. Runtime CLI cũng còn thiếu nguồn xác nhận first prefill cho
quyết định enforcement.

HTTP MP cung cấp `GET /metrics` và
`GET /telemetry/cost-aware/events?cursor=&limit=`. Canary greedy dùng fixture
chính sách để xác nhận Load có transfer gắn attempt và Recompute có 0 byte
payload, giữ 16 APC token và cùng token đầu ra. [Kết quả canary và scrape](../../build/cost-aware-phase6-gpu-final/test_greedy_recompute_with_gpu0/)

- Với external transfer tắt trong fixture hiệu chuẩn, chuẩn bị một prompt dài và nhiều mức APC bằng seed có prefix chung căn block, divergent suffix. Đo cả `cached_tokens=0` hợp lệ và các bucket có APC. Xác minh observed APC ở từng sample và thực hiện lại với ít nhất một lớp tải riêng khi cần. Giữ raw SSE/histogram/trace theo nguồn, bỏ warm-up và mẫu APC không đúng bucket. Đối chiếu holdout và ghi policy xử lý outside-profile.
- Dùng cùng venv WSL2 để chạy những test liên quan tới controller và lookup. Sau khi thêm test theo thứ tự test-first, chạy ca mới riêng ở baseline để ghi fail đúng lý do rồi chạy đầy đủ tập tập trung.

```bash
python -m pytest -q \
  tests/v1/distributed/storage_controllers/test_prefetch_controller.py \
  tests/v1/distributed/storage_controllers/test_prefetch_prefix_retention.py \
  tests/v1/multiprocess/modules/test_apc_covered_lookup.py \
  tests/v1/multiprocess/modules/test_abandoned_lookup.py \
  tests/v1/multiprocess/modules/test_lookup_load_policy.py \
  tests/v1/multiprocess/modules/test_lookup_outcome_attribution.py \
  tests/v1/multiprocess/modules/test_lookup_hybrid_prefix_retention.py
```

Chạy riêng node ID của test mới khi khoanh lỗi. Đối với E2E, ưu tiên fixture greedy `return_token_ids` của `scripts/cost-aware/run_smoke_tests.py`. Có thể chạy một phase khi đã có artifacts prerequisites cùng cấu hình và đã xác nhận endpoint đang phục vụ đúng mode:

```bash
python -I scripts/cost-aware/run_smoke_tests.py l1 \
  --output "$SMOKE_ARTIFACTS" --vllm-url "$VLLM_URL" --mp-http-url "$MP_HTTP_URL"
```

Phase `l1` cần fixture/dữ liệu của runbook; nếu thiếu, dùng fixture nhỏ của canary hoặc chỉ chuẩn bị phase còn thiếu. Dùng `apc` hoặc `l2` khi cần xác nhận riêng các ca mà giai đoạn tích hợp mới chạm tới, với MP/Redis tương ứng. Giữ provenance của run đang điền. Exit 0/1/2 của runner tương ứng all pass, fail hoặc còn Not Run theo phase. [Runbook smoke](../../docs/cost-aware/smoke-test-plan.md).

## 3. Kết quả mong đợi sau integration

| Ca | Bằng chứng cần lưu |
| --- | --- |
| OFF và Load | Greedy token IDs, boundary/owners/range đúng, lookup và Store parity. OFF có 0 decision hoặc sampling Cost-Aware riêng. |
| Enforce, Recompute | Baseline candidate có external hit trước quyết định. Status về zero external sau APC, không reserve staging/payload/restore do attempt, read-lock/pin đã settle. |
| Fallback | Chạy cùng fixture với profile thiếu, stale hoặc estimator error. Cùng boundary/range với baseline còn hợp lệ và reason tương ứng. |
| Prefix và lỗi | Full hit/replay, natural partial/hole theo KV group, APC overlap/shrink, L2 fail/reserve fail, timeout, abort trước/sau consume, concurrent readers và retry. Greedy output, served prefix, refcount/cleanup riêng từng ca. |

L2-isolated dùng preset RESP có thể bỏ L1. Ca mixed cần giữ cả L1 resident và L2-only cells có kiểm soát, xác minh tier trước khi đo. Sau consume, thu evidence FREE hoặc retrieve trước và sau TTL khi thích hợp. Dùng cùng fixture để chứng minh reader thứ hai vẫn có thể retrieve.

## 4. Dùng benchmark Java

Trong runtime Java/SSH đã sẵn sàng, dùng giao diện Benchmark hiện có hoặc `POST /api/v1/benchmarks`. Có thể chạy canary OFF/L1 hiện tại bằng JSON minimal từ runbook Java ở repo bên cạnh `../vLLM/docs/COST_AWARE_BENCHMARK.md`. Giữ JSON request, raw response, model/cấu hình và export của job.
Từ shell đã có quyền quản trị API, với `JAVA_BENCH_URL` và `BENCH_ID` của môi trường thật:

```bash
curl -fsS "$JAVA_BENCH_URL/api/v1/benchmarks/$BENCH_ID/progress"
curl -fsS "$JAVA_BENCH_URL/api/v1/benchmarks/$BENCH_ID/results"
curl -fsS "$JAVA_BENCH_URL/api/v1/benchmarks/$BENCH_ID/export?format=JSON" \
  > "$COST_AWARE_RUN_DIR/java-benchmark.json"
```

Bổ sung cơ chế xác thực sẵn có của backend cho các lệnh HTTP khi áp dụng. Sau khi có arm Cost-Aware thật, dùng cùng manifest/request cases và warm-up/reset cho OFF, mặc định, Cost-Aware; lưu seed chung và artifact profile. Chạy ít nhất ba lượt cho workload mixed đã định trước, thêm pha thay đổi tải/chi phí và ghi thứ tự arm. Báo TTFT/E2E p50/p95/p99 từ sample thành công, throughput thành công và output tokens/s trên cùng cửa sổ, sample lỗi/thiếu riêng và số liệu bắt buộc theo FR-010. Đo collector riêng trên baseline có instrumentation kiểm soát và overhead policy trong run Cost-Aware. Không thêm lookup/probe lần hai vào tổng TTFT client.

Ghi **Pass** khi có bằng chứng chạy đạt, **Fail** khi chạy và vi phạm tiêu chí, **Not Run** khi ca chưa chạy, **Unverified** khi có sample nhưng chưa chứng minh scope/correlation. Bản kế hoạch hiện tại không kèm kết quả chạy mới.
