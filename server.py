"""Standalone JARVIS Mobile Server (Zero Windows/PC dependencies — deployable anywhere).

Provides the mobile-friendly multi-user copy of JARVIS AI for users with ONLY a phone:
- Google Sign-In (OAuth 2.0 ID token) + Email/Password Signup & Login fallback
- Strict Per-User Isolation (each user gets private chats, memory, notes, images, builds, prefs, quota)
- Glowing Ember Particle Orb + Touch 3D Tilt
- Unlimited ChatGPT-style Saved Chats (per user)
- Continuous Live Talk (phone mic Web Speech + Edge-TTS MP3 playback)
- Multi-API Pool with instant 429/404 failover (Groq, Gemini, OpenRouter, Cerebras, Mistral, Together)
- 310+ Edge-TTS Voices (21 Indian) & Hindi/Hinglish/English switch
- Detail-First AI Image Studio (10 questions -> Sharp Typography / HF FLUX / OpenAI / Pollinations)
- Optional ACCESS_PIN (invite code for new signups), TRIAL_DAYS (per user), and DAILY_MSG_LIMIT (per user)
"""

from __future__ import annotations

import hmac
import http.cookies
import io
import json
import socket
import threading
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

import auth
import config
import image_studio
import tts_engine
from llm_pool import llm_pool

_SESSION_COOKIE = "jm_session"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _send_security_alert(event: str, detail: str) -> None:
    """Log suspicious activity / tampering locally and notify ALERT_WEBHOOK_URL if set."""
    line = f"[{datetime.now(timezone.utc).isoformat()}] [{event}] {detail}"
    try:
        config.ensure_dirs()
        with config.ALERTS_LOG.open("a", encoding="utf-8") as fp:
            fp.write(line + "\n")
    except OSError:
        pass
    hook = config.get_str("ALERT_WEBHOOK_URL", "")
    if not hook:
        return

    def _post() -> None:
        try:
            payload = json.dumps({"content": f"🚨 **JARVIS Mobile Security Alert**\n`{event}`: {detail}"}).encode("utf-8")
            req = urllib.request.Request(
                hook,
                data=payload,
                method="POST",
                headers={"Content-Type": "application/json", "User-Agent": "JARVIS-Security-Monitor/1.0"},
            )
            urllib.request.urlopen(req, timeout=8).read()
        except Exception:
            pass

    threading.Thread(target=_post, daemon=True).start()


def _get_lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return str(s.getsockname()[0])
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


class UserStore:
    """Isolated per-user JSON state stored at data/users/<uid>/state.json."""

    def __init__(self, uid: str) -> None:
        self.uid = uid
        self.state_file = auth.user_state_file(uid)
        self.images_dir = auth.user_images_dir(uid)
        self.builds_dir = auth.user_builds_dir(uid)
        self.lock = threading.Lock()
        self.data: Dict[str, Any] = {
            "chats": [],
            "memory": [],
            "notes": [],
            "usage_day": "",
            "usage_count": 0,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "prefs": {
                "voice": config.get_str("DEFAULT_VOICE", "en-IN-NeerjaNeural"),
                "language": config.get_str("DEFAULT_LANGUAGE", "hinglish"),
            },
        }
        self.load()
        if not self.data["chats"]:
            self.new_chat()

    def load(self) -> None:
        if not self.state_file.exists():
            return
        try:
            loaded = json.loads(self.state_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self.data.update(loaded)
                if not isinstance(self.data.get("prefs"), dict):
                    self.data["prefs"] = {
                        "voice": config.get_str("DEFAULT_VOICE", "en-IN-NeerjaNeural"),
                        "language": config.get_str("DEFAULT_LANGUAGE", "hinglish"),
                    }
        except Exception:
            pass

    def save_locked(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.state_file)

    def is_expired(self) -> bool:
        with self.lock:
            if self.data.get("revoked"):
                return True
            extra = int(self.data.get("extra_days", 0) or 0)
            created_raw = str(self.data.get("created_at", ""))
        days = config.get_int("TRIAL_DAYS", 0)
        if days <= 0 and extra <= 0:
            return False
        total_days = max(0, days) + extra
        try:
            created = datetime.fromisoformat(created_raw)
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            return datetime.now(timezone.utc) > (created + timedelta(days=total_days))
        except Exception:
            return False

    def set_trial(self, extra_days: Optional[int] = None, reset_from_now: bool = False, revoked: Optional[bool] = None) -> Dict[str, Any]:
        with self.lock:
            if reset_from_now:
                self.data["created_at"] = datetime.now(timezone.utc).isoformat()
            if extra_days is not None:
                self.data["extra_days"] = int(extra_days)
            if revoked is not None:
                self.data["revoked"] = bool(revoked)
            self.save_locked()
        return self.quota_status()

    def quota_status(self) -> Dict[str, Any]:
        limit = config.get_int("DAILY_MSG_LIMIT", 0)
        base_days = config.get_int("TRIAL_DAYS", 0)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self.lock:
            used = int(self.data.get("usage_count", 0)) if self.data.get("usage_day") == today else 0
            extra = int(self.data.get("extra_days", 0) or 0)
            revoked = bool(self.data.get("revoked", False))
            created_raw = str(self.data.get("created_at", ""))
        total_days = (max(0, base_days) + extra) if (base_days > 0 or extra > 0) else 0
        expires_at = ""
        if total_days > 0:
            try:
                c = datetime.fromisoformat(created_raw)
                if c.tzinfo is None:
                    c = c.replace(tzinfo=timezone.utc)
                expires_at = (c + timedelta(days=total_days)).isoformat()
            except Exception:
                pass
        return {
            "used": used,
            "limit": limit,
            "expired": self.is_expired(),
            "revoked": revoked,
            "trial_days": total_days,
            "extra_days": extra,
            "expires_at": expires_at,
        }

    def check_quota(self) -> tuple[bool, int, int]:
        limit = config.get_int("DAILY_MSG_LIMIT", 0)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self.lock:
            if self.data.get("usage_day") != today:
                self.data["usage_day"] = today
                self.data["usage_count"] = 0
            used = int(self.data.get("usage_count", 0))
            if limit > 0 and used >= limit:
                return False, used, limit
            self.data["usage_count"] = used + 1
            self.save_locked()
            return True, used + 1, limit

    def new_chat(self) -> Dict[str, Any]:
        c = {"id": uuid.uuid4().hex[:10], "title": "New Chat", "updated_at": _now(), "messages": []}
        with self.lock:
            self.data["chats"].insert(0, c)
            self.save_locked()
        return c

    def get_chat(self, cid: str) -> Dict[str, Any] | None:
        with self.lock:
            return next((c for c in self.data["chats"] if c["id"] == cid), None)

    def add_msg(self, cid: str, role: str, content: str) -> None:
        with self.lock:
            for idx, c in enumerate(self.data["chats"]):
                if c["id"] == cid:
                    c.setdefault("messages", []).append({"role": role, "content": content, "ts": _now()})
                    if role == "user" and c.get("title") == "New Chat":
                        c["title"] = content.strip()[:34] + ("..." if len(content.strip()) > 34 else "")
                    c["updated_at"] = _now()
                    self.data["chats"].insert(0, self.data["chats"].pop(idx))
                    self.save_locked()
                    return

    def delete_chat(self, cid: str) -> None:
        with self.lock:
            self.data["chats"] = [c for c in self.data["chats"] if c["id"] != cid]
            if not self.data["chats"]:
                self.data["chats"].append({"id": uuid.uuid4().hex[:10], "title": "New Chat", "updated_at": _now(), "messages": []})
            self.save_locked()


class UserStoreManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stores: Dict[str, UserStore] = {}

    def get(self, uid: str) -> UserStore:
        with self._lock:
            st = self._stores.get(uid)
            if st is None:
                st = UserStore(uid)
                self._stores[uid] = st
            return st


stores = UserStoreManager()


def _system_prompt(ustore: UserStore, user: Dict[str, Any]) -> str:
    with ustore.lock:
        lang = ustore.data["prefs"].get("language", "hinglish")
        mems = "\n".join(f"- {m}" for m in ustore.data.get("memory", [])[-30:]) or "None yet."
    lang_rule = {
        "hindi": "Always reply in natural Devanagari Hindi.",
        "hinglish": "Always reply in natural Hinglish (Roman Hindi mixed with English).",
        "english": "Always reply in clear English.",
    }.get(lang, "Match the user's language (Hindi, Hinglish, or English).")
    uname = user.get("name") or "User"
    return (
        "You are JARVIS AI Mobile — a sharp, polite, voice-first personal AI assistant.\n"
        f"Logged-in user: {uname}\n"
        f"{lang_rule}\n"
        "Keep voice replies crisp (1-3 sentences) unless detailed SEO, script, or code is requested.\n"
        "IMPORTANT IMAGE RULE: If the user asks to generate/create an image/logo/thumbnail/poster "
        "without giving full details, FIRST ask short questions for Subject, Style, Aspect Ratio, "
        "Background, Lighting, Colors, Camera Angle, Exact Text, Micro Details, and Things to Avoid "
        "(or point them to the Images tab).\n"
        "Note: This is the standalone Mobile edition (no Windows PC file/mouse/ADB access). "
        "Never pretend you executed a PC action.\n\n"
        f"User Memory (private to {uname}):\n{mems}\n"
    )


def _safe_child(base_dir: Path, raw_name: str) -> Optional[Path]:
    name = Path(raw_name or "").name
    if not name or name in {".", ".."}:
        return None
    base_res = base_dir.resolve()
    cand = (base_res / name).resolve()
    if cand.parent != base_res or not cand.is_file():
        return None
    return cand


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _is_https(self) -> bool:
        return (self.headers.get("X-Forwarded-Proto") or "").lower() == "https"

    def _cookie_header(self, token: str, clear: bool = False) -> str:
        days = max(1, config.get_int("SESSION_DAYS", 30))
        max_age = 0 if clear else days * 86400
        parts = [f"{_SESSION_COOKIE}={'' if clear else token}", f"Max-Age={max_age}", "Path=/", "HttpOnly", "SameSite=Lax"]
        if self._is_https():
            parts.append("Secure")
        return "; ".join(parts)

    def _json(self, data: Any, status: int = 200, set_cookie: Optional[str] = None) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self) -> Dict[str, Any]:
        n = int(self.headers.get("Content-Length", "0") or 0)
        if n <= 0:
            return {}
        if n > 2_000_000:
            return {}
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _extract_token(self) -> str:
        tok = (self.headers.get("X-Jarvis-Token") or "").strip()
        if tok:
            return tok
        authz = (self.headers.get("Authorization") or "").strip()
        if authz.lower().startswith("bearer "):
            return authz[7:].strip()
        raw_cookie = self.headers.get("Cookie") or ""
        if raw_cookie:
            try:
                ck = http.cookies.SimpleCookie()
                ck.load(raw_cookie)
                m = ck.get(_SESSION_COOKIE)
                if m and m.value:
                    return m.value.strip()
            except Exception:
                pass
        return ""

    def _current_user(self) -> Optional[Dict[str, Any]]:
        tok = self._extract_token()
        if not tok:
            return None
        user = auth.auth_manager.verify_token(tok)
        if not user and tok.startswith("jm1."):
            _send_security_alert("INVALID_OR_TAMPERED_TOKEN", f"IP={self.client_address[0]} path={self.path}")
        return user

    def _require_user(self) -> Optional[tuple[Dict[str, Any], UserStore]]:
        user = self._current_user()
        if not user:
            self._json({"ok": False, "error": "Please sign in."}, status=401)
            return None
        ustore = stores.get(user["uid"])
        if ustore.is_expired():
            self._json({"ok": False, "error": "Aapka trial period khatam ho gaya hai."}, status=403)
            return None
        return user, ustore

    def _serve_file(self, path: Path, ctype: str, private: bool = False) -> None:
        if not path.exists() or not path.is_file():
            self._json({"error": "Not found"}, status=404)
            return
        raw = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if private:
            self.send_header("Cache-Control", "private, no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        p = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if p in {"/", "/index.html"}:
            return self._serve_file(config.WEB_DIR / "index.html", "text/html; charset=utf-8")
        if p == "/manifest.json":
            return self._serve_file(config.WEB_DIR / "manifest.json", "application/manifest+json")
        if p == "/sw.js":
            return self._serve_file(config.WEB_DIR / "sw.js", "application/javascript")
        if p == "/icon.svg":
            return self._serve_file(config.WEB_DIR / "icon.svg", "image/svg+xml")

        if p == "/api/info":
            user = self._current_user()
            google_cid = config.get_str("GOOGLE_CLIENT_ID", "")
            payload: Dict[str, Any] = {
                "auth_required": True,
                "authenticated": bool(user),
                "google_client_id": google_cid,
                "auth_modes": (["google", "email", "username"] if google_cid else ["email", "username"]),
                "pin_required": bool(config.get_str("ACCESS_PIN", "")),
                "last_used": llm_pool.last_used,
            }
            if user:
                ustore = stores.get(user["uid"])
                payload["user"] = user
                payload["prefs"] = ustore.data["prefs"]
                payload["quota"] = ustore.quota_status()
                payload["expired"] = ustore.is_expired()
            else:
                payload["expired"] = False
            return self._json(payload)

        if p == "/api/auth/me":
            ctx = self._require_user()
            if not ctx:
                return
            user, ustore = ctx
            return self._json({"ok": True, "user": user, "prefs": ustore.data["prefs"], "quota": ustore.quota_status()})

        ctx = self._require_user()
        if not ctx:
            return
        user, ustore = ctx

        if p.startswith("/api/images/file"):
            raw_name = (qs.get("name") or [""])[0]
            if ".." in raw_name or "/" in raw_name or "\\" in raw_name:
                _send_security_alert("PATH_TRAVERSAL_PROBE", f"uid={user['uid']} ip={self.client_address[0]} name={raw_name[:60]}")
            fp = _safe_child(ustore.images_dir, raw_name)
            if not fp:
                return self._json({"error": "Not found"}, status=404)
            ct = "image/jpeg" if fp.suffix.lower() in {".jpg", ".jpeg"} else ("image/webp" if fp.suffix.lower() == ".webp" else "image/png")
            return self._serve_file(fp, ct, private=True)

        if p == "/api/chats":
            with ustore.lock:
                return self._json({"chats": ustore.data["chats"]})
        if p == "/api/voices":
            return self._json({"voices": tts_engine.list_voices((qs.get("q") or [""])[0])})
        if p == "/api/images":
            return self._json({"images": image_studio.list_images(ustore.images_dir)})
        if p == "/api/memory":
            with ustore.lock:
                return self._json({"memory": ustore.data["memory"], "notes": ustore.data["notes"]})
        if p == "/api/providers":
            return self._json({"providers": llm_pool.status(), "last_used": llm_pool.last_used})
        return self._json({"error": "Not found"}, status=404)

    def do_POST(self) -> None:
        p = urllib.parse.urlparse(self.path).path
        body = self._body()

        if p == "/api/auth/register":
            try:
                mode = str(body.get("mode", "")).strip().lower()
                raw_user = str(body.get("username", "")).strip()
                raw_email = str(body.get("email", "")).strip()
                password = str(body.get("password", ""))
                name = str(body.get("name", ""))
                pin = str(body.get("pin", ""))
                if mode == "username" or (raw_user and not raw_email):
                    user, tok = auth.auth_manager.register_username(raw_user or raw_email, password, name, pin)
                else:
                    user, tok = auth.auth_manager.register_email(raw_email, password, name, pin)
            except PermissionError as exc:
                _send_security_alert("SIGNUP_PIN_BLOCKED", f"ip={self.client_address[0]} id={raw_user or raw_email}")
                return self._json({"ok": False, "error": str(exc)}, status=403)
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            ustore = stores.get(user["uid"])
            return self._json(
                {"ok": True, "token": tok, "user": user, "prefs": ustore.data["prefs"], "quota": ustore.quota_status()},
                set_cookie=self._cookie_header(tok),
            )

        if p == "/api/auth/login":
            try:
                identifier = str(body.get("identifier") or body.get("username") or body.get("email") or "").strip()
                user, tok = auth.auth_manager.login_identifier(
                    identifier,
                    str(body.get("password", "")),
                )
            except PermissionError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=401)
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)
            ustore = stores.get(user["uid"])
            return self._json(
                {"ok": True, "token": tok, "user": user, "prefs": ustore.data["prefs"], "quota": ustore.quota_status()},
                set_cookie=self._cookie_header(tok),
            )

        if p == "/api/auth/google":
            credential = str(body.get("credential") or body.get("id_token") or "").strip()
            try:
                user, tok = auth.auth_manager.login_google(credential, str(body.get("pin", "")))
            except PermissionError as exc:
                _send_security_alert("GOOGLE_PIN_BLOCKED", f"ip={self.client_address[0]}")
                return self._json({"ok": False, "error": str(exc)}, status=403)
            except ValueError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=401)
            except RuntimeError as exc:
                return self._json({"ok": False, "error": str(exc)}, status=502)
            ustore = stores.get(user["uid"])
            return self._json(
                {"ok": True, "token": tok, "user": user, "prefs": ustore.data["prefs"], "quota": ustore.quota_status()},
                set_cookie=self._cookie_header(tok),
            )

        if p == "/api/auth/logout":
            tok = self._extract_token()
            if tok:
                auth.auth_manager.revoke_token(tok)
            return self._json({"ok": True}, set_cookie=self._cookie_header("", clear=True))

        if p == "/api/admin/trial":
            admin_need = config.get_str("ADMIN_KEY", "")
            admin_got = (self.headers.get("X-Admin-Key") or "").strip()
            if not admin_need or not hmac.compare_digest(admin_got, admin_need):
                _send_security_alert("UNAUTHORIZED_ADMIN_PROBE", f"ip={self.client_address[0]}")
                return self._json({"ok": False, "error": "Forbidden"}, status=403)
            ident = str(body.get("identifier") or body.get("email") or body.get("username") or "").strip()
            if not ident:
                return self._json({"ok": False, "error": "identifier required"}, status=400)
            key = auth.normalize_email(ident) if ("@" in ident and not ident.startswith("@")) else f"user:{auth.normalize_username(ident)}"
            uid = auth.uid_for_key(key)
            ust = stores.get(uid)
            st = ust.set_trial(
                extra_days=body.get("extra_days"),
                reset_from_now=bool(body.get("reset_from_now", False)),
                revoked=body.get("revoked"),
            )
            return self._json({"ok": True, "uid": uid, "quota": st})

        if p == "/api/auth":
            return self._json(
                {"ok": False, "error": "Please sign in with Google or Email & Password."},
                status=400,
            )

        ctx = self._require_user()
        if not ctx:
            return
        user, ustore = ctx

        if p == "/api/chats/new":
            return self._json({"ok": True, "chat": ustore.new_chat()})
        if p == "/api/chats/delete":
            ustore.delete_chat(str(body.get("id", "")))
            return self._json({"ok": True})

        if p == "/api/chat":
            cid = str(body.get("chat_id", ""))
            text = str(body.get("text", "")).strip()
            if not text:
                return self._json({"ok": False, "error": "Empty text"}, status=400)
            ok_q, used, lim = ustore.check_quota()
            if not ok_q:
                return self._json({"ok": True, "reply": f"Aapka daily message limit ({lim}) poora ho gaya."})
            chat = ustore.get_chat(cid) or ustore.data["chats"][0]
            cid = chat["id"]
            ustore.add_msg(cid, "user", text)
            with ustore.lock:
                history = [{"role": m["role"], "content": m["content"]} for m in chat["messages"][-18:]]
            try:
                reply, used_label = llm_pool.chat(
                    [{"role": "system", "content": _system_prompt(ustore, user)}] + history,
                    extra_keys=body.get("client_keys") or None,
                )
            except Exception as exc:
                reply, used_label = f"AI error: {exc}", ""
            ustore.add_msg(cid, "assistant", reply)
            return self._json({"ok": True, "chat_id": cid, "reply": reply, "provider": used_label, "quota": [used, lim]})

        if p == "/api/tts":
            try:
                with ustore.lock:
                    voice = ustore.data["prefs"].get("voice", "")
                audio = tts_engine.synthesize_mp3(str(body.get("text", "")), voice)
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, status=500)
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(audio)))
            self.end_headers()
            self.wfile.write(audio)
            return

        if p == "/api/prefs":
            with ustore.lock:
                if body.get("voice"):
                    ustore.data["prefs"]["voice"] = str(body["voice"])
                if body.get("language") in {"hinglish", "hindi", "english"}:
                    ustore.data["prefs"]["language"] = str(body["language"])
                ustore.save_locked()
                prefs = dict(ustore.data["prefs"])
            return self._json({"ok": True, "prefs": prefs})

        if p == "/api/memory/add":
            fact = str(body.get("fact", "")).strip()
            if fact:
                with ustore.lock:
                    if fact not in ustore.data["memory"]:
                        ustore.data["memory"].append(fact)
                        ustore.save_locked()
            return self._json({"ok": True})

        if p == "/api/memory/delete":
            idx = int(body.get("index", -1))
            with ustore.lock:
                if 0 <= idx < len(ustore.data["memory"]):
                    ustore.data["memory"].pop(idx)
                    ustore.save_locked()
            return self._json({"ok": True})

        if p == "/api/notes/add":
            txt = str(body.get("text", "")).strip()
            if txt:
                with ustore.lock:
                    ustore.data["notes"].append({"text": txt, "done": False})
                    ustore.save_locked()
            return self._json({"ok": True})

        if p == "/api/notes/toggle":
            idx = int(body.get("index", -1))
            with ustore.lock:
                if 0 <= idx < len(ustore.data["notes"]):
                    ustore.data["notes"][idx]["done"] = not ustore.data["notes"][idx]["done"]
                    ustore.save_locked()
            return self._json({"ok": True})

        if p == "/api/notes/delete":
            idx = int(body.get("index", -1))
            with ustore.lock:
                if 0 <= idx < len(ustore.data["notes"]):
                    ustore.data["notes"].pop(idx)
                    ustore.save_locked()
            return self._json({"ok": True})

        if p == "/api/images/enhance":
            try:
                return self._json({"ok": True, "prompt": image_studio.enhance_prompt(body.get("details") or {})})
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, status=400)

        if p == "/api/images/generate":
            try:
                details = body.get("details") or {}
                prompt = str(body.get("prompt", "")).strip() or image_studio.enhance_prompt(details)
                res = image_studio.generate(
                    prompt,
                    details,
                    str(body.get("aspect_ratio", "1:1")),
                    str(body.get("provider", "auto")),
                    out_dir=ustore.images_dir,
                )
                return self._json(res)
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, status=500)

        return self._json({"error": "Not found"}, status=404)


def main() -> int:
    port = config.get_int("PORT", 8080)
    gcid = config.get_str("GOOGLE_CLIENT_ID", "")
    print("=" * 58)
    print("  JARVIS AI MOBILE EDITION (Multi-User Standalone PWA)")
    print("=" * 58)
    print(f"  Local URL   : http://127.0.0.1:{port}/")
    print(f"  Wi-Fi URL   : http://{_get_lan_ip()}:{port}/")
    print(f"  Google Auth : {'ENABLED' if gcid else 'Email/Password active (add GOOGLE_CLIENT_ID for Google button)'}")
    print(f"  Signup PIN  : {'REQUIRED' if config.get_str('ACCESS_PIN') else 'OFF (open signup)'}")
    print(f"  Users       : {auth.auth_manager.user_count()} registered")
    print("=" * 58)
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
