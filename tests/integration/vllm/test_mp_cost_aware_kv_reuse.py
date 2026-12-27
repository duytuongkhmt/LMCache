# SPDX-License-Identifier: Apache-2.0
"""Drive Cost-Aware prefix planning through the existing gRPC contract."""

# Standard
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock
import shutil
import subprocess
import threading
import time

# Third Party
import pytest
import torch

# First Party
from lmcache.v1.client.transport.factory import RequestClientFactory
from lmcache.v1.common.attn_window import AttnWindowDesc
from lmcache.v1.common.custom_types import IPCCacheServerKey
from lmcache.v1.common.token_hasher import TokenHasher
from lmcache.v1.distributed.api import (
    DEFAULT_SHARD_REPLICATION_DESC,
    MemoryLayoutDesc,
    ObjectKey,
    ipc_key_to_object_keys,
)
from lmcache.v1.distributed.config import (
    EvictionConfig,
    L1ManagerConfig,
    L1MemoryManagerConfig,
    L2AdaptersConfig,
    StorageManagerConfig,
)
from lmcache.v1.distributed.cost_aware.estimator import (
    RetrievalCalibration,
    RetrievalKey,
)
from lmcache.v1.distributed.cost_aware.integration import CostAwareRuntime
from lmcache.v1.distributed.cost_aware.profile import load_profile
from lmcache.v1.distributed.error import L1Error
from lmcache.v1.distributed.key_codec import encode_storage_key
from lmcache.v1.distributed.l2_adapters.config import L2AdapterConfigBase
from lmcache.v1.distributed.l2_adapters.fault_inject_l2_adapter import (
    FaultInjectL2AdapterConfig,
)
from lmcache.v1.distributed.l2_adapters.resp_l2_adapter import RESPL2AdapterConfig
from lmcache.v1.distributed.storage_manager import l1_owners_of
from lmcache.v1.mp_observability import event_bus as event_bus_module
from lmcache.v1.mp_observability.event import Event, EventType
from lmcache.v1.mp_observability.event_bus import EventBus, EventBusConfig
from lmcache.v1.multiprocess.config import MPServerConfig
from lmcache.v1.multiprocess.engine_context import MPCacheServerContext
from lmcache.v1.multiprocess.modules.engine_driven_transfer import (
    EngineDrivenTransferModule,
)
from lmcache.v1.multiprocess.modules.lookup import (
    LookupModule,
    engine_reports_first_prefill,
)
from lmcache.v1.multiprocess.transport.server_factory import create_request_server
from lmcache.v1.transport.request_client import RequestClient
from tests.v1.distributed.test_cost_aware_profile import profile_file as profile_file
from tests.v1.distributed.test_cost_aware_profile_cli import (
    profile_inputs as profile_inputs,
)

CHUNK = 16
TOKENS = tuple(range(64))
TIMEOUT = 10.0
EXPIRY = datetime(2099, 1, 1, tzinfo=timezone.utc)
LAYOUT = MemoryLayoutDesc([torch.Size([CHUNK, 8])], [torch.float32])


def lookup_key(
    request_id: str, *, start: int = 0, apc: int | None = 0, end: int = 32
) -> IPCCacheServerKey:
    """Use packed input tokens with the existing connector APC hint."""
    return IPCCacheServerKey.from_token_ids(
        "model",
        1,
        None,
        TOKENS,
        start=start,
        end=end,
        request_id=request_id,
        request_configs={}
        if apc is None
        else {"lmcache.hint.engine_computed_tokens": apc},
    )


@dataclass
class Harness:
    """A live gRPC client and the matching cache server context."""

    client: RequestClient
    ctx: MPCacheServerContext
    calibrated: list[RetrievalKey]
    keys: list[ObjectKey]
    events: list[Event]

    def lookup(self, key: IPCCacheServerKey) -> int | None:
        """Submit LOOKUP and consume the returned absolute prefix boundary."""
        assert self.client.lookup(key, 1).result(timeout=TIMEOUT) is None
        return self.client.wait_prefetch_status(key.request_id, TIMEOUT).result(
            timeout=TIMEOUT + 1
        )

    def snapshot(self) -> dict:
        """Return observable state of the L1 manager."""
        return self.ctx.storage_manager.report_status()["l1_manager"]


@pytest.fixture
def make_server(
    free_tcp_port: int,
    profile_file: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Callable[..., Harness]]:
    """Start an isolated MP server with optional test-only calibrated costs."""
    with ExitStack() as resources:
        bus = EventBus(EventBusConfig())
        monkeypatch.setattr(event_bus_module, "_global_bus", bus)
        bus.start()
        resources.callback(bus.stop)

        def start(
            cost_ms: float | None,
            *,
            enabled: bool = True,
            seed: bool = True,
            redis_port: int | None = None,
            calibration_gate: tuple[threading.Event, threading.Event] | None = None,
            seed_end: int = 32,
            read_ttl_seconds: int = 300,
            fail_payload: bool = False,
            verify: Callable[[IPCCacheServerKey], bool] = (
                lambda key: key.request_id != "unverified"
            ),
        ) -> Harness:
            path, fingerprint = profile_file
            profile = load_profile(path, fingerprint=fingerprint)
            calls: list[RetrievalKey] = []
            events: list[Event] = []
            stored: set[ObjectKey] = set()
            l2_ready = threading.Event()
            key = lookup_key("seed", end=seed_end)
            hashes = TokenHasher(CHUNK, "blake3").compute_packed_chunk_hashes(
                key.token_bytes
            )[: seed_end // CHUNK]
            keys = ipc_key_to_object_keys(
                key, hashes, [0], DEFAULT_SHARD_REPLICATION_DESC
            )[0]

            def on_store(event: Event) -> None:
                stored.update(event.metadata["keys"])
                if stored.issuperset(keys):
                    l2_ready.set()

            bus.subscribe(EventType.L2_KEYS_STORED, on_store)
            bus.subscribe(EventType.L2_PREFETCH_LOAD_SUBMITTED, events.append)

            def calibration(key: RetrievalKey) -> RetrievalCalibration | None:
                calls.append(key)
                if calibration_gate is not None:
                    entered, release = calibration_gate
                    entered.set()
                    if not release.wait(TIMEOUT):
                        raise TimeoutError("test did not release the evaluator")
                if cost_ms is None:
                    return None
                return RetrievalCalibration(
                    key,
                    "fixture-profile",
                    "fixture",
                    EXPIRY,
                    0 if key.tier == "l1" else cost_ms / 2,
                    cost_ms if key.tier == "l1" else cost_ms / 2,
                    0,
                )

            runtime = (
                CostAwareRuntime(
                    profile, calibration_for=calibration, allow_fixture=True
                )
                if enabled
                else None
            )
            adapters: list[L2AdapterConfigBase] = []
            if redis_port is not None:
                resp = RESPL2AdapterConfig("127.0.0.1", redis_port, num_workers=2)
                adapters.append(
                    FaultInjectL2AdapterConfig(resp, rate=0, seed=0, gap_indices=(0,))
                    if fail_payload
                    else resp
                )
            cfg = StorageManagerConfig(
                l1_manager_config=L1ManagerConfig(
                    memory_config=L1MemoryManagerConfig(
                        size_in_bytes=4 * 1024 * 1024, use_lazy=False, shm_name=""
                    ),
                    read_ttl_seconds=read_ttl_seconds,
                ),
                l2_adapter_config=L2AdaptersConfig(adapters=adapters),
                eviction_config=EvictionConfig(eviction_policy="LRU"),
            )
            ctx = MPCacheServerContext(cfg, chunk_size=CHUNK, cost_aware=runtime)
            resources.callback(ctx.close)
            ctx.layout_desc_registry.register(
                "model",
                1,
                LAYOUT,
                chunk_size=CHUNK,
                hash_algorithm="blake3",
                attn_desc=AttnWindowDesc(num_chunks_in_sw=[-1]),
            )
            lookup = LookupModule(
                ctx,
                cost_aware_enabled=enabled,
                verify_first_prefill=verify,
            )
            resources.callback(lookup.close)
            transfer = EngineDrivenTransferModule(ctx)
            resources.callback(transfer.close)
            server = create_request_server(
                [transfer, lookup], MPServerConfig(host="127.0.0.1", port=free_tcp_port)
            )
            server.start()
            resources.callback(server.close)
            client = RequestClientFactory.create(f"grpc://127.0.0.1:{free_tcp_port}")
            resources.callback(client.close)
            if seed:
                reserved = ctx.storage_manager.reserve_write(keys, LAYOUT)
                assert set(reserved) == set(keys)
                for obj in reserved.values():
                    tensor = obj.get_tensor(0)
                    assert tensor is not None
                    tensor.fill_(7)
                ctx.storage_manager.finish_write(keys, l1_owners_of(reserved))
                if redis_port is not None:
                    assert l2_ready.wait(TIMEOUT)
                    deadline = time.monotonic() + TIMEOUT
                    while (
                        ctx.storage_manager.report_status()["l1_manager"][
                            "read_locked_count"
                        ]
                        and time.monotonic() < deadline
                    ):
                        time.sleep(0.01)
                    assert (
                        ctx.storage_manager.report_status()["l1_manager"][
                            "read_locked_count"
                        ]
                        == 0
                    )
            return Harness(client, ctx, calls, keys, events)

        yield start


@pytest.mark.parametrize(
    "cost,enabled,seed,request_id,apc,expected,calls",
    [
        (9, False, True, "off", 0, 32, 0),
        (0.25, True, True, "load", 0, 32, 1),
        (None, True, True, "fallback", 0, 32, 1),
        (9, True, False, "miss", 0, 0, 0),
        (9, True, True, "recompute", 0, 0, 1),
        (9, True, True, "recompute-apc", 16, 16, 1),
        (9, True, True, "unverified", 0, 32, 0),
        (9, True, True, "no-apc-hint", None, 32, 0),
    ],
)
def test_l1_lookup_contract(
    make_server: Callable[..., Harness],
    cost: float | None,
    enabled: bool,
    seed: bool,
    request_id: str,
    apc: int | None,
    expected: int,
    calls: int,
) -> None:
    """Cover OFF, LOAD, FALLBACK, MISS and RECOMPUTE on the synchronous path."""
    server = make_server(cost, enabled=enabled, seed=seed)
    key = lookup_key(request_id, start=16 if apc == 16 else 0, apc=apc)
    assert server.lookup(key) == expected
    assert [item.tier for item in server.calibrated] == ["l1"] * calls
    if expected > key.start:
        server.client.free_lookup_locks(key, 1).result(timeout=TIMEOUT)
    server.client.end_session(request_id).result(timeout=TIMEOUT)
    assert server.snapshot()["read_locked_count"] == 0
    assert server.snapshot()["staging_bytes"] == 0


@pytest.mark.parametrize("hint,expected", [(True, 0), (False, 32), (None, 32)])
def test_connector_hint_verifies_first_prefill(
    make_server: Callable[..., Harness], hint: bool | None, expected: int
) -> None:
    """Only an explicit first-prefill hint makes a hit eligible to be declined."""
    server = make_server(9, verify=engine_reports_first_prefill)
    key = lookup_key("hinted")
    assert key.request_configs is not None
    if hint is not None:
        key.request_configs["lmcache.hint.first_prefill"] = hint
    assert server.lookup(key) == expected
    assert len(server.calibrated) == (1 if hint else 0)
    if expected:
        server.client.free_lookup_locks(key, 1).result(timeout=TIMEOUT)
    server.client.end_session(key.request_id).result(timeout=TIMEOUT)
    assert server.snapshot()["read_locked_count"] == 0


@pytest.fixture
def redis_port(
    free_tcp_port_factory: Callable[[], int], tmp_path: Path
) -> Iterator[int]:
    """Start a loopback-only Redis for real RESP payload and lookup I/O."""
    if not shutil.which("redis-server") or not shutil.which("redis-cli"):
        pytest.skip("requires redis-server and redis-cli")
    port = free_tcp_port_factory()
    process = subprocess.Popen(
        [
            "redis-server",
            "--bind",
            "127.0.0.1",
            "--port",
            str(port),
            "--dir",
            str(tmp_path),
            "--save",
            "",
            "--appendonly",
            "no",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            reply = subprocess.run(
                ["redis-cli", "-p", str(port), "PING"], capture_output=True, check=False
            )
            if reply.stdout.strip() == b"PONG":
                break
            time.sleep(0.05)
        else:
            pytest.fail("Redis never became ready")
        yield port
    finally:
        process.terminate()
        process.wait(timeout=TIMEOUT)


@pytest.mark.parametrize("tier,evicted", [("l1", 0), ("l2", 2), ("mixed", 1)])
@pytest.mark.parametrize("recompute", [True, False], ids=["recompute", "load"])
def test_daemon_lookup_contract(
    make_server: Callable[..., Harness],
    redis_port: int,
    tier: str,
    evicted: int,
    recompute: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify tier selection, payload submission and cleanup with a RESP adapter."""
    server = make_server(9 if recompute else 0.25, redis_port=redis_port)
    assert server.ctx.storage_manager.delete_l1_keys(server.keys[:evicted]) == (
        evicted,
        0,
    )
    manager = server.ctx.storage_manager.l1_managers()[0]
    reserve = Mock(wraps=manager.reserve_write)
    monkeypatch.setattr(manager, "reserve_write", reserve)
    key = lookup_key("daemon")
    assert server.lookup(key) == (0 if recompute else 32)
    assert [item.tier for item in server.calibrated] == [tier]
    if not recompute:
        server.client.free_lookup_locks(key, 1).result(timeout=TIMEOUT)
    server.client.end_session(key.request_id).result(timeout=TIMEOUT)
    bus = server.ctx.event_bus
    bus.stop()
    bus.start()
    assert len(server.events) == (1 if evicted and not recompute else 0)
    assert reserve.call_count == (1 if evicted and not recompute else 0)
    assert server.snapshot()["staging_bytes"] == 0
    assert server.snapshot()["read_locked_count"] == 0


@pytest.mark.parametrize("consume_other", [False, True])
def test_recompute_preserves_other_readers(
    make_server: Callable[..., Harness],
    consume_other: bool,
) -> None:
    """Decline a shared prefix while another attempt owns its read locks."""
    server = make_server(9)
    other = lookup_key("unverified")
    server.client.lookup(other, 1).result(timeout=TIMEOUT)
    if consume_other:
        assert (
            server.client.wait_prefetch_status(other.request_id, TIMEOUT).result(
                timeout=TIMEOUT + 1
            )
            == 32
        )
    assert server.snapshot()["read_locked_count"] == 2
    declined = lookup_key("declined")
    assert server.lookup(declined) == 0
    server.client.end_session(declined.request_id).result(timeout=TIMEOUT)
    assert server.ctx.storage_manager.delete_l1_keys(server.keys) == (0, 2)
    if consume_other:
        server.client.free_lookup_locks(other, 1).result(timeout=TIMEOUT)
    server.client.end_session(other.request_id).result(timeout=TIMEOUT)
    assert server.snapshot()["read_locked_count"] == 0
    assert server.ctx.storage_manager.delete_l1_keys(server.keys) == (2, 0)


def test_wait_timeout_then_abort(
    make_server: Callable[..., Harness],
    redis_port: int,
) -> None:
    """Abandon a pending daemon attempt, then let its declined plan settle."""
    entered, release = threading.Event(), threading.Event()
    server = make_server(9, redis_port=redis_port, calibration_gate=(entered, release))
    assert server.ctx.storage_manager.delete_l1_keys(server.keys[:1]) == (1, 0)
    key = lookup_key("timeout")
    try:
        server.client.lookup(key, 1).result(timeout=TIMEOUT)
        assert entered.wait(TIMEOUT)
        assert (
            server.client.wait_prefetch_status(key.request_id, 0.05).result(
                timeout=TIMEOUT
            )
            is None
        )
        server.client.end_session(key.request_id).result(timeout=TIMEOUT)
    finally:
        release.set()
    deadline = time.monotonic() + TIMEOUT
    while server.snapshot()["read_locked_count"] and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.snapshot()["read_locked_count"] == 0
    assert server.snapshot()["staging_bytes"] == 0
    assert len(server.calibrated) == 1
    assert (
        server.client.query_prefetch_status(key.request_id).result(timeout=TIMEOUT) == 0
    )


def test_full_hit_without_replay_evidence_keeps_wire_boundary(
    make_server: Callable[..., Harness],
) -> None:
    """Leave final-token allocation to the connector for an unverified full hit."""
    server = make_server(9, seed_end=64)
    key = lookup_key("full-hit", end=64)
    assert server.lookup(key) == 64
    assert not server.calibrated
    server.client.free_lookup_locks(key, 1).result(timeout=TIMEOUT)
    server.client.end_session(key.request_id).result(timeout=TIMEOUT)
    assert server.snapshot()["read_locked_count"] == 0


@pytest.mark.parametrize(
    "apc,expected_boundary,calibration_calls",
    [(16, 16, 1), (0, 32, 0)],
    ids=["start-covered-by-apc", "start-not-covered-by-apc"],
)
def test_recompute_requires_apc_to_cover_lookup_start(
    make_server: Callable[..., Harness],
    apc: int,
    expected_boundary: int,
    calibration_calls: int,
) -> None:
    """Return the absolute start on decline and the baseline on uncovered start."""
    server = make_server(9)
    key = lookup_key("nonzero-start", start=16, apc=apc)
    assert server.lookup(key) == expected_boundary
    assert len(server.calibrated) == calibration_calls
    if expected_boundary > key.start:
        server.client.free_lookup_locks(key, 1).result(timeout=TIMEOUT)
    server.client.end_session(key.request_id).result(timeout=TIMEOUT)
    assert server.snapshot()["read_locked_count"] == 0


def test_partial_reservation_failure_keeps_only_the_live_prefix(
    make_server: Callable[..., Harness],
    redis_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retain the L1 prefix after an L2 staging failure without deciding twice."""
    server = make_server(0.25, redis_port=redis_port)
    assert server.ctx.storage_manager.delete_l1_keys(server.keys[1:]) == (1, 0)
    manager = server.ctx.storage_manager.l1_managers()[0]

    def no_space(*, keys: list[ObjectKey], **kwargs) -> dict:
        return {key: (L1Error.OUT_OF_MEMORY, None) for key in keys}

    monkeypatch.setattr(manager, "reserve_write", no_space)
    key = lookup_key("partial")
    assert server.lookup(key) == 16
    assert [item.tier for item in server.calibrated] == ["mixed"]
    assert server.snapshot()["read_locked_count"] == 1
    assert server.snapshot()["staging_bytes"] == 0
    server.client.free_lookup_locks(lookup_key(key.request_id, end=16), 1).result(
        timeout=TIMEOUT
    )
    server.client.end_session(key.request_id).result(timeout=TIMEOUT)
    assert server.snapshot()["read_locked_count"] == 0


def test_payload_failure_after_probe_keeps_only_the_live_prefix(
    make_server: Callable[..., Harness],
    redis_port: int,
) -> None:
    """A failed L2 load result leaves only the successful L1 prefix published."""
    server = make_server(0.25, redis_port=redis_port, fail_payload=True)
    assert server.ctx.storage_manager.delete_l1_keys(server.keys[1:]) == (1, 0)
    key = lookup_key("payload-failure")
    assert server.lookup(key) == 16
    assert [item.tier for item in server.calibrated] == ["mixed"]
    assert server.snapshot()["staging_bytes"] == 0
    server.client.free_lookup_locks(lookup_key(key.request_id, end=16), 1).result(
        timeout=TIMEOUT
    )
    server.client.end_session(key.request_id).result(timeout=TIMEOUT)
    assert server.snapshot()["read_locked_count"] == 0


def test_resp_key_deleted_after_probe_settles_mixed_lookup(
    make_server: Callable[..., Harness],
    redis_port: int,
) -> None:
    """Publish the surviving prefix when Redis loses a key after EXISTS."""
    entered, release = threading.Event(), threading.Event()
    server = make_server(
        0.25, redis_port=redis_port, calibration_gate=(entered, release)
    )
    assert server.ctx.storage_manager.delete_l1_keys(server.keys[1:]) == (1, 0)
    key = lookup_key("resp-key-deleted")
    try:
        server.client.lookup(key, 1).result(timeout=TIMEOUT)
        assert entered.wait(TIMEOUT)
        deleted = subprocess.run(
            ["redis-cli", "-p", str(redis_port), "-x", "DEL"],
            input=encode_storage_key(server.keys[1]).encode(),
            capture_output=True,
            check=True,
            timeout=TIMEOUT,
        )
        assert deleted.stdout.strip() == b"1"
    finally:
        release.set()

    assert (
        server.client.wait_prefetch_status(key.request_id, 2).result(timeout=TIMEOUT)
        == 16
    )
    assert server.snapshot()["staging_bytes"] == 0
    server.client.free_lookup_locks(lookup_key(key.request_id, end=16), 1).result(
        timeout=TIMEOUT
    )
    server.client.end_session(key.request_id).result(timeout=TIMEOUT)
    assert server.snapshot()["read_locked_count"] == 0

    assert server.ctx.storage_manager.delete_l1_keys(server.keys[:1]) == (1, 0)
    retry = lookup_key("unverified", end=16)
    assert server.lookup(retry) == 16
    server.client.free_lookup_locks(retry, 1).result(timeout=TIMEOUT)
    server.client.end_session(retry.request_id).result(timeout=TIMEOUT)
    assert server.snapshot()["staging_bytes"] == 0
    assert server.snapshot()["read_locked_count"] == 0


def test_resp_payload_timeout_then_abort(
    make_server: Callable[..., Harness],
    redis_port: int,
) -> None:
    """Release an abandoned attempt after the in-flight Redis GET finishes."""
    entered, release = threading.Event(), threading.Event()
    server = make_server(
        0.25, redis_port=redis_port, calibration_gate=(entered, release)
    )
    assert server.ctx.storage_manager.delete_l1_keys(server.keys[1:]) == (1, 0)
    key = lookup_key("resp-payload-timeout")
    redis_cli = ["redis-cli", "-p", str(redis_port)]
    try:
        server.client.lookup(key, 1).result(timeout=TIMEOUT)
        assert entered.wait(TIMEOUT)
        paused = subprocess.run(
            [*redis_cli, "CLIENT", "PAUSE", "5000", "ALL"],
            capture_output=True,
            check=True,
            timeout=TIMEOUT,
        )
        assert paused.stdout.strip() == b"OK"
        release.set()
        deadline = time.monotonic() + 2
        while not server.snapshot()["staging_bytes"] and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.snapshot()["staging_bytes"] > 0
        assert (
            server.client.wait_prefetch_status(key.request_id, 0.05).result(
                timeout=TIMEOUT
            )
            is None
        )
        server.client.end_session(key.request_id).result(timeout=TIMEOUT)
    finally:
        release.set()
        subprocess.run(
            [*redis_cli, "CLIENT", "UNPAUSE"],
            capture_output=True,
            check=True,
            timeout=TIMEOUT,
        )

    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        state = server.ctx.storage_manager.report_status()
        if state["prefetch_controller"]["in_flight_request_count"] == 0:
            break
        time.sleep(0.01)
    assert state["prefetch_controller"]["in_flight_request_count"] == 0
    assert state["l1_manager"]["staging_bytes"] == 0
    assert state["l1_manager"]["read_locked_count"] == 0
    assert (
        server.client.query_prefetch_status(key.request_id).result(timeout=TIMEOUT) == 0
    )
    retry = lookup_key("resp-payload-retry")
    assert server.lookup(retry) == 32
    server.client.free_lookup_locks(retry, 1).result(timeout=TIMEOUT)
    server.client.end_session(retry.request_id).result(timeout=TIMEOUT)
    assert server.snapshot()["read_locked_count"] == 0


def test_consumed_abort_without_free_settles_at_read_ttl(
    make_server: Callable[..., Harness],
) -> None:
    """An already-published Load retains ownership until the baseline TTL."""
    server = make_server(0.25, read_ttl_seconds=2)
    key = lookup_key("consumed-abort")
    assert server.lookup(key) == 32
    server.client.end_session(key.request_id).result(timeout=TIMEOUT)
    assert server.snapshot()["read_locked_count"] == 2
    deadline = time.monotonic() + TIMEOUT
    while server.snapshot()["read_locked_count"] and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.snapshot()["read_locked_count"] == 0
    assert server.ctx.storage_manager.delete_l1_keys(server.keys) == (2, 0)
