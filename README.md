<div align="center">
  <p align="center">
    <img src="asset/logo.png" alt="lmcache logo" width="45%">
  </p>
  <h3 align="center">
    A KV Cache Management Layer for Scalable LLM Inference
  </h3>
    <hr width="78%">

  <h3 align="center">
    <a href="https://blog.lmcache.ai/">Blog</a> |
    <a href="https://docs.lmcache.ai/">Documentation</a> |
    <a href="https://docs.lmcache.ai/community/faq.html">FAQ</a> |
    <a href="https://join.slack.com/t/lmcacheworkspace/shared_invite/zt-3zxjao8h0-lRfBfnLqbALOtLsWn2ITxA">Join Slack</a> |
    <a href="https://docs.lmcache.ai/community/meetings.html">Community Meeting</a> |
    <a href="https://github.com/LMCache/LMCache/issues/2923">Roadmap</a>
  </h3>

  [![GitHub Repo stars](https://img.shields.io/github/stars/LMCache/LMCache?style=flat&logo=github)](https://github.com/LMCache/LMCache/stargazers)
  [![PyPI](https://img.shields.io/pypi/v/lmcache)](https://pypi.org/project/lmcache/)
  [![PyPI - Downloads](https://img.shields.io/pypi/dm/lmcache)](https://pypi.org/project/lmcache/)
  [![GitHub commit activity](https://img.shields.io/github/commit-activity/w/LMCache/LMCache)](https://github.com/LMCache/LMCache/graphs/commit-activity)
  [![GitHub contributors](https://img.shields.io/github/contributors/LMCache/LMCache)](https://github.com/LMCache/LMCache/graphs/contributors)
  [![Good first issues](https://img.shields.io/github/issues/LMCache/LMCache/good%20first%20issue?label=good%20first%20issues&color=7057ff)](https://github.com/LMCache/LMCache/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
  [![Slack](https://img.shields.io/badge/Slack-Join%20us-4A154B?logo=slack)](https://join.slack.com/t/lmcacheworkspace/shared_invite/zt-3zxjao8h0-lRfBfnLqbALOtLsWn2ITxA)
  [![Ask DeepWiki](https://img.shields.io/badge/Ask-DeepWiki-1E88E5)](https://deepwiki.com/LMCache/LMCache/)

  ⭐ **If LMCache helps you serve LLMs faster and cheaper, [give us a star](https://github.com/LMCache/LMCache) — it helps more teams discover the project.**

</div>

## Updates
- [2026/05] 🔥 Agentic workload benchmark on AMD MI300X ([blog](https://blog.lmcache.ai/en/2026/05/12/benchmarking-lmcache-for-multi-turn-agentic-workloads-on-amd-mi300x/)).
- [2026/04] 🔥 LMCache's new multiprocess (MP) architecture release ([blog](https://blog.lmcache.ai/en/2026/04/03/lmcaches-new-architecture-boosts-moe-inference-performance-by-10x/)).
- [2026/03] LMCache at GTC 2026 ([post](https://www.linkedin.com/posts/lmcache-lab_llm-opensource-nvidiagtc-activity-7442721875664826369-pMAu?utm_source=share&utm_medium=member_desktop&rcm=ACoAADkIIvQBTyG53kXXX70OZdE5rhpllYQqmIA)).
- [2026/01] LMCache multi-node P2P CPU memory sharing, from experimental feature to production ([blog](https://blog.lmcache.ai/en/2026/01/21/p2p-1/)).

<details>
<summary>More</summary>

- [2025/11] LMCache x CoreWeave accelerate efficient LLM inference for Cohere ([blog](https://blog.lmcache.ai/en/2025/10/29/breaking-the-memory-barrier-how-lmcache-and-coreweave-power-efficient-llm-inference-for-cohere/)).
- [2025/10] LMCache joins the PyTorch Foundation and Tensormesh unveiled ([blog](https://blog.lmcache.ai/en/2025/10/31/tensormesh-unveiled-and-lmcache-joins-the-pytorch-foundation/), [PyTorch](https://pytorch.org/blog/lmcache-joins-pytorch-ecosystem/)).
- [2025/09] NVIDIA Dynamo integrates LMCache, accelerating LLM inference ([blog](https://blog.lmcache.ai/en/2025/09/18/nvidia-dynamo-integrates-lmcache-accelerating-llm-inference/)).
- [2025/08] 🎉 LMCache hits 5,000+ GitHub stars ([blog](https://blog.lmcache.ai/en/2025/08/28/%f0%9f%8e%89-lmcache-hits-5000-github-stars-thank-you-community/)).
- [2025/08] LMCache supports gpt-oss (20B/120B) on day 1 ([blog](https://blog.lmcache.ai/en/2025/08/05/lmcache-supports-gpt-oss-20b-120b-on-day-1/)).
- [2025/07] Get faster LLM inference and cheaper responses with LMCache and Redis ([Redis blog](https://redis.io/blog/get-faster-llm-inference-and-cheaper-responses-with-lmcache-and-redis/)).
- [2025/07] LMCache extends its turbo-boost to multimodal models in vLLM V1 ([blog](https://blog.lmcache.ai/en/2025/07/03/lmcache-extends-its-turbo-boost-to-multimodal-models-in-vllm-v1/)).
- [2025/06] LLM Production Stack goes cross-hardware: AMD, Arm and Ascend ([blog](https://blog.lmcache.ai/en/2025/06/20/llm-production-stack-goes-cross-hardware-ascend-arm-and-amd-support-incoming/)).

</details>

## About

LMCache is a **KV cache management layer** for LLM inference. It turns KV cache from a temporary state into reusable *AI-native knowledge* that can be *stored* persistently, *reused* across multiple serving engines, *monitored* with an observability stack, and *transformed* for better generation quality. As a result, LMCache **reduces TTFT** (time-to-first-token) and **improves throughput**, especially for long-context agentic, multi-turn conversation, and knowledge-augmented workloads (e.g., RAG).

LMCache is **vendor-neutral**. It can be used as a KV cache layer for a range of mainstream open-source serving engines, inference frameworks, hardware vendors, storage systems, and infrastructure providers. The vendor neutrality allows users to freely switch between serving engines and storage vendors, while reusing the stored KV caches.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="asset/deployment_modes_dark.png">
  <source media="(prefers-color-scheme: light)" srcset="asset/deployment_modes_light.png">
  <img alt="LMCache Deployment Modes" src="asset/deployment_modes_light.png">
</picture>
</p>

### Key features

- **Engine-independent deployment**: LMCache, as a standalone daemon process, manages KV cache independently from the inference engine process, so that KV cache will not be lost even if the inference engine crashes (i.e., no fate-sharing with engines).

- **Persistent, tiered KV cache offloading and reuse**: Move KV caches out of GPU memory into a tiered storage hierarchy spanning CPU memory, local storage, and remote backends, enabling reuse across requests, sessions, and engine instances to reduce repeated prefill computation and improve TTFT.

- **Production-level KV cache observability**: LMCache provides a rich set of KV cache observability metrics, including typical Kubernetes metrics (health monitoring, performance diagnostics), KV-cache-specific metrics (request-level and token-level prefix cache hits, lifecycle, request-level KV cache performance), management metrics (user-specific usage), and more.

- **Pluggable storage and transport backends**: Easily integrate remote storage and KV transfer backends through a unified interface, enabling KV cache offloading and sharing across storage providers. Through this interface, LMCache supports storage backends including CPU RAM, local disk (SSD), Redis/Valkey, Mooncake, InfiniStore, S3-compatible object storage, NIXL, and GDS.

- **Non-prefix KV reuse**: Extend KV reuse beyond prefix caching by reusing cached KV blocks at any position in the prompt. This leverages CacheBlend to selectively recompute tokens for quality recovery.

- **PD disaggregation and KV transfer**: Support KV cache transfer from prefill workers to decode workers over NVLink, RDMA, or TCP through transport layers such as NIXL.

- **Pluggable KV transformation**: A simple interface for researchers to write compression, token dropping, and custom serialization through a flexible SERDE interface.

LMCache is becoming an integral layer in the LLM inference *ecosystem*, with *community*-driven integration with serving engines, inference frameworks, hardware vendors, storage systems, and infrastructure providers:

<p align="center">
  <img src="asset/ecosystem.png" alt="LMCache ecosystem">
</p>

## Getting Started

To use LMCache, simply install `lmcache` from your package manager, e.g. pip:
```bash
pip install lmcache
```

For more setup options and examples, see:
- [Installation](https://docs.lmcache.ai/getting_started/installation.html)
- [Quickstart](https://docs.lmcache.ai/getting_started/quickstart.html)
- [LMCache Recipes](https://docs.lmcache.ai/recipes/index.html)
- [CLI Reference](https://docs.lmcache.ai/cli/index.html)
- [Benchmarking Guide](https://docs.lmcache.ai/getting_started/benchmarking.html)
- [Production Deployment](https://docs.lmcache.ai/mp/deployment.html)
- [FAQ](https://docs.lmcache.ai/community/faq.html) (also in [简体中文](https://docs.lmcache.ai/zh_CN/community/faq.html))

## Cost-Aware KV Reuse (this fork)

This fork adds an opt-in policy to the multiprocess (MP) server. When a lookup finds KV in L1 or L2, LMCache compares the prefill time it would save with the time needed to load it, and loads only when the gain is large enough:

```text
avoided prefill = full prefill - remaining prefill
retrieval cost  = L2 to L1 staging + L1 to GPU load
net benefit     = avoided prefill - retrieval cost
```

| Decision | When | What happens |
|---|---|---|
| `load` | Net benefit > margin | KV is loaded from L1 or L2 |
| `recompute` | Net benefit <= margin | The hit is declined and vLLM prefills |
| `miss` | No reusable prefix was found | vLLM prefills |
| `fallback` | The costs cannot be compared | The default LMCache plan is used |

No decision is emitted when vLLM's own prefix cache already holds every full chunk. The costs come from a profile measured on your GPU, never from guesses: a prompt or KV size outside the measured range falls back.

### Run it

The commands below were used on Ubuntu 24.04 (WSL2) with vLLM 0.29.0, Redis on port 6379 and an 8 GB RTX 5050. Run them from the repository root, in an environment that has vLLM and the LMCache dependencies.

**1. Measure a profile once.** The GPU must be free. The script uses its own ports and Redis, and `OUTPUT_DIR` must not exist yet.

```bash
CAL_QUANTIZATION=awq bash scripts/cost-aware/calibrate.sh \
  Qwen/Qwen2.5-7B-Instruct-AWQ build/cost-aware-7b-awq
```

The profile is valid for 30 days. Measure again after changing the model, GPU, vLLM version, chunk size or L2 adapter.

**2. Start LMCache.**

```bash
export PYTHONPATH=$PWD
python -m lmcache.cli.main server \
  --host 127.0.0.1 --port 5555 \
  --http-host 127.0.0.1 --http-port 8080 \
  --l1-size-gb 4 --eviction-policy LRU --chunk-size 64 \
  --supported-transfer-mode lmcache_driven \
  --l2-adapter '{"type":"resp","host":"127.0.0.1","port":6379,"num_workers":8}' \
  --cost-aware-kv-reuse \
  --cost-aware-safety-margin-ms 1 \
  --cost-aware-profile $PWD/build/cost-aware-7b-awq/profile/profile.json
```

The startup log must show `status=loaded` and `retrieval=calibrated`. Otherwise every hit falls back.

**3. Start vLLM in a second terminal.**

```bash
export PYTHONPATH=$PWD
VLLM_SERVER_DEV_MODE=1 VLLM_USE_V2_MODEL_RUNNER=0 \
python -m vllm.entrypoints.cli.main serve Qwen/Qwen2.5-7B-Instruct-AWQ \
  --port 8000 --quantization awq \
  --gpu-memory-utilization 0.80 --kv-cache-memory-bytes 268435456 \
  --max-model-len 4096 --max-num-seqs 4 \
  --enforce-eager --enable-prefix-caching \
  --enable-prompt-tokens-details --disable-hybrid-kv-cache-manager \
  --kv-transfer-config '{"kv_connector":"LMCacheMPConnector","kv_connector_module_path":"lmcache.integration.vllm.lmcache_mp_connector","kv_role":"kv_both","kv_load_failure_policy":"recompute","kv_connector_extra_config":{"lmcache.mp.host":"127.0.0.1","lmcache.mp.port":5555}}'
```

`VLLM_SERVER_DEV_MODE=1` exposes the reset endpoint used below. Keep it off on servers that others can reach.

### Reproduce each decision

1. **`miss`**: send a new prompt of at least 65 tokens.
2. **`load`**: wait two seconds, run `curl -X POST http://127.0.0.1:8000/reset_prefix_cache` until it returns `{"success":true}`, then send the same prompt again.
3. **`recompute`**: restart both servers with `--cost-aware-safety-margin-ms 100`, then send a stored prompt of about 100 tokens again.
4. **`fallback`**: restart both servers without `--cost-aware-profile`, then send a stored prompt again.

### Observe it

- `GET http://127.0.0.1:8080/metrics` has totals and timings under `lmcache_mp_cost_aware_*`. See [METRICS.md](docs/design/v1/mp_observability/METRICS.md).
- `GET http://127.0.0.1:8080/telemetry/cost-aware/events` has each decision with its reason and cost terms. See [EVENTS.md](docs/design/v1/mp_observability/EVENTS.md).

### Refresh the profile

KV loading costs drift with the network and storage. Re-measure them on the running servers, without a restart:

```bash
curl -X POST http://127.0.0.1:8080/cost-aware/profile/refresh \
  -H 'Content-Type: application/json' -d '{"vllm_url":"http://127.0.0.1:8000"}'
curl http://127.0.0.1:8080/cost-aware/profile
```

This takes about a minute, resets the vLLM prefix cache and clears L1, so keep other traffic away. vLLM needs
`VLLM_SERVER_DEV_MODE=1`. Prefill costs and the expiry date are kept; run `calibrate.sh` again after the profile
expires or the GPU, model or vLLM version changes.

### Status and limits

- With a 1 ms margin on the setup above, every hit in the check run was a `load`, which is also what LMCache does by default. A speedup over the default policy has not been shown yet.
- Costs are measured one request at a time and can be off under concurrent load.
- Image, LoRA and preempted requests fall back.

The design is described in [cost-aware-kv-reuse.md](docs/design/v1/distributed/storage_controllers/cost-aware-kv-reuse.md). The policy lives in [lmcache/v1/distributed/cost_aware](lmcache/v1/distributed/cost_aware).

## Contributing
We welcome and value contributions and collaborations. Join us in improving LMCache. Check out the [Contributing Guide](https://docs.lmcache.ai/developer_guide/contributing.html) or join our [Slack community](https://join.slack.com/t/lmcacheworkspace/shared_invite/zt-3zxjao8h0-lRfBfnLqbALOtLsWn2ITxA) to get started.

## Adoption and Partnerships
LMCache has a growing community of developers, researchers, industry adopters, and partners building the next generation of efficient LLM inference systems.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="asset/partner_dark.png">
    <source media="(prefers-color-scheme: light)" srcset="asset/partner_light.png">
    <img alt="LMCache Adoption and Partnerships" src="asset/partner_light.png">
  </picture>
</p>

As an independent open-source project, LMCache is becoming the de-facto standard for KV Cache management in LLM inference. Its continued development and community work are supported in part by [Tensormesh](https://www.tensormesh.ai/).

## Citation

LMCache builds on research in KV cache management, including cache reuse, offloading, compression, and serving optimization. If you use LMCache in your research, please cite the LMCache paper and related work.

~~~bibtex
@article{cheng2025lmcache,
  title={LMCache: An Efficient KV Cache Layer for Enterprise-Scale LLM Inference},
  author={Cheng, Yihua and Liu, Yuhan and Yao, Jiayi and An, Yuwei and Chen, Xiaokun and Feng, Shaoting and Huang, Yuyang and Shen, Samuel and Du, Kuntai and Jiang, Junchen},
  journal={arXiv preprint arXiv:2510.09665},
  year={2025}
}
~~~

<details>
<summary>Related papers</summary>

~~~bibtex
@inproceedings{liu2024cachegen,
  title={Cachegen: Kv cache compression and streaming for fast large language model serving},
  author={Liu, Yuhan and Li, Hanchen and Cheng, Yihua and Ray, Siddhant and Huang, Yuyang and Zhang, Qizheng and Du, Kuntai and Yao, Jiayi and Lu, Shan and Ananthanarayanan, Ganesh and others},
  booktitle={Proceedings of the ACM SIGCOMM 2024 Conference},
  pages={38--56},
  year={2024}
}

@inproceedings{yao2025cacheblend,
  title={Cacheblend: Fast large language model serving for rag with cached knowledge fusion},
  author={Yao, Jiayi and Li, Hanchen and Liu, Yuhan and Ray, Siddhant and Cheng, Yihua and Zhang, Qizheng and Du, Kuntai and Lu, Shan and Jiang, Junchen},
  booktitle={Proceedings of the twentieth European conference on computer systems},
  pages={94--109},
  year={2025}
}
~~~

</details>

## License

The LMCache codebase is licensed under Apache License 2.0. See the [LICENSE](LICENSE) file for details.
