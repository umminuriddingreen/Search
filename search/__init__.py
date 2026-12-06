"""Centralized, model-independent, agent-independent search infrastructure."""

from .config import SearchConfig, load_config
from .providers.base import SearchProvider
from .router import SearchRouter
from .schema import (
    ElementHandle,
    MediaAttachment,
    PageSnapshot,
    Provenance,
    ProviderBatch,
    ProviderHealth,
    Refusal,
    SearchQuery,
    SearchResponse,
    SearchResult,
)
from .sdk import SearchClient

__version__ = "0.2.0"

__all__ = [
    "SearchClient",
    "SearchConfig",
    "SearchProvider",
    "SearchRouter",
    "SearchQuery",
    "SearchResponse",
    "SearchResult",
    "MediaAttachment",
    "Provenance",
    "ProviderBatch",
    "ProviderHealth",
    "PageSnapshot",
    "ElementHandle",
    "Refusal",
    "load_config",
]
