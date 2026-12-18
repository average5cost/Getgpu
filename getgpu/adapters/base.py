"""Adapter interfaces and error types for GPU cloud providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from getgpu.models import MarketMachine, OwnedInstance


class AdapterError(Exception):
    """Base error raised by provider adapters."""


class AuthExpiredError(AdapterError):
    """Raised when the user token is missing, invalid, or expired."""


class RateLimitError(AdapterError):
    """Raised when the upstream API throttles requests."""


@dataclass
class AcquireResult:
    success: bool
    action: str  # "power_on" | "create_payg" | "dry_run"
    instance_uuid: str = ""
    gpu_name: str = ""
    gpu_num: int = 0
    region_sign: str = ""
    price_per_hour: float = 0.0
    ssh_command: str = ""
    message: str = ""


class ProviderAdapter(ABC):
    name: str = "base"

    @abstractmethod
    async def list_market_machines(
        self,
        regions: list[str] | None = None,
        gpu_names: list[str] | None = None,
        max_pages: int = 5,
    ) -> list[MarketMachine]:
        """Return currently available GPU machines in the marketplace."""

    async def resolve_gpu_type_names(self, patterns: list[str]) -> list[str]:
        """Map fuzzy GPU patterns to exact upstream gpu_type_name strings if known."""
        return []

    @abstractmethod
    async def list_owned_instances(self) -> list[OwnedInstance]:
        """Return instances owned by the current account / sub-account."""

    @abstractmethod
    async def power_on_instance(self, instance: OwnedInstance) -> AcquireResult:
        """Power on an existing shutdown instance in GPU mode."""

    @abstractmethod
    async def create_payg_instance(
        self,
        machine: MarketMachine,
        gpu_num: int,
        image_uuid: str,
        expand_data_disk_gb: int = 0,
    ) -> AcquireResult:
        """Create a new pay-as-you-go GPU instance."""

    async def check_auth(self) -> tuple[bool, str]:
        try:
            await self.list_owned_instances()
            return True, "Token 有效"
        except AuthExpiredError as exc:
            return False, str(exc)
        except Exception as exc:  # noqa: BLE001
            return False, f"连通性异常: {exc}"

    async def close(self) -> None:
        return None
