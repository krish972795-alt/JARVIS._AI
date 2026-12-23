"""Multi-Provider OpenAI-compatible LLM pool with instant 429/404 failover."""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import config

PROVIDERS = [
    {
        "id": "groq",
        "label": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "env_key": "GROQ_API_KEY",
        "models": ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"],
    },
    {
        "id": "gemini",
        "label": "Google Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "env_key": "GEMINI_API_KEY",
        "models": ["gemini-2.5-flash", "gemini-2.0-flash"],
    },
    {
        "id": "openrouter",
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "env_key": "OPENROUTER_API_KEY",
        "models": [
            "meta-llama/llama-3.3-70b-instruct:free",
            "google/gemma-3-27b-it:free",
            "qwen/qwen-2.5-72b-instruct:free",
        ],
    },
    {
        "id": "cerebras",
        "label": "Cerebras",
        "base_url": "https://api.cerebras.ai/v1",
        "env_key": "CEREBRAS_API_KEY",
        "models": ["llama-3.3-70b", "llama3.1-8b"],
    },
    {
        "id": "mistral",
        "label": "Mistral",
        "base_url": "https://api.mistral.ai/v1",
        "env_key": "MISTRAL_API_KEY",
        "models": ["mistral-small-latest", "open-mistral-nemo"],
    },
    {
        "id": "together",
        "label": "Together AI",
        "base_url": "https://api.together.xyz/v1",
        "env_key": "TOGETHER_API_KEY",
        "models": ["meta-llama/Llama-3.3-70B-Instruct-Turbo-Free"],
    },
]


class MobileLLMPool:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cooldown: Dict[str, float] = {}
        self._clients: Dict[Tuple[str, str], Any] = {}
        self.last_used = ""

    def _client(self, base_url: str, api_key: str):
        with self._lock:
            c = self._clients.get((base_url, api_key))
        if c is None:
            from openai import OpenAI

            c = OpenAI(api_key=api_key, base_url=base_url, max_retries=0)
            with self._lock:
                self._clients[(base_url, api_key)] = c
        return c

    def _candidates(self, extra_keys: Optional[Dict[str, str]] = None) -> List[Tuple[Dict[str, Any], str, str]]:
        out = []
        extra = extra_keys or {}
        for p in PROVIDERS:
            raw = (extra.get(p["env_key"]) or os.environ.get(p["env_key"], "")).strip()
            if not raw or "your_" in raw.lower():
                continue
            keys = [k.strip() for k in raw.split(",") if k.strip() and "your_" not in k.lower()]
            for k in keys:
                for m in p["models"]:
                    out.append((p, k, m))
        return out

    def status(self) -> List[Dict[str, Any]]:
        now = time.monotonic()
        rows = []
        for p in PROVIDERS:
            raw = os.environ.get(p["env_key"], "").strip()
            configured = bool(raw and "your_" not in raw.lower())
            cd = max(0.0, max((v - now for k, v in self._cooldown.items() if k.startswith(p["id"] + ":")), default=0.0))
            rows.append(
                {
                    "id": p["id"],
                    "label": p["label"],
                    "configured": configured,
                    "status": "cooldown" if (configured and cd > 1) else ("ready" if configured else "not_set"),
                    "cooldown_sec": round(cd),
                }
            )
        return rows

    def chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.5,
        extra_keys: Optional[Dict[str, str]] = None,
    ) -> Tuple[str, str]:
        cands = self._candidates(extra_keys=extra_keys)
        if not cands:
            raise RuntimeError("Koi API key set nahi hai. Server .env ya app Settings me Groq/Gemini/OpenRouter key dalein.")
        now = time.monotonic()
        ready = [c for c in cands if self._cooldown.get(f"{c[0]['id']}:{c[2]}", 0) <= now]
        cool = [c for c in cands if self._cooldown.get(f"{c[0]['id']}:{c[2]}", 0) > now]
        last_exc = None
        for p, key, model in ready + cool:
            try:
                client = self._client(p["base_url"], key)
                resp = client.chat.completions.create(model=model, messages=messages, temperature=temperature)
                text = (resp.choices[0].message.content or "").strip()
                self.last_used = f"{p['label']} / {model}"
                return text, self.last_used
            except Exception as exc:
                last_exc = exc
                low = str(exc).lower()
                secs = 45.0 if "429" in low else (600.0 if "404" in low else 25.0)
                with self._lock:
                    self._cooldown[f"{p['id']}:{model}"] = time.monotonic() + secs
                continue
        raise RuntimeError(f"All AI providers failed: {last_exc}")


llm_pool = MobileLLMPool()
