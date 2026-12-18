"""AutoDL Web console adapter for personal accounts and sub-accounts."""

from __future__ import annotations

import importlib.util
from typing import Any
import httpx

from getgpu.adapters.base import (
    AcquireResult,
    AdapterError,
    AuthExpiredError,
    ProviderAdapter,
    RateLimitError,
)
from getgpu.models import DEFAULT_PYTORCH_IMAGE, MarketMachine, OwnedInstance
from getgpu.regions import DEFAULT_REGION_SIGNS, region_display_name, resolve_region_signs


def _is_rentable_machine(item: dict[str, Any]) -> bool:
    """Filter out AutoDL ghost machines (offline/maintenance, non-payg, or full binding slots)."""
    if int(item.get("gpu_idle_num") or 0) <= 0:
        return False
    if item.get("payg") is False:
        return False
    if item.get("on_line") is not None and int(item["on_line"]) != 2:
        return False
    if int(item.get("health_status") or 0) != 0 or int(item.get("heart_status") or 0) != 0:
        return False
    max_inst = int(item.get("max_instance_num") or 0)
    bind_inst = int(item.get("binding_instance_num") or 0)
    if max_inst > 0 and bind_inst >= max_inst:
        return False
    return True


def _normalize_price(raw_price: Any) -> float:
    """Convert AutoDL price values (often integer milliyuan, e.g. 2480 -> 2.48)."""
    try:
        val = float(raw_price or 0)
    except (TypeError, ValueError):
        return 0.0
    if val >= 100:
        return round(val / 1000.0, 3)
    return round(val, 3)


def _normalize_status(raw_status: Any) -> str:
    text = str(raw_status or "").lower()
    if text in {"running", "starting", "booting", "creating", "restarting"}:
        return text
    if text in {"shutdown", "stopped", "shutting_down", "closed"}:
        return "shutdown"
    return text or "unknown"


class AutoDLWebAdapter(ProviderAdapter):
    """Connects to AutoDL web API using personal/sub-account Authorization token."""

    name = "autodl_web"

    def __init__(
        self,
        token: str,
        base_url: str = "https://www.autodl.com",
        timeout_sec: float = 12.0,
        direct_connect: bool = True,
    ) -> None:
        self.token = token.strip()
        self.base_url = base_url.rstrip("/")
        self.direct_connect = direct_connect
        self._resolved_paths: dict[str, str] = {}
        self._cached_regions: list[str] = []
        self._cached_gpu_types: list[str] = []
        use_http2 = importlib.util.find_spec("h2") is not None
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout_sec,
            trust_env=not direct_connect,
            http2=use_http2,
            limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
            headers={
                "Authorization": self.token,
                "Content-Type": "application/json;charset=UTF-8",
                "Accept": "*/*",
                "Appversion": "v6.62.0",
                "Origin": self.base_url,
                "Referer": f"{self.base_url}/market/list",
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/130.0.0.0 Safari/537.36"
                ),
            },
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def check_auth(self) -> tuple[bool, str]:
        report: list[str] = []
        all_ok = True
        try:
            insts = await self.list_owned_instances()
            running = sum(max(1, i.gpu_num) for i in insts if i.is_running)
            report.append(f"实例列表: OK (共 {len(insts)} 台，运行中 {running} 卡)")
        except Exception as exc:  # noqa: BLE001
            all_ok = False
            report.append(f"实例列表: 失败 ({exc})")
        try:
            machines = await self.list_market_machines()
            report.append(f"算力市场: OK (扫描 {len(self._cached_regions) or '全'} 个地区，拉到 {len(machines)} 台空闲机器)")
            for m in machines[:3]:
                report.append(f"  · {m.region_name or m.region_sign} | {m.gpu_name} | 空闲{m.gpu_idle_num}卡 | ¥{m.price_per_hour:.2f}/时")
        except Exception as exc:  # noqa: BLE001
            all_ok = False
            report.append(f"算力市场: 失败 ({exc})")
        return all_ok, "\n".join(report)

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.token:
            raise AuthExpiredError("未配置 AutoDL Authorization Token")
        resp = await self._client.post(path, json=payload)
        if resp.status_code == 401:
            raise AuthExpiredError(f"{path} 鉴权失效 (HTTP 401)")
        if resp.status_code == 429:
            raise RateLimitError(f"{path} 触发频率限制 (HTTP 429)")
        if resp.status_code >= 400:
            raise AdapterError(f"{path} 请求失败: HTTP {resp.status_code} {resp.text[:200]}")

        body = resp.json()
        code = str(body.get("code", ""))
        msg = str(body.get("msg", "") or body.get("message", ""))
        if code.lower() in {"unauthorized", "401", "tokeninvalid", "token_expired"}:
            raise AuthExpiredError(f"{path} 鉴权失效: {msg or code}")
        if code and code.lower() not in {"success", "0", "200"}:
            raise AdapterError(f"{path} 返回错误 [{code}]: {msg}")
        return body

    async def _post_any(
        self,
        key: str,
        paths: list[str],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        cached = self._resolved_paths.get(key)
        ordered = [cached, *[p for p in paths if p != cached]] if cached else paths
        errors: list[str] = []
        for path in ordered:
            try:
                body = await self._post(path, payload)
                self._resolved_paths[key] = path
                return body
            except (AuthExpiredError, RateLimitError):
                raise
            except AdapterError as exc:
                msg = str(exc)
                errors.append(msg)
                # Only fall back to alternative routes on route/permission mismatch
                if "HTTP 404" in msg or "无当前资源访问权限" in msg:
                    continue
                raise
        raise AdapterError(" | ".join(errors) or f"{key} 所有候选路径均失败")

    def _market_payload(
        self,
        regions: list[str],
        gpu_names: list[str],
        page_index: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        return {
            "charge_type": "payg",
            "chip_corp": [],
            "cpu_arch": [],
            "date_from": "",
            "date_range": "",
            "date_to": "",
            "default_order": True,
            "gpu_idle_num": 1,
            "gpu_idle_type": "",
            "gpu_type_name": gpu_names,
            "instance_disk_size_order": "",
            "machine_id": "",
            "machine_tag_name": [],
            "mount_net_disk": False,
            "page_index": page_index,
            "page_size": page_size,
            "pay_price_order": "",
            "region_sign": "",
            "region_sign_list": regions,
        }

    async def _discover_catalog(self) -> tuple[list[str], list[str]]:
        if self._cached_regions:
            return self._cached_regions, self._cached_gpu_types
        found_regions: list[str] = []
        found_gpus: list[str] = []
        gpu_hints = ("rtx", "gtx", "a100", "a800", "h800", "h100", "h20", "v100", "l20", "l40", "a40", "t4", "3090", "4090", "5090")
        try:
            body = await self._post_any(
                "region_gpu_type",
                ["/api/v1/sub_user/machine/region/gpu_type", "/api/v1/machine/region/gpu_type"],
                {"region_sign_list": DEFAULT_REGION_SIGNS, "charge_type": "payg"},
            )
            stack: list[Any] = [body.get("data")]
            while stack:
                cur = stack.pop()
                if isinstance(cur, dict):
                    rs = cur.get("region_sign")
                    if isinstance(rs, str) and rs and rs not in found_regions:
                        found_regions.append(rs)
                    for k, v in cur.items():
                        if k in {"gpu_name", "gpu_type_name", "gpu_type"} and isinstance(v, str) and v:
                            if v not in found_gpus:
                                found_gpus.append(v)
                        elif isinstance(k, str) and any(h in k.lower() for h in gpu_hints) and k not in found_gpus:
                            found_gpus.append(k)
                        stack.append(v)
                elif isinstance(cur, list):
                    stack.extend(cur)
        except Exception:  # noqa: BLE001
            pass

        merged: list[str] = list(DEFAULT_REGION_SIGNS)
        for rs in found_regions:
            if rs not in merged:
                merged.append(rs)
        self._cached_regions = merged
        self._cached_gpu_types = found_gpus
        return merged, found_gpus

    async def resolve_gpu_type_names(self, patterns: list[str]) -> list[str]:
        if not patterns:
            return []
        from getgpu.engine.matcher import match_gpu_priority

        _, gpu_types = await self._discover_catalog()
        return [g for g in gpu_types if match_gpu_priority(g, patterns) is not None]

    async def list_market_machines(
        self,
        regions: list[str] | None = None,
        gpu_names: list[str] | None = None,
        max_pages: int = 5,
    ) -> list[MarketMachine]:
        paths = [
            "/api/v1/sub_user/user/machine/list",
            "/api/v1/user/machine/list",
        ]
        known_regions, _ = await self._discover_catalog()
        target_regions = resolve_region_signs(regions, known_regions) if regions else known_regions
        target_gpus = list(gpu_names or [])
        machines: list[MarketMachine] = []
        hard_limit = max(max_pages, 3) if target_gpus else max(1, max_pages)

        for page in range(1, hard_limit + 1):
            payload = self._market_payload(target_regions, target_gpus, page_index=page, page_size=20)
            body = await self._post_any("market_list", paths, payload)
            data = body.get("data") or {}
            page_items = data.get("list") if isinstance(data, dict) else data
            if not isinstance(page_items, list) or not page_items:
                break
            for item in page_items:
                if not isinstance(item, dict) or not _is_rentable_machine(item):
                    continue
                gpu_name = str(item.get("gpu_name") or item.get("gpu_type_name") or "")
                price_raw = item.get("payg_price") if item.get("payg_price") is not None else item.get("price")
                raw_mem = int(item.get("mem_per_gpu") or item.get("memory_per_gpu") or 0)
                mem_gb = raw_mem // (1024**3) if raw_mem > 100000 else raw_mem
                machines.append(
                    MarketMachine(
                        machine_id=str(item.get("machine_id") or item.get("uuid") or ""),
                        machine_alias=str(item.get("machine_alias") or item.get("hostname") or ""),
                        region_sign=str(item.get("region_sign") or ""),
                        region_name=region_display_name(
                            str(item.get("region_sign") or ""),
                            str(item.get("region_name") or ""),
                        ),
                        gpu_name=gpu_name,
                        gpu_idle_num=int(item.get("gpu_idle_num") or 0),
                        gpu_total_num=int(item.get("gpu_number") or item.get("gpu_total_num") or 0),
                        price_per_hour=_normalize_price(price_raw),
                        cuda_version=str(item.get("highest_cuda_version") or item.get("cuda_v") or item.get("cuda_version") or ""),
                        cpu_per_gpu=int(item.get("cpu_per_gpu") or 0),
                        memory_gb_per_gpu=mem_gb,
                        binding_instance_num=int(item.get("binding_instance_num") or 0),
                        max_instance_num=int(item.get("max_instance_num") or 0),
                        on_line=int(item.get("on_line") or 2),
                        can_create_new=True,
                        raw=item,
                    )
                )
            if len(page_items) < 20:
                break
            if page >= max_pages and machines:
                break
        return machines

    async def list_owned_instances(self) -> list[OwnedInstance]:
        body = await self._post_any(
            "instance_list",
            ["/api/v1/sub_user/instance", "/api/v1/instance"],
            {"page_index": 1, "page_size": 100},
        )
        data = body.get("data") or {}
        items = data.get("list") if isinstance(data, dict) else data
        if not isinstance(items, list):
            return []

        instances: list[OwnedInstance] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            price_raw = (
                item.get("payg_price")
                if item.get("payg_price") is not None
                else item.get("price")
            )
            instances.append(
                OwnedInstance(
                    instance_uuid=str(item.get("uuid") or item.get("instance_uuid") or ""),
                    name=str(item.get("instance_name") or item.get("machine_alias") or ""),
                    region_sign=str(item.get("region_sign") or ""),
                    machine_id=str(item.get("machine_id") or ""),
                    gpu_name=str(item.get("gpu_name") or item.get("gpu_type_name") or ""),
                    gpu_num=int(item.get("req_gpu_amount") or item.get("gpu_num") or 1),
                    status=_normalize_status(item.get("status")),
                    ssh_command=str(item.get("ssh_command") or ""),
                    price_per_hour=_normalize_price(price_raw),
                    machine_gpu_idle_num=int(item.get("machine_gpu_idle_num") or item.get("gpu_idle_num") or 0),
                    raw=item,
                )
            )
        return instances

    async def power_on_instance(self, instance: OwnedInstance) -> AcquireResult:
        payload = {"instance_uuid": instance.instance_uuid, "payload": "gpu"}
        try:
            await self._post_any(
                "power_on",
                ["/api/v1/sub_user/instance/power_on", "/api/v1/instance/power_on"],
                payload,
            )
            return AcquireResult(
                success=True,
                action="power_on",
                instance_uuid=instance.instance_uuid,
                gpu_name=instance.gpu_name,
                gpu_num=max(1, instance.gpu_num),
                region_sign=instance.region_sign,
                price_per_hour=instance.price_per_hour,
                ssh_command=instance.ssh_command,
                message=f"已发送开机请求: {instance.name or instance.instance_uuid}",
            )
        except AdapterError as exc:
            return AcquireResult(
                success=False,
                action="power_on",
                instance_uuid=instance.instance_uuid,
                message=str(exc),
            )

    async def create_payg_instance(
        self,
        machine: MarketMachine,
        gpu_num: int,
        image_uuid: str,
        expand_data_disk_gb: int = 0,
    ) -> AcquireResult:
        chosen_image = (image_uuid or DEFAULT_PYTORCH_IMAGE).strip()
        is_private = chosen_image.startswith("image-")
        machine_id_val: int | str = int(machine.machine_id) if machine.machine_id.isdigit() else machine.machine_id
        payload = {
            "instance_info": {
                "charge_type": "payg",
                "expand_data_disk": expand_data_disk_gb,
                "image": "" if is_private else chosen_image,
                "private_image_uuid": chosen_image if is_private else "",
                "req_gpu_amount": gpu_num,
                "gpu_num": gpu_num,
                "gpu_type_name": machine.gpu_name,
                "machine_id": machine_id_val,
                "region_sign": machine.region_sign,
            },
            "price_info": {
                "charge_type": "payg",
                "coupon_id_list": [],
                "duration": 1,
                "expand_data_disk": expand_data_disk_gb,
                "machine_id": machine_id_val,
                "num": gpu_num,
            },
        }
        try:
            body = await self._post_any(
                "create_payg",
                [
                    "/api/v1/sub_user/order/instance/create/payg",
                    "/api/v1/order/instance/create/payg",
                ],
                payload,
            )
            data = body.get("data") or {}
            inst_uuid = str(data.get("instance_uuid") or data.get("uuid") or "") if isinstance(data, dict) else ""
            return AcquireResult(
                success=True,
                action="create_payg",
                instance_uuid=inst_uuid,
                gpu_name=machine.gpu_name,
                gpu_num=gpu_num,
                region_sign=machine.region_sign,
                price_per_hour=machine.price_per_hour,
                message=f"按量实例下单成功 ({machine.region_sign} {machine.gpu_name} x{gpu_num})",
            )
        except AdapterError as exc:
            return AcquireResult(
                success=False,
                action="create_payg",
                message=str(exc),
            )
