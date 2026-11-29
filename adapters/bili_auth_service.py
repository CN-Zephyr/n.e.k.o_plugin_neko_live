"""B站 扫码登录服务（P5 登录态）。

移植自旧插件 `bilibili_danmaku/bili_auth_service.py`（依赖注入式、与 neko_live 解耦）：
只编排 `bilibili_api.login_v2` 的二维码登录状态机，凭据的加载/加密保存/重载由注入的三个
回调负责（在 neko_live 里由 `stores/credential_store.py` + runtime 提供）。返回状态字典。
"""

from __future__ import annotations

import asyncio
import base64
import time
from typing import Any, Awaitable, Callable, Dict, Optional

CredentialProvider = Callable[[], Awaitable[Optional[object]]]
CredentialSaver = Callable[[Dict[str, str]], Awaitable[bool]]
CredentialReloader = Callable[[], Awaitable[None]]
QrCleanup = Callable[[], None]
CredentialDeleter = Callable[[], Awaitable[list[str]]]

# Hosted UI 默认 30s 超时。资料接口和 passport 扫码接口近年常被风控拖住，
# 没有上限时点「扫码登录」会空等一整段超时才出码。
_PROFILE_FETCH_TIMEOUT_SECONDS = 3.0
_CREDENTIAL_VALIDITY_TIMEOUT_SECONDS = 5.0
_EXISTING_LOGIN_CHECK_TIMEOUT_SECONDS = 6.0
_QR_GENERATE_TIMEOUT_SECONDS = 8.0
_QR_POLL_TIMEOUT_SECONDS = 8.0


class BiliAuthService:
    def __init__(
        self,
        *,
        logger: Any = None,
        credential_provider: CredentialProvider,
        credential_saver: CredentialSaver,
        credential_reloader: CredentialReloader,
        cleanup_callback: Optional[QrCleanup] = None,
    ) -> None:
        self.logger = logger
        self._credential_provider = credential_provider
        self._credential_saver = credential_saver
        self._credential_reloader = credential_reloader
        self._cleanup_callback = cleanup_callback
        self._login_session = None
        self._login_generated_at: float = 0.0
        self._login_generation = 0
        self._credential_mutation_lock = asyncio.Lock()

    def _require_login_sdk(self):
        try:
            from bilibili_api.login_v2 import QrCodeLogin, QrCodeLoginEvents
        except ImportError as exc:
            raise RuntimeError("缺少 bilibili_api 依赖，无法使用扫码登录。") from exc
        return QrCodeLogin, QrCodeLoginEvents

    def clear_qr_session(self) -> None:
        self._login_session = None
        self._login_generation += 1
        if self._cleanup_callback:
            try:
                self._cleanup_callback()
            except Exception:
                if self.logger:
                    self.logger.debug("清理二维码会话失败")

    async def delete_credential(self, delete: CredentialDeleter) -> list[str]:
        self.clear_qr_session()
        async with self._credential_mutation_lock:
            return await delete()

    @staticmethod
    def _no_session() -> Dict[str, Any]:
        return {
            "status": "no_session",
            "qr_active": False,
            "message": "没有进行中的登录，请先调用 bili_login 生成二维码",
        }

    async def _check_existing_login(self) -> Optional[Dict[str, Any]]:
        status = await self.check_credential()
        if status.get("logged_in") is not True:
            return None
        return {
            "status": "already_logged_in",
            "logged_in": True,
            "auth_state": "authenticated",
            "qr_active": False,
            "message": "已登录B站，无需重复登录" if status.get("username") else "B站凭据有效；账号资料暂不可用。",
            "uid": status.get("uid", ""),
            "username": status.get("username", ""),
        }

    async def login(self) -> Dict[str, Any]:
        generation = self._login_generation
        try:
            existing = await asyncio.wait_for(
                self._check_existing_login(),
                timeout=_EXISTING_LOGIN_CHECK_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            existing = None
        if generation != self._login_generation:
            return self._no_session()
        if existing:
            return existing

        if self._login_session is not None:
            self.clear_qr_session()

        QrCodeLogin, _ = self._require_login_sdk()
        session = QrCodeLogin()
        self._login_session = session
        try:
            await asyncio.wait_for(
                session.generate_qrcode(),
                timeout=_QR_GENERATE_TIMEOUT_SECONDS,
            )
        except TimeoutError as exc:
            if self._login_session is not session:
                return self._no_session()
            self.clear_qr_session()
            raise RuntimeError("获取二维码超时，请检查网络后重试。") from exc
        if self._login_session is not session:
            return self._no_session()
        self._login_generated_at = time.time()
        pic = session.get_qrcode_picture()
        png_bytes = pic.content
        img_base64 = base64.b64encode(png_bytes).decode("utf-8")
        terminal_qr = session.get_qrcode_terminal()
        qr_url = str(getattr(session, "qr_link", "") or getattr(session, "qrcode_url", "") or "")
        return {
            "status": "qrcode_ready",
            "qr_active": True,
            "message": "请用B站App扫描二维码登录（180秒内有效）",
            "qrcode_image": f"data:image/png;base64,{img_base64}",
            "qrcode_terminal": terminal_qr,
            "qrcode_url": qr_url,
            "next_step": "用户扫码后，请调用 bili_login_check 检查登录状态",
        }

    async def login_check(self) -> Dict[str, Any]:
        session = self._login_session
        if session is None:
            existing = await self._check_existing_login()
            if existing:
                return existing
            return self._no_session()

        _, QrCodeLoginEvents = self._require_login_sdk()
        try:
            state = await asyncio.wait_for(
                session.check_state(),
                timeout=_QR_POLL_TIMEOUT_SECONDS,
            )
        except TimeoutError as exc:
            if self._login_session is not session:
                return self._no_session()
            raise RuntimeError("检查扫码状态超时，请稍后重试。") from exc
        if self._login_session is not session:
            return self._no_session()
        none_state = getattr(QrCodeLoginEvents, "NONE", None)
        if none_state is not None and state == none_state:
            return {
                "status": "waiting",
                "qr_active": True,
                "message": "等待扫码...",
                "next_step": "请用B站App扫描二维码",
            }
        # 防误报：刚生成二维码时 check_state() 可能立刻返回 SCAN
        #（bilibili_api 某些版本中 SCAN 枚举值为 0，与"无事件"混淆）
        if state == QrCodeLoginEvents.SCAN and time.time() - self._login_generated_at < 1.0:
            return {
                "status": "waiting",
                "qr_active": True,
                "message": "等待扫码...",
                "next_step": "请用B站App扫描二维码",
            }
        if state == QrCodeLoginEvents.SCAN:
            return {
                "status": "scanning",
                "qr_active": True,
                "message": "已扫码，等待用户在手机上确认...",
                "next_step": "请等待3秒后再次调用 bili_login_check",
            }
        if state == QrCodeLoginEvents.CONF:
            return {
                "status": "confirming",
                "qr_active": True,
                "message": "用户已确认，正在处理...",
                "next_step": "请等待2秒后再次调用 bili_login_check",
            }
        if state == QrCodeLoginEvents.TIMEOUT:
            self.clear_qr_session()
            return {
                "status": "timeout",
                "qr_active": False,
                "message": "二维码已过期，请重新调用 bili_login 生成新二维码",
            }
        if state == QrCodeLoginEvents.DONE:
            return await self._complete_login(session)
        return {"status": "unknown", "qr_active": False, "message": f"未知状态: {state}"}

    async def _complete_login(self, session: Any) -> Dict[str, Any]:
        async with self._credential_mutation_lock:
            if self._login_session is not session:
                return self._no_session()
            cred = session.get_credential()
            payload = {
                "SESSDATA": getattr(cred, "sessdata", "") or "",
                "bili_jct": getattr(cred, "bili_jct", "") or "",
                "DedeUserID": str(getattr(cred, "dedeuserid", "") or ""),
                "buvid3": getattr(cred, "buvid3", "") or "",
            }
            ok = await self._credential_saver(payload)
            if self._login_session is not session:
                return self._no_session()
            if not ok:
                self.clear_qr_session()
                raise RuntimeError("登录成功，但保存加密凭据失败。")
            await self._credential_reloader()
            if self._login_session is not session:
                return self._no_session()
            self.clear_qr_session()
            generation = self._login_generation

        username = ""
        try:
            uid = int(getattr(cred, "dedeuserid", 0) or 0)
            if uid > 0:
                fresh_cred = await self._credential_provider()
                user_info = await self._fetch_user_info(uid, fresh_cred)
                username = user_info.get("name", "")
        except Exception:
            if self.logger:
                self.logger.warning("login user info fetch failed")

        if generation != self._login_generation:
            return self._no_session()
        return {
            "status": "done",
            "logged_in": True,
            "auth_state": "authenticated",
            "qr_active": False,
            "message": "登录成功！凭据已加密保存，现在可以使用所有B站功能了",
            "uid": payload["DedeUserID"],
            "username": username,
            "has_buvid3": bool(payload["buvid3"]),
        }

    async def check_credential(self) -> Dict[str, Any]:
        generation = self._login_generation
        credential = await self._credential_provider()
        if not credential:
            return {
                "logged_in": False,
                "auth_state": "unauthenticated",
                "message": "尚未登录 B 站，请点击「扫码登录」",
            }
        uid = str(getattr(credential, "dedeuserid", "") or "")
        validity = await self._credential_validity_state(credential)
        if generation != self._login_generation:
            return {
                "logged_in": False,
                "auth_state": "unverified",
                "message": "credential validation was superseded",
            }
        if validity == "invalid":
            return {
                "logged_in": False,
                "auth_state": "unauthenticated",
                "message": "credential could not be verified; please login again",
            }
        if validity == "unverified":
            return {
                "logged_in": False,
                "auth_state": "unverified",
                "uid": uid,
                "message": "credential verification temporarily unavailable; please retry",
            }
        try:
            info = await self._fetch_user_info(int(uid or 0), credential)
            username = info.get("name", "")
            message = "凭证有效"
        except Exception:
            username = ""
            message = "credential valid; account profile temporarily unavailable"
        if generation != self._login_generation:
            return {
                "logged_in": False,
                "auth_state": "unverified",
                "message": "credential validation was superseded",
            }
        return {
            "logged_in": True,
            "auth_state": "authenticated",
            "uid": uid,
            "username": username,
            "message": message,
        }

    @staticmethod
    async def _fetch_user_info(uid: int, credential: object) -> Dict[str, Any]:
        from bilibili_api import user

        info = await asyncio.wait_for(
            user.User(uid=uid, credential=credential).get_user_info(),
            timeout=_PROFILE_FETCH_TIMEOUT_SECONDS,
        )
        return info if isinstance(info, dict) else {}

    @staticmethod
    async def _credential_validity_state(credential: object) -> str:
        checker = getattr(credential, "check_valid", None)
        if not callable(checker):
            return "invalid"
        try:
            valid = await asyncio.wait_for(
                checker(),
                timeout=_CREDENTIAL_VALIDITY_TIMEOUT_SECONDS,
            )
        except (TimeoutError, Exception):
            return "unverified"
        return "valid" if valid is True else "invalid"

    @classmethod
    async def _credential_is_valid(cls, credential: object) -> bool:
        return await cls._credential_validity_state(credential) == "valid"
