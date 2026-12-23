"""Multi-user Authentication & Per-User Data Isolation for JARVIS Mobile.

Supports:
1. Real Google Sign-In (Google Identity Services ID token verified with Google's
   tokeninfo endpoint when GOOGLE_CLIENT_ID is configured in .env / host env).
   Note: For very high-traffic production, swap tokeninfo HTTP verification for
   local JWKS signature verification via `google-auth`.
2. Email / Gmail + Password Signup & Login fallback using stdlib PBKDF2-HMAC-SHA256
   with per-user random salt (works immediately even before GOOGLE_CLIENT_ID is set).
3. HMAC-SHA256 signed session tokens with server-side logout revocation.
4. Strict per-user directory isolation under data/users/<16-hex-uid>/.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import config

_EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")
_USERNAME_RE = re.compile(r"^[a-zA-Z0-9._\-]{3,30}$")
_UID_RE = re.compile(r"^[a-f0-9]{16}$")
_PBKDF2_ITERS = 200_000
_TOKEN_PREFIX = "jm1"
_GOOGLE_ISSUERS = {"https://accounts.google.com", "accounts.google.com"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def validate_email(email: str) -> bool:
    return bool(email and len(email) <= 180 and _EMAIL_RE.match(email))


def normalize_username(username: str) -> str:
    return (username or "").strip().lstrip("@").lower()


def validate_username(username: str) -> bool:
    return bool(username and _USERNAME_RE.match(username))


def _username_key(norm_username: str) -> str:
    return f"user:{norm_username}"


def uid_for_email(email: str) -> str:
    norm = normalize_email(email)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def uid_for_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _check_uid(uid: str) -> str:
    if not _UID_RE.match(uid or ""):
        raise ValueError("Invalid user id.")
    return uid


def user_dir(uid: str) -> Path:
    safe_uid = _check_uid(uid)
    d = config.USERS_DIR / safe_uid
    d.mkdir(parents=True, exist_ok=True)
    return d


def user_state_file(uid: str) -> Path:
    return user_dir(uid) / "state.json"


def user_images_dir(uid: str) -> Path:
    d = user_dir(uid) / "images"
    d.mkdir(parents=True, exist_ok=True)
    return d


def user_builds_dir(uid: str) -> Path:
    d = user_dir(uid) / "builds"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _hash_password(password: str, salt_hex: str) -> str:
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        _PBKDF2_ITERS,
    )
    return dk.hex()


def verify_google_id_token(id_token: str) -> Dict[str, str]:
    """Verify a Google Identity Services JWT ID token against Google tokeninfo."""
    client_id = config.get_str("GOOGLE_CLIENT_ID", "")
    if not client_id:
        raise ValueError("Google Sign-In abhi configure nahi hai (GOOGLE_CLIENT_ID set karein).")
    tok = (id_token or "").strip()
    if not tok or len(tok) > 8192:
        raise ValueError("Invalid Google token.")

    url = "https://oauth2.googleapis.com/tokeninfo?id_token=" + urllib.parse.quote(tok, safe="")
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            info = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise ValueError("Google token verify nahi ho saka (expired ya invalid).") from exc
    except Exception as exc:
        raise RuntimeError(f"Google verification server unreachable: {exc}") from exc

    if str(info.get("aud", "")) != client_id:
        raise ValueError("Google token client ID mismatch.")
    if str(info.get("iss", "")) not in _GOOGLE_ISSUERS:
        raise ValueError("Google token issuer invalid.")
    verified = info.get("email_verified")
    if str(verified).lower() != "true":
        raise ValueError("Google account email verified nahi hai.")
    try:
        exp = int(info.get("exp", 0))
    except (TypeError, ValueError):
        exp = 0
    if exp <= int(time.time()):
        raise ValueError("Google login session expired. Dobara try karein.")

    email = normalize_email(str(info.get("email", "")))
    if not validate_email(email):
        raise ValueError("Google account se valid email nahi mila.")

    name = str(info.get("name", "")).strip() or email.split("@")[0]
    picture = str(info.get("picture", "")).strip()
    if picture and not picture.startswith("https://"):
        picture = ""
    return {
        "email": email,
        "name": name[:80],
        "picture": picture[:400],
        "sub": str(info.get("sub", ""))[:120],
    }


def _check_invite_pin(pin: str) -> None:
    need = config.get_str("ACCESS_PIN", "")
    if not need:
        return
    if not hmac.compare_digest((pin or "").strip(), need):
        raise PermissionError("Naye account ke liye sahi Access PIN zaroori hai.")


class AuthManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._secret_cache: Optional[bytes] = None
        self._users: Dict[str, Dict[str, Any]] = {}
        self._revoked: Dict[str, int] = {}
        self._load_users()
        self._load_revoked()

    def _secret(self) -> bytes:
        env_secret = config.get_str("AUTH_SECRET", "")
        if env_secret:
            return hashlib.sha256(env_secret.encode("utf-8")).digest()
        if self._secret_cache is not None:
            return self._secret_cache
        config.ensure_dirs()
        sf = config.AUTH_SECRET_FILE
        if sf.exists():
            raw = sf.read_text(encoding="utf-8").strip()
            if len(raw) >= 32:
                self._secret_cache = bytes.fromhex(raw) if re.fullmatch(r"[a-f0-9]+", raw) else hashlib.sha256(raw.encode("utf-8")).digest()
                return self._secret_cache
        new_hex = secrets.token_hex(32)
        sf.write_text(new_hex, encoding="utf-8")
        try:
            os.chmod(sf, 0o600)
        except OSError:
            pass
        self._secret_cache = bytes.fromhex(new_hex)
        return self._secret_cache

    def _load_users(self) -> None:
        if not config.USERS_FILE.exists():
            return
        try:
            data = json.loads(config.USERS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._users = data
        except Exception:
            self._users = {}

    def _save_users_locked(self) -> None:
        config.ensure_dirs()
        tmp = config.USERS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._users, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(config.USERS_FILE)

    def _load_revoked(self) -> None:
        if not config.REVOKED_TOKENS_FILE.exists():
            return
        try:
            data = json.loads(config.REVOKED_TOKENS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                now = int(time.time())
                self._revoked = {k: int(v) for k, v in data.items() if int(v) > now}
        except Exception:
            self._revoked = {}

    def _save_revoked_locked(self) -> None:
        config.ensure_dirs()
        now = int(time.time())
        self._revoked = {k: v for k, v in self._revoked.items() if v > now}
        tmp = config.REVOKED_TOKENS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._revoked), encoding="utf-8")
        tmp.replace(config.REVOKED_TOKENS_FILE)

    def _record_key(self, rec: Dict[str, Any]) -> str:
        email = normalize_email(str(rec.get("email", "")))
        if email:
            return email
        uname = normalize_username(str(rec.get("username", "")))
        return _username_key(uname) if uname else ""

    def _public_user(self, rec: Dict[str, Any]) -> Dict[str, Any]:
        email = str(rec.get("email", ""))
        username = str(rec.get("username", ""))
        display_id = email or (f"@{username}" if username else "")
        fallback_name = email.split("@")[0] if email else (username or "User")
        return {
            "uid": rec["uid"],
            "email": email,
            "username": username,
            "display_id": display_id,
            "name": rec.get("name") or fallback_name,
            "picture": rec.get("picture", ""),
            "provider": rec.get("provider", "email"),
            "created_at": rec.get("created_at", ""),
        }

    def issue_token(self, user: Dict[str, Any]) -> str:
        days = max(1, config.get_int("SESSION_DAYS", 30))
        exp = int(time.time()) + days * 86400
        key = normalize_email(user.get("email", "")) or _username_key(normalize_username(user.get("username", "")))
        payload = {
            "uid": user["uid"],
            "key": key,
            "email": user.get("email", ""),
            "name": user.get("name", ""),
            "jti": secrets.token_hex(12),
            "exp": exp,
        }
        body = _b64u_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{_TOKEN_PREFIX}.{body}".encode("ascii")
        sig = _b64u_encode(hmac.new(self._secret(), signing_input, hashlib.sha256).digest())
        return f"{_TOKEN_PREFIX}.{body}.{sig}"

    def verify_token(self, token: str) -> Optional[Dict[str, Any]]:
        tok = (token or "").strip()
        if not tok:
            return None
        parts = tok.split(".")
        if len(parts) != 3 or parts[0] != _TOKEN_PREFIX:
            return None
        signing_input = f"{parts[0]}.{parts[1]}".encode("ascii", errors="ignore")
        expected_sig = _b64u_encode(hmac.new(self._secret(), signing_input, hashlib.sha256).digest())
        if not hmac.compare_digest(parts[2], expected_sig):
            return None
        try:
            payload = json.loads(_b64u_decode(parts[1]).decode("utf-8"))
            if int(payload.get("exp", 0)) <= int(time.time()):
                return None
            jti = str(payload.get("jti", ""))
            key = str(payload.get("key") or normalize_email(str(payload.get("email", "")))).strip().lower()
            uid = _check_uid(str(payload.get("uid", "")))
        except Exception:
            return None

        with self._lock:
            if jti and jti in self._revoked:
                return None
            rec = self._users.get(key)
            if not rec or rec.get("uid") != uid:
                return None
            return self._public_user(rec)

    def revoke_token(self, token: str) -> None:
        tok = (token or "").strip()
        parts = tok.split(".")
        if len(parts) != 3 or parts[0] != _TOKEN_PREFIX:
            return
        try:
            payload = json.loads(_b64u_decode(parts[1]).decode("utf-8"))
            jti = str(payload.get("jti", ""))
            exp = int(payload.get("exp", 0))
        except Exception:
            return
        if not jti:
            return
        with self._lock:
            self._revoked[jti] = exp
            self._save_revoked_locked()

    def register_email(self, email: str, password: str, name: str = "", pin: str = "") -> tuple[Dict[str, Any], str]:
        norm = normalize_email(email)
        if not validate_email(norm):
            raise ValueError("Sahi Gmail / email address dalein.")
        if not password or len(password) < 6:
            raise ValueError("Password kam se kam 6 characters ka hona chahiye.")
        if len(password) > 128:
            raise ValueError("Password bahut lamba hai.")
        _check_invite_pin(pin)

        clean_name = (name or "").strip()[:80] or norm.split("@")[0]
        salt_hex = secrets.token_hex(16)
        pw_hash = _hash_password(password, salt_hex)
        uid = uid_for_email(norm)

        with self._lock:
            if norm in self._users:
                raise ValueError("Yeh email pehle se registered hai. Login tab use karein.")
            rec: Dict[str, Any] = {
                "uid": uid,
                "email": norm,
                "username": "",
                "name": clean_name,
                "picture": "",
                "provider": "email",
                "pw_salt": salt_hex,
                "pw_hash": pw_hash,
                "created_at": _now_iso(),
                "last_login": _now_iso(),
            }
            self._users[norm] = rec
            self._save_users_locked()
            user_dir(uid)
            user_images_dir(uid)
            user_builds_dir(uid)
            pub = self._public_user(rec)
        return pub, self.issue_token(pub)

    def register_username(self, username: str, password: str, name: str = "", pin: str = "") -> tuple[Dict[str, Any], str]:
        norm_u = normalize_username(username)
        if not validate_username(norm_u):
            raise ValueError("Username 3-30 chars ka ho (letters, numbers, _, ., - only).")
        if not password or len(password) < 6:
            raise ValueError("Password kam se kam 6 characters ka hona chahiye.")
        if len(password) > 128:
            raise ValueError("Password bahut lamba hai.")
        _check_invite_pin(pin)

        key = _username_key(norm_u)
        clean_name = (name or "").strip()[:80] or norm_u
        salt_hex = secrets.token_hex(16)
        pw_hash = _hash_password(password, salt_hex)
        uid = uid_for_key(key)

        with self._lock:
            if key in self._users:
                raise ValueError("Yeh username pehle se liya ja chuka hai. Dusra choose karein.")
            rec: Dict[str, Any] = {
                "uid": uid,
                "email": "",
                "username": norm_u,
                "name": clean_name,
                "picture": "",
                "provider": "username",
                "pw_salt": salt_hex,
                "pw_hash": pw_hash,
                "created_at": _now_iso(),
                "last_login": _now_iso(),
            }
            self._users[key] = rec
            self._save_users_locked()
            user_dir(uid)
            user_images_dir(uid)
            user_builds_dir(uid)
            pub = self._public_user(rec)
        return pub, self.issue_token(pub)

    def login_identifier(self, identifier: str, password: str) -> tuple[Dict[str, Any], str]:
        raw_id = (identifier or "").strip()
        if not raw_id or not password:
            raise ValueError("Username/Email aur password dono dalein.")
        if "@" in raw_id and not raw_id.startswith("@"):
            key = normalize_email(raw_id)
            if not validate_email(key):
                raise ValueError("Sahi email ya username dalein.")
        else:
            norm_u = normalize_username(raw_id)
            if not validate_username(norm_u):
                raise ValueError("Sahi username ya email dalein.")
            key = _username_key(norm_u)

        with self._lock:
            rec = self._users.get(key)
            if not rec:
                raise PermissionError("Account nahi mila. Pehle Sign Up karein.")
            if not rec.get("pw_hash") or not rec.get("pw_salt"):
                raise PermissionError("Yeh account Google se bana hai. 'Continue with Google' use karein.")
            expected = _hash_password(password, rec["pw_salt"])
            if not hmac.compare_digest(expected, rec["pw_hash"]):
                raise PermissionError("Galat password!")
            rec["last_login"] = _now_iso()
            self._save_users_locked()
            pub = self._public_user(rec)
        return pub, self.issue_token(pub)

    def login_email(self, email: str, password: str) -> tuple[Dict[str, Any], str]:
        return self.login_identifier(email, password)

    def login_google(self, id_token: str, pin: str = "") -> tuple[Dict[str, Any], str]:
        ginfo = verify_google_id_token(id_token)
        norm = ginfo["email"]
        uid = uid_for_email(norm)
        with self._lock:
            rec = self._users.get(norm)
            if rec is None:
                _check_invite_pin(pin)
                rec = {
                    "uid": uid,
                    "email": norm,
                    "name": ginfo["name"],
                    "picture": ginfo["picture"],
                    "provider": "google",
                    "google_sub": ginfo["sub"],
                    "created_at": _now_iso(),
                    "last_login": _now_iso(),
                }
                self._users[norm] = rec
                user_dir(uid)
                user_images_dir(uid)
                user_builds_dir(uid)
            else:
                # Link verified Google identity to existing account seamlessly while keeping same uid & data
                rec["google_sub"] = ginfo["sub"]
                if ginfo["picture"]:
                    rec["picture"] = ginfo["picture"]
                if ginfo["name"] and not rec.get("name"):
                    rec["name"] = ginfo["name"]
                rec["last_login"] = _now_iso()
                rec["provider"] = "google" if not rec.get("pw_hash") else "google+email"
            self._save_users_locked()
            pub = self._public_user(rec)
        return pub, self.issue_token(pub)

    def user_count(self) -> int:
        with self._lock:
            return len(self._users)


auth_manager = AuthManager()
