#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo=$(git -C "$script_dir" rev-parse --show-toplevel)
python=${SMOKE_PYTHON:-python}

"$python" -I - "$repo" <<'PY'
import importlib.metadata
import inspect
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from collections.abc import Callable

repo = Path(sys.argv[1]).resolve()
expected = "e5872b6ce24b557d1356374b824cf71afd2e8a61"
connector_path = "lmcache.integration.vllm.lmcache_mp_connector"
code_paths = ["lmcache", "csrc", "rust", "setup_extensions", "requirements",
              "setup.py", "pyproject.toml", "CMakeLists.txt"]
report = {"repo": str(repo), "python": sys.executable, "python_version": sys.version,
          "platform": platform.platform(), "runner_env": os.getenv("VLLM_USE_V2_MODEL_RUNNER"),
          "errors": []}


def command(*args: str) -> str:
    """Run a diagnostic command and return its output."""
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT, timeout=30).strip()


def check(condition: bool, message: str) -> None:
    """Keep collecting evidence if a preflight assertion fails."""
    if not condition:
        report["errors"].append(message)


def collect(name: str, probe: Callable[[], object]) -> None:
    """Record an unavailable diagnostic as a failure rather than hiding it."""
    try:
        report[name] = probe()
    except Exception as error:
        report["errors"].append(f"{name}: {error}")


def package_probe() -> dict:
    """Check actual imports, connector resolution and a CUDA kernel."""
    import torch
    import vllm
    import lmcache
    import lmcache.cuda_ops as cuda_ops
    import lmcache.lmcache_native as native
    import lmcache.lmcache_redis as redis_native
    from lmcache.v1.client.transport.grpc_impl.client import GrpcMultiprocessClient
    from lmcache.v1.common.utils import COMMIT_ID
    from vllm.config import KVTransferConfig
    from vllm.distributed.kv_transfer.kv_connector.factory import KVConnectorFactory

    module = KVConnectorFactory.get_connector_class(
        KVTransferConfig(
            kv_connector="LMCacheMPConnector",
            kv_connector_module_path=connector_path,
            kv_role="kv_both",
        )
    )
    native_file = Path(native.__file__).resolve()
    cuda_ops_file = Path(cuda_ops.__file__).resolve()
    redis_native_file = Path(redis_native.__file__).resolve()
    lmcache_file = Path(lmcache.__file__).resolve()
    connector_file = Path(inspect.getfile(module)).resolve()
    torch_cuda = torch.version.cuda
    cuda_available = torch.cuda.is_available()
    torch_abi = torch.compiled_with_cxx11_abi()
    check(module.__module__ == connector_path, "unexpected connector implementation")
    check(lmcache_file == repo / "lmcache/__init__.py", "LMCache import is outside checkout")
    for extension_path in (native_file, cuda_ops_file, redis_native_file):
        check(extension_path.is_relative_to(repo / "lmcache"),
              f"native extension is outside checkout: {extension_path}")
    check(connector_file.is_relative_to(repo / "lmcache"), "connector is outside checkout")
    lmcache_version = importlib.metadata.version("lmcache")
    vllm_version = importlib.metadata.version("vllm")
    check(vllm_version.partition("+")[0] == "0.29.0", "expected vLLM 0.29.0")
    check(Path(vllm.__file__).resolve().is_relative_to(Path(sys.prefix)),
          "vLLM import is outside the selected virtual environment")
    check(torch_cuda == "13.0", f"expected PyTorch CUDA 13.0, got {torch_cuda}")
    check(cuda_available, "PyTorch CUDA device unavailable")
    if COMMIT_ID:
        check(expected.startswith(COMMIT_ID.removeprefix("g")), "LMCache build commit mismatch")
    result = {
        "lmcache_version": lmcache_version, "lmcache_path": str(lmcache_file),
        "lmcache_build_commit": COMMIT_ID, "native_path": str(native_file),
        "cuda_ops_path": str(cuda_ops_file), "redis_native_path": str(redis_native_file),
        "vllm_version": vllm_version, "vllm_path": vllm.__file__,
        "connector_module": module.__module__, "connector_path": str(connector_file),
        "torch": torch.__version__, "torch_cuda": torch_cuda,
        "torch_cxx11_abi": torch_abi, "cuda_available": cuda_available,
        "grpc_client": GrpcMultiprocessClient.__module__,
    }
    if cuda_available:
        result["gpu"] = torch.cuda.get_device_name(0)
        result["gpu_bytes"] = torch.cuda.get_device_properties(0).total_memory
        result["gpu_capability"] = torch.cuda.get_device_capability(0)
        result["torch_arch_list"] = torch.cuda.get_arch_list()
        check("RTX 5050" in result["gpu"] and result["gpu_capability"] == (12, 0)
              and 7 * 2**30 <= result["gpu_bytes"] <= 8 * 2**30,
              "expected an RTX 5050 with approximately 8 GiB and SM 12.0 on device 0")
        try:
            check((torch.ones(4, device="cuda") + 2).sum().item() == 12,
                  "CUDA kernel returned an unexpected result")
            torch.cuda.synchronize()
            result["torch_cuda_kernel"] = "completed"
        except Exception as error:
            report["errors"].append(f"CUDA kernel: {error}")
    return result


report["revision"] = command("git", "-C", str(repo), "rev-parse", "HEAD")
report["working_tree"] = command("git", "-C", str(repo), "status", "--short",
                                 "--untracked-files=normal")
check(report["revision"] == expected, "unexpected LMCache checkout revision")
check(not command("git", "-C", str(repo), "status", "--porcelain", "--", *code_paths),
      "tracked or untracked application/build changes in the checkout")
check(sys.prefix != sys.base_prefix, "activate the isolated smoke virtual environment")
check(sys.version_info[:2] == (3, 12), "smoke recipe expects Python 3.12")
check("wsl2" in platform.release().lower(), "expected a WSL2 kernel")
os_release = Path("/etc/os-release")
report["os_release"] = os_release.read_text(encoding="utf-8") if os_release.exists() else ""
check('ID=ubuntu' in report["os_release"] and 'VERSION_ID="24.04"' in report["os_release"],
      "expected Ubuntu 24.04")
collect("driver", lambda: command("nvidia-smi"))
collect("nvcc", lambda: command("nvcc", "--version"))
check("release 13.0" in report.get("nvcc", ""), "expected a CUDA 13.0 build toolkit")
collect("packages", package_probe)
collect("pip_check", lambda: command(sys.executable, "-m", "pip", "check"))
report["cli_paths"] = {name: shutil.which(name) for name in ("lmcache", "vllm")}
if os.environ.get("SMOKE_CHECK_REDIS", "1") == "1":
    host = os.environ.get("SMOKE_REDIS_HOST", "127.0.0.1")
    port = os.environ.get("SMOKE_REDIS_PORT", "16379")
    collect("redis_ping", lambda: command("redis-cli", "-h", host, "-p", port, "PING"))
    check(report.get("redis_ping") == "PONG", "Redis PING did not return PONG")

print(json.dumps(report, indent=2))
sys.exit(bool(report["errors"]))
PY
