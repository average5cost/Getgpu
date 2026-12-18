"""Background polling scheduler and quota-based auto-acquire state machine."""

from __future__ import annotations

import asyncio
import random
import time
from datetime import datetime, timezone

from getgpu.adapters import build_adapter
from getgpu.adapters.base import (
    AcquireResult,
    AuthExpiredError,
    ProviderAdapter,
    RateLimitError,
)
from getgpu.config import RuntimeSettings
from getgpu.engine.matcher import (
    count_running_gpus,
    select_market_candidates,
    select_shutdown_candidates,
)
from getgpu.models import (
    AcquireMode,
    EventRecord,
    MarketMachine,
    MonitorTask,
    OwnedInstance,
    TaskState,
    utc_now_iso,
)
from getgpu.notifiers.manager import NotificationManager
from getgpu.storage import Storage
from getgpu.token_utils import inspect_jwt_token


def _seconds_since(iso_ts: str | None) -> float:
    if not iso_ts:
        return 1e9
    try:
        dt = datetime.fromisoformat(iso_ts)
        return (datetime.now(timezone.utc) - dt).total_seconds()
    except ValueError:
        return 1e9


class MonitorEngine:
    def __init__(
        self,
        storage: Storage,
        settings: RuntimeSettings,
        notifier: NotificationManager,
        adapter: ProviderAdapter | None = None,
    ) -> None:
        self.storage = storage
        self.settings = settings
        self.notifier = notifier
        self.adapter = adapter or build_adapter(settings)
        self._acquire_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._loop_task: asyncio.Task[None] | None = None
        self._backoff_sec: int = 0
        self._auth_alerted: bool = False
        self._expiring_alerted_exp: int | None = None
        self._full_machine_until: dict[str, float] = {}
        self._last_alert_sig: dict[str, tuple[str, ...]] = {}
        self._instances_fetched_at: float = 0.0
        self._bg_tasks: set[asyncio.Task[object]] = set()

        self.latest_machines: list[MarketMachine] = []
        self.latest_instances: list[OwnedInstance] = []
        self.last_poll_at: str | None = None
        self.last_error: str = ""
        self.paused: bool = False
        self.poll_mode: str = "monitor"  # "armed" | "monitor"

    async def start(self) -> None:
        recovered = self.storage.recover_stuck_acquiring()
        if recovered:
            self.storage.add_event(
                EventRecord(
                    level="warning",
                    event_type="recovery",
                    title=f"启动安全保护：暂停了 {recovered} 个中断的下单任务",
                    detail="上次进程在下单途中退出，已自动置为 PAUSED 防止重复下单。",
                )
            )
        self._stop_event.clear()
        if not self._loop_task or self._loop_task.done():
            self._loop_task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._loop_task:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
        await self.flush_notifications(timeout=5.0)
        await self.adapter.close()

    async def flush_notifications(self, timeout: float = 10.0) -> None:
        if self._bg_tasks:
            await asyncio.wait(list(self._bg_tasks), timeout=timeout)

    def _fire_notify(self, title: str, body: str, badge: str) -> None:
        task = asyncio.create_task(self.notifier.notify(title=title, body=body, badge=badge))
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def reload_settings(self, new_settings: RuntimeSettings) -> None:
        old_adapter = self.adapter
        self.settings = new_settings
        self.notifier.update_settings(new_settings)
        self.adapter = build_adapter(new_settings)
        self._auth_alerted = False
        self._expiring_alerted_exp = None
        self._instances_fetched_at = 0.0
        await old_adapter.close()

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            if not self.paused:
                await self.run_once()
            if self.poll_mode == "armed":
                base = self.settings.armed_poll_interval_sec
                jitter = random.uniform(-0.8, 0.8)
                wait_sec = max(2.0, base + jitter + self._backoff_sec)
            else:
                base = self.settings.poll_interval_sec
                jitter = random.uniform(-self.settings.poll_jitter_sec, self.settings.poll_jitter_sec)
                wait_sec = max(5.0, base + jitter + self._backoff_sec)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=wait_sec)
            except asyncio.TimeoutError:
                continue

    async def _check_token_expiry(self) -> None:
        if not self.settings.autodl_token:
            return
        info = inspect_jwt_token(self.settings.autodl_token)
        if info["status"] != "expiring_soon":
            return
        exp = info.get("exp")
        if exp is None or self._expiring_alerted_exp == exp:
            return
        self._expiring_alerted_exp = exp
        title = f"[GetGPU 预警] AutoDL Token 即将过期（{info['label']}）"
        detail = (
            f"当前子账号 Token 将于 {info.get('expires_at')} 过期。\n"
            "请提前登录 AutoDL 网页控制台获取新的 Authorization Token 并更新，避免影响自动拿卡。"
        )
        self.storage.add_event(
            EventRecord(level="warning", event_type="token_expiring", title=title, detail=detail)
        )
        await self.notifier.notify(title=title, body=detail, badge="Token 预警")

    async def _build_market_query(
        self,
        tasks: list[MonitorTask],
    ) -> tuple[list[str] | None, list[str] | None, int]:
        armed = [t for t in tasks if t.state == TaskState.ARMED]
        if not armed:
            self.poll_mode = "monitor"
            return None, None, 5

        self.poll_mode = "armed"
        all_regions = any(not t.regions for t in armed)
        regions: list[str] | None = None
        if not all_regions:
            regions = []
            for t in armed:
                for r in t.regions:
                    if r.strip() and r.strip() not in regions:
                        regions.append(r.strip())

        patterns: list[str] = []
        for t in armed:
            for p in t.gpu_patterns:
                if p.strip() and p.strip() not in patterns:
                    patterns.append(p.strip())
        gpu_names = await self.adapter.resolve_gpu_type_names(patterns)
        # Single-page fast query when server-side gpu_type_name filter is active; else 2 pages
        max_pages = 1 if gpu_names else 2
        return regions, (gpu_names or None), max_pages

    async def run_once(self, force_refresh_instances: bool = False) -> dict[str, int]:
        await self._check_token_expiry()
        tasks = self.storage.list_tasks()
        try:
            regions, gpu_names, max_pages = await self._build_market_query(tasks)
            now = time.monotonic()
            need_instances = (
                force_refresh_instances
                or self._instances_fetched_at == 0.0
                or (now - self._instances_fetched_at) >= self.settings.instance_sync_interval_sec
            )
            if need_instances:
                machines, instances = await asyncio.gather(
                    self.adapter.list_market_machines(regions=regions, gpu_names=gpu_names, max_pages=max_pages),
                    self.adapter.list_owned_instances(),
                )
                self._instances_fetched_at = time.monotonic()
                self.latest_instances = instances
            else:
                machines = await self.adapter.list_market_machines(
                    regions=regions, gpu_names=gpu_names, max_pages=max_pages
                )
                instances = self.latest_instances

            self.latest_machines = machines
            self.last_poll_at = utc_now_iso()
            self.last_error = ""
            self._backoff_sec = 0
            self._auth_alerted = False
            self._save_market_snapshot(machines)
        except AuthExpiredError as exc:
            self.last_error = str(exc)
            if not self._auth_alerted:
                self._auth_alerted = True
                self.storage.add_event(
                    EventRecord(level="error", event_type="auth_expired", title="AutoDL Token 已失效", detail=str(exc))
                )
                await self.notifier.notify(
                    title="[GetGPU 告警] AutoDL 登录 Token 已失效",
                    body=f"错误详情：{exc}\n请重新获取子账号 Authorization Token 并在设置中更新。",
                    badge="Token 失效",
                )
            return {"machines": 0, "instances": 0, "tasks": 0}
        except RateLimitError as exc:
            self.last_error = str(exc)
            self._backoff_sec = min(300, max(30, (self._backoff_sec or 15) * 2))
            self.storage.add_event(
                EventRecord(level="warning", event_type="rate_limit", title="触发限流，已自动退避", detail=f"{exc}，额外等待 {self._backoff_sec}s")
            )
            return {"machines": 0, "instances": 0, "tasks": 0}
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"轮询异常: {exc}"
            return {"machines": 0, "instances": 0, "tasks": 0}

        for task in tasks:
            if task.state == TaskState.PAUSED:
                continue
            await self._process_task(task, machines, self.latest_instances)
        # Re-evaluate poll_mode after state transitions (e.g. ARMED -> MONITOR_ONLY)
        after_tasks = self.storage.list_tasks()
        self.poll_mode = "armed" if any(t.state == TaskState.ARMED for t in after_tasks) else "monitor"
        return {"machines": len(machines), "instances": len(self.latest_instances), "tasks": len(after_tasks)}

    def _save_market_snapshot(self, machines: list[MarketMachine]) -> None:
        agg: dict[tuple[str, str], tuple[int, float]] = {}
        for m in machines:
            key = (m.region_sign, m.gpu_name)
            idle, min_p = agg.get(key, (0, 9999.0))
            agg[key] = (idle + m.gpu_idle_num, min(min_p, m.price_per_hour or min_p))
        rows = [(r, g, idle, 0.0 if mp >= 9999 else mp) for (r, g), (idle, mp) in agg.items() if idle > 0]
        self.storage.record_snapshots(rows)

    async def _process_task(
        self,
        task: MonitorTask,
        machines: list[MarketMachine],
        instances: list[OwnedInstance],
    ) -> None:
        if task.state == TaskState.ARMED:
            remaining = task.quota_cards - task.acquired_cards
            if remaining <= 0:
                task.state = TaskState.MONITOR_ONLY
                self.storage.save_task(task)
                return

            running = count_running_gpus(task, instances)
            should_acquire = (
                (running == 0 or task.acquired_cards > 0)
                if task.only_when_zero_running
                else (running < task.quota_cards)
            )
            if should_acquire:
                acquired = await self._try_acquire(task, machines, instances, remaining)
                if acquired:
                    return
            await self._notify_idle_availability(task, machines)
        elif task.state == TaskState.MONITOR_ONLY:
            await self._notify_idle_availability(task, machines)

    async def _try_acquire(
        self,
        task: MonitorTask,
        machines: list[MarketMachine],
        instances: list[OwnedInstance],
        remaining: int,
    ) -> bool:
        async with self._acquire_lock:
            fresh = self.storage.get_task(task.id)
            if not fresh or fresh.state != TaskState.ARMED:
                return False
            remaining = fresh.quota_cards - fresh.acquired_cards
            if remaining <= 0:
                fresh.state = TaskState.MONITOR_ONLY
                self.storage.save_task(fresh)
                return False

            cache_age = time.monotonic() - self._instances_fetched_at
            if self._instances_fetched_at == 0.0 or cache_age >= self.settings.instance_sync_interval_sec:
                live_instances = await self.adapter.list_owned_instances()
                self.latest_instances = live_instances
                self._instances_fetched_at = time.monotonic()
            else:
                live_instances = instances
            running = count_running_gpus(fresh, live_instances)
            if fresh.only_when_zero_running and fresh.acquired_cards == 0 and running > 0:
                return False
            if not fresh.only_when_zero_running and running >= fresh.quota_cards:
                return False

            want_gpus = min(fresh.gpu_num_per_instance, remaining)
            shutdown_list = (
                select_shutdown_candidates(fresh, live_instances, machines, remaining)
                if fresh.acquire_mode in {AcquireMode.POWER_ON_FIRST, AcquireMode.POWER_ON_ONLY}
                else []
            )
            market_list = (
                select_market_candidates(fresh, machines, want_gpus)
                if fresh.acquire_mode in {AcquireMode.POWER_ON_FIRST, AcquireMode.NEW_ONLY}
                else []
            )
            if not shutdown_list and not market_list:
                return False

            fresh.state = TaskState.ACQUIRING
            self.storage.save_task(fresh)
            result = await self._execute_acquire(fresh, shutdown_list, market_list, want_gpus)
            self._instances_fetched_at = 0.0  # Force fresh instance list on next poll

            if result.success:
                fresh.acquired_cards += max(1, result.gpu_num)
                if result.instance_uuid:
                    fresh.acquired_instances.append(result.instance_uuid)
                fresh.last_error = ""
                if fresh.acquired_cards >= fresh.quota_cards:
                    fresh.state = TaskState.MONITOR_ONLY
                else:
                    fresh.state = TaskState.ARMED
                fresh.last_notified_at = utc_now_iso()
                self.storage.save_task(fresh)
                await self._record_and_notify_acquire(fresh, result)
                return True

            fresh.state = TaskState.ARMED
            fresh.last_error = result.message
            self.storage.save_task(fresh)
            self.storage.add_event(
                EventRecord(
                    task_id=fresh.id,
                    level="warning",
                    event_type="acquire_failed",
                    title=f"[{fresh.name}] 自动拿卡未成功，将继续监测",
                    detail=result.message,
                )
            )
            return False

    async def _execute_acquire(
        self,
        task: MonitorTask,
        shutdown_list: list[OwnedInstance],
        market_list: list[MarketMachine],
        want_gpus: int,
    ) -> AcquireResult:
        last_result: AcquireResult | None = None
        for inst in shutdown_list[:2]:
            if task.dry_run:
                return AcquireResult(
                    success=True,
                    action="dry_run_power_on",
                    instance_uuid=inst.instance_uuid,
                    gpu_name=inst.gpu_name,
                    gpu_num=max(1, inst.gpu_num),
                    region_sign=inst.region_sign,
                    price_per_hour=inst.price_per_hour,
                    ssh_command=inst.ssh_command,
                    message=f"[演习模式] 模拟开机原有实例 {inst.name or inst.instance_uuid}",
                )
            res = await self.adapter.power_on_instance(inst)
            if res.success:
                return res
            last_result = res

        now = time.monotonic()
        self._full_machine_until = {k: v for k, v in self._full_machine_until.items() if v > now}
        fresh_machines = [m for m in market_list if m.machine_id not in self._full_machine_until]
        candidates = fresh_machines or market_list

        for machine in candidates[:3]:
            if task.dry_run:
                return AcquireResult(
                    success=True,
                    action="dry_run_create",
                    instance_uuid=f"dryrun-{machine.machine_id}",
                    gpu_name=machine.gpu_name,
                    gpu_num=want_gpus,
                    region_sign=machine.region_sign,
                    price_per_hour=machine.price_per_hour,
                    message=f"[演习模式] 模拟新租 {machine.region_sign} {machine.gpu_name} x{want_gpus}",
                )
            res = await self.adapter.create_payg_instance(
                machine=machine,
                gpu_num=want_gpus,
                image_uuid=task.image_uuid,
                expand_data_disk_gb=task.expand_data_disk_gb,
            )
            if res.success:
                return res
            last_result = res
            if any(kw in res.message for kw in ("满租", "不足", "无可用", "更换")):
                self._full_machine_until[machine.machine_id] = time.monotonic() + 60.0

        return last_result or AcquireResult(success=False, action="create_payg", message="无可用候选主机")

    async def _record_and_notify_acquire(self, task: MonitorTask, result: AcquireResult) -> None:
        locked_tip = (
            "已拿满目标配额，自动锁定切换为【仅监测模式】，后续不再下单。"
            if task.state == TaskState.MONITOR_ONLY
            else f"当前进度 {task.acquired_cards}/{task.quota_cards} 张，将继续拿取剩余配额。"
        )
        prefix = "[演习] " if task.dry_run else ""
        title = f"{prefix}[GetGPU 已拿下显卡] {result.gpu_name} x{result.gpu_num} ({result.region_sign})"
        detail = (
            f"策略任务：{task.name}\n"
            f"执行动作：{result.action} ({result.message})\n"
            f"显卡型号：{result.gpu_name} x{result.gpu_num}\n"
            f"所在地区：{result.region_sign}\n"
            f"参考单价：¥{result.price_per_hour:.2f}/小时/卡\n"
            f"实例 ID：{result.instance_uuid or '请到 AutoDL 控制台查看'}\n"
            f"SSH 命令：{result.ssh_command or '实例启动中，请稍后在控制台复制'}\n"
            f"配额状态：{locked_tip}"
        )
        self.storage.add_event(
            EventRecord(task_id=task.id, level="success", event_type="acquired", title=title, detail=detail)
        )
        self._fire_notify(title=title, body=detail, badge="已拿卡" if not task.dry_run else "演习拿卡")

    async def _notify_idle_availability(self, task: MonitorTask, machines: list[MarketMachine]) -> None:
        candidates = select_market_candidates(task, machines, required_gpus=1)
        if not candidates:
            self._last_alert_sig.pop(task.id, None)
            return
        top = candidates[:5]
        sig = tuple(m.machine_id for m in top)
        prev_sig = self._last_alert_sig.get(task.id)
        elapsed = _seconds_since(task.last_notified_at)
        # Same exact machines as last email -> wait 3x cooldown (e.g. 30 min) instead of spamming every 10 min
        min_wait = task.notify_cooldown_sec * 3 if prev_sig == sig else task.notify_cooldown_sec
        if elapsed < min_wait:
            return

        lines = [
            f"- {m.region_name or m.region_sign} {m.machine_alias} | {m.gpu_name} | 空闲 {m.gpu_idle_num}/{m.gpu_total_num} 卡 | 槽位 {m.binding_instance_num}/{m.max_instance_num} | ¥{m.price_per_hour:.2f}/时"
            for m in top
        ]
        mode_desc = "仅监测模式（不自动下单）" if task.state == TaskState.MONITOR_ONLY else "已有运行中卡，本次仅提醒"
        title = f"[GetGPU 空卡提醒] {task.name} 发现 {len(candidates)} 台真可租机器"
        body = (
            f"当前状态：{mode_desc}\n"
            f"已拿配额：{task.acquired_cards}/{task.quota_cards}\n"
            f"优先候选机器：\n" + "\n".join(lines) + "\n\n前往控制台：https://www.autodl.com/market/list"
        )
        self._last_alert_sig[task.id] = sig
        task.last_notified_at = utc_now_iso()
        self.storage.save_task(task)
        self.storage.add_event(
            EventRecord(task_id=task.id, level="info", event_type="idle_alert", title=title, detail=body)
        )
        self._fire_notify(title=title, body=body, badge="空卡提醒")

    def rearm_task(self, task_id: str, reset_acquired: bool = True) -> MonitorTask | None:
        task = self.storage.get_task(task_id)
        if not task:
            return None
        if reset_acquired:
            task.acquired_cards = 0
        task.state = TaskState.MONITOR_ONLY if task.quota_cards == 0 else TaskState.ARMED
        task.last_error = ""
        self.storage.save_task(task)
        self.storage.add_event(
            EventRecord(
                task_id=task.id,
                level="info",
                event_type="rearm",
                title=f"[{task.name}] 已手动重新启用自动拿卡 ({task.state.value})",
                detail=f"当前配额进度 {task.acquired_cards}/{task.quota_cards}",
            )
        )
        return task
