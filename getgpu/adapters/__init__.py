"""Factory helper for provider adapters."""

from __future__ import annotations

from getgpu.adapters.autodl_web import AutoDLWebAdapter
from getgpu.adapters.base import ProviderAdapter
from getgpu.adapters.mock import MockAutoDLAdapter
from getgpu.config import RuntimeSettings


def build_adapter(settings: RuntimeSettings) -> ProviderAdapter:
    if settings.adapter == "autodl_web":
        return AutoDLWebAdapter(
            token=settings.autodl_token,
            base_url=settings.autodl_base_url,
            direct_connect=settings.direct_connect,
        )
    return MockAutoDLAdapter()
