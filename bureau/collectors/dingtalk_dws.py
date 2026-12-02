"""钉钉只读采集器：调用官方 ``dws`` CLI（洁净室只读，绝不执行发消息或写操作）。

经本机官方 DWS CLI（v1.0.70）``--help`` 与 ``--dry-run`` 核实的真实只读命令：
- ``dws auth status --readonly --format json``：只读检测本地登录态，不抢认证锁；
- ``dws chat +chat-list --types group --page-size 100 --page-all --format json``：只读拉取群列表；
- ``dws chat +chat-messages --conversation-id <cid> --start <iso> --end <iso> --page-all --max-items <n> --format json``：只读拉取指定群消息。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any, Awaitable, Callable, Sequence

from bureau.collectors.base import Collector, CollectorContext
from bureau.contracts import (Attachment, ConfigField, FetchResult, GroupInfo, Health, HealthStatus, MessageKind,
                              Platform, RawMessage)
from bureau.integrations.common import as_str, from_timestamp, get_tz, local_tz

DwsRunner = Callable[[Sequence[str], float, dict[str, str] | None], Awaitable[tuple[int, str, str]]]


def find_dws_cli(cli_path: str | None = None) -> str | None:
    """按配置路径 → PATH 顺序查找钉钉官方 dws 可执行文件。"""
    if cli_path and cli_path.strip():
        p = Path(os.path.expandvars(os.path.expanduser(cli_path.strip().strip('"'))))
        if p.is_file():
            return str(p)
    found = shutil.which("dws")
    return str(Path(found)) if found else None


async def _default_runner(argv: Sequence[str], timeout: float,
                          env: dict[str, str] | None) -> tuple[int, str, str]:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = await asyncio.to_thread(
            subprocess.run, list(argv), capture_output=True, encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=flags, env=env, stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"dws 执行超时（{timeout:g} 秒）") from None
    except FileNotFoundError:
        raise RuntimeError("找不到钉钉官方 dws 命令") from None
    except OSError as exc:
        raise RuntimeError(f"无法启动 dws：{exc}") from None
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _extract_json(text: str) -> Any:
    s = (text or "").strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except ValueError:
        pass
    dec = json.JSONDecoder()
    for m in re.finditer(r"[{\[]", s):
        try:
            obj, _ = dec.raw_decode(s, m.start())
            if isinstance(obj, (dict, list)):
                return obj
        except ValueError:
            continue
    return None


def _parse_time(value: Any, tz: tzinfo) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return from_timestamp(value, tz)
    s = as_str(value)
    if not s:
        return None
    if s.isdigit():
        return from_timestamp(s, tz)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone(tz) if dt.tzinfo else dt.replace(tzinfo=tz)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    return None


_KIND_MAP = {
    "text": MessageKind.TEXT,
    "markdown": MessageKind.TEXT,
    "richText": MessageKind.TEXT,
    "image": MessageKind.IMAGE,
    "picture": MessageKind.IMAGE,
    "file": MessageKind.FILE,
    "link": MessageKind.LINK,
    "video": MessageKind.VIDEO,
    "audio": MessageKind.VOICE,
    "voice": MessageKind.VOICE,
    "card": MessageKind.CARD,
    "interactiveCard": MessageKind.CARD,
    "system": MessageKind.SYSTEM,
    "recall": MessageKind.RECALL,
}


def dws_message_to_raw(item: dict[str, Any], *, group: GroupInfo, tz: tzinfo) -> RawMessage | None:
    mid = as_str(item.get("messageId") or item.get("msgId") or item.get("id"))
    sent_at = _parse_time(
        item.get("createAt") or item.get("createdAt") or item.get("createTime") or item.get("createdTime")
        or item.get("sendTime") or item.get("sentAt") or item.get("timestamp"),
        tz,
    )
    if not mid or sent_at is None:
        return None
    mtype = as_str(item.get("msgType") or item.get("type") or "text")
    kind = _KIND_MAP.get(mtype, MessageKind.TEXT)
    raw_sender = item.get("sender")
    sender = raw_sender if isinstance(raw_sender, dict) else {}
    sender_str = as_str(raw_sender) if isinstance(raw_sender, str) else ""
    sid = as_str(sender.get("userId") or sender.get("staffId") or item.get("senderId")) or None
    sname = as_str(sender.get("nick") or sender.get("name") or item.get("senderName")
                   or item.get("senderNick") or sender_str) or sid or "未知成员"
    content = item.get("content")
    text = ""
    atts: list[Attachment] = []
    if isinstance(content, dict):
        text = as_str(content.get("text") or content.get("content") or content.get("title"))
        url = as_str(content.get("url") or content.get("messageUrl"))
        if url.startswith(("http://", "https://")):
            atts.append(Attachment(kind="link", title=as_str(content.get("title")) or None, url=url))
            if url not in text:
                text = f"{text} {url}".strip()
        fname = as_str(content.get("fileName") or content.get("name"))
        if kind is MessageKind.FILE and fname:
            atts.append(Attachment(kind="file", title=fname))
            text = text or f"[文件] {fname}"
    else:
        text = as_str(content or item.get("text"))
    if not text:
        text = f"[{mtype}]"
    reply_to = as_str(item.get("replyTo") or item.get("parentMessageId")) or None
    if reply_to and kind is MessageKind.TEXT:
        kind = MessageKind.REPLY
    return RawMessage(
        platform=Platform.DINGTALK,
        group_native_id=group.native_id,
        group_name=group.name,
        native_id=mid,
        sender_id=sid,
        sender_name=sname,
        sent_at=sent_at,
        kind=kind,
        text=text,
        reply_to=reply_to,
        attachments=atts,
    )


class DingTalkDwsCollector(Collector):
    """钉钉官方 dws CLI 只读采集器（仅执行只读查询命令）。"""

    key = "dingtalk.dws_cli"
    label = "钉钉官方 dws CLI（只读）"
    platforms = (Platform.DINGTALK,)
    supports_realtime = False

    def __init__(self, ctx: CollectorContext, *, runner: DwsRunner | None = None,
                 cli_path: str | None = None) -> None:
        super().__init__(ctx)
        s = ctx.settings or {}
        self.profile = as_str(s.get("profile"))
        try:
            self.timeout = float(s.get("timeout_sec") or 60)
        except (TypeError, ValueError):
            self.timeout = 60.0
        self.cli_tz = get_tz(ctx.tz) if ctx.tz else local_tz()
        self.path = cli_path if cli_path is not None else find_dws_cli(as_str(s.get("cli_path")) or None)
        self.runner = runner or _default_runner

    @classmethod
    def config_schema(cls) -> list[ConfigField]:
        return [
            ConfigField(key="cli_path", label="dws 命令路径", placeholder="留空自动从 PATH 查找",
                        help="钉钉官方 DWS CLI 可执行文件路径，仅用于只读查询群列表与群消息"),
            ConfigField(key="profile", label="组织 Profile", placeholder="留空使用默认组织",
                        help="多组织环境下可指定 dws --profile 参数"),
            ConfigField(key="timeout_sec", label="单次命令超时（秒）", type="number", default=60),
        ]

    def _base_args(self) -> list[str]:
        if not self.path:
            raise RuntimeError("没有找到钉钉官方 dws 命令，请先安装并登录 dws")
        args = [self.path]
        if self.profile:
            args += ["--profile", self.profile]
        return args

    async def _run_json(self, subargs: list[str], *, timeout: float | None = None) -> Any:
        argv = [*self._base_args(), *subargs]
        rc, out, err = await self.runner(argv, float(timeout or self.timeout), dict(os.environ))
        payload = _extract_json(out)
        if payload is None:
            payload = _extract_json(err)
        if rc != 0:
            msg = ""
            if isinstance(payload, dict):
                e = payload.get("error")
                msg = as_str(e.get("message") if isinstance(e, dict) else (e or payload.get("message")))
            if not msg:
                lines = (err or out or "").strip().splitlines()
                msg = lines[-1][:160] if lines else f"退出码 {rc}"
            raise RuntimeError(f"dws 调用失败：{msg}")
        return payload

    async def health(self) -> HealthStatus:
        if not self.path:
            return HealthStatus(
                ok=False, state=Health.UNCONFIGURED, detail="没有找到钉钉官方 dws 命令",
                hint="请先安装官方 dws CLI 并在终端执行 dws auth login 完成授权",
            )
        try:
            data = await self._run_json(["auth", "status", "--readonly", "--format", "json"], timeout=8.0)
        except RuntimeError as exc:
            return HealthStatus(ok=False, state=Health.DOWN, detail=str(exc),
                                hint="在终端运行 dws auth status --readonly 检查钉钉登录状态")
        ok = True
        detail = "dws CLI 只读通道可用"
        if isinstance(data, dict):
            if data.get("authenticated") is False or data.get("ok") is False or data.get("loggedIn") is False:
                ok = False
                detail = as_str(data.get("message")) or "dws 尚未登录"
            else:
                who = as_str(data.get("userName") or data.get("nick") or data.get("orgName") or "")
                if who:
                    detail = f"dws CLI 只读通道可用（{who}）"
        return HealthStatus(
            ok=ok, state=Health.OK if ok else Health.DOWN, detail=detail,
            hint=None if ok else "在终端运行 dws auth login 完成授权",
            data={"cli_path": self.path, "profile": self.profile or "default"},
        )

    async def list_groups(self) -> list[GroupInfo]:
        payload = await self._run_json([
            "chat", "+chat-list",
            "--types", "group",
            "--page-size", "100",
            "--page-all",
            "--format", "json",
        ])
        rows: list[Any] = []
        if isinstance(payload, list):
            rows = payload
        elif isinstance(payload, dict):
            data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
            rows = data.get("chats") or data.get("groups") or data.get("items") or payload.get("result") or []
        out: list[GroupInfo] = []
        for g in rows:
            if not isinstance(g, dict):
                continue
            cid = as_str(g.get("openConversationId") or g.get("conversationId") or g.get("chatId") or g.get("id"))
            if not cid:
                continue
            name = as_str(g.get("title") or g.get("name")) or cid
            cnt = g.get("memberCount")
            try:
                member_count = int(cnt) if cnt is not None else None
            except (TypeError, ValueError):
                member_count = None
            out.append(GroupInfo(platform=Platform.DINGTALK, native_id=cid, name=name, member_count=member_count))
        return out

    async def fetch_messages(self, group: GroupInfo, since: datetime, until: datetime, *,
                             cursor: str | None = None, limit: int = 5000) -> FetchResult:
        max_items = max(1, min(int(limit), 5000))
        args = [
            "chat", "+chat-messages",
            "--conversation-id", group.native_id,
            "--start", since.isoformat(timespec="seconds"),
            "--end", until.isoformat(timespec="seconds"),
            "--page-all",
            "--max-items", str(max_items),
            "--format", "json",
        ]
        if cursor:
            args += ["--page-token", cursor]
        payload = await self._run_json(args)
        rows: list[Any] = []
        next_cursor: str | None = None
        has_more = False
        if isinstance(payload, list):
            rows = payload
        elif isinstance(payload, dict):
            data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
            rows = data.get("messages") or data.get("items") or payload.get("result") or []
            next_cursor = as_str(
                data.get("nextPageToken") or data.get("next_page_token")
                or data.get("nextCursor") or data.get("next_cursor")
            ) or None
            has_more = bool(
                data.get("hasMore") or data.get("has_more")
                or data.get("truncated") or data.get("truncatedByPageLimit")
                or data.get("truncatedByResultLimit") or (data.get("complete") is False)
            )
        uniq: dict[str, RawMessage] = {}
        for item in rows:
            if not isinstance(item, dict):
                continue
            raw = dws_message_to_raw(item, group=group, tz=self.cli_tz)
            if raw is not None and since <= raw.sent_at < until:
                uniq[raw.native_id] = raw
        msgs = sorted(uniq.values(), key=lambda r: (r.sent_at, r.native_id))
        complete = not has_more
        warnings = [] if complete else [f"钉钉群消息较多，本次只取回前 {len(msgs)} 条"]
        if len(msgs) > limit:
            msgs, complete = msgs[:limit], False
        return FetchResult(messages=msgs, complete=complete, warnings=warnings,
                           next_cursor=next_cursor if not complete else None)
