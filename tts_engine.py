"""Edge-TTS voice synthesis & searchable 300+ voice directory for JARVIS Mobile."""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Dict, List

import config

_CACHE_FILE = config.DATA_DIR / "voices_cache.json"
_FALLBACK = [
    {"short_name": "en-IN-NeerjaNeural", "friendly": "Neerja (Indian / EN)", "gender": "Female", "locale": "en-IN", "category": "Indian"},
    {"short_name": "en-IN-PrabhatNeural", "friendly": "Prabhat (Indian / EN)", "gender": "Male", "locale": "en-IN", "category": "Indian"},
    {"short_name": "hi-IN-MadhurNeural", "friendly": "Madhur (Hindi / HI)", "gender": "Male", "locale": "hi-IN", "category": "Indian"},
    {"short_name": "hi-IN-SwaraNeural", "friendly": "Swara (Hindi / HI)", "gender": "Female", "locale": "hi-IN", "category": "Indian"},
    {"short_name": "gu-IN-DhwaniNeural", "friendly": "Dhwani (Gujarati / GU)", "gender": "Female", "locale": "gu-IN", "category": "Indian"},
    {"short_name": "en-GB-RyanNeural", "friendly": "Ryan (British / EN)", "gender": "Male", "locale": "en-GB", "category": "British"},
    {"short_name": "en-US-AriaNeural", "friendly": "Aria (American / EN)", "gender": "Female", "locale": "en-US", "category": "American"},
]
_CAT_MAP = {"IN": "Indian", "GB": "British", "US": "American", "AU": "Australian", "ZA": "African", "NG": "African"}


def list_voices(query: str = "") -> List[Dict[str, str]]:
    voices: List[Dict[str, str]] = []
    if _CACHE_FILE.exists():
        try:
            data = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list) and len(data) > 20:
                voices = data
        except Exception:
            pass
    if not voices:
        try:
            import edge_tts

            raw = asyncio.run(edge_tts.list_voices())
            for item in raw:
                short = str(item.get("ShortName", ""))
                loc = str(item.get("Locale", ""))
                cc = loc.split("-")[1].upper() if "-" in loc else ""
                cat = _CAT_MAP.get(cc, "Other")
                tail = short.split("-")[-1].replace("Neural", "")
                voices.append(
                    {
                        "short_name": short,
                        "friendly": f"{tail} ({cat} / {loc.split('-')[0].upper()})",
                        "gender": str(item.get("Gender", "")),
                        "locale": loc,
                        "category": cat,
                    }
                )
            prio = {"Indian": 0, "British": 1, "American": 2, "Australian": 3, "African": 4}
            voices.sort(key=lambda v: (prio.get(v["category"], 9), v["locale"], v["short_name"]))
            if voices:
                config.ensure_dirs()
                _CACHE_FILE.write_text(json.dumps(voices, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            voices = list(_FALLBACK)

    tokens = [t.lower() for t in (query or "").split() if t.strip()]
    if not tokens:
        return voices[:60]
    return [
        v
        for v in voices
        if all(
            tok in f"{v['short_name']} {v['friendly']} {v['gender']} {v['locale']} {v['category']}".lower()
            for tok in tokens
        )
    ][:60]


def synthesize_mp3(text: str, voice: str = "") -> bytes:
    import edge_tts

    clean = re.sub(r"[`*_#>|•]+", " ", text or "")
    clean = re.sub(r"https?://\S+", "link", clean)
    clean = " ".join(clean.split())[:700]
    if not clean:
        return b""
    use_voice = (
        config.get_str("DEFAULT_HINDI_VOICE", "hi-IN-MadhurNeural")
        if re.search(r"[\u0900-\u097F]", clean)
        else (voice.strip() or config.get_str("DEFAULT_VOICE", "en-IN-NeerjaNeural"))
    )
    fd, tmp = tempfile.mkstemp(suffix=".mp3")
    os.close(fd)
    try:
        async def _go():
            await edge_tts.Communicate(text=clean, voice=use_voice).save(tmp)

        asyncio.run(_go())
        return Path(tmp).read_bytes()
    finally:
        Path(tmp).unlink(missing_ok=True)
