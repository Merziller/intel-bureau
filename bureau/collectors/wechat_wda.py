"""微信采集器：WeChatDataAnalysis 本地 API（默认 http://127.0.0.1:10392）。

接口与字段按 WeChatDataAnalysis 源码的 routers/chat.py 核对（GitHub: LifeArchiveProject/WeChatDataAnalysis）：
- ``GET /api/chat/accounts`` → {status, accounts, default_account, default_switchable_account, accountInfos[...]}；
  没有账号时 status="error"、message 为英文说明。accountInfos 里有 realtimeAvailable、dataSourceStatus。
- ``GET /api/chat/sessions?account=&limit=(≤2000)&include_hidden=&preview=none`` →
  {status, sessions:[{id, username, name, avatar, isGroup, ...}]}；群聊 username 以 @chatroom 结尾。
- ``GET /api/chat/messages?username=&account=&limit=(≤500)&offset=&order=desc&source=`` →
  {status, total, hasMore, messages:[...]}。order=desc 时从最新开始按 offset 翻页；字段见 chat_formats。
  source 缺省为 auto：有实时条件时直接读微信本地数据库（WCDB），否则读解密快照。
- ``POST /api/chat/realtime/sync?username=&account=&max_scan=`` 只把实时库的新消息写进 WDA 自己的
  解密快照（output/databases），不影响微信本身。读实时库（source=auto/realtime）时不需要它；
  只有固定读解密快照（source=decrypted）时才有意义，所以 sync_before_fetch 默认关闭。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, time as dt_time, timedelta
from typing import Any
from urllib.parse import urlparse

import httpx

from bureau.collectors.base import Collector, CollectorContext
from bureau.contracts import ConfigField, FetchResult, GroupInfo, Health, HealthStatus, Platform, RawMessage
from bureau.integrations.chat_formats import external_url, wda_message_to_raw
from bureau.integrations.common import as_str, get_tz

log = logging.getLogger("bureau.collector.wda")

DEFAULT_BASE_URL = "http://127.0.0.1:10392"
SECURITY_NOTE = "本地 API 无鉴权且 CORS 为 *，不用时请关闭"
PAGE_SIZE = 500                 # /api/chat/messages 的上限
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_CORE_MSG_DB_RE = re.compile(r"(?:^|[/\\:\s'\"])(message(?:_\d+)?\.db)(?:$|\s|:|[,;\"')\]])", re.IGNORECASE)
_KNOWN_ERRORS = {
    "No chat accounts found": "WeChatDataAnalysis 里还没有可用的账号：请先在 WDA 里获取密钥并解密",
    "Account not found": "找不到设置里的微信账号，请留空让程序自动选择，或填写 WDA 账号列表里的名字",
    "No message databases found": "该账号还没有解密出消息数据库，请先在 WDA 里完成解密",
    "Invalid source": "source 参数不正确，可选 auto / realtime / decrypted",
    "fixed expiration time": "WeChatDataAnalysis 内置实时内核已过 45 天有效期",
    "NativeCorePolicyError": "WeChatDataAnalysis 实时内核策略受限（已过有效期或未授权）",
}


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").strip().lower()
    return host in _LOOPBACK_HOSTS


def _is_hex64(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdefABCDEF" for c in value)


def _extract_failed_file(item: Any) -> str:
    if isinstance(item, dict):
        for key in ("file", "path", "db", "db_path", "name"):
            val = as_str(item.get(key))
            if val:
                return val
    return as_str(item)


def wda_fetch_spec(m: dict[str, Any], kind: str, *, account: str | None, username: str) -> dict[str, Any] | None:
    """v2：bureau.media.fetch_media 取回附件用的描述（字段按 WDA routers/chat_media.py 的接口参数）。

    图片 → /api/chat/media/image（md5 / file_id / server_id），视频 → /api/chat/media/video（md5 / file_id），
    文件 → WDA 没有下载接口，记下文件名、大小、MD5、时间，取回时到 wxidDir/msg/file/<YYYY-MM>/ 里找。
    """
    base: dict[str, Any] = {"type": "wda", "kind": kind, "account": account or None, "username": username}
    if kind == "image":
        sid = as_str(m.get("serverIdStr")) or as_str(m.get("serverId"))
        spec = base | {"md5": as_str(m.get("imageMd5")) or None, "file_id": as_str(m.get("imageFileId")) or None,
                       "server_id": int(sid) if sid.isdigit() and sid != "0" else None}
        if not (spec["md5"] or spec["file_id"] or spec["server_id"]):
            return None
    elif kind == "video":
        spec = base | {"md5": as_str(m.get("videoMd5")) or None, "file_id": as_str(m.get("videoFileId")) or None}
        if not (spec["md5"] or spec["file_id"]):
            return None
    elif kind == "file":
        title = as_str(m.get("title"))
        if not title:
            return None
        spec = base | {"title": title, "file_size": as_str(m.get("fileSize")) or None,
                       "md5": as_str(m.get("fileMd5")) or None, "create_time": m.get("createTime")}
    else:
        return None
    return {k: v for k, v in spec.items() if v is not None}


def attach_wda_fetch(raw: RawMessage, m: dict[str, Any], *, account: str | None, username: str) -> None:
    for att in raw.attachments:
        if att.kind in ("image", "video", "file"):
            spec = wda_fetch_spec(m, att.kind, account=account, username=username)
            if spec:
                att.extra["fetch"] = spec


class WdaError(RuntimeError):
    def __init__(self, message: str, hint: str | None = None, *, down: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.down = down


def _cn(detail: str) -> str:
    for en, cn in _KNOWN_ERRORS.items():
        if en.lower() in (detail or "").lower():
            return cn
    return detail


class WdaCollector(Collector):
    key = "wechat.wda"
    label = "WeChatDataAnalysis 本地 API"
    platforms = (Platform.WECHAT,)
    supports_realtime = False

    def __init__(self, ctx: CollectorContext, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__(ctx)
        s = ctx.settings or {}
        self.base_url = (as_str(s.get("base_url")) or DEFAULT_BASE_URL).rstrip("/")
        self.account_setting = as_str(s.get("account")) or None
        self.sync_before_fetch = bool(s.get("sync_before_fetch", False))
        self.auto_decrypt_fallback = bool(s.get("auto_decrypt_fallback", True))
        raw_source = as_str(s.get("source")).lower()
        self.source: str | None = None if raw_source in ("", "auto") else raw_source
        self.tz = get_tz(ctx.tz)
        self._transport = transport
        self._account: str | None = None
        self._account_info: dict[str, Any] = {}
        self._source_lock: asyncio.Lock | None = None
        self._source_ready = False
        self._effective_source: str | None = self.source
        self._source_error: WdaError | None = None
        self._down_failures = 0
        self._decrypted_refreshed = False
        self.fallback_notice: str | None = None

    @classmethod
    def config_schema(cls) -> list[ConfigField]:
        return [
            ConfigField(key="base_url", label="WDA 地址", type="url", default=DEFAULT_BASE_URL,
                        help="WeChatDataAnalysis 桌面版或源码版启动后的本地 API 地址，默认端口 10392"),
            ConfigField(key="account", label="微信账号", placeholder="留空自动使用默认账号",
                        help="WDA 账号列表里的名字（通常是 wxid 目录名）；只登录一个号时留空即可"),
            ConfigField(key="source", label="数据来源", type="select", default="",
                        options=[{"value": "", "label": "自动（优先实时，失效自动解密兜底）"},
                                 {"value": "realtime", "label": "只读实时库"},
                                 {"value": "decrypted", "label": "只读解密快照"}],
                        help="一般保持自动。实时模式不可用或内核过期时，可自动触发 WDA 纯 Python 解密快照读取最新消息"),
            ConfigField(key="auto_decrypt_fallback", label="实时失效时自动解密快照兜底", type="bool", default=True,
                        help="自动模式下探测到 WDA 实时内核失效（如 45 天有效期到期）时，自动调用本机 WDA 纯 Python 解密接口刷新快照"),
            ConfigField(key="sync_before_fetch", label="拉取前先同步到解密快照", type="bool", default=False,
                        help="只在数据来源为「只读解密快照」时有用：先调用 WDA 的实时同步再读取"),
        ]

    async def _get(self, path: str, params: dict[str, Any] | None = None, *, timeout: float = 30.0,
                   method: str = "GET", json_body: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        req_kw: dict[str, Any] = {"params": {k: v for k, v in (params or {}).items() if v not in (None, "")}}
        if json_body is not None:
            req_kw["json"] = json_body
        try:
            async with httpx.AsyncClient(timeout=timeout, transport=self._transport, trust_env=False) as client:
                resp = await client.request(method, url, **req_kw)
        except httpx.ConnectError:
            raise WdaError(f"连不上 WeChatDataAnalysis（{self.base_url}）",
                           "启动 WeChatDataAnalysis 桌面版（或运行 uv run main.py），确认端口是 10392", down=True) from None
        except httpx.TimeoutException:
            raise WdaError(f"WeChatDataAnalysis 响应超时（{timeout:g} 秒）",
                           "WDA 可能正在解密或建索引，稍后再试", down=True) from None
        except httpx.HTTPError as exc:
            raise WdaError(f"访问 WeChatDataAnalysis 出错（{type(exc).__name__}）", down=True) from None
        try:
            data = resp.json()
        except ValueError:
            raise WdaError(f"WeChatDataAnalysis 返回的不是 JSON（HTTP {resp.status_code}），请确认地址正确") from None
        if resp.status_code >= 400:
            detail = data.get("detail") if isinstance(data, dict) else None
            if isinstance(detail, dict):
                detail = detail.get("message") or detail.get("code")
            raise WdaError(f"WeChatDataAnalysis 返回错误（HTTP {resp.status_code}）：{_cn(as_str(detail))[:200]}",
                           "在 WDA 界面里确认账号已解密、实时模式正常")
        if not isinstance(data, dict):
            raise WdaError("WeChatDataAnalysis 返回格式不正确")
        return data

    async def _accounts(self, timeout: float = 5.0) -> dict[str, Any]:
        return await self._get("/api/chat/accounts", timeout=timeout)

    @staticmethod
    def _find_account_info(data: dict[str, Any], account: str | None) -> dict[str, Any]:
        for item in data.get("accountInfos") or []:
            if isinstance(item, dict) and as_str(item.get("account")) == (account or ""):
                return item
        return {}

    async def _resolve_account(self) -> str | None:
        if self.account_setting:
            return self.account_setting
        if self._account is None:
            data = await self._accounts(timeout=15.0)
            if data.get("status") != "success":
                raise WdaError(_cn(as_str(data.get("message"))) or "WeChatDataAnalysis 里没有可用账号",
                               "在 WDA 里获取密钥并解密后再试")
            self._account = (as_str(data.get("default_switchable_account"))
                             or as_str(data.get("default_account")) or None)
            self._account_info = self._find_account_info(data, self._account)
        return self._account

    @staticmethod
    def _account_realtime_error(info: dict[str, Any]) -> str:
        rt_obj = info.get("realtime") if isinstance(info.get("realtime"), dict) else {}
        src = info.get("dataSourceStatus") if isinstance(info.get("dataSourceStatus"), dict) else {}
        err = as_str(rt_obj.get("error")) or as_str(rt_obj.get("failureReason"))
        if err:
            return err
        if src.get("fallbackActive"):
            return as_str(src.get("reason")) or as_str(src.get("message")) or "实时读取已回退到解密快照"
        return ""

    async def _ensure_account_info(self, account: str | None) -> dict[str, Any]:
        if self._account_info and (not account or as_str(self._account_info.get("account")) == account):
            return self._account_info
        try:
            acc_data = await self._accounts(timeout=10.0)
            info = self._find_account_info(acc_data, account)
            self._account_info = info
            return info
        except WdaError:
            return self._account_info

    def _check_source_response(self, data: dict[str, Any]) -> tuple[bool, str, bool]:
        """判断 WDA sessions/messages 响应是否正常走实时源。
        返回 (是否无需兜底, 原因说明, 是否属于明确实时失效/硬回退)。"""
        if data.get("status") != "success":
            return False, as_str(data.get("message")) or "读取会话列表失败", True
        reason = as_str(data.get("sourceFallbackReason")) or as_str(data.get("sourceFallbackMessage"))
        if data.get("sourceFallback") or reason:
            return False, reason or "实时读取已回退到解密快照", True
        src = as_str(data.get("source")).lower()
        req = as_str(data.get("sourceRequested")).lower()
        if self.source == "realtime" and src == "decrypted":
            return False, "实时读取不可用，WDA 回退到了解密快照", True
        if self.source is None and src == "decrypted" and req in ("auto", "realtime"):
            info = self._account_info or {}
            hard = bool(info.get("realtimeAvailable")) or bool(self._account_realtime_error(info))
            return False, "实时读取不可用，WDA 回退到了解密快照", hard
        return True, "", False

    async def _probe_realtime(self, account: str | None, *, timeout: float = 8.0) -> tuple[bool, str, bool]:
        """探测 WDA 实时查询是否真正可用（弥补 /api/chat/accounts 缓存旧连接导致的假绿与 /api/chat/messages 假空）。"""
        data = await self._get("/api/chat/sessions", {
            "account": account, "limit": 1, "include_hidden": "true", "preview": "none", "source": self.source,
        }, timeout=timeout)
        return self._check_source_response(data)

    async def _refresh_decrypted_snapshot(self, account: str | None) -> tuple[int, int, float, list[str]]:
        """调用本机 WDA 纯 Python 解密接口刷新 decrypted 快照（不依赖会过期的 native DLL，严禁记录密钥）。"""
        if not _is_loopback_url(self.base_url):
            raise WdaError("出于安全限制，仅允许对本机回环地址的 WDA 触发自动解密快照",
                           "请确认 WDA 地址为 http://127.0.0.1:10392")
        kdata = await self._get("/api/keys", {"account": account}, timeout=15.0)
        keys = kdata.get("keys") if isinstance(kdata.get("keys"), dict) else {}
        db_key = as_str(keys.get("db_key"))
        db_storage_path = as_str(keys.get("db_key_source_db_storage_path"))
        if not db_storage_path:
            info = await self._ensure_account_info(account)
            db_storage_path = as_str(info.get("dbStoragePath")) or as_str(info.get("dataSourcePath")) or as_str(info.get("path"))
        if not _is_hex64(db_key):
            blocked = as_str(keys.get("db_key_blocked_reason"))
            suffix = f"（{blocked[:100]}）" if blocked else ""
            raise WdaError(f"WDA 中未找到有效的已保存数据库密钥，无法自动刷新解密快照{suffix}",
                           "请在 WDA 界面里重新执行「获取密钥」和「解密数据库」")
        if not db_storage_path:
            raise WdaError("WDA 中未找到微信 db_storage 目录路径，无法自动刷新解密快照",
                           "请在 WDA 界面里重新执行「解密数据库」")
        t0 = time.monotonic()
        res = await self._get("/api/decrypt", timeout=300.0, method="POST",
                              json_body={"key": db_key, "db_storage_path": db_storage_path})
        elapsed = time.monotonic() - t0
        status = as_str(res.get("status")).lower()
        ok_cnt = int(res.get("success_count") or 0)
        total_cnt = int(res.get("total_databases") or ok_cnt)
        fail_cnt = int(res.get("failure_count") or 0)
        if status not in ("completed", "success") or ok_cnt <= 0:
            raise WdaError(as_str(res.get("message")) or "WDA 纯 Python 解密失败",
                           "请在 WDA 界面里重新获取密钥并解密数据库")
        failed_files = [_extract_failed_file(x) for x in (res.get("failed_files") or []) if _extract_failed_file(x)]
        for fp in failed_files:
            m = _CORE_MSG_DB_RE.search(fp)
            if m:
                name = m.group(1).lower()
                raise WdaError(f"关键微信消息库 {name} 解密失败，为避免漏采已中止",
                               "请确认微信处于正常状态后重试，或在 WDA 界面手动重新解密")
        effective_fail_cnt = max(fail_cnt, len(failed_files))
        warnings: list[str] = []
        if effective_fail_cnt > 0:
            warnings.append(f"有 {effective_fail_cnt} 个非核心库未解密成功")
        return ok_cnt, total_cnt, elapsed, warnings

    async def _activate_decrypted_fallback_locked(self, account: str | None, probe_reason: str,
                                                  *, hard_fallback: bool = True) -> str:
        """调用方已持有 self._source_lock：将失效的实时模式切换为纯 Python 解密快照（每实例只刷新一次）。"""
        if self._effective_source == "decrypted" and (self._decrypted_refreshed or not hard_fallback):
            return "decrypted"
        if self._source_error is not None:
            raise self._source_error
        cn_reason = _cn(probe_reason)
        if self.source == "realtime":
            self._source_error = WdaError(
                f"WeChatDataAnalysis 实时读取已失效：{cn_reason}",
                "请升级最新版 WDA，或将数据来源改为「自动」以启用纯 Python 解密快照兜底",
            )
            self._source_ready = True
            raise self._source_error
        if not hard_fallback:
            info = await self._ensure_account_info(account)
            if not (bool(info.get("realtimeAvailable")) or bool(self._account_realtime_error(info))):
                has_decrypted = bool(info.get("hasDecryptedDbs"))
                can_try_refresh = (self.auto_decrypt_fallback and _is_loopback_url(self.base_url)
                                   and bool(info.get("dbKeyPresent")))
                if not can_try_refresh and has_decrypted:
                    self._effective_source = "decrypted"
                    self._source_ready = True
                    return "decrypted"
        if not self.auto_decrypt_fallback:
            self._source_error = WdaError(
                f"WeChatDataAnalysis 实时读取已失效：{cn_reason}",
                "请在「情报源 → 微信」开启「实时失效时自动解密快照兜底」，或升级最新版 WDA",
            )
            self._source_ready = True
            raise self._source_error
        try:
            ok_cnt, total_cnt, elapsed, dec_warns = await self._refresh_decrypted_snapshot(account)
        except WdaError as exc:
            self._source_error = WdaError(
                f"WeChatDataAnalysis 实时读取已失效（{cn_reason}），自动解密快照兜底也失败：{exc.message}",
                exc.hint or "请在 WDA 界面重新获取密钥并解密，或升级最新版 WDA",
            )
            self._source_ready = True
            raise self._source_error from None
        self._effective_source = "decrypted"
        self._decrypted_refreshed = True
        self._source_ready = True
        extra = f"（{'；'.join(dec_warns)}）" if dec_warns else ""
        self.fallback_notice = (
            f"WeChatDataAnalysis 实时读取已失效（{cn_reason}），"
            f"已自动刷新纯 Python 解密快照（{ok_cnt}/{total_cnt} 个库，耗时 {elapsed:.1f} 秒）并切换快照采集{extra}"
        )
        log.warning("%s", self.fallback_notice)
        return "decrypted"

    async def _activate_decrypted_fallback(self, account: str | None, probe_reason: str,
                                           *, hard_fallback: bool = True) -> str:
        if self._source_lock is None:
            self._source_lock = asyncio.Lock()
        async with self._source_lock:
            return await self._activate_decrypted_fallback_locked(account, probe_reason, hard_fallback=hard_fallback)

    async def _ensure_source_ready(self) -> tuple[str | None, str | None]:
        """并发安全地解析账号并探测数据源，避免并发拉取多个群时重复探测或重复解密。"""
        if self._source_lock is None:
            self._source_lock = asyncio.Lock()
        async with self._source_lock:
            if self._source_ready:
                if self._source_error is not None:
                    raise self._source_error
                return self._account or self.account_setting, self._effective_source
            try:
                account = await self._resolve_account()
                if self.source == "decrypted":
                    self._effective_source = "decrypted"
                    self._source_ready = True
                    return account, self._effective_source
                probe_ok, probe_reason, hard = await self._probe_realtime(account, timeout=15.0)
            except WdaError as exc:
                if exc.down:
                    self._down_failures += 1
                    if self._down_failures >= 2:
                        self._source_error = exc
                        self._source_ready = True
                raise
            self._down_failures = 0
            if probe_ok:
                self._effective_source = self.source
                self._source_ready = True
                return account, self._effective_source
            effective = await self._activate_decrypted_fallback_locked(account, probe_reason, hard_fallback=hard)
            return account, effective

    async def health(self) -> HealthStatus:
        try:
            data = await self._accounts(timeout=3.0)
        except WdaError as exc:
            return HealthStatus(ok=False, state=Health.DOWN, detail=exc.message,
                                hint=f"{exc.hint or ''}。{SECURITY_NOTE}".lstrip("。"),
                                data={"base_url": self.base_url})
        accounts = [as_str(a) for a in data.get("accounts") or [] if as_str(a)]
        if data.get("status") != "success" or not accounts:
            return HealthStatus(ok=False, state=Health.DEGRADED,
                                detail=_cn(as_str(data.get("message"))) or "WeChatDataAnalysis 已运行，但还没有可用账号",
                                hint=f"在 WDA 里获取密钥并解密，然后开启实时模式。{SECURITY_NOTE}",
                                data={"base_url": self.base_url})
        account = self.account_setting or as_str(data.get("default_switchable_account")) or accounts[0]
        if self.account_setting and self.account_setting not in accounts:
            return HealthStatus(ok=False, state=Health.DEGRADED,
                                detail=f"设置里的账号 {self.account_setting} 不在 WDA 账号列表中",
                                hint=f"清空「微信账号」让程序自动选择。{SECURITY_NOTE}",
                                data={"base_url": self.base_url, "accounts": len(accounts)})
        info = self._find_account_info(data, account)
        self._account_info = info
        realtime = bool(info.get("realtimeAvailable"))
        src = info.get("dataSourceStatus") if isinstance(info.get("dataSourceStatus"), dict) else {}
        fallback = as_str(src.get("message")) or as_str(src.get("reason"))
        realtime_error = ""
        if self.source != "decrypted":
            if realtime:
                probe_down_error = ""
                try:
                    probe_ok, probe_reason, _ = await self._probe_realtime(account, timeout=2.5)
                except WdaError as exc:
                    if exc.down:
                        probe_ok, probe_reason = False, ""
                        probe_down_error = exc.message
                    else:
                        probe_ok, probe_reason = False, exc.message
                if probe_down_error:
                    return HealthStatus(
                        ok=False, state=Health.DEGRADED,
                        detail=f"已连接 WeChatDataAnalysis，账号 {account}，但实时读取探测失败：{probe_down_error}",
                        hint=f"WDA 可能正在解密或建索引，请稍后重试；若持续超时请检查 WDA 运行状态。{SECURITY_NOTE}",
                        data={"base_url": self.base_url, "account": account, "accounts": len(accounts),
                              "realtime": False, "probe_error": probe_down_error},
                    )
                if not probe_ok:
                    realtime = False
                    realtime_error = probe_reason
                    fallback = _cn(probe_reason)
            else:
                acc_rt_err = self._account_realtime_error(info)
                if acc_rt_err:
                    realtime_error = acc_rt_err
                    fallback = _cn(acc_rt_err)
        if realtime_error:
            has_key = bool(info.get("dbKeyPresent"))
            has_storage = bool(info.get("dbStoragePath") or info.get("dataSourcePath") or info.get("path"))
            is_loopback = _is_loopback_url(self.base_url)
            can_fallback = (self.source is None and self.auto_decrypt_fallback
                            and has_key and has_storage and is_loopback)
            if self.source == "realtime":
                detail = f"已连接 WeChatDataAnalysis，账号 {account}，实时读取已失效：{fallback}"
                hint = f"请升级最新版 WDA，或将数据来源改为「自动」以启用纯 Python 解密快照兜底。{SECURITY_NOTE}"
            elif can_fallback:
                detail = f"已连接 WeChatDataAnalysis，账号 {account}，实时读取已失效（{fallback}），采集时将自动刷新解密快照兜底"
                hint = f"定时与手动采集会自动通过纯 Python 解密快照读取最新微信消息；如需毫秒级实时请升级最新版 WDA。{SECURITY_NOTE}"
            elif not self.auto_decrypt_fallback:
                detail = f"已连接 WeChatDataAnalysis，账号 {account}，实时读取已失效（{fallback}），且已关闭自动解密快照兜底"
                hint = f"请在「情报源 → 微信」开启「实时失效时自动解密快照兜底」，或升级最新版 WDA。{SECURITY_NOTE}"
            elif not is_loopback:
                detail = f"已连接 WeChatDataAnalysis，账号 {account}，实时读取已失效（{fallback}），且非本机回环地址不支持自动解密快照兜底"
                hint = f"仅允许对本机回环地址触发自动解密；请改用本机 WDA 或升级最新版 WDA。{SECURITY_NOTE}"
            else:
                detail = f"已连接 WeChatDataAnalysis，账号 {account}，实时读取已失效（{fallback}），且未检测到可用的自动解密密钥"
                hint = f"请在 WDA 里重新获取密钥并解密数据库，或升级最新版 WDA。{SECURITY_NOTE}"
            return HealthStatus(
                ok=False, state=Health.DEGRADED, detail=detail, hint=hint,
                data={"base_url": self.base_url, "account": account, "accounts": len(accounts),
                      "realtime": False, "realtime_error": realtime_error, "auto_decrypt_fallback": can_fallback},
            )
        detail = f"已连接 WeChatDataAnalysis，账号 {account}（共 {len(accounts)} 个），" + (
            "实时读取可用" if realtime else "实时读取不可用，将读取解密快照")
        state = Health.OK if realtime or info.get("hasDecryptedDbs") else Health.DEGRADED
        hint = SECURITY_NOTE if realtime else f"在 WDA 里开启实时模式以读取最新消息{('（' + fallback[:60] + '）') if fallback else ''}。{SECURITY_NOTE}"
        return HealthStatus(ok=state is Health.OK, state=state, detail=detail, hint=hint,
                            data={"base_url": self.base_url, "account": account, "accounts": len(accounts),
                                  "realtime": realtime})

    async def list_groups(self) -> list[GroupInfo]:
        account = await self._resolve_account()
        query_source = self._effective_source if self._decrypted_refreshed else self.source
        data = await self._get("/api/chat/sessions", {"account": account, "limit": 2000, "include_hidden": "true",
                                                       "preview": "none", "source": query_source}, timeout=60.0)
        if data.get("status") != "success":
            raise WdaError(_cn(as_str(data.get("message"))) or "读取会话列表失败")
        if query_source != "decrypted":
            src_ok, fb_reason, hard = self._check_source_response(data)
            if not src_ok:
                if self.source == "realtime":
                    raise WdaError(f"WeChatDataAnalysis 实时读取已失效：{_cn(fb_reason)}",
                                   "请升级最新版 WDA，或将数据来源改为「自动」")
                if self.auto_decrypt_fallback and _is_loopback_url(self.base_url) and not self._decrypted_refreshed:
                    try:
                        effective = await self._activate_decrypted_fallback(account, fb_reason, hard_fallback=hard)
                        if effective == "decrypted" and self._decrypted_refreshed:
                            data = await self._get("/api/chat/sessions", {
                                "account": account, "limit": 2000, "include_hidden": "true",
                                "preview": "none", "source": "decrypted",
                            }, timeout=60.0)
                            if data.get("status") != "success":
                                raise WdaError(_cn(as_str(data.get("message"))) or "读取会话列表失败")
                    except WdaError as exc:
                        log.warning("WDA list_groups 实时模式已回退，自动刷新解密快照失败（%s），继续返回已有快照群列表", exc.message)
                else:
                    log.warning("WDA list_groups 实时模式已回退到解密快照：%s", _cn(fb_reason))
        groups: list[GroupInfo] = []
        for s in data.get("sessions") or []:
            uname = as_str(s.get("username")) or as_str(s.get("id"))
            if not uname.endswith("@chatroom"):
                continue
            groups.append(GroupInfo(platform=Platform.WECHAT, native_id=uname, name=as_str(s.get("name")) or uname,
                                    avatar_url=external_url(s.get("avatar")),
                                    extra={k: s.get(k) for k in ("isTop", "isEnterpriseGroup", "lastMessageTime")
                                           if s.get(k) not in (None, "")}))
        return groups

    async def fetch_messages(self, group: GroupInfo, since: datetime, until: datetime, *,
                             cursor: str | None = None, limit: int = 5000) -> FetchResult:
        try:
            return await self._fetch(group, since, until, limit)
        except WdaError as exc:
            raise RuntimeError(f"{exc.message}" + (f"（{exc.hint}）" if exc.hint else "")) from None

    async def _fetch(self, group: GroupInfo, since: datetime, until: datetime, limit: int) -> FetchResult:
        account, effective_source = await self._ensure_source_ready()
        warnings: list[str] = []
        if self.sync_before_fetch and not self._decrypted_refreshed:
            try:
                await self._get("/api/chat/realtime/sync", {"username": group.native_id, "account": account,
                                                            "max_scan": 2000}, timeout=120.0, method="POST")
            except WdaError as exc:
                warnings.append(f"拉取前同步失败，继续读取已有数据：{exc.message}")
        lo, hi = since.timestamp(), until.timestamp()
        collected: dict[str, RawMessage] = {}
        offset = 0
        complete = True
        while True:
            data = await self._get("/api/chat/messages", {
                "username": group.native_id, "account": account, "limit": PAGE_SIZE, "offset": offset,
                "order": "desc", "source": effective_source}, timeout=90.0)
            if data.get("status") != "success":
                raise WdaError(_cn(as_str(data.get("message"))) or "读取消息失败")
            if effective_source != "decrypted":
                src_ok, fb_reason, hard = self._check_source_response(data)
                if not src_ok:
                    effective_source = await self._activate_decrypted_fallback(account, fb_reason, hard_fallback=hard)
                    collected.clear()
                    offset = 0
                    continue
            page = [m for m in data.get("messages") or [] if isinstance(m, dict)]
            reached_start = False
            for m in page:
                ct = m.get("createTime")
                try:
                    ts = float(ct)
                except (TypeError, ValueError):
                    continue
                if ts < lo:
                    reached_start = True
                    continue
                if ts >= hi:
                    continue
                raw = wda_message_to_raw(m, group_id=group.native_id, group_name=group.name, tz=self.tz)
                if raw is not None:
                    attach_wda_fetch(raw, m, account=account, username=group.native_id)
                    collected.setdefault(raw.native_id, raw)
            if reached_start or not page or not data.get("hasMore"):
                break
            if len(collected) >= limit:
                complete = False
                warnings.append(f"超过单群上限 {limit} 条，只保留最近的 {limit} 条")
                break
            offset += len(page)
        msgs = sorted(collected.values(), key=lambda r: (r.sent_at, r.native_id))
        if len(msgs) > limit:
            msgs = msgs[-limit:]
            complete = False
        by_id = {m.native_id: m for m in msgs}
        for m in msgs:
            if m.reply_to and not m.quote_text and m.reply_to in by_id:
                m.quote_text = by_id[m.reply_to].text[:200]
        return FetchResult(messages=msgs, complete=complete, warnings=warnings)

    def _build_day_slices(self, start_dt: datetime, end_dt: datetime) -> list[tuple[float, float, str]]:
        """将 [start_dt, end_dt) 按本地日历天倒序切片，返回 [(lo_ts, hi_ts, YYYY-MM-DD), ...]。"""
        start_local = start_dt.replace(tzinfo=self.tz) if start_dt.tzinfo is None else start_dt.astimezone(self.tz)
        end_local = end_dt.replace(tzinfo=self.tz) if end_dt.tzinfo is None else end_dt.astimezone(self.tz)
        if start_local >= end_local:
            return []
        slices: list[tuple[float, float, str]] = []
        cur_end = end_local
        while cur_end > start_local:
            midnight = datetime.combine(cur_end.date(), dt_time.min, tzinfo=self.tz)
            if cur_end <= midnight:
                prev_day = cur_end.date() - timedelta(days=1)
                cand_start = datetime.combine(prev_day, dt_time.min, tzinfo=self.tz)
            else:
                cand_start = midnight
            slice_start = max(start_local, cand_start)
            slices.append((slice_start.timestamp(), cur_end.timestamp(), slice_start.strftime("%Y-%m-%d")))
            cur_end = slice_start
        return slices

    async def fetch_window_sliced(
        self,
        group_id: str | GroupInfo,
        start_dt: datetime,
        end_dt: datetime,
        *,
        max_per_day: int = 5000,
        max_pages_per_day: int = 30,
        group_name: str | None = None,
    ) -> FetchResult:
        """按单日切片倒序扫描任意历史时间窗，提前探测实时状态并自动触发解密兜底，避免跨多日 5,000 条硬截断。"""
        try:
            return await self._fetch_window_sliced(
                group_id,
                start_dt,
                end_dt,
                max_per_day=max_per_day,
                max_pages_per_day=max_pages_per_day,
                group_name=group_name,
            )
        except WdaError as exc:
            raise RuntimeError(f"{exc.message}" + (f"（{exc.hint}）" if exc.hint else "")) from None

    async def _fetch_window_sliced(
        self,
        group_id: str | GroupInfo,
        start_dt: datetime,
        end_dt: datetime,
        *,
        max_per_day: int = 5000,
        max_pages_per_day: int = 30,
        group_name: str | None = None,
    ) -> FetchResult:
        if isinstance(group_id, GroupInfo):
            native_id = group_id.native_id
            gname = group_name or group_id.name or native_id
        else:
            raw_gid = str(group_id or "").strip()
            native_id = raw_gid.split(":", 1)[1] if raw_gid.startswith("wechat:") else raw_gid
            gname = group_name or native_id

        slices = self._build_day_slices(start_dt, end_dt)
        if not slices:
            return FetchResult(messages=[], complete=True, warnings=[])

        # 提前探测实时源可用性（实时失效时先自动刷新 /api/decrypt 快照再开始倒序扫描）
        account, effective_source = await self._ensure_source_ready()
        warnings: list[str] = []
        if self.sync_before_fetch and not self._decrypted_refreshed:
            try:
                await self._get(
                    "/api/chat/realtime/sync",
                    {"username": native_id, "account": account, "max_scan": 2000},
                    timeout=120.0,
                    method="POST",
                )
            except WdaError as exc:
                warnings.append(f"拉取前同步失败，继续读取已有数据：{exc.message}")

        per_day_cap = max(1, int(max_per_day))
        per_day_pages_cap = max(1, int(max_pages_per_day))
        overall_lo = slices[-1][0]
        overall_hi = slices[0][1]
        max_seek_pages = max(200, len(slices) * per_day_pages_cap * 2)

        collected: dict[str, RawMessage] = {}
        day_counts = [0] * len(slices)
        day_pages = [0] * len(slices)
        day_truncated = [False] * len(slices)
        complete = True
        offset = 0
        seek_pages = 0

        while True:
            data = await self._get(
                "/api/chat/messages",
                {
                    "username": native_id,
                    "account": account,
                    "limit": PAGE_SIZE,
                    "offset": offset,
                    "order": "desc",
                    "source": effective_source,
                },
                timeout=90.0,
            )
            if data.get("status") != "success":
                raise WdaError(_cn(as_str(data.get("message"))) or "读取消息失败")
            if effective_source != "decrypted":
                src_ok, fb_reason, hard = self._check_source_response(data)
                if not src_ok:
                    effective_source = await self._activate_decrypted_fallback(account, fb_reason, hard_fallback=hard)
                    collected.clear()
                    day_counts = [0] * len(slices)
                    day_pages = [0] * len(slices)
                    day_truncated = [False] * len(slices)
                    complete = True
                    offset = 0
                    seek_pages = 0
                    continue

            page = [m for m in data.get("messages") or [] if isinstance(m, dict)]
            if not page:
                break

            reached_start = False
            all_above_hi = True
            touched_slices: set[int] = set()

            for m in page:
                ct = m.get("createTime")
                try:
                    ts = float(ct)
                except (TypeError, ValueError):
                    continue
                if ts >= overall_hi:
                    continue
                all_above_hi = False
                if ts < overall_lo:
                    reached_start = True
                    continue

                sidx = -1
                for idx, (slo, shi, _) in enumerate(slices):
                    if slo <= ts < shi:
                        sidx = idx
                        break
                if sidx < 0:
                    continue

                touched_slices.add(sidx)
                if day_counts[sidx] >= per_day_cap:
                    day_truncated[sidx] = True
                    complete = False
                    continue

                raw = wda_message_to_raw(m, group_id=native_id, group_name=gname, tz=self.tz)
                if raw is not None:
                    attach_wda_fetch(raw, m, account=account, username=native_id)
                    if raw.native_id not in collected:
                        collected[raw.native_id] = raw
                        day_counts[sidx] += 1

            for sidx in touched_slices:
                day_pages[sidx] += 1

            if reached_start or not data.get("hasMore"):
                break

            if all_above_hi:
                seek_pages += 1
                if seek_pages >= max_seek_pages:
                    complete = False
                    warnings.append(f"定位历史窗口超过安全页数上限（{max_seek_pages} 页），已提前终止")
                    break

            if touched_slices and all(day_pages[idx] >= per_day_pages_cap for idx in touched_slices):
                for idx in touched_slices:
                    day_truncated[idx] = True
                complete = False
                break

            offset += len(page)

        for idx, truncated in enumerate(day_truncated):
            if truncated:
                label = slices[idx][2]
                warnings.append(
                    f"日期 {label} 达到单日采集上限（{day_counts[idx]} 条 / {day_pages[idx]} 页），已截断当天并继续保留其余日期"
                )

        msgs = sorted(collected.values(), key=lambda r: (r.sent_at, r.native_id))
        by_id = {m.native_id: m for m in msgs}
        for m in msgs:
            if m.reply_to and not m.quote_text and m.reply_to in by_id:
                m.quote_text = by_id[m.reply_to].text[:200]
        return FetchResult(messages=msgs, complete=complete, warnings=warnings)