"""Modular search providers."""

from .base import SearchProvider
from .browser import BrowserProvider
from .chatgpt_history import ChatGPTHistoryProvider
from .hii_memory import HiiMemoryProvider
from .local_fd import LocalFileFinderProvider
from .local_fts import LocalFTSProvider, generate_thumbnail
from .local_rg import LocalRipgrepProvider
from .local_semantic import LocalSemanticProvider
from .web_metasearch import WebMetasearchProvider

__all__ = [
    "SearchProvider",
    "LocalFTSProvider",
    "LocalRipgrepProvider",
    "LocalFileFinderProvider",
    "LocalSemanticProvider",
    "HiiMemoryProvider",
    "ChatGPTHistoryProvider",
    "WebMetasearchProvider",
    "BrowserProvider",
    "generate_thumbnail",
]
