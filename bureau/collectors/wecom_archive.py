"""企业微信合规归档只读采集器（洁净室实现）。

安全合规声明：
- 仅只读解析用户合法持有的企业微信合规会话存档 / 合规导出文件（JSON / JSONL / CSV / TXT / ZIP）；
- 严禁任何微信/企微运行内存扫描、密钥提取或自动群发外挂行为；
- 同时兼容 WeChatDataAnalysis / ChatLab 等通用导出格式，顺畅衔接已有本地工作流。
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

from bureau.collectors.base import Collector, CollectorContext
from bureau.contracts import (Attachment, ConfigField, FetchResult, GroupInfo, Health, HealthStatus, MessageKind,
                              ParsedImport, Platform, RawMessage)
from bureau.integrations.common import as_str, from_timestamp, get_tz, local_tz
from bureau.integrations.export_parsers import ImportFormatError, parse_export_all

ARCHIVE_SUFFIXES = {".json", ".jsonl", ".csv", ".tsv", ".txt", ".zip"}

_WECOM_KIND = {
    "text": MessageKind.TEXT,
    "image": MessageKind.IMAGE,
    "file": MessageKind.FILE,
    "link": MessageKind.LINK,
    "video": MessageKind.VIDEO,
    "voice": MessageKind.VOICE,
    "emotion": MessageKind.STICKER,
    "card": MessageKind.CARD,
    "chatrecord": MessageKind.FORWARD,
    "mixed": MessageKind.TEXT,
    "revoke": MessageKind.RECALL,
    "redpacket": MessageKind.REDPACKET,
}


def _wecom_text_and_atts(rec: dict[str, Any], mtype: str) -> tuple[str, list[Attachment]]:
    atts: list[Attachment] = []
    if mtype == "text":
        body = rec.get("text")
        if isinstance(body, dict):
            return as_str(body.get("content")), atts
        return as_str(body or rec.get("content")), atts
    if mtype == "link":
        lk = rec.get("link") if isinstance(rec.get("link"), dict) else {}
        title = as_str(lk.get("title"))
        url = as_str(lk.get("link_url") or lk.get("url"))
        desc = as_str(lk.get("description"))
        if url.startswith(("http://", "https://")):
            atts.append(Attachment(kind="link", title=title or None, url=url))
        text = " ".join(x for x in (f"[链接] {title}" if title else "", desc, url) if x).strip()
        return text or "[链接]", atts
    if mtype == "file":
        fi = rec.get("file") if isinstance(rec.get("file"), dict) else {}
        fname = as_str(fi.get("filename") or fi.get("name"))
        atts.append(Attachment(kind="file", title=fname or None))
        return f"[文件] {fname}".strip(), atts
    if mtype == "image":
        atts.append(Attachment(kind="image"))
        return "[图片]", atts
    if mtype == "revoke":
        return "[已撤回]", atts
    if mtype == "mixed":
        items = (rec.get("mixed") or {}).get("item") if isinstance(rec.get("mixed"), dict) else []
        parts: list[str] = []
        for sub in items or []:
            if not isinstance(sub, dict):
                continue
            sub_type = as_str(sub.get("type"))
            raw_c = sub.get("content")
            if isinstance(raw_c, str):
                try:
                    raw_c = json.loads(raw_c)
                except ValueError:
                    pass
            if sub_type == "text" and isinstance(raw_c, dict):
                parts.append(as_str(raw_c.get("content")))
            elif sub_type == "image":
                parts.append("[图片]")
        return " ".join(p for p in parts if p).strip() or "[图文消息]", atts
    return as_str(rec.get("content") or f"[{mtype}]"), atts


def parse_wecom_archive_bytes(raw: bytes, *, filename: str, tz: tzinfo) -> list[ParsedImport] | None:
    """尝试解析企业微信官方会话存档 JSON / JSONL；非企微存档结构返回 None 以便回退通用解析器。"""
    text = raw.decode("utf-8-sig", errors="replace").strip()
    if not text:
        return None
    records: list[dict[str, Any]] = []
    if text.startswith("[") or text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, list):
                records = [r for r in obj if isinstance(r, dict)]
            elif isinstance(obj, dict):
                if isinstance(obj.get("chatdata"), list):
                    records = [r for r in obj["chatdata"] if isinstance(r, dict)]
                elif isinstance(obj.get("messages"), list) and any("roomid" in m or "msgtime" in m for m in obj["messages"] if isinstance(m, dict)):
                    records = [r for r in obj["messages"] if isinstance(r, dict)]
                elif "msgid" in obj and ("msgtime" in obj or "msgtype" in obj):
                    records = [obj]
        except ValueError:
            # 尝试按 JSONL 解析
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                    if isinstance(item, dict):
                        records.append(item)
                except ValueError:
                    return None
    if not records:
        return None
    # 识别是否为企微会话存档结构（存在 msgid / msgtime / roomid / action 字段）
    if not any(("msgid" in r and ("msgtime" in r or "msgtype" in r)) or "roomid" in r for r in records):
        return None

    by_room: dict[str, tuple[str, list[RawMessage]]] = {}
    fallback_room = Path(filename).stem or "wecom_archive"
    for idx, rec in enumerate(records):
        if as_str(rec.get("action")) == "switch":
            continue
        room_id = as_str(rec.get("roomid") or rec.get("room_id") or rec.get("chat_id")) or fallback_room
        room_name = as_str(rec.get("roomname") or rec.get("room_name") or rec.get("group_name")) or room_id
        mid = as_str(rec.get("msgid") or rec.get("id")) or f"{room_id}-{idx}"
        sent_at = from_timestamp(rec.get("msgtime") or rec.get("time"), tz)
        if sent_at is None:
            continue
        mtype = as_str(rec.get("msgtype") or "text").lower()
        kind = _WECOM_KIND.get(mtype, MessageKind.OTHER)
        sender_id = as_str(rec.get("from") or rec.get("sender_id")) or None
        sender_name = as_str(rec.get("sender_name") or rec.get("from_name") or sender_id) or "未知成员"
        msg_text, atts = _wecom_text_and_atts(rec, mtype)
        msg = RawMessage(
            platform=Platform.WECOM,
            group_native_id=room_id,
            group_name=room_name,
            native_id=mid,
            sender_id=sender_id,
            sender_name=sender_name,
            sent_at=sent_at,
            kind=kind,
            text=msg_text,
            attachments=atts,
        )
        cur_name, cur_list = by_room.setdefault(room_id, (room_name, []))
        if cur_name == room_id and room_name != room_id:
            by_room[room_id] = (room_name, cur_list)
        cur_list.append(msg)

    out: list[ParsedImport] = []
    for rid, (rname, msgs) in by_room.items():
        msgs.sort(key=lambda m: (m.sent_at, m.native_id))
        out.append(ParsedImport(
            group=GroupInfo(platform=Platform.WECOM, native_id=rid, name=rname),
            messages=msgs,
            format="wecom_archive_json",
        ))
    return out or None


class WeComArchiveCollector(Collector):
    """企业微信合规归档导入采集器（只读本地合规导出目录）。"""

    key = "wecom.archive_import"
    label = "企业微信合规归档导入"
    platforms = (Platform.WECOM,)
    supports_realtime = False

    def __init__(self, ctx: CollectorContext) -> None:
        super().__init__(ctx)
        s = ctx.settings or {}
        raw_dir = as_str(s.get("archive_dir"))
        if raw_dir:
            self.archive_dir = Path(os.path.expandvars(os.path.expanduser(raw_dir)))
        else:
            self.archive_dir = Path(ctx.data_dir) / "inbox" / "wecom"
        self.corp_id = as_str(s.get("corp_id"))
        self.tz_obj = get_tz(ctx.tz) if ctx.tz else local_tz()

    @classmethod
    def config_schema(cls) -> list[ConfigField]:
        return [
            ConfigField(key="archive_dir", label="企微合规归档目录", placeholder="留空默认读取 data/inbox/wecom/",
                        help="存放企业微信合规会话存档 JSON/JSONL 或标准导出文件的本地目录（只读）"),
            ConfigField(key="corp_id", label="企业 ID（可选）", placeholder="用于标注来源归属"),
            ConfigField(key="archive_token", label="归档校验 Token（可选）", type="secret",
                        help="可选：本地归档清单校验令牌，仅存入 secrets.yaml"),
        ]

    def _files(self) -> list[Path]:
        if not self.archive_dir.is_dir():
            return []
        return [
            p for p in sorted(self.archive_dir.iterdir())
            if p.is_file() and not p.name.startswith((".", "~$")) and p.suffix.lower() in ARCHIVE_SUFFIXES
        ]

    def _parse_file(self, path: Path) -> list[ParsedImport]:
        raw = path.read_bytes()
        if path.suffix.lower() in (".json", ".jsonl"):
            parsed = parse_wecom_archive_bytes(raw, filename=path.name, tz=self.tz_obj)
            if parsed:
                return parsed
        return parse_export_all(raw, filename=path.name, platform=Platform.WECOM, group_name=None, tz=self.ctx.tz)

    async def health(self) -> HealthStatus:
        def check() -> int:
            self.archive_dir.mkdir(parents=True, exist_ok=True)
            return len(self._files())

        try:
            count = await asyncio.to_thread(check)
        except OSError as exc:
            return HealthStatus(ok=False, state=Health.DOWN, detail=f"无法访问企微归档目录：{exc}",
                                hint=f"检查目录权限：{self.archive_dir}")
        detail = f"企微合规归档目录就绪（共 {count} 个归档文件）" if count else "企微合规归档目录为空"
        return HealthStatus(
            ok=True, state=Health.OK, detail=detail,
            hint=None if count else f"把合规导出的 JSON / JSONL / CSV 文件放入 {self.archive_dir}",
            data={"archive_dir": str(self.archive_dir), "files": count, "corp_id": self.corp_id or None},
        )

    async def list_groups(self) -> list[GroupInfo]:
        def scan() -> list[GroupInfo]:
            found: dict[str, GroupInfo] = {}
            for p in self._files():
                try:
                    results = self._parse_file(p)
                except (ImportFormatError, OSError, ValueError):
                    continue
                for r in results:
                    found.setdefault(r.group.native_id, r.group)
            return list(found.values())

        return await asyncio.to_thread(scan)

    async def fetch_messages(self, group: GroupInfo, since: datetime, until: datetime, *,
                             cursor: str | None = None, limit: int = 5000) -> FetchResult:
        def fetch_sync() -> FetchResult:
            uniq: dict[str, RawMessage] = {}
            warnings: list[str] = []
            for p in self._files():
                try:
                    results = self._parse_file(p)
                except (ImportFormatError, OSError, ValueError) as exc:
                    warnings.append(f"{p.name} 解析失败：{exc}"[:160])
                    continue
                for r in results:
                    if r.group.native_id != group.native_id and r.group.name != group.name:
                        continue
                    for m in r.messages:
                        if since <= m.sent_at < until:
                            uniq[m.native_id] = m.model_copy(update={"group_native_id": group.native_id})
            msgs = sorted(uniq.values(), key=lambda m: (m.sent_at, m.native_id))
            complete = True
            if len(msgs) > limit:
                msgs, complete = msgs[-limit:], False
                warnings.append(f"超过单群上限 {limit} 条，只保留最近的 {limit} 条")
            return FetchResult(messages=msgs, complete=complete, warnings=warnings)

        return await asyncio.to_thread(fetch_sync)
