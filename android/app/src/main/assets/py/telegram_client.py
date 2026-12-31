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
import html
import json
import mimetypes
import os
import re
import time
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


def telethon_import_error() -> Optional[str]:
    """Exact import failure (module + message) for diagnostics, never swallowed."""
    _import_telethon()
    return _TELETHON_IMPORT_ERROR


def _import_telethon():
    global _TELETHON_IMPORT_ERROR
    try:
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
    """Manages local on-device Telegram MTProto session & media/file downloads via Telethon."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.state_dir / "config.json"
        self.session_base = self.state_dir / "clipdock_tg"
        self._pending_auth: dict[str, Any] = {}
        self._loop = asyncio.new_event_loop()
        self._client: Any = None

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

    def _run_async(self, coro):
        asyncio.set_event_loop(self._loop)
        return self._loop.run_until_complete(coro)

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
            return f"Telegram rate-limited login attempts. Wait {wait_txt} and try again."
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
                "Turn on a VPN and tap Send Telegram Code or QR Login."
            )
        return msg[:220]

    async def _ensure_client(self, api_id: Optional[int] = None, api_hash: Optional[str] = None):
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
                await asyncio.wait_for(self._client.connect(), timeout=10)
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
            # Bundled Python without sqlite3: Telethon SQLite session would fail.
            # Persist a StringSession in the same private no-backup folder instead.
            from telethon.sessions import StringSession

            saved = ""
            sfile = self.state_dir / "session_string.txt"
            if sfile.exists():
                saved = sfile.read_text(encoding="utf-8").strip()
            session_arg = StringSession(saved or None)
            self._string_session_file = sfile

        # Try Obfuscated2 first (best resilience on carriers that throttle plain MTProto),
        # then Abridged, then Full — each bounded to 9s so we never exceed Android RPC timeout.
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
                app_version="3.2.4",
                connection_retries=1,
                retry_delay=1,
                timeout=8,
                use_ipv6=False,
            )
            try:
                await asyncio.wait_for(client.connect(), timeout=9)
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
                "configured": has_cfg,
                "connected": False,
                "user_name": None,
                "username": None,
                "saved_api_id": cfg.get("api_id"),
                "phone_masked": self._mask_phone(cfg.get("phone", "")) if cfg.get("phone") else None,
            }

        async def _check():
            client = await self._ensure_client()
            if not await client.is_user_authorized():
                return {"connected": False, "user_name": None, "username": None}
            me = await client.get_me()
            name = " ".join(p for p in [getattr(me, "first_name", ""), getattr(me, "last_name", "")] if p).strip()
            return {
                "connected": True,
                "user_name": name or "Telegram User",
                "username": getattr(me, "username", None),
            }

        try:
            res = self._run_async(_check())
            return {
                "telethon_available": True,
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
        self._qr_login = None
        for p in self.state_dir.glob("*"):
            try:
                if p.is_file():
                    p.unlink()
            except Exception:
                pass
        return {"status": "logged_out", "connected": False, "configured": False}

    async def _resolve_message(self, target: dict[str, Any]):
        client = await self._ensure_client()
        if not await client.is_user_authorized():
            raise ValueError("Telegram account is not signed in. Connect it in Settings → Telegram first.")

        entity_ref = target["chat_id"] if target["is_private"] else target["username"]
        try:
            entity = await client.get_entity(entity_ref)
        except Exception:
            # Refresh dialogs cache so private chats/channels/supergroups resolve cleanly
            await client.get_dialogs(limit=250)
            try:
                entity = await client.get_entity(entity_ref)
            except Exception as exc:
                raise ValueError(
                    "Could not access this Telegram chat. Make sure your signed-in Telegram account is a member of this chat."
                ) from exc

        if getattr(entity, "noforwards", False):
            raise ValueError(
                "This Telegram channel or group has restricted saving/forwarding enabled by its admin. "
                "ClipDock respects content protection settings."
            )

        msg = await client.get_messages(entity, ids=target["message_id"])
        if not msg:
            raise ValueError(f"Telegram message #{target['message_id']} was not found or was deleted.")
        if getattr(msg, "noforwards", False):
            raise ValueError("This Telegram message has saving/forwarding restricted by the sender or admin.")
        if not msg.media:
            raise ValueError("This Telegram message contains text only — no downloadable file or media attached.")
        return client, entity, msg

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
        }

    def inspect_link(self, url: str) -> dict[str, Any]:
        target = parse_telegram_link(url)
        # Try authenticated MTProto first if already signed in (works for BOTH private chats & large public files!)
        status = self.get_status()
        if status.get("connected"):
            async def _insp():
                _, entity, msg = await self._resolve_message(target)
                return self._describe_message(target, entity, msg)

            return self._run_async(_insp())

        # Otherwise use fast zero-login public embed for public channels
        return inspect_public_embed(url)

    def download_link(
        self,
        url: str,
        work_dir: Path,
        on_progress: Optional[Callable[[float, float, int, int, Optional[int]], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        """Download Telegram media/file into work_dir via MTProto (if connected/private) or public embed."""
        target = parse_telegram_link(url)
        work_dir = Path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        status = self.get_status()

        if not status.get("connected"):
            if target["is_private"]:
                raise ValueError(
                    "Private Telegram chat/channel links require connecting your own Telegram account in Settings → Telegram."
                )
            meta = inspect_public_embed(url)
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
            return meta

        async def _dl():
            client, entity, msg = await self._resolve_message(target)
            meta = self._describe_message(target, entity, msg)
            safe_ext = re.sub(r"[^a-zA-Z0-9]", "", meta.get("ext") or "bin") or "bin"
            dest = work_dir / f"source.{safe_ext}"
            t0 = time.monotonic()
            last_emit = [0.0]

            def _cb(current: int, total: int):
                if is_cancelled and is_cancelled():
                    raise RuntimeError("Cancelled")
                now = time.monotonic()
                if on_progress and total > 0 and (now - last_emit[0] >= 0.2 or current >= total):
                    last_emit[0] = now
                    elapsed = max(0.05, now - t0)
                    bps = current / elapsed
                    eta = int((total - current) / bps) if bps > 0 else None
                    on_progress((current / total) * 100.0, bps, current, total, eta)

            out_path = await client.download_media(msg, file=str(dest), progress_callback=_cb)
            if not out_path or not Path(out_path).exists():
                raise RuntimeError("Telegram download did not produce a file.")
            meta["downloaded_path"] = str(out_path)
            return meta

        return self._run_async(_dl())
