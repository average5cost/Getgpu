"""Tests verifying quota-based auto-acquire, auto-downgrade to monitor-only, and safety guards."""

from __future__ import annotations

import asyncio
from pathlib import Path

from getgpu.adapters.mock import MockAutoDLAdapter
from getgpu.config import RuntimeSettings
from getgpu.engine.matcher import match_gpu_priority
from getgpu.engine.scheduler import MonitorEngine
from getgpu.models import AcquireMode, MonitorTaskCreate, TaskState
from getgpu.notifiers.manager import NotificationManager
from getgpu.storage import Storage


def _build_env(tmp_path: Path, adapter: MockAutoDLAdapter):
    storage = Storage(tmp_path / "test.db")
    settings = RuntimeSettings(adapter="mock")
    notifier = NotificationManager(settings)
    sent: list[tuple[str, str]] = []
    notifier.register_desktop_hook(lambda title, body: sent.append((title, body)))
    engine = MonitorEngine(storage=storage, settings=settings, notifier=notifier, adapter=adapter)
    return storage, engine, sent


def test_series_pattern_priority() -> None:
    patterns = ["RTX 4090", "40系", "RTX 3090"]
    assert match_gpu_priority("RTX 4090", patterns) == 0
    assert match_gpu_priority("RTX 4080 Super", patterns) == 1
    assert match_gpu_priority("RTX 3090", patterns) == 2
    assert match_gpu_priority("RTX 2080 Ti", patterns) is None


def test_acquire_one_then_lock_monitor_only(tmp_path: Path) -> None:
    adapter = MockAutoDLAdapter()
    storage, engine, sent = _build_env(tmp_path, adapter)
    task = storage.create_task(
        MonitorTaskCreate(
            name="实验-40系或3090",
            gpu_patterns=["RTX 4090", "40系", "RTX 3090"],
            max_price_per_hour=3.0,
            quota_cards=1,
            acquire_mode=AcquireMode.NEW_ONLY,
            image_uuid="pytorch-2.5",
            only_when_zero_running=True,
            dry_run=False,
        )
    )

    async def _poll_once() -> None:
        await engine.run_once()
        await engine.flush_notifications()

    asyncio.run(_poll_once())
    updated = storage.get_task(task.id)
    assert updated is not None
    assert updated.acquired_cards == 1
    assert updated.state == TaskState.MONITOR_ONLY
    assert engine.poll_mode == "monitor"
    assert any("已拿下显卡" in title for title, _ in sent)
    assert sum(1 for i in adapter.instances if i.is_running) == 1

    # Simulate user shutting down the instance: locked MONITOR_ONLY must NOT buy again!
    for inst in adapter.instances:
        inst.status = "shutdown"
    asyncio.run(engine.run_once())
    assert sum(1 for i in adapter.instances if i.is_running) == 0
    assert storage.get_task(task.id).acquired_cards == 1  # type: ignore[union-attr]


def test_multi_card_quota_and_power_on_first(tmp_path: Path) -> None:
    adapter = MockAutoDLAdapter()
    storage, engine, _ = _build_env(tmp_path, adapter)
    task = storage.create_task(
        MonitorTaskCreate(
            name="先唤醒旧3090再补1张4090",
            gpu_patterns=["RTX 4090", "RTX 3090"],
            max_price_per_hour=3.0,
            quota_cards=2,
            acquire_mode=AcquireMode.POWER_ON_FIRST,
            image_uuid="pytorch-2.5",
            only_when_zero_running=True,
            dry_run=False,
        )
    )

    # Poll 1: powers on existing shutdown 3090 (1/2)
    asyncio.run(engine.run_once())
    t1 = storage.get_task(task.id)
    assert t1 is not None and t1.acquired_cards == 1 and t1.state == TaskState.ARMED

    # Poll 2: rents 1 new RTX 4090 -> hits quota (2/2) -> locks to MONITOR_ONLY
    asyncio.run(engine.run_once())
    t2 = storage.get_task(task.id)
    assert t2 is not None and t2.acquired_cards == 2 and t2.state == TaskState.MONITOR_ONLY

    # Poll 3: must not acquire a 3rd card
    asyncio.run(engine.run_once())
    assert storage.get_task(task.id).acquired_cards == 2  # type: ignore[union-attr]


def test_skip_acquire_when_already_has_running_card(tmp_path: Path) -> None:
    adapter = MockAutoDLAdapter()
    adapter.instances[0].status = "running"
    storage, engine, _ = _build_env(tmp_path, adapter)
    task = storage.create_task(
        MonitorTaskCreate(
            name="仅0卡时才拿",
            gpu_patterns=["RTX 4090", "RTX 3090"],
            quota_cards=1,
            acquire_mode=AcquireMode.NEW_ONLY,
            image_uuid="pytorch-2.5",
            only_when_zero_running=True,
            dry_run=False,
        )
    )

    asyncio.run(engine.run_once())
    t = storage.get_task(task.id)
    assert t is not None and t.acquired_cards == 0 and t.state == TaskState.ARMED


def _make_fake_jwt(exp: int) -> str:
    import base64
    import json

    b64 = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{b64({'alg': 'HS256'})}.{b64({'exp': exp})}.sig"


def test_jwt_expiry_warning_fires_once(tmp_path: Path) -> None:
    import time
    from getgpu.token_utils import inspect_jwt_token

    soon_exp = int(time.time()) + 3600  # 1 hour left (< 24h)
    token = _make_fake_jwt(soon_exp)
    info = inspect_jwt_token(token)
    assert info["status"] == "expiring_soon"
    assert info["exp"] == soon_exp

    adapter = MockAutoDLAdapter()
    storage = Storage(tmp_path / "jwt.db")
    settings = RuntimeSettings(adapter="mock", autodl_token=token)
    notifier = NotificationManager(settings)
    sent: list[str] = []
    notifier.register_desktop_hook(lambda title, _body: sent.append(title))
    engine = MonitorEngine(storage=storage, settings=settings, notifier=notifier, adapter=adapter)

    asyncio.run(engine.run_once())
    asyncio.run(engine.run_once())  # Second poll must NOT duplicate warning
    warnings = [t for t in sent if "即将过期" in t]
    assert len(warnings) == 1


def test_chinese_region_priority_prefers_neimeng() -> None:
    from getgpu.engine.matcher import select_market_candidates
    from getgpu.models import MarketMachine, MonitorTask

    machines = [
        MarketMachine(machine_id="m1", region_sign="bj-B1", gpu_name="RTX 3090", gpu_idle_num=2, price_per_hour=1.2),
        MarketMachine(machine_id="m2", region_sign="west-B", gpu_name="RTX 3090", gpu_idle_num=2, price_per_hour=1.3),
        MarketMachine(machine_id="m3", region_sign="nm-B1", gpu_name="RTX 3090", gpu_idle_num=1, price_per_hour=1.4),
        MarketMachine(machine_id="m4", region_sign="cq-A1", gpu_name="RTX 3090", gpu_idle_num=3, price_per_hour=1.35),
    ]
    task = MonitorTask(
        id="t-reg",
        name="3090内蒙优先",
        gpu_patterns=["RTX 3090"],
        regions=["内蒙", "西北", "重庆", "北京A"],
        max_price_per_hour=2.5,
    )
    picked = select_market_candidates(task, machines, required_gpus=1)
    # bj-B1 (北京B区) excluded; nm-B1 (内蒙) beats west-B (西北) beats cq-A1 (重庆)
    assert [m.machine_id for m in picked] == ["m3", "m2", "m4"]


def test_anti_collision_prefers_more_idle_and_region_expansion() -> None:
    from getgpu.engine.matcher import select_market_candidates
    from getgpu.models import MarketMachine, MonitorTask
    from getgpu.regions import resolve_region_signs

    signs = resolve_region_signs(["内蒙", "重庆"])
    assert "nm-B1" in signs and "cq-A1" in signs and "west-B" not in signs

    machines = [
        MarketMachine(machine_id="cheap-1", region_sign="nm-B1", gpu_name="RTX 3090", gpu_idle_num=1, price_per_hour=1.20),
        MarketMachine(machine_id="safe-4", region_sign="nm-B1", gpu_name="RTX 3090", gpu_idle_num=4, price_per_hour=1.38),
    ]
    task_safe = MonitorTask(
        id="t-safe", name="防撞车", gpu_patterns=["RTX 3090"],
        regions=["内蒙"], max_price_per_hour=2.0, prefer_more_idle=True,
    )
    assert select_market_candidates(task_safe, machines, 1)[0].machine_id == "safe-4"

    task_cheap = task_safe.model_copy(update={"prefer_more_idle": False})
    assert select_market_candidates(task_cheap, machines, 1)[0].machine_id == "cheap-1"


def test_filter_autodl_ghost_machines() -> None:
    from getgpu.adapters.autodl_web import _is_rentable_machine

    # Real full-slot host (151/151) -> must be rejected
    assert not _is_rentable_machine(
        {"gpu_idle_num": 1, "payg": True, "on_line": 2, "health_status": 0, "heart_status": 0, "binding_instance_num": 151, "max_instance_num": 151}
    )
    # Real maintenance/offline host (on_line=3) -> must be rejected
    assert not _is_rentable_machine(
        {"gpu_idle_num": 7, "payg": True, "on_line": 3, "health_status": 0, "heart_status": 0, "binding_instance_num": 121, "max_instance_num": 156}
    )
    # Real rentable host (on_line=2 and binding < max) -> must pass
    assert _is_rentable_machine(
        {"gpu_idle_num": 1, "payg": True, "on_line": 2, "health_status": 0, "heart_status": 0, "binding_instance_num": 143, "max_instance_num": 144}
    )
