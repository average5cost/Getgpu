"""Core domain models for GPU market, instances, tasks, and events."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class TaskState(str, Enum):
    ARMED = "ARMED"              # 待命：满足条件时自动拿卡
    ACQUIRING = "ACQUIRING"      # 正在下单/开机（防并发）
    MONITOR_ONLY = "MONITOR_ONLY"  # 已拿满配额，锁定为仅监测通知
    PAUSED = "PAUSED"            # 用户暂停


class AcquireMode(str, Enum):
    POWER_ON_FIRST = "power_on_first"  # 优先开机已有匹配关机实例，否则新租
    NEW_ONLY = "new_only"              # 直接从市场新租按量实例
    POWER_ON_ONLY = "power_on_only"    # 仅蹲守并开机已有匹配关机实例


class MarketMachine(BaseModel):
    machine_id: str
    machine_alias: str = ""
    region_sign: str
    region_name: str = ""
    gpu_name: str
    gpu_idle_num: int = 0
    gpu_total_num: int = 0
    price_per_hour: float = 0.0  # 单卡元/小时
    cuda_version: str = ""
    cpu_per_gpu: int = 0
    memory_gb_per_gpu: int = 0
    binding_instance_num: int = 0
    max_instance_num: int = 0
    on_line: int = 2
    can_create_new: bool = True
    raw: dict[str, Any] = Field(default_factory=dict)


class OwnedInstance(BaseModel):
    instance_uuid: str
    name: str = ""
    region_sign: str = ""
    machine_id: str = ""
    gpu_name: str = ""
    gpu_num: int = 0
    status: str = ""  # running | shutdown | starting | unknown
    ssh_command: str = ""
    price_per_hour: float = 0.0
    machine_gpu_idle_num: int = 0
    raw: dict[str, Any] = Field(default_factory=dict)

    @property
    def is_running(self) -> bool:
        return self.status.lower() in {"running", "starting", "creating", "booting"}

    @property
    def is_shutdown(self) -> bool:
        return self.status.lower() in {"shutdown", "stopped", "shutting_down"}


DEFAULT_PYTORCH_IMAGE = (
    "hub.kce.ksyun.com/autodl-image/torch:"
    "cuda12.4-cudnn-devel-ubuntu22.04-py312-torch2.5.1"
)


class MonitorTaskCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    gpu_patterns: list[str] = Field(default_factory=lambda: ["RTX 4090", "RTX 40", "RTX 3090"])
    regions: list[str] = Field(default_factory=list)
    max_price_per_hour: float = Field(default=3.0, gt=0)
    quota_cards: int = Field(default=1, ge=0, le=16)
    gpu_num_per_instance: int = Field(default=1, ge=1, le=8)
    only_when_zero_running: bool = True
    count_scope: str = "matching"  # "matching" | "all"
    acquire_mode: AcquireMode = AcquireMode.POWER_ON_FIRST
    target_instance_uuids: list[str] = Field(default_factory=list)
    image_uuid: str = DEFAULT_PYTORCH_IMAGE
    expand_data_disk_gb: int = Field(default=0, ge=0, le=2000)
    prefer_more_idle: bool = True
    dry_run: bool = True
    notify_cooldown_sec: int = Field(default=600, ge=30, le=86400)


class MonitorTask(MonitorTaskCreate):
    id: str
    state: TaskState = TaskState.ARMED
    acquired_cards: int = 0
    acquired_instances: list[str] = Field(default_factory=list)
    last_notified_at: str | None = None
    last_error: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class EventRecord(BaseModel):
    id: int | None = None
    task_id: str | None = None
    level: str = "info"  # info | success | warning | error
    event_type: str = "system"
    title: str
    detail: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
