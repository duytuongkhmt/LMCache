#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Measure prefill and retrieval on dedicated servers, then build a profile.
# Needs a free GPU. Uses its own ports and Redis, and stops what it starts.
set -euo pipefail

usage="Usage: calibrate.sh MODEL OUTPUT_DIR (see CAL_* variables in this script)"
model=${1:?$usage}
output=${2:?$usage}
[[ ! -e $output ]] || { echo "$output already exists" >&2; exit 2; }

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo=$(cd -- "$here/../.." && pwd -P)
export PYTHONPATH=$repo VLLM_USE_V2_MODEL_RUNNER=0 VLLM_SERVER_DEV_MODE=1
python=${CAL_PYTHON:-python}
quantization=${CAL_QUANTIZATION:-}
max_len=${CAL_MAX_MODEL_LEN:-4096}
kv_bytes=${CAL_KV_BYTES:-268435456}
gpu_util=${CAL_GPU_UTIL:-0.80}
chunk=${CAL_CHUNK_SIZE:-64}
l1_gb=${CAL_L1_GB:-2}
# Quarters of the context window, so grid squares tile it up to the far edge.
q=$(((max_len - 64) / 64 * 16))
half=$((q / 32 * 16))
floor() { echo $(($1 / chunk * chunk)); }
hits=${CAL_HIT_TOKENS:-$chunk,$(floor $half),$(floor $q),$(floor $((2 * q))),$(floor $((4 * q)))}
computed=${CAL_COMPUTED_TOKENS:-1,$half,$q,$((2 * q)),$((3 * q)),$((4 * q))}
cached=${CAL_CACHED_TOKENS:-0,$half,$q,$((2 * q)),$((3 * q)),$((4 * q))}
days=${CAL_VALID_DAYS:-30}
iterations=${CAL_ITERATIONS:-8}
prefill_iterations=${CAL_PREFILL_ITERATIONS:-5}
startup=${CAL_STARTUP_TIMEOUT:-300}
vllm_port=18000 mp_port=16555 http_port=18080 redis_port=16380

revision=$("$python" -I -c 'import sys
from huggingface_hub import try_to_load_from_cache
path = try_to_load_from_cache(sys.argv[1], "config.json")
if not isinstance(path, str):
    sys.exit(f"{sys.argv[1]} is not in the Hugging Face cache; download it first")
print(path.split("/")[-2])' "$model")

mkdir -p "$output"
output=$(cd -- "$output" && pwd -P)
pids=()
cleanup() {
    # Newest first: vLLM owns the GPU memory that LMCache has mapped.
    local i
    for ((i = ${#pids[@]} - 1; i >= 0; i--)); do
        kill -TERM -- "-${pids[i]}" 2>/dev/null || true
        wait "${pids[i]}" 2>/dev/null || true
    done
}
trap cleanup EXIT
wait_http() {
    local pid=$1 url=$2 log=$3 deadline=$((SECONDS + startup))
    until curl -fsS -o /dev/null "$url" 2>/dev/null; do
        if ! kill -0 "$pid" 2>/dev/null || ((SECONDS > deadline)); then
            echo "Server failed to start, see $log" >&2
            exit 1
        fi
        sleep 1
    done
}

# Set CAL_CAPTURE_DIR to reuse the prefill capture of an earlier run.
capture=${CAL_CAPTURE_DIR:-$output/capture}
echo "== 1/4 prefill ($model @ $revision)"
[[ -n ${CAL_CAPTURE_DIR:-} ]] || "$python" "$here/profile_prefill.py" --model "$model" --revision "$revision" \
    --computed-tokens "$computed" --cached-tokens "$cached" \
    --max-prompt-tokens $((max_len - 2)) ${quantization:+--quantization "$quantization"} \
    --gpu-memory-utilization "$gpu_util" --kv-cache-bytes "$kv_bytes" \
    --startup-timeout "$startup" --warmup 1 --iterations "$prefill_iterations" \
    --output-dir "$capture"

echo "== 2/4 start LMCache and vLLM"
mkdir -p "$output/redis"
setsid redis-server --bind 127.0.0.1 --port "$redis_port" --dir "$output/redis" \
    --save "" --appendonly no >"$output/redis.log" 2>&1 &
pids+=($!)
setsid "$python" -m lmcache.cli.main server --host 127.0.0.1 --port "$mp_port" \
    --transport grpc --http-host 127.0.0.1 --http-port "$http_port" \
    --prometheus-port 19090 --l1-size-gb "$l1_gb" --eviction-policy LRU \
    --chunk-size "$chunk" --supported-transfer-mode lmcache_driven \
    --l2-adapter "{\"type\":\"resp\",\"host\":\"127.0.0.1\",\"port\":$redis_port,\"num_workers\":8}" \
    --cost-aware-kv-reuse >"$output/lmcache.log" 2>&1 &
pids+=($!)
wait_http $! "http://127.0.0.1:$http_port/healthcheck" "$output/lmcache.log"
setsid "$python" -m vllm.entrypoints.cli.main serve "$model" --revision "$revision" \
    --host 127.0.0.1 --port "$vllm_port" ${quantization:+--quantization "$quantization"} \
    --dtype float16 --gpu-memory-utilization "$gpu_util" \
    --kv-cache-memory-bytes "$kv_bytes" --max-model-len "$max_len" --max-num-seqs 4 \
    --enforce-eager --enable-prefix-caching --enable-prompt-tokens-details \
    --disable-hybrid-kv-cache-manager --kv-transfer-config \
    "{\"kv_connector\":\"LMCacheMPConnector\",\"kv_connector_module_path\":\"lmcache.integration.vllm.lmcache_mp_connector\",\"kv_role\":\"kv_both\",\"kv_connector_extra_config\":{\"lmcache.mp.host\":\"127.0.0.1\",\"lmcache.mp.port\":$mp_port}}" \
    >"$output/vllm.log" 2>&1 &
pids+=($!)
wait_http $! "http://127.0.0.1:$vllm_port/health" "$output/vllm.log"

echo "== 3/4 retrieval"
"$python" "$here/profile_retrieval.py" --vllm-url "http://127.0.0.1:$vllm_port" \
    --mp-url "http://127.0.0.1:$http_port" --hit-tokens "$hits" \
    --iterations "$iterations" --output "$output/retrieval.json"

echo "== 4/4 build"
"$python" "$here/build_cost_profile.py" --raw "$capture/raw.json" \
    --holdout "$capture/holdout.json" --retrieval "$output/retrieval.json" \
    --valid-until-utc "$(date -u -d "+$days days" +%FT%TZ)" \
    --output-dir "$output/profile" || {
    echo "Not enough coverage, see $output/profile/validation.json" >&2
    exit 1
}
echo "Profile: $output/profile/profile.json"
