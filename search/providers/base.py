"""Modular search provider interface."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from typing import Optional

from ..schema import ProviderBatch, ProviderHealth, ProviderKind, SearchQuery


class SearchProvider(ABC):
    """Replaceable retrieval backend registered with the SearchRouter."""

    name: str
    kind: ProviderKind
    capabilities: list[str]

    @abstractmethod
    async def search(
        self, query: SearchQuery, cancel_event: Optional[asyncio.Event] = None
    ) -> ProviderBatch:
        ...

    @abstractmethod
    def health(self) -> ProviderHealth:
        ...

    async def close(self) -> None:
        return None
