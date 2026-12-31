"""Telegram public embed + official MTProto (Telethon) media & file downloader for ClipDock.

Security & privacy:
- Zero hardcoded API credentials or personal data.
- Credentials and MTProto SQLite session files stay strictly local in app-private storage (0600).
- Accesses only public channels (via official t.me embed) or private chats/channels that the user's
  own authenticated Telegram account is legitimately a member of.
- Respects Telegram `noforwards` content-protection restrictions without circumventing them.
"""

from __future__ import annotations

import asyncio
import ctypes
import html
import json
import mimetypes
import os
import re
import sys
import threading
import time
import types
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

TG_LINK_RE = re.compile(
    r"^https?://(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/(?:s/)?"
    r"(?:(c)/(\d+)(?:/(\d+))?/(\d+)|([A-Za-z][A-Za-z0-9_]{3,})(?:/(\d+))?/(\d+))",
    re.IGNORECASE,
)


def is_telegram_url(url: str) -> bool:
    u = (url or "").strip()
    if u.lower().startswith("tg://"):
        return True
    return bool(TG_LINK_RE.match(u)) or bool(
        re.match(r"^https?://(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/", u, re.IGNORECASE)
    )


def parse_telegram_link(url: str) -> dict[str, Any]:
    """Parse public or private Telegram message URL into structured target info."""
    raw = (url or "").strip()
    if raw.lower().startswith("tg://"):
        parsed = urllib.parse.urlparse(raw)
        qs = urllib.parse.parse_qs(parsed.query)
        host = (parsed.netloc or "").lower()
        if host == "privatepost" and qs.get("channel") and qs.get("post"):
            cid = int(qs["channel"][0])
            mid = int(qs["post"][0])
            return {
                "is_private": True,
                "chat_id": int(f"-100{cid}"),
                "raw_chat_id": str(cid),
                "username": None,
                "message_id": mid,
                "canonical_url": f"https://t.me/c/{cid}/{mid}",
            }
        if host == "resolve" and qs.get("domain") and qs.get("post"):
            uname = qs["domain"][0].lstrip("@")
            mid = int(qs["post"][0])
            return {
                "is_private": False,
                "chat_id": None,
                "raw_chat_id": None,
                "username": uname,
                "message_id": mid,
                "canonical_url": f"https://t.me/{uname}/{mid}",
            }
        raise ValueError("Unsupported tg:// link. Copy a message link (t.me/channel/123 or t.me/c/123456/78).")

    m = TG_LINK_RE.match(raw)
    if not m:
        raise ValueError(
            "Invalid Telegram message link. Right-click or tap a message in Telegram and choose 'Copy Link' "
            "(e.g. https://t.me/channel/123 or https://t.me/c/1234567890/42)."
        )

    if m.group(1):  # Private chat/channel: t.me/c/<chat_id>[/<topic_id>]/<msg_id>
        raw_cid = m.group(2)
        msg_id = int(m.group(4))
        return {
            "is_private": True,
            "chat_id": int(f"-100{raw_cid}"),
            "raw_chat_id": raw_cid,
            "username": None,
            "message_id": msg_id,
            "canonical_url": f"https://t.me/c/{raw_cid}/{msg_id}",
        }

    username = m.group(5)
    msg_id = int(m.group(7))
    return {
        "is_private": False,
        "chat_id": None,
        "raw_chat_id": None,
        "username": username,
        "message_id": msg_id,
        "canonical_url": f"https://t.me/{username}/{msg_id}",
    }


def inspect_public_embed(url: str) -> dict[str, Any]:
    """Fast zero-login extraction for public Telegram channel posts via official t.me embed."""
    target = parse_telegram_link(url)
    if target["is_private"]:
        raise ValueError(
            "This is a private Telegram chat/channel link (t.me/c/...). "
            "Connect your own Telegram account in Settings → Telegram to download from private chats you belong to."
        )

    embed_url = f"https://t.me/{target['username']}/{target['message_id']}?embed=1&mode=tme"
    req = urllib.request.Request(
        embed_url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
            )
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        page = resp.read(2 * 1024 * 1024).decode("utf-8", "ignore")

    if "tgme_widget_message_error" in page:
        raise ValueError(
            "This Telegram post is unavailable publicly or requires signing into your Telegram account in Settings → Telegram."
        )

    # Extract video, audio, or photo direct URLs
    video_urls = [html.unescape(u) for u in re.findall(r'<video[^>]+src="([^"]+)"', page)]
    audio_urls = [html.unescape(u) for u in re.findall(r'<audio[^>]+src="([^"]+)"', page)]
    photo_urls = [
        html.unescape(u)
        for u in re.findall(r"tgme_widget_message_photo_wrap[^>]+background-image:url\(['\"]([^'\"]+)['\"]\)", page)
    ]
    thumb_matches = [
        html.unescape(u)
        for u in re.findall(r"background-image:url\(['\"](https://[^'\"]+)['\"]\)", page)
    ]
    thumb = thumb_matches[0] if thumb_matches else None

    doc_title_m = re.search(r'tgme_widget_message_document_title[^>]*>(.*?)</div>', page, re.S)
    doc_extra_m = re.search(r'tgme_widget_message_document_extra[^>]*>(.*?)</div>', page, re.S)
    text_m = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', page, re.S)
    author_m = re.search(r'tgme_widget_message_author_name[^>]*>.*?<span[^>]*>(.*?)</span>', page, re.S)

    clean_text = re.sub(r"<[^>]+>", " ", html.unescape(text_m.group(1))).strip() if text_m else ""
    clean_text = re.sub(r"\s+", " ", clean_text)
    author = re.sub(r"<[^>]+>", "", html.unescape(author_m.group(1))).strip() if author_m else f"@{target['username']}"
    doc_title = re.sub(r"<[^>]+>", "", html.unescape(doc_title_m.group(1))).strip() if doc_title_m else ""

    dur_m = re.search(r'message_video_duration[^>]*>([0-9:]+)<', page)
    duration = 0.0
    if dur_m:
        parts = [int(p) for p in dur_m.group(1).split(":") if p.isdigit()]
        if len(parts) == 2:
            duration = float(parts[0] * 60 + parts[1])
        elif len(parts) == 3:
            duration = float(parts[0] * 3600 + parts[1] * 60 + parts[2])

    media_url: Optional[str] = None
    media_kind = "video"
    ext = "mp4"
    if video_urls:
        media_url = video_urls[0]
        media_kind = "video"
        ext = "mp4"
    elif audio_urls:
        media_url = audio_urls[0]
        media_kind = "audio"
        ext = "ogg" if ".ogg" in media_url.lower() else "mp3"
    elif photo_urls:
        media_url = photo_urls[0]
        media_kind = "file"
        ext = "jpg"
    elif doc_title or "media is too big" in page.lower() or "view in telegram" in page.lower():
        extra_note = f" ({doc_title})" if doc_title else ""
        size_note = f" [{re.sub(r'<[^>]+>', '', html.unescape(doc_extra_m.group(1))).strip()}]" if doc_extra_m else ""
        raise ValueError(
            f"This Telegram file{extra_note}{size_note} is too large or is a document that Telegram hides from web previews. "
            "Connect your own Telegram account in Settings → Telegram to download full files up to 2 GB."
        )
    else:
        raise ValueError("No downloadable media or file was found in this public Telegram message.")

    title = doc_title or (clean_text[:72] if clean_text else f"Telegram {target['username']} #{target['message_id']}")
    return {
        "url": target["canonical_url"],
        "direct_url": media_url,
        "id": f"tg_{target['username']}_{target['message_id']}",
        "title": title,
        "uploader": author,
        "platform": "telegram",
        "platform_label": "Telegram",
        "duration": duration,
        "thumbnail": thumb,
        "ext": ext,
        "media_kind": media_kind,
        "is_audio_only": media_kind == "audio",
        "is_direct_file": media_kind == "file",
        "filesize": None,
        "filename": f"{title}.{ext}",
        "requires_mtproto": False,
    }


_TELETHON_IMPORT_ERROR: Optional[str] = None
_TG_CRYPTO_BACKEND: str = "pyaes"
_CRYPTG_INIT_DONE: bool = False


def telegram_crypto_backend() -> str:
    """Return active MTProto AES-256-IGE backend ('libcrypto-C' or 'pyaes')."""
    _install_fast_cryptg()
    return _TG_CRYPTO_BACKEND


def _install_fast_cryptg() -> None:
    """Inject a native OpenSSL libcrypto.so.3 AES-256-IGE module as sys.modules['cryptg'] before importing Telethon.

    On Android, Telethon's ctypes.util.find_library('ssl') returns None (no ldconfig), forcing a 260x slower
    pure-Python pyaes fallback (~42 KiB/s on ARM). Loading the bundled OpenSSL libcrypto.so.3 directly via
    zero-copy ctypes buffers unlocks 50+ MB/s native C decryption with zero extra APK weight.
    """
    global _TG_CRYPTO_BACKEND, _CRYPTG_INIT_DONE
    if _CRYPTG_INIT_DONE:
        return
    _CRYPTG_INIT_DONE = True

    if "cryptg" in sys.modules:
        _TG_CRYPTO_BACKEND = "cryptg-native"
        return

    candidates: list[str] = []
    py_home = os.environ.get("PYTHONHOME", "").strip()
    if py_home:
        candidates.extend([
            os.path.join(py_home, "lib", "libcrypto.so.3"),
            os.path.join(py_home, "lib", "libcrypto.so"),
        ])
    for ld_dir in os.environ.get("LD_LIBRARY_PATH", "").split(":"):
        if ld_dir:
            candidates.append(os.path.join(ld_dir, "libcrypto.so.3"))
            candidates.append(os.path.join(ld_dir, "libcrypto.so"))
    candidates.extend(["libcrypto.so.3", "libcrypto.so.1.1", "libcrypto.so"])

    lib = None
    for cand in candidates:
        if os.sep in cand and not os.path.exists(cand):
            continue
        try:
            loaded = ctypes.CDLL(cand)
            if (
                hasattr(loaded, "AES_ige_encrypt")
                and hasattr(loaded, "AES_set_encrypt_key")
                and hasattr(loaded, "AES_set_decrypt_key")
            ):
                lib = loaded
                break
        except OSError:
            continue

    if lib is None:
        return

    class _AES_KEY(ctypes.Structure):
        _fields_ = [("rd_key", ctypes.c_uint32 * 60), ("rounds", ctypes.c_uint)]

    _AES_ENCRYPT = ctypes.c_int(1)
    _AES_DECRYPT = ctypes.c_int(0)

    def encrypt_ige(plain_text: bytes, key: bytes, iv: bytes) -> bytes:
        n = len(plain_text)
        if n == 0:
            return b""
        aes_key = _AES_KEY()
        kbuf = (ctypes.c_ubyte * len(key)).from_buffer_copy(key)
        ivbuf = (ctypes.c_ubyte * len(iv)).from_buffer_copy(iv)
        inbuf = (ctypes.c_ubyte * n).from_buffer_copy(plain_text)
        outbuf = (ctypes.c_ubyte * n)()
        lib.AES_set_encrypt_key(kbuf, ctypes.c_int(8 * len(key)), ctypes.byref(aes_key))
        lib.AES_ige_encrypt(inbuf, outbuf, ctypes.c_size_t(n), ctypes.byref(aes_key), ivbuf, _AES_ENCRYPT)
        return bytes(outbuf)

    def decrypt_ige(cipher_text: bytes, key: bytes, iv: bytes) -> bytes:
        n = len(cipher_text)
        if n == 0:
            return b""
        aes_key = _AES_KEY()
        kbuf = (ctypes.c_ubyte * len(key)).from_buffer_copy(key)
        ivbuf = (ctypes.c_ubyte * len(iv)).from_buffer_copy(iv)
        inbuf = (ctypes.c_ubyte * n).from_buffer_copy(cipher_text)
        outbuf = (ctypes.c_ubyte * n)()
        lib.AES_set_decrypt_key(kbuf, ctypes.c_int(8 * len(key)), ctypes.byref(aes_key))
        lib.AES_ige_encrypt(inbuf, outbuf, ctypes.c_size_t(n), ctypes.byref(aes_key), ivbuf, _AES_DECRYPT)
        return bytes(outbuf)

    # Roundtrip self-test before activating!
    try:
        tk = b"\x11" * 32
        tiv = b"\x22" * 32
        tplain = b"ClipDock-OpenSSL-AES-256-IGE-OK!" * 2
        if decrypt_ige(encrypt_ige(tplain, tk, tiv), tk, tiv) != tplain:
            return
    except Exception:
        return

    mod = types.ModuleType("cryptg")
    mod.encrypt_ige = encrypt_ige  # type: ignore[attr-defined]
    mod.decrypt_ige = decrypt_ige  # type: ignore[attr-defined]
    sys.modules["cryptg"] = mod
    _TG_CRYPTO_BACKEND = "libcrypto-C"


def telethon_import_error() -> Optional[str]:
    """Exact import failure (module + message) for diagnostics, never swallowed."""
    _import_telethon()
    return _TELETHON_IMPORT_ERROR


def _import_telethon():
    global _TELETHON_IMPORT_ERROR
    try:
        _install_fast_cryptg()
        from telethon import TelegramClient
        from telethon.errors import SessionPasswordNeededError
        from telethon.tl.types import (
            DocumentAttributeAudio,
            DocumentAttributeFilename,
            DocumentAttributeVideo,
        )

        _TELETHON_IMPORT_ERROR = None
        return TelegramClient, SessionPasswordNeededError, DocumentAttributeFilename, DocumentAttributeVideo, DocumentAttributeAudio
    except Exception as exc:  # ImportError and any native-load failure
        _TELETHON_IMPORT_ERROR = f"{type(exc).__name__}: {exc}"[:240]
        return None


class TelegramSessionManager:
    """Manages local on-device Telegram MTProto session & concurrent media/file downloads via Telethon."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.state_dir / "config.json"
        self.session_base = self.state_dir / "clipdock_tg"
        self._pending_auth: dict[str, Any] = {}
        self._client: Any = None
        self._entity_cache: dict[Any, Any] = {}
        self._auth_cached_at: float = 0.0
        self._auth_cached_ok: bool = False
        self._dialogs_loaded: bool = False
        # Dedicated persistent asyncio event loop thread so multiple Telegram downloads,
        # inspects, and status checks run concurrently without blocking each other!
        self._loop = asyncio.new_event_loop()
        self._connect_lock: Optional[asyncio.Lock] = None
        self._dialogs_lock: Optional[asyncio.Lock] = None
        self._dl_sem: Optional[asyncio.Semaphore] = None
        self._loop_ready = threading.Event()
        self._loop_thread = threading.Thread(target=self._run_loop_forever, name="clipdock-tg-loop", daemon=True)
        self._loop_thread.start()
        self._loop_ready.wait(timeout=3.0)

    def _run_loop_forever(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._connect_lock = asyncio.Lock()
        self._dialogs_lock = asyncio.Lock()
        self._dl_sem = asyncio.Semaphore(3)
        self._loop_ready.set()
        self._loop.run_forever()

    def warm_connect_background(self) -> None:
        """Silently warm MTProto TCP connection + entity dialogs on worker startup if already signed in."""
        cfg = self._load_config()
        if not (cfg.get("api_id") and cfg.get("api_hash")):
            return
        if not self.is_telethon_available():
            return

        async def _warm():
            try:
                client = await self._ensure_client()
                if not await self._is_authorized_fast(client):
                    return
                if not self._dialogs_loaded and self._dialogs_lock is not None:
                    async with self._dialogs_lock:
                        if not self._dialogs_loaded:
                            await asyncio.wait_for(client.get_dialogs(limit=80), timeout=18)
                            self._dialogs_loaded = True
            except Exception:
                pass

        try:
            asyncio.run_coroutine_threadsafe(_warm(), self._loop)
        except Exception:
            pass

    def _load_config(self) -> dict[str, Any]:
        if not self.config_path.exists():
            return {}
        try:
            return json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_config(self, data: dict[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            os.chmod(self.config_path, 0o600)
        except Exception:
            pass

    @staticmethod
    def _mask_phone(phone: str) -> str:
        clean = re.sub(r"\s+", "", phone or "")
        if len(clean) <= 5:
            return "***"
        return f"{clean[:3]}****{clean[-3:]}"

    def is_telethon_available(self) -> bool:
        return _import_telethon() is not None

    def crypto_backend(self) -> str:
        return telegram_crypto_backend()

    def _run_async(self, coro, timeout: Optional[float] = None):
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=timeout)

    @staticmethod
    def _normalize_phone(raw_phone: str) -> str:
        cleaned = re.sub(r"[\s\-()]+", "", (raw_phone or "").strip())
        if cleaned.startswith("00") and len(cleaned) > 6:
            cleaned = "+" + cleaned[2:]
        if cleaned and not cleaned.startswith("+"):
            if cleaned.startswith("0"):
                raise ValueError(
                    "Include your country code starting with + (for example +923001234567, not 03001234567)."
                )
            cleaned = "+" + cleaned
        if not re.match(r"^\+[0-9]{7,16}$", cleaned):
            raise ValueError("Enter a valid phone number with country code (e.g. +923001234567).")
        return cleaned

    @staticmethod
    def _friendly_tg_error(exc: Exception) -> str:
        name = type(exc).__name__
        msg = str(exc) or name
        low = msg.lower()
        if "ApiIdInvalid" in name or "api_id" in low and "invalid" in low:
            return "Invalid API ID or API Hash. Double-check both values from my.telegram.org/apps (no extra spaces)."
        if "PhoneNumberInvalid" in name or "phone_number_invalid" in low:
            return "Invalid phone number. Include your country code starting with + (e.g. +923001234567)."
        if "PhoneNumberBanned" in name:
            return "Telegram reported this phone number is restricted/banned."
        if "SendCodeUnavailable" in name or "PhoneNumberFlood" in name or "sms" in low and "blocked" in low:
            return "Telegram blocked code sending for this phone/API right now. Use QR Login instead (no SMS needed), or try again later."
        if "FloodWait" in name or "wait of" in low:
            sec = getattr(exc, "seconds", None)
            wait_txt = f"{sec} seconds" if sec else "a few minutes"
            return f"Telegram rate-limited requests. Wait {wait_txt} and try again."
        if "PhoneCodeInvalid" in name:
            return "Incorrect login code. Check the latest 5-digit code in your official Telegram app."
        if "PhoneCodeExpired" in name:
            return "Login code expired. Tap Send Telegram Code to request a fresh code."
        if "PasswordHashInvalid" in name:
            return "Incorrect Telegram Two-Step Verification (2FA) password."
        if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError, OSError)) or any(
            k in low for k in ("timed out", "timeout", "connection", "network", "unreachable", "reset by peer", "errno")
        ):
            return (
                "Could not reach Telegram servers (your carrier or ISP may be blocking Telegram MTProto). "
                "Turn on a VPN and tap Retry."
            )
        return msg[:220]

    async def _ensure_client(self, api_id: Optional[int] = None, api_hash: Optional[str] = None):
        if self._connect_lock is None:
            self._connect_lock = asyncio.Lock()
        async with self._connect_lock:
            mods = _import_telethon()
            if mods is None:
                raise RuntimeError(
                    "Telegram runtime failed to load: "
                    + (telethon_import_error() or "unknown import error")
                )
            TelegramClient = mods[0]
            from telethon.network.connection import (
                ConnectionTcpAbridged,
                ConnectionTcpFull,
                ConnectionTcpObfuscated,
            )

            cfg = self._load_config()
            aid = int(api_id or cfg.get("api_id") or 0)
            ahash = str(api_hash or cfg.get("api_hash") or "").strip().strip("'\"")
            if not aid or not ahash:
                raise ValueError("Telegram API ID and API Hash are not configured. Set them in Settings → Telegram.")

            if self._client is not None:
                try:
                    if self._client.is_connected():
                        return self._client
                    await asyncio.wait_for(self._client.connect(), timeout=12)
                    return self._client
                except Exception:
                    try:
                        await self._client.disconnect()
                    except Exception:
                        pass
                    self._client = None

            session_arg: Any = str(self.session_base)
            try:
                import sqlite3  # noqa: F401
            except Exception:
                from telethon.sessions import StringSession

                saved = ""
                sfile = self.state_dir / "session_string.txt"
                if sfile.exists():
                    saved = sfile.read_text(encoding="utf-8").strip()
                session_arg = StringSession(saved or None)
                self._string_session_file = sfile

            # Try Obfuscated2 first (best resilience on carriers that throttle plain MTProto),
            # then Abridged, then Full — resilient retries for long downloads.
            last_conn_err: Optional[Exception] = None
            for conn_cls in (ConnectionTcpObfuscated, ConnectionTcpAbridged, ConnectionTcpFull):
                client = TelegramClient(
                    session_arg,
                    aid,
                    ahash,
                    connection=conn_cls,
                    receive_updates=False,
                    device_model="ClipDock Studio",
                    system_version="Android",
                    app_version="3.2.7",
                    connection_retries=5,
                    request_retries=5,
                    retry_delay=1,
                    timeout=15,
                    flood_sleep_threshold=30,
                    use_ipv6=False,
                )
                try:
                    await asyncio.wait_for(client.connect(), timeout=10)
                    self._client = client
                    self._persist_string_session()
                    return self._client
                except Exception as exc:
                    last_conn_err = exc
                    try:
                        await client.disconnect()
                    except Exception:
                        pass

            raise last_conn_err or ConnectionError("Unable to connect to Telegram servers.")

    def _persist_string_session(self) -> None:
        sfile = getattr(self, "_string_session_file", None)
        if sfile is None or self._client is None:
            return
        try:
            value = self._client.session.save()
            if value:
                sfile.write_text(value, encoding="utf-8")
                os.chmod(sfile, 0o600)
        except Exception:
            pass

    def get_status(self) -> dict[str, Any]:
        avail = self.is_telethon_available()
        cfg = self._load_config()
        has_cfg = bool(cfg.get("api_id") and cfg.get("api_hash"))
        if not avail or not has_cfg:
            return {
                "telethon_available": avail,
                "telethon_error": telethon_import_error(),
                "crypto_backend": telegram_crypto_backend(),
                "configured": has_cfg,
                "connected": False,
                "user_name": None,
                "username": None,
                "saved_api_id": cfg.get("api_id"),
                "phone_masked": self._mask_phone(cfg.get("phone", "")) if cfg.get("phone") else None,
            }

        async def _check():
            client = await self._ensure_client()
            if not await self._is_authorized_fast(client):
                return {"connected": False, "user_name": None, "username": None}
            me = await client.get_me()
            name = " ".join(p for p in [getattr(me, "first_name", ""), getattr(me, "last_name", "")] if p).strip()
            return {
                "connected": True,
                "user_name": name or "Telegram User",
                "username": getattr(me, "username", None),
            }

        try:
            res = self._run_async(_check(), timeout=20.0)
            return {
                "telethon_available": True,
                "crypto_backend": telegram_crypto_backend(),
                "configured": True,
                "connected": res["connected"],
                "user_name": res["user_name"],
                "username": res["username"],
                "saved_api_id": cfg.get("api_id"),
                "phone_masked": self._mask_phone(cfg.get("phone", "")),
            }
        except Exception as exc:
            return {
                "telethon_available": True,
                "crypto_backend": telegram_crypto_backend(),
                "configured": has_cfg,
                "connected": False,
                "user_name": None,
                "username": None,
                "saved_api_id": cfg.get("api_id"),
                "phone_masked": self._mask_phone(cfg.get("phone", "")) if cfg.get("phone") else None,
                "error": self._friendly_tg_error(exc),
            }

    def send_code(self, api_id: int, api_hash: str, phone: str) -> dict[str, Any]:
        cfg = self._load_config()
        api_id = int(api_id or cfg.get("api_id") or 0)
        clean_hash = (api_hash or "").strip().strip("'\"") or str(cfg.get("api_hash") or "")
        raw_phone = (phone or "").strip() or str(cfg.get("phone") or "")
        if int(api_id) <= 0 or len(clean_hash) < 16:
            raise ValueError("Enter a valid numeric Telegram API ID and 32-character API Hash from my.telegram.org.")
        clean_phone = self._normalize_phone(raw_phone)

        self._save_config({"api_id": int(api_id), "api_hash": clean_hash, "phone": clean_phone})

        async def _send():
            if self._client is not None:
                try:
                    await self._client.disconnect()
                except Exception:
                    pass
                self._client = None
            client = await self._ensure_client(int(api_id), clean_hash)
            if await client.is_user_authorized():
                me = await client.get_me()
                return {"status": "already_connected", "user_name": getattr(me, "first_name", "User")}
            sent = await asyncio.wait_for(client.send_code_request(clean_phone), timeout=15)
            self._pending_auth = {
                "phone": clean_phone,
                "phone_code_hash": sent.phone_code_hash,
            }
            self._persist_string_session()
            sent_type = type(getattr(sent, "type", None)).__name__
            via = "your official Telegram app (chat from 'Telegram')" if "App" in sent_type else "SMS/Telegram"
            return {"status": "code_sent", "phone_masked": self._mask_phone(clean_phone), "via": via}

        try:
            return self._run_async(_send())
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(self._friendly_tg_error(exc)) from exc

    def verify_code(self, code: str) -> dict[str, Any]:
        clean_code = re.sub(r"[^0-9]", "", code or "")
        if not clean_code:
            raise ValueError("Enter the verification code sent to your Telegram app.")
        if not self._pending_auth.get("phone_code_hash"):
            raise ValueError("No pending login code. Tap 'Send Telegram Code' first.")

        mods = _import_telethon()
        SessionPasswordNeededError = mods[1]

        async def _verify():
            client = await self._ensure_client()
            try:
                await asyncio.wait_for(
                    client.sign_in(
                        phone=self._pending_auth["phone"],
                        code=clean_code,
                        phone_code_hash=self._pending_auth["phone_code_hash"],
                    ),
                    timeout=15,
                )
            except SessionPasswordNeededError:
                return {"status": "2fa_required"}
            self._pending_auth.clear()
            self._persist_string_session()
            me = await client.get_me()
            name = " ".join(p for p in [getattr(me, "first_name", ""), getattr(me, "last_name", "")] if p).strip()
            return {"status": "connected", "user_name": name or "Telegram User", "username": getattr(me, "username", None)}

        try:
            return self._run_async(_verify())
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(self._friendly_tg_error(exc)) from exc

    def verify_2fa(self, password: str) -> dict[str, Any]:
        if not password:
            raise ValueError("Enter your Telegram 2FA cloud password.")

        async def _verify_pw():
            client = await self._ensure_client()
            await asyncio.wait_for(client.sign_in(password=password), timeout=15)
            self._pending_auth.clear()
            self._persist_string_session()
            me = await client.get_me()
            name = " ".join(p for p in [getattr(me, "first_name", ""), getattr(me, "last_name", "")] if p).strip()
            return {"status": "connected", "user_name": name or "Telegram User", "username": getattr(me, "username", None)}

        try:
            return self._run_async(_verify_pw())
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(self._friendly_tg_error(exc)) from exc

    def qr_login_start(self, api_id: int, api_hash: str) -> dict[str, Any]:
        cfg = self._load_config()
        api_id = int(api_id or cfg.get("api_id") or 0)
        clean_hash = (api_hash or "").strip().strip("'\"") or str(cfg.get("api_hash") or "")
        if api_id <= 0 or len(clean_hash) < 16:
            raise ValueError("QR login still needs your own API ID and API Hash from my.telegram.org (one time).")
        self._save_config({"api_id": api_id, "api_hash": clean_hash, "phone": cfg.get("phone", "")})

        async def _start():
            client = await self._ensure_client(api_id, clean_hash)
            if await client.is_user_authorized():
                return {"status": "already_connected"}
            qr = await asyncio.wait_for(client.qr_login(), timeout=15)
            self._qr_login = qr
            return {"status": "qr_ready", "qr_url": qr.url}

        try:
            return self._run_async(_start())
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(self._friendly_tg_error(exc)) from exc

    def qr_login_wait(self) -> dict[str, Any]:
        qr = getattr(self, "_qr_login", None)
        if qr is None:
            raise ValueError("No QR login in progress. Tap QR Login first.")

        async def _wait():
            try:
                await asyncio.wait_for(qr.wait(), timeout=8)
            except asyncio.TimeoutError:
                return {"status": "waiting"}
            except Exception as exc:
                if "password" in str(exc).lower() or type(exc).__name__ == "SessionPasswordNeededError":
                    return {"status": "2fa_required"}
                raise
            self._persist_string_session()
            client = await self._ensure_client()
            me = await client.get_me()
            name = " ".join(p for p in [getattr(me, "first_name", ""), getattr(me, "last_name", "")] if p).strip()
            return {"status": "connected", "user_name": name or "Telegram User",
                    "username": getattr(me, "username", None)}

        try:
            return self._run_async(_wait())
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(self._friendly_tg_error(exc)) from exc

    def logout(self) -> dict[str, Any]:
        async def _out():
            if self._client is not None:
                try:
                    if not self._client.is_connected():
                        await asyncio.wait_for(self._client.connect(), timeout=6)
                    if await self._client.is_user_authorized():
                        await asyncio.wait_for(self._client.log_out(), timeout=6)
                except Exception:
                    pass
                try:
                    await self._client.disconnect()
                except Exception:
                    pass
                self._client = None

        try:
            self._run_async(_out())
        except Exception:
            pass

        self._pending_auth.clear()
        self._entity_cache.clear()
        self._auth_cached_ok = False
        self._auth_cached_at = 0.0
        self._dialogs_loaded = False
        self._qr_login = None
        for p in self.state_dir.glob("*"):
            try:
                if p.is_file():
                    p.unlink()
            except Exception:
                pass
        return {"status": "logged_out", "connected": False, "configured": False}

    async def _is_authorized_fast(self, client: Any) -> bool:
        now = time.monotonic()
        if self._auth_cached_ok and client.is_connected() and (now - self._auth_cached_at) < 120.0:
            return True
        ok = await asyncio.wait_for(client.is_user_authorized(), timeout=12)
        self._auth_cached_ok = bool(ok)
        self._auth_cached_at = now
        return bool(ok)

    async def _resolve_message(self, target: dict[str, Any], on_stage: Optional[Callable[[str], None]] = None):
        if on_stage:
            on_stage("Connecting to Telegram…")
        client = await self._ensure_client()
        if not await self._is_authorized_fast(client):
            raise ValueError("Telegram account is not signed in. Connect it in Settings → Telegram first.")

        if on_stage:
            on_stage("Resolving Telegram chat…")
        entity_ref = target["chat_id"] if target["is_private"] else target["username"]
        entity = self._entity_cache.get(entity_ref)
        if entity is None:
            try:
                entity = await asyncio.wait_for(client.get_entity(entity_ref), timeout=15)
            except Exception:
                # Deduplicate dialog cache refresh across concurrent jobs (runs at most once per session!)
                if self._dialogs_lock is None:
                    self._dialogs_lock = asyncio.Lock()
                async with self._dialogs_lock:
                    entity = self._entity_cache.get(entity_ref)
                    if entity is None:
                        try:
                            entity = await asyncio.wait_for(client.get_entity(entity_ref), timeout=10)
                        except Exception:
                            if on_stage:
                                on_stage("Loading Telegram chat list…")
                            await asyncio.wait_for(client.get_dialogs(limit=120), timeout=20)
                            self._dialogs_loaded = True
                            try:
                                entity = await asyncio.wait_for(client.get_entity(entity_ref), timeout=15)
                            except Exception as exc:
                                raise ValueError(
                                    "Could not access this Telegram chat. Make sure your signed-in Telegram account is a member of this chat."
                                ) from exc
            self._entity_cache[entity_ref] = entity

        if getattr(entity, "noforwards", False):
            raise ValueError(
                "This Telegram channel or group has restricted saving/forwarding enabled by its admin. "
                "ClipDock respects content protection settings."
            )

        if on_stage:
            on_stage("Fetching message info…")
        msg = await asyncio.wait_for(client.get_messages(entity, ids=target["message_id"]), timeout=15)
        if not msg:
            raise ValueError(f"Telegram message #{target['message_id']} was not found or was deleted.")
        if getattr(msg, "noforwards", False):
            raise ValueError("This Telegram message has saving/forwarding restricted by the sender or admin.")
        if not msg.media:
            raise ValueError("This Telegram message contains text only — no downloadable file or media attached.")
        return client, entity, msg

    @staticmethod
    def _sniff_file_ext(path: Path) -> Optional[str]:
        """Inspect magic header bytes so extensionless Telegram files never get misnamed."""
        try:
            with open(path, "rb") as f:
                hdr = f.read(16)
            if len(hdr) < 4:
                return None
            if len(hdr) >= 8 and hdr[4:8] == b"ftyp":
                return "mp4"
            if hdr[:4] == b"\x1a\x45\xdf\xa3":
                return "mkv"
            if hdr[:4] == b"PK\x03\x04":
                return "zip"
            if hdr[:4] == b"Rar!":
                return "rar"
            if hdr[:6] == b"7z\xbc\xaf\x27\x1c":
                return "7z"
            if hdr[:4] == b"%PDF":
                return "pdf"
            if hdr[:3] == b"\xff\xd8\xff":
                return "jpg"
            if hdr[:8] == b"\x89PNG\r\n\x1a\n":
                return "png"
            if hdr[:4] == b"RIFF" and len(hdr) >= 12 and hdr[8:12] == b"WEBP":
                return "webp"
            if hdr[:3] == b"ID3" or hdr[:2] in (b"\xff\xfb", b"\xff\xf3"):
                return "mp3"
            if hdr[:4] == b"OggS":
                return "ogg"
            if hdr[:4] == b"fLaC":
                return "flac"
        except Exception:
            pass
        return None

    def _describe_message(self, target: dict[str, Any], entity: Any, msg: Any) -> dict[str, Any]:
        mods = _import_telethon()
        DocumentAttributeFilename, DocumentAttributeVideo, DocumentAttributeAudio = mods[2], mods[3], mods[4]

        chat_title = (
            getattr(entity, "title", None)
            or " ".join(p for p in [getattr(entity, "first_name", ""), getattr(entity, "last_name", "")] if p).strip()
            or (f"@{target['username']}" if target.get("username") else f"Chat {target.get('raw_chat_id')}")
        )

        filename = ""
        mime = ""
        filesize = None
        duration = 0.0
        height = None
        media_kind = "file"
        has_explicit_filename = False

        if msg.photo:
            media_kind = "file"
            mime = "image/jpeg"
            ext = "jpg"
            filename = f"telegram_photo_{msg.id}.jpg"
        elif msg.document:
            doc = msg.document
            filesize = getattr(doc, "size", None)
            mime = getattr(doc, "mime_type", "") or ""
            for attr in getattr(doc, "attributes", []) or []:
                if isinstance(attr, DocumentAttributeFilename) and attr.file_name:
                    filename = attr.file_name
                    has_explicit_filename = True
                elif isinstance(attr, DocumentAttributeVideo):
                    media_kind = "video"
                    duration = float(getattr(attr, "duration", 0) or 0)
                    height = getattr(attr, "h", None)
                elif isinstance(attr, DocumentAttributeAudio):
                    media_kind = "audio"
                    duration = float(getattr(attr, "duration", 0) or 0)

            if media_kind == "file":
                if mime.startswith("video/"):
                    media_kind = "video"
                elif mime.startswith("audio/"):
                    media_kind = "audio"

            if filename and "." in filename:
                ext = filename.rsplit(".", 1)[-1].lower()
            else:
                guessed = mimetypes.guess_extension(mime) if mime else None
                ext = (guessed or ".bin").lstrip(".").lower()
                if ext == "jpe":
                    ext = "jpg"
                filename = f"telegram_{msg.id}.{ext}"
        else:
            raise ValueError("This Telegram message attachment type is not directly downloadable.")

        caption = (getattr(msg, "message", "") or "").strip()
        stem = filename.rsplit(".", 1)[0] if "." in filename else filename
        title = stem or (caption[:72] if caption else f"{chat_title} #{msg.id}")

        return {
            "url": target["canonical_url"],
            "id": f"tg_{target.get('raw_chat_id') or target.get('username')}_{msg.id}",
            "title": title,
            "filename": filename,
            "has_explicit_filename": has_explicit_filename,
            "uploader": chat_title,
            "platform": "telegram",
            "platform_label": "Telegram (Private)" if target["is_private"] else "Telegram",
            "duration": duration,
            "height": height,
            "filesize": filesize,
            "ext": ext,
            "mime_type": mime,
            "media_kind": media_kind,
            "is_audio_only": media_kind == "audio",
            "is_direct_file": media_kind == "file",
            "requires_mtproto": True,
            "crypto_backend": telegram_crypto_backend(),
        }

    def inspect_link(self, url: str) -> dict[str, Any]:
        target = parse_telegram_link(url)
        cfg = self._load_config()
        if cfg.get("api_id") and cfg.get("api_hash"):
            try:
                async def _insp():
                    _, entity, msg = await self._resolve_message(target)
                    return self._describe_message(target, entity, msg)

                return self._run_async(_insp(), timeout=35.0)
            except Exception:
                if target["is_private"]:
                    raise

        # Otherwise use fast zero-login public embed for public channels
        return inspect_public_embed(url)

    async def _open_dedicated_dc_sender(self, client: Any, dc_id: int) -> Any:
        """Open a fresh independent TCP MTProtoSender to dc_id so simultaneous downloads never starve each other."""
        from telethon.network import MTProtoSender
        from telethon.tl import functions
        from telethon.tl.alltlobjects import LAYER

        if dc_id != client.session.dc_id:
            return await asyncio.wait_for(client._create_exported_sender(dc_id), timeout=15)

        # Same-DC dedicated TCP socket reusing the existing session auth_key (like official Telegram Desktop!)
        dc = await client._get_dc(dc_id)
        sender = MTProtoSender(client.session.auth_key, loggers=client._log)
        try:
            await asyncio.wait_for(
                sender.connect(client._connection(
                    dc.ip_address,
                    dc.port,
                    dc.id,
                    loggers=client._log,
                    proxy=client._proxy,
                    local_addr=client._local_addr,
                )),
                timeout=12,
            )
            init_req = functions.InvokeWithLayerRequest(LAYER, client._init_request)
            await asyncio.wait_for(client._call(sender, init_req), timeout=12)
            return sender
        except Exception:
            try:
                await sender.disconnect()
            except Exception:
                pass
            raise

    async def _fast_parallel_document_download(
        self,
        client: Any,
        msg: Any,
        dest: Path,
        on_progress: Optional[Callable[[float, float, int, int, Optional[int]], None]],
        is_cancelled: Optional[Callable[[], bool]],
    ) -> bool:
        """Byte-verified multi-socket MTProto downloader (dedicated TCP sockets per job, zero starvation & zero sparse holes)."""
        doc = getattr(msg, "document", None)
        if not doc:
            return False
        total = int(getattr(doc, "size", 0) or 0)
        if total < 1024 * 1024:  # < 1 MB: standard download_media is already instant
            return False

        from telethon.tl.functions.upload import GetFileRequest
        from telethon.tl.types import InputDocumentFileLocation

        chunk_size = 512 * 1024  # 512 KB max MTProto chunk size
        location = InputDocumentFileLocation(
            id=doc.id,
            access_hash=doc.access_hash,
            file_reference=doc.file_reference,
            thumb_size="",
        )
        dc_id = int(getattr(doc, "dc_id", 0) or client.session.dc_id)

        offsets = list(range(0, total, chunk_size))
        queue: asyncio.Queue[int] = asyncio.Queue()
        for off in offsets:
            queue.put_nowait(off)

        # Open 2 independent dedicated TCP sockets for >= 8 MB files (4 concurrent pipelined workers = 2x speed!),
        # or 1 dedicated socket for 1-8 MB files — completely isolated from other simultaneous downloads!
        target_sockets = 2 if total >= 8 * 1024 * 1024 else 1
        dedicated_senders: list[Any] = []
        borrowed_fallback: Any = None
        for _ in range(target_sockets):
            try:
                s = await self._open_dedicated_dc_sender(client, dc_id)
                dedicated_senders.append(s)
            except Exception:
                break

        senders: list[Any] = list(dedicated_senders)
        if not senders:
            try:
                if dc_id != client.session.dc_id:
                    borrowed_fallback = await asyncio.wait_for(client._borrow_exported_sender(dc_id), timeout=15)
                    senders.append(borrowed_fallback)
                else:
                    senders.append(client._sender)
            except Exception:
                return False

        num_workers = len(senders) * 2
        done_bytes = 0
        chunks_ok = 0
        t0 = time.monotonic()
        last_emit = 0.0
        samples: list[tuple[float, int]] = [(t0, 0)]
        first_err: list[Exception] = []

        fh = open(dest, "wb")
        try:
            async def _worker(wid: int) -> None:
                nonlocal done_bytes, chunks_ok, last_emit
                sender = senders[wid % len(senders)]
                while not queue.empty() and not first_err:
                    if is_cancelled and is_cancelled():
                        first_err.append(RuntimeError("Cancelled"))
                        return
                    try:
                        off = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    expected_len = min(chunk_size, total - off)
                    try:
                        req = GetFileRequest(location=location, offset=off, limit=chunk_size)
                        res = await asyncio.wait_for(client._call(sender, req), timeout=25)
                        # Reject FileCdnRedirect or unexpected short chunks -> let download_media handle CDN/framing!
                        if type(res).__name__ != "File":
                            first_err.append(RuntimeError(f"Non-File response: {type(res).__name__}"))
                            return
                        data = getattr(res, "bytes", b"")
                        if len(data) != expected_len:
                            first_err.append(RuntimeError(f"Short chunk at {off}: got {len(data)} != {expected_len}"))
                            return
                        fh.seek(off)
                        fh.write(data)
                        done_bytes += len(data)
                        chunks_ok += 1
                        now = time.monotonic()
                        if on_progress and (now - last_emit >= 0.22 or done_bytes >= total):
                            last_emit = now
                            samples.append((now, done_bytes))
                            while len(samples) > 2 and (now - samples[0][0]) > 4.0:
                                samples.pop(0)
                            dt = max(0.1, now - samples[0][0])
                            bps = (done_bytes - samples[0][1]) / dt
                            if bps <= 0:
                                bps = done_bytes / max(0.1, now - t0)
                            eta = int((total - done_bytes) / bps) if bps > 0 else None
                            pct = min(99.5, (done_bytes / total) * 100.0)
                            on_progress(pct, bps, done_bytes, total, eta)
                    except Exception as exc:
                        first_err.append(exc)
                        return

            tasks = [asyncio.create_task(_worker(i)) for i in range(num_workers)]
            await asyncio.gather(*tasks)
            fh.flush()
        finally:
            fh.close()
            for s in dedicated_senders:
                try:
                    await s.disconnect()
                except Exception:
                    pass
            if borrowed_fallback is not None:
                try:
                    await client._return_exported_sender(borrowed_fallback)
                except Exception:
                    pass

        if first_err:
            if "Cancelled" in str(first_err[0]):
                dest.unlink(missing_ok=True)
                raise RuntimeError("Cancelled")
            dest.unlink(missing_ok=True)
            return False

        # Strict byte-exact integrity check (zero sparse holes permitted!)
        if done_bytes != total or chunks_ok != len(offsets) or not dest.exists() or dest.stat().st_size != total:
            dest.unlink(missing_ok=True)
            return False
        return True

    def download_link(
        self,
        url: str,
        work_dir: Path,
        on_progress: Optional[Callable[[float, float, int, int, Optional[int]], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
        on_meta: Optional[Callable[[dict[str, Any]], None]] = None,
        on_stage: Optional[Callable[[str], None]] = None,
    ) -> dict[str, Any]:
        """Download Telegram media/file into work_dir via byte-verified MTProto (with libcrypto-C) or public embed."""
        target = parse_telegram_link(url)
        work_dir = Path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        cfg = self._load_config()
        has_mtproto_cfg = bool(cfg.get("api_id") and cfg.get("api_hash"))

        def _download_public() -> dict[str, Any]:
            meta = inspect_public_embed(url)
            if on_meta:
                on_meta(meta)
            direct_url = meta["direct_url"]
            ext = meta["ext"]
            dest = work_dir / f"source.{ext}"
            req = urllib.request.Request(direct_url, headers={"User-Agent": "Mozilla/5.0"})
            t0 = time.monotonic()
            with urllib.request.urlopen(req, timeout=30) as resp, open(dest, "wb") as out:
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                while True:
                    if is_cancelled and is_cancelled():
                        raise RuntimeError("Cancelled")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    if on_progress and total > 0:
                        elapsed = max(0.05, time.monotonic() - t0)
                        bps = done / elapsed
                        eta = int((total - done) / bps) if bps > 0 else None
                        on_progress((done / total) * 100.0, bps, done, total, eta)
            meta["downloaded_path"] = str(dest)
            meta["transfer_mode"] = "public-embed"
            return meta

        if not has_mtproto_cfg:
            if target["is_private"]:
                raise ValueError(
                    "Private Telegram chat/channel links require connecting your own Telegram account in Settings → Telegram."
                )
            return _download_public()

        async def _dl():
            if self._dl_sem is None:
                self._dl_sem = asyncio.Semaphore(3)
            if self._dl_sem.locked() and on_stage:
                on_stage("Queued for Telegram slot…")
            async with self._dl_sem:
                client, entity, msg = await self._resolve_message(target, on_stage=on_stage)
                meta = self._describe_message(target, entity, msg)
                if on_meta:
                    on_meta(meta)
                if on_stage:
                    on_stage("Downloading from Telegram")
                safe_ext = re.sub(r"[^a-zA-Z0-9]", "", meta.get("ext") or "bin") or "bin"
                dest = work_dir / f"source.{safe_ext}"

                # Fast byte-verified multi-socket MTProto path for files >= 1 MB
                used_mode = ""
                try:
                    fast_ok = await self._fast_parallel_document_download(client, msg, dest, on_progress, is_cancelled)
                    if fast_ok:
                        used_mode = f"mtproto-multisocket ({telegram_crypto_backend()})"
                except RuntimeError as cancel_exc:
                    if "Cancelled" in str(cancel_exc):
                        raise

                if not used_mode:
                    # Official Telethon streaming path (handles CDN decryption & arbitrary chunk sizes at 260x libcrypto-C!)
                    t0 = time.monotonic()
                    last_emit = [0.0]
                    samples: list[tuple[float, int]] = [(t0, 0)]

                    def _cb(current: int, total: int):
                        if is_cancelled and is_cancelled():
                            raise RuntimeError("Cancelled")
                        now = time.monotonic()
                        if on_progress and total > 0 and (now - last_emit[0] >= 0.22 or current >= total):
                            last_emit[0] = now
                            samples.append((now, current))
                            while len(samples) > 2 and (now - samples[0][0]) > 4.0:
                                samples.pop(0)
                            dt = max(0.1, now - samples[0][0])
                            bps = (current - samples[0][1]) / dt
                            if bps <= 0:
                                bps = current / max(0.05, now - t0)
                            eta = int((total - current) / bps) if bps > 0 else None
                            on_progress((current / total) * 100.0, bps, current, total, eta)

                    out_path = await client.download_media(msg, file=str(dest), progress_callback=_cb)
                    if not out_path or not Path(out_path).exists():
                        raise RuntimeError("Telegram download did not produce a file.")
                    dest = Path(out_path)
                    used_mode = f"mtproto-stream ({telegram_crypto_backend()})"

                # Magic-byte verification if Telegram did not include an explicit filename
                if not meta.get("has_explicit_filename"):
                    sniffed = self._sniff_file_ext(dest)
                    if sniffed and sniffed != safe_ext:
                        new_dest = work_dir / f"source.{sniffed}"
                        try:
                            dest.rename(new_dest)
                            dest = new_dest
                            meta["ext"] = sniffed
                            meta["filename"] = f"telegram_{msg.id}.{sniffed}"
                            if sniffed in ("mp4", "mkv", "webm", "mov"):
                                meta["media_kind"] = "video"
                                meta["is_direct_file"] = False
                            elif sniffed in ("mp3", "m4a", "ogg", "flac"):
                                meta["media_kind"] = "audio"
                                meta["is_audio_only"] = True
                                meta["is_direct_file"] = False
                        except Exception:
                            pass

                meta["downloaded_path"] = str(dest)
                meta["transfer_mode"] = used_mode
                return meta

        try:
            return self._run_async(_dl())
        except Exception as exc:
            if not target["is_private"] and "not signed in" in str(exc).lower():
                return _download_public()
            raise
