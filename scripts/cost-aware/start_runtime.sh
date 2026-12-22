#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 ]]; then
    echo "Usage: bash start_runtime.sh redis|mp-l1|mp-l2|baseline|l1|l2|apc" >&2
    exit 2
fi
mode=$1
case "$mode" in
    redis|mp-l1|mp-l2|baseline|l1|l2|apc) ;;
    *) echo "Unknown mode: $mode" >&2; exit 2 ;;
esac

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
artifacts=${SMOKE_ARTIFACTS:-smoke-artifacts}
mkdir -p -- "$artifacts"
redis_host=${SMOKE_REDIS_HOST:-127.0.0.1}
redis_port=${SMOKE_REDIS_PORT:-16379}
if [[ $mode == redis ]]; then
    # Keep this instance separate from a developer's existing Redis.
    redis_dir=$(mktemp -d "$artifacts/redis.XXXXXXXX")
    exec redis-server --bind 127.0.0.1 --port "$redis_port" --dir "$redis_dir" \
        --save "" --appendonly no
fi

python=${SMOKE_PYTHON:-python}
mp_port=${SMOKE_MP_PORT:-6555}
http_port=${SMOKE_MP_HTTP_PORT:-8080}
chunk=${SMOKE_CHUNK_SIZE:-64}
export VLLM_USE_V2_MODEL_RUNNER=${VLLM_USE_V2_MODEL_RUNNER:-1}
if [[ $mode == mp-l2 ]]; then
    SMOKE_CHECK_REDIS=1 bash "$script_dir/check_environment.sh" \
        > "$artifacts/provenance-$mode.json"
else
    SMOKE_CHECK_REDIS=0 bash "$script_dir/check_environment.sh" \
        > "$artifacts/provenance-$mode.json"
fi

if [[ $mode == mp-* ]]; then
    args=(server --host 127.0.0.1 --port "$mp_port" --http-host 127.0.0.1
        --http-port "$http_port" --l1-size-gb "${SMOKE_L1_GB:-1}"
        --transport grpc --eviction-policy LRU --chunk-size "$chunk"
        --supported-transfer-mode lmcache_driven
        --l1-read-ttl-seconds "${SMOKE_READ_TTL:-30}")
    if [[ $mode == mp-l2 ]]; then
        adapter=$("$python" -I -c 'import json, sys; print(json.dumps(
            {"type": "resp", "host": sys.argv[1], "port": int(sys.argv[2])}))' \
            "$redis_host" "$redis_port")
        args+=(--l2-adapter "$adapter" --l2-store-policy skip_l1
            --l2-prefetch-policy skip_l1)
    fi
    export LMCACHE_LOG_LEVEL=${LMCACHE_LOG_LEVEL:-DEBUG}
    exec "$python" -I -c 'from lmcache.cli.main import main; main()' "${args[@]}"
fi

model=${SMOKE_MODEL:-Qwen/Qwen2.5-0.5B-Instruct}
args=(serve "$model" --host 127.0.0.1 --port "${SMOKE_VLLM_PORT:-8000}"
    --dtype float16 --kv-cache-dtype auto --tensor-parallel-size 1
    --block-size 16 --prefix-match-unit 16 --max-model-len 512
    --max-num-seqs 4 --gpu-memory-utilization "${SMOKE_GPU_UTIL:-0.65}"
    --enforce-eager --generation-config vllm --enable-prompt-tokens-details
    --enable-per-request-metrics
    --enable-log-requests)
if [[ $mode == apc ]]; then
    args+=(--enable-prefix-caching)
else
    args+=(--no-enable-prefix-caching)
fi
if [[ $mode != baseline ]]; then
    connector=$("$python" -I -c 'import json, sys; print(json.dumps({
        "kv_connector": "LMCacheMPConnector",
        "kv_connector_module_path": "lmcache.integration.vllm.lmcache_mp_connector",
        "kv_role": "kv_both",
        "kv_connector_extra_config": {
            "lmcache.mp.host": "127.0.0.1", "lmcache.mp.port": int(sys.argv[1]),
            "lmcache.mp.eager_prefetch": False, "lmcache.mp.save_unfull_chunk": False,
            "lmcache.mp.save_decode_cache": False,
        },
    }))' "$mp_port")
    args+=(--kv-transfer-config "$connector")
fi
export LMCACHE_LOG_LEVEL=${LMCACHE_LOG_LEVEL:-DEBUG}
exec "$python" -I -c 'from vllm.entrypoints.cli.main import main; main()' "${args[@]}"
