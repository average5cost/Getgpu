"""Mock adapter for safe local testing of monitoring and quota-based acquisition."""

from __future__ import annotations

import uuid
from getgpu.adapters.base import AcquireResult, ProviderAdapter
from getgpu.models import MarketMachine, OwnedInstance


class MockAutoDLAdapter(ProviderAdapter):
    name = "mock"

    def __init__(
        self,
        machines: list[MarketMachine] | None = None,
        instances: list[OwnedInstance] | None = None,
    ) -> None:
        self.machines: list[MarketMachine] = machines if machines is not None else [
            MarketMachine(
                machine_id="mock-m-4090-1",
                machine_alias="西北B区-12号机",
                region_sign="west-B",
                region_name="西北B区",
                gpu_name="RTX 4090",
                gpu_idle_num=2,
                gpu_total_num=8,
                price_per_hour=2.48,
                cuda_version="12.4",
                cpu_per_gpu=16,
                memory_gb_per_gpu=64,
            ),
            MarketMachine(
                machine_id="mock-m-4090d-1",
                machine_alias="北京A区-05号机",
                region_sign="beijing-A",
                region_name="北京A区",
                gpu_name="RTX 4090D",
                gpu_idle_num=1,
                gpu_total_num=8,
                price_per_hour=2.18,
                cuda_version="12.4",
                cpu_per_gpu=14,
                memory_gb_per_gpu=60,
            ),
            MarketMachine(
                machine_id="mock-m-3090-1",
                machine_alias="内蒙A区-09号机",
                region_sign="neimeng-A",
                region_name="内蒙A区",
                gpu_name="RTX 3090",
                gpu_idle_num=3,
                gpu_total_num=8,
                price_per_hour=1.38,
                cuda_version="12.1",
                cpu_per_gpu=12,
                memory_gb_per_gpu=45,
            ),
        ]
        self.instances: list[OwnedInstance] = instances if instances is not None else [
            OwnedInstance(
                instance_uuid="mock-inst-3090-old",
                name="旧实验-3090(已关机)",
                region_sign="neimeng-A",
                machine_id="mock-m-3090-1",
                gpu_name="RTX 3090",
                gpu_num=1,
                status="shutdown",
                ssh_command="ssh -p 31022 root@mock.autodl.com",
                price_per_hour=1.38,
                machine_gpu_idle_num=3,
            )
        ]

    async def list_market_machines(
        self,
        regions: list[str] | None = None,
        gpu_names: list[str] | None = None,
        max_pages: int = 5,
    ) -> list[MarketMachine]:
        result = [m.model_copy(deep=True) for m in self.machines]
        if regions:
            result = [m for m in result if m.region_sign in regions]
        if gpu_names:
            result = [m for m in result if m.gpu_name in gpu_names]
        return result

    async def list_owned_instances(self) -> list[OwnedInstance]:
        return [i.model_copy(deep=True) for i in self.instances]

    async def power_on_instance(self, instance: OwnedInstance) -> AcquireResult:
        for item in self.instances:
            if item.instance_uuid == instance.instance_uuid:
                item.status = "running"
                for m in self.machines:
                    if m.machine_id == item.machine_id:
                        m.gpu_idle_num = max(0, m.gpu_idle_num - max(1, item.gpu_num))
                return AcquireResult(
                    success=True,
                    action="power_on",
                    instance_uuid=item.instance_uuid,
                    gpu_name=item.gpu_name,
                    gpu_num=max(1, item.gpu_num),
                    region_sign=item.region_sign,
                    price_per_hour=item.price_per_hour,
                    ssh_command=item.ssh_command,
                    message=f"[Mock] 已开机原有实例 {item.name or item.instance_uuid}",
                )
        return AcquireResult(success=False, action="power_on", message="未找到目标实例")

    async def create_payg_instance(
        self,
        machine: MarketMachine,
        gpu_num: int,
        image_uuid: str,
        expand_data_disk_gb: int = 0,
    ) -> AcquireResult:
        for m in self.machines:
            if m.machine_id == machine.machine_id and m.gpu_idle_num >= gpu_num:
                m.gpu_idle_num -= gpu_num
                inst_id = f"mock-inst-{uuid.uuid4().hex[:8]}"
                inst = OwnedInstance(
                    instance_uuid=inst_id,
                    name=f"Auto-{m.gpu_name}",
                    region_sign=m.region_sign,
                    machine_id=m.machine_id,
                    gpu_name=m.gpu_name,
                    gpu_num=gpu_num,
                    status="running",
                    ssh_command=f"ssh -p 32000 root@{m.region_sign}.mock.autodl.com",
                    price_per_hour=m.price_per_hour,
                    machine_gpu_idle_num=m.gpu_idle_num,
                )
                self.instances.append(inst)
                return AcquireResult(
                    success=True,
                    action="create_payg",
                    instance_uuid=inst_id,
                    gpu_name=m.gpu_name,
                    gpu_num=gpu_num,
                    region_sign=m.region_sign,
                    price_per_hour=m.price_per_hour,
                    ssh_command=inst.ssh_command,
                    message=f"[Mock] 已新建按量实例 {inst_id}",
                )
        return AcquireResult(success=False, action="create_payg", message="目标机器空闲卡不足")
