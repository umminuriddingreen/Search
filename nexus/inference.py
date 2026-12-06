"""Low-latency streaming LLM inference client with instant cancellation.

Patterns learned from C:\\Users\\ummin\\Search\\Engine\\search-ai-engine.cpp:
- Token-by-token streaming with mid-generation cancellation (barge-in)
- Auto-discovery of local OpenAI-compatible & Ollama runtimes (:11434, :1234, :8080)
- Zero-hang timeouts + fast deterministic extractive fallback when no local LLM is running
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any, AsyncGenerator, Optional

import httpx

from .config import LocalInfraSnapshot


@dataclass
class DetectedLLM:
    provider: str  # "ollama" | "openai_compat" | "extractive_fallback"
    base_url: str
    model: str
    api_key: str = ""


class InferenceEngine:
    def __init__(self, infra: LocalInfraSnapshot):
        self.infra = infra
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=2.0))
        self._cached_llm: Optional[DetectedLLM] = None

    async def close(self) -> None:
        await self._client.aclose()

    async def detect_llm(
        self,
        override_base_url: Optional[str] = None,
        override_model: Optional[str] = None,
        override_api_key: Optional[str] = None,
        force_refresh: bool = False,
    ) -> DetectedLLM:
        if override_base_url:
            return DetectedLLM(
                provider="openai_compat",
                base_url=override_base_url.rstrip("/"),
                model=override_model or self.infra.llm_model or "default",
                api_key=override_api_key or self.infra.llm_api_key or "",
            )

        if self._cached_llm and not force_refresh:
            return self._cached_llm

        if self.infra.llm_base_url:
            self._cached_llm = DetectedLLM(
                provider="openai_compat",
                base_url=self.infra.llm_base_url.rstrip("/"),
                model=self.infra.llm_model or "default",
                api_key=self.infra.llm_api_key,
            )
            return self._cached_llm

        # Probe local runtimes in parallel (fast 0.8s timeout each)
        candidates = [
            ("ollama", "http://127.0.0.1:11434/api/tags", "http://127.0.0.1:11434/v1"),
            ("openai_compat", "http://127.0.0.1:1234/v1/models", "http://127.0.0.1:1234/v1"),
            ("openai_compat", "http://127.0.0.1:8080/v1/models", "http://127.0.0.1:8080/v1"),
        ]

        async def _probe(kind: str, probe_url: str, base_url: str) -> Optional[DetectedLLM]:
            try:
                r = await self._client.get(probe_url, timeout=0.8)
                if r.status_code != 200:
                    return None
                data = r.json()
                if kind == "ollama":
                    models = data.get("models") or []
                    if models:
                        return DetectedLLM(provider="ollama", base_url=base_url, model=models[0]["name"])
                else:
                    models = data.get("data") or []
                    model_id = models[0]["id"] if models else "local-model"
                    return DetectedLLM(provider="openai_compat", base_url=base_url, model=model_id)
            except Exception:
                return None
            return None

        results = await asyncio.gather(*[_probe(*c) for c in candidates])
        for res in results:
            if res is not None:
                self._cached_llm = res
                return res

        return DetectedLLM(provider="extractive_fallback", base_url="", model="extractive-local")

    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        cancel_event: asyncio.Event,
        llm: Optional[DetectedLLM] = None,
        temperature: float = 0.2,
        max_tokens: int = 1024,
    ) -> AsyncGenerator[str, None]:
        """Stream response tokens with immediate cancellation support."""
        target = llm or await self.detect_llm()
        if target.provider == "extractive_fallback" or not target.base_url:
            return

        url = f"{target.base_url.rstrip('/')}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if target.api_key:
            headers["Authorization"] = f"Bearer {target.api_key}"

        payload: dict[str, Any] = {
            "model": target.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }

        try:
            async with self._client.stream("POST", url, headers=headers, json=payload) as resp:
                if resp.status_code != 200:
                    return
                async for line in resp.aiter_lines():
                    if cancel_event.is_set():
                        break
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                        delta = chunk["choices"][0].get("delta", {})
                        token = delta.get("content")
                        if token:
                            yield token
                    except Exception:
                        continue
        except Exception:
            return
