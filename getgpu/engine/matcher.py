"""GPU model matching, priority sorting, and candidate selection."""

from __future__ import annotations

import re
from getgpu.models import MarketMachine, MonitorTask, OwnedInstance
from getgpu.regions import match_region_priority


_SERIES_RE = re.compile(r"^(?:rtx\s*)?([2345]0)(?:系|系列|xx)?$", re.IGNORECASE)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def match_gpu_priority(gpu_name: str, patterns: list[str]) -> int | None:
    """Return the index of the first matching pattern (smaller = higher priority)."""
    if not patterns:
        return 0
    target = _norm(gpu_name)
    for idx, raw_pat in enumerate(patterns):
        pat = _norm(raw_pat)
        if not pat:
            continue
        series_match = _SERIES_RE.match(pat)
        if series_match:
            prefix = series_match.group(1)
            if re.search(rf"\b{prefix}\d{{2}}\b", target) or f"rtx {prefix}" in target:
                return idx
            continue
        if pat in target:
            return idx
    return None


def count_running_gpus(task: MonitorTask, instances: list[OwnedInstance]) -> int:
    total = 0
    for inst in instances:
        if not inst.is_running:
            continue
        if task.count_scope == "all" or match_gpu_priority(inst.gpu_name, task.gpu_patterns) is not None:
            total += max(1, inst.gpu_num)
    return total


def select_market_candidates(
    task: MonitorTask,
    machines: list[MarketMachine],
    required_gpus: int,
) -> list[MarketMachine]:
    scored: list[tuple[int, int, float, int, MarketMachine]] = []
    for m in machines:
        if not m.can_create_new or m.gpu_idle_num < required_gpus:
            continue
        reg_prio = match_region_priority(m.region_sign, m.region_name, task.regions)
        if reg_prio is None:
            continue
        if m.price_per_hour > 0 and m.price_per_hour > task.max_price_per_hour:
            continue
        prio = match_gpu_priority(m.gpu_name, task.gpu_patterns)
        if prio is None:
            continue
        if task.prefer_more_idle:
            scored.append((prio, reg_prio, -m.gpu_idle_num, m.price_per_hour, m))
        else:
            scored.append((prio, reg_prio, m.price_per_hour, -m.gpu_idle_num, m))
    scored.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    return [item[4] for item in scored]


def select_shutdown_candidates(
    task: MonitorTask,
    instances: list[OwnedInstance],
    machines: list[MarketMachine],
    max_gpu_num: int,
) -> list[OwnedInstance]:
    idle_by_machine = {m.machine_id: m.gpu_idle_num for m in machines if m.machine_id}
    pinned = [u.strip() for u in task.target_instance_uuids if u.strip()]
    scored: list[tuple[int, int, int, float, OwnedInstance]] = []

    for inst in instances:
        if not inst.is_shutdown:
            continue
        need = max(1, inst.gpu_num)
        if need > max_gpu_num:
            continue
        if pinned and inst.instance_uuid not in pinned:
            continue
        reg_prio = match_region_priority(inst.region_sign, "", task.regions)
        if not pinned:
            if reg_prio is None:
                continue
            if inst.price_per_hour > 0 and inst.price_per_hour > task.max_price_per_hour:
                continue
        prio = match_gpu_priority(inst.gpu_name, task.gpu_patterns)
        if prio is None and not pinned:
            continue
        host_idle = idle_by_machine.get(inst.machine_id, inst.machine_gpu_idle_num)
        if host_idle < need:
            continue
        pin_rank = pinned.index(inst.instance_uuid) if pinned else 999
        scored.append((pin_rank, prio if prio is not None else 999, reg_prio or 0, inst.price_per_hour, inst))

    scored.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    return [item[4] for item in scored]
