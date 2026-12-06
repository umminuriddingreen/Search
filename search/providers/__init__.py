"""Modular search providers."""

from .base import SearchProvider
from .browser import BrowserProvider
from .hii_memory import HiiMemoryProvider
from .local_fts import LocalFTSProvider, generate_thumbnail
from .local_rg import LocalRipgrepProvider
from .web_metasearch import WebMetasearchProvider

__all__ = [
    "SearchProvider",
    "LocalFTSProvider",
    "LocalRipgrepProvider",
    "HiiMemoryProvider",
    "WebMetasearchProvider",
    "BrowserProvider",
    "generate_thumbnail",
]
