"""Detail-first image studio for JARVIS Mobile (Sharp Pillow Typography + HF FLUX / OpenAI / Pollinations)."""

from __future__ import annotations

import base64
import io
import json
import os
import random
import re
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import config
from llm_pool import llm_pool

ASPECT_SIZES: Dict[str, Tuple[int, int]] = {
    "1:1": (1024, 1024),
    "16:9": (1280, 720),
    "9:16": (720, 1280),
    "4:5": (896, 1120),
}

_COLORS = {
    "black": (0, 0, 0),
    "dark": (10, 12, 18),
    "white": (250, 250, 252),
    "orange": (255, 122, 26),
    "amber": (255, 179, 71),
    "gold": (250, 204, 21),
    "red": (239, 68, 68),
    "blue": (56, 189, 248),
    "cyan": (34, 211, 238),
    "purple": (167, 139, 250),
    "green": (16, 185, 129),
}


def _valid_img(raw: bytes) -> Tuple[bool, str]:
    if not raw or len(raw) < 1000:
        return False, ""
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return True, ".png"
    if raw[:3] == b"\xff\xd8\xff":
        return True, ".jpg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return True, ".webp"
    return False, ""


def _pick_rgb(txt: str, default: Tuple[int, int, int]) -> Tuple[int, int, int]:
    low = (txt or "").lower()
    for name, rgb in _COLORS.items():
        if name in low:
            return rgb
    return default


def _load_font(size: int, bold: bool = True):
    from PIL import ImageFont

    candidates = [
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    if not bold:
        candidates = [
            r"C:\Windows\Fonts\segoeui.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    for fp in candidates:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                pass
    return ImageFont.load_default()


def render_typography(title: str, w: int, h: int, bg_rgb=(0, 0, 0), fg_rgb=(255, 255, 255), accent=(255, 122, 26)) -> bytes:
    from PIL import Image, ImageDraw, ImageFilter

    img = Image.new("RGB", (w, h), bg_rgb)
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    cx, cy = w // 2, h // 2
    rg = int(min(w, h) * 0.42)
    gd.ellipse((cx - rg, cy - int(rg * 0.6), cx + rg, cy + int(rg * 0.6)), fill=(accent[0], accent[1], accent[2], 54))
    img = Image.alpha_composite(img.convert("RGBA"), glow.filter(ImageFilter.GaussianBlur(85))).convert("RGB")
    draw = ImageDraw.Draw(img)

    m, bl = int(min(w, h) * 0.07), int(min(w, h) * 0.06)
    line_col = tuple(min(255, int(c * 0.45 + accent[i] * 0.55)) for i, c in enumerate(bg_rgb))
    lw = max(3, int(min(w, h) * 0.004))
    for x0, y0, sx, sy in ((m, m, 1, 1), (w - m, m, -1, 1), (m, h - m, 1, -1), (w - m, h - m, -1, -1)):
        draw.line((x0, y0, x0 + sx * bl, y0), fill=line_col, width=lw)
        draw.line((x0, y0, x0, y0 + sy * bl), fill=line_col, width=lw)

    clean = (title or "JARVIS").strip()
    words = clean.split()
    lines = [" ".join(words[: len(words) // 2]), " ".join(words[len(words) // 2 :])] if len(words) >= 2 and len(clean) > 8 else [clean]
    max_w = int(w * 0.80)
    fsize = int(min(w, h) * 0.19)
    while fsize > 28:
        font = _load_font(fsize, True)
        widest = max(draw.textbbox((0, 0), ln, font=font)[2] - draw.textbbox((0, 0), ln, font=font)[0] for ln in lines)
        if widest <= max_w:
            break
        fsize -= 6
    gap = int(fsize * 1.15)
    y0 = cy - (gap * len(lines)) // 2
    for i, ln in enumerate(lines):
        bb = draw.textbbox((0, 0), ln, font=font)
        draw.text((cx - (bb[2] - bb[0]) // 2, y0 + i * gap), ln, font=font, fill=fg_rgb)
    by = y0 + gap * len(lines) + 16
    bh = int(min(w * 0.2, 180))
    draw.rectangle((cx - bh, by, cx + bh, by + max(4, lw + 1)), fill=accent)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def enhance_prompt(details: Dict[str, str]) -> str:
    parts = [f"- {k}: {v}" for k, v in details.items() if str(v).strip()]
    if not parts:
        raise ValueError("Main subject zaroor likhein.")
    try:
        text, _ = llm_pool.chat(
            [
                {"role": "system", "content": "Output ONLY one crisp 60-120 word English image prompt combining all user details accurately."},
                {"role": "user", "content": "\n".join(parts)},
            ],
            temperature=0.45,
        )
        return text.strip('"')
    except Exception:
        return ", ".join(str(v).strip() for k, v in details.items() if k != "avoid" and str(v).strip())


def generate(
    prompt: str,
    details: Dict[str, str],
    aspect: str = "1:1",
    provider: str = "auto",
    out_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    w, h = ASPECT_SIZES.get(aspect, (1024, 1024))
    subj = str(details.get("subject", ""))
    style = str(details.get("style", "")).lower()
    text_ov = str(details.get("text_overlay", "")).strip()
    is_typo = provider == "typography" or (
        bool(text_ov) or any(k in style for k in ("logo", "thumbnail", "title"))
    )

    raw, ext, used = b"", ".png", ""
    if provider == "typography" or (provider == "auto" and is_typo and not os.environ.get("OPENAI_API_KEY")):
        bg = _pick_rgb(details.get("background", ""), (0, 0, 0))
        fg = _pick_rgb(details.get("colors", ""), (255, 255, 255))
        if fg == bg:
            fg = (255, 255, 255) if sum(bg) < 128 else (10, 10, 15)
        acc = _pick_rgb(details.get("lighting", ""), (255, 122, 26))
        raw = render_typography(text_ov or subj or "JARVIS", w, h, bg, fg, acc)
        used = "typography"
    elif os.environ.get("OPENAI_API_KEY", "").strip() and provider in {"auto", "openai"}:
        from openai import OpenAI

        c = OpenAI(api_key=os.environ["OPENAI_API_KEY"].strip(), max_retries=0)
        res = c.images.generate(model="gpt-image-1", prompt=prompt, size="1024x1024")
        raw = base64.b64decode(res.data[0].b64_json)
        used = "openai"
    elif os.environ.get("HF_TOKEN", "").strip() and provider in {"auto", "huggingface"}:
        req = urllib.request.Request(
            "https://router.huggingface.co/hf-inference/models/black-forest-labs/FLUX.1-schnell",
            data=json.dumps({"inputs": prompt, "parameters": {"width": w, "height": h}}).encode("utf-8"),
            method="POST",
            headers={"Authorization": f"Bearer {os.environ['HF_TOKEN'].strip()}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=90) as r:
            raw = r.read()
        ok, ext = _valid_img(raw)
        if not ok:
            raise RuntimeError("HF FLUX response invalid.")
        used = "huggingface"
    else:
        seed = random.randint(1000, 999999)
        url = f"https://image.pollinations.ai/prompt/{urllib.parse.quote(prompt, safe='')}?model=flux&width={w}&height={h}&seed={seed}&nologo=true"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=75) as r:
            raw = r.read()
        ok, ext = _valid_img(raw)
        if not ok:
            raise RuntimeError("Free image provider failed. Add HF_TOKEN or OPENAI_API_KEY for HD images.")
        used = "pollinations"

    target_dir = out_dir or config.GENERATED_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", (text_ov or prompt)[:28]).strip("_").lower() or "img"
    fname = f"{slug}_{datetime.now().strftime('%Y%m%d_%H%M%S')}{ext}"
    out = target_dir / fname
    out.write_bytes(raw)
    return {"ok": True, "filename": fname, "provider": used, "size_kb": round(len(raw) / 1024, 1), "prompt": prompt}


def list_images(img_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    target_dir = img_dir or config.GENERATED_DIR
    if not target_dir.exists():
        return []
    files = sorted(target_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"filename": p.name, "size_kb": round(p.stat().st_size / 1024, 1)} for p in files if p.is_file()]
