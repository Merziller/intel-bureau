"""QQ 推送：通过 OneBot 11 服务端用情报员小号发私聊或群消息。

- 私聊 ``send_private_msg``（user_id），群 ``send_group_msg``（group_id），消息用数组格式的 text 段，
  不会被当作 CQ 码解析。参数名按 OneBot 11 标准核实（对照过 NapCat 的 OB11PostSendMsgSchema）。
- 内容用 ``summary_text``（纯文本）；每段不超过 1500 字，段间隔 1.5 秒，最多 6 段；
  超出时在最后一段末尾提示"完整内容请在工作台查看"。
"""

from __future__ import annotations

import base64
import hashlib
from typing import Any

import httpx

from bureau.channels.base import Channel, split_text
from bureau.contracts import ConfigField, DeliveryResult, ReportPayload
from bureau.core.channel_service import (
    CONFIDENTIAL_BLOCK_MSG,
    delivery_cfg,
    is_confidential_report,
    resolve_channel_urls,
    safe_http_url,
    sanitize_no_loopback,
)
from bureau.core.reportfiles import basic_markdown_html
from bureau.integrations.onebot import DEFAULT_BASE_URL, OneBotClient, OneBotError
from bureau.integrations.push_common import DeliveryPlan, PartOutcome, SendError, deliver_parts, report_text

PART_CHARS = 1500
MAX_PARTS = 6
TAG_RESERVE = 8                  # "[6/6] " 的长度余量
MORE_NOTE = "……（完整内容请在工作台查看）"


def plan_qq_parts(text: str, dashboard_url: str | None = None) -> list[str]:
    """按 1500 字分段，最多 6 段；超出时截断并在最后一段提示去工作台查看（屏蔽回环死链）。"""
    body = PART_CHARS - TAG_RESERVE
    parts = split_text(text, body)
    if len(parts) <= MAX_PARTS:
        return parts
    safe_url = safe_http_url(dashboard_url)
    note = MORE_NOTE + (f"\n{safe_url}" if safe_url else "")
    parts = parts[:MAX_PARTS]
    last = parts[-1]
    if len(last) + len(note) + 1 > body:
        last = last[: body - len(note) - 1].rstrip()
    parts[-1] = f"{last}\n{note}"
    return parts


def _brief_3lines(report: ReportPayload, urls: dict[str, str | None], *, hide_loopback: bool) -> str:
    """极简 3 行文字摘要（0 回环死链，防 QQ 吞链封小号）。"""
    line1 = (report.title or "情报局 · 每日风向标").strip()
    articles = list(getattr(report, "articles", None) or [])
    resources = list(getattr(report, "resources", None) or [])
    netdisk_n = sum(1 for r in resources if getattr(r, "kind", None) == "netdisk")
    other_n = len(resources) - netdisk_n
    if articles or resources:
        line2 = f"今日专题 {len(articles)} 篇 · 网盘 {netdisk_n} 套 · 精选外链 {other_n} 条（长按长图可提取链接与口令）"
    else:
        raw = sanitize_no_loopback(report.summary_text or report.summary_md or "", hide_loopback=hide_loopback)
        first = next((ln.strip() for ln in raw.splitlines() if ln.strip() and ln.strip() != line1), "")
        line2 = (first[:80] + "…") if len(first) > 80 else (first or "今日简报已生成，请查看上方长图卡片")
    best = urls.get("best_url")
    line3 = f"云文档直达：{best}" if best else "完整归档已保存至本机工作台"
    return "\n".join((line1, line2, line3))


class QQOneBotChannel(Channel):
    kind = "qq_onebot"
    label = "QQ（OneBot 11）"
    platform_label = "QQ"
    transport: httpx.AsyncBaseTransport | None = None
    retry_base_delay = 1.0
    part_interval = 1.5

    @classmethod
    def config_schema(cls) -> list[ConfigField]:
        return [
            ConfigField(key="base_url", label="OneBot HTTP 地址", type="url", default=DEFAULT_BASE_URL,
                        help="与 QQ 采集器相同的 OneBot 11 服务端地址"),
            ConfigField(key="token", label="Token", type="secret", help="OneBot 11 服务端的 token"),
            ConfigField(key="target_type", label="发送到", type="select", default="private",
                        options=[{"value": "private", "label": "私聊（推荐：小号私聊主号）"},
                                 {"value": "group", "label": "群聊"}]),
            ConfigField(key="target_id", label="QQ 号 / 群号", required=True,
                        help="私聊填主号 QQ 号（需先和小号互为好友），群聊填群号"),
            ConfigField(key="qq_style", label="推送形态", type="select", default="image_brief",
                        options=[{"value": "image_brief", "label": "高清竖版长图 + 3 行摘要（推荐，防吞链防封号）"},
                                 {"value": "html_file", "label": "离线手机网页文件（report-mobile.html）"},
                                 {"value": "compact_text", "label": "精简纯文字（零本机死链）"}]),
        ]

    def validate(self) -> list[str]:
        errors = super().validate()
        tid = str(self.ctx.settings.get("target_id") or "").strip()
        if tid and not tid.isdigit():
            errors.append("QQ 号 / 群号只能是数字")
        return errors

    def _qq_style(self) -> str:
        raw = str(delivery_cfg(self.ctx, "qq_style", "image_brief") or "image_brief").strip().lower()
        return raw if raw in ("image_brief", "html_file", "compact_text") else "image_brief"

    def _onebot_err(self, exc: OneBotError, group: bool) -> SendError:
        hint = exc.hint or ("确认小号和接收方互为好友" if not group else "确认小号在该群里且没有被禁言")
        return SendError(f"{exc.message}（{hint}）", retryable=exc.retryable, code=exc.retcode)

    async def _send_segments(self, client: OneBotClient, target: str, group: bool,
                             segments: list[dict[str, Any]]) -> PartOutcome:
        action = "send_group_msg" if group else "send_private_msg"
        key = "group_id" if group else "user_id"
        try:
            data = await client.call(action, timeout=30.0, **{key: target, "message": segments})
        except OneBotError as exc:
            raise self._onebot_err(exc, group) from None
        mid = (data or {}).get("message_id") if isinstance(data, dict) else None
        return PartOutcome(external_id=str(mid) if mid is not None else None)

    async def _send_image_brief(self, client: OneBotClient, target: str, group: bool, report: ReportPayload,
                                urls: dict[str, str | None], *, max_netdisk: int,
                                hide_loopback: bool) -> DeliveryResult | None:
        try:
            from bureau.pipeline.mobile_card_image import render_mobile_card_pngs

            pngs = render_mobile_card_pngs(report, width=1080, max_pages=3, max_netdisk=max_netdisk, max_links=6)
        except ImportError:
            return None
        except Exception as exc:                                      # noqa: BLE001
            self.ctx.logger.warning("[%s] 生成 QQ 手机长图失败，降级精简文字：%s", self.ctx.channel_id, exc)
            return None
        if not pngs:
            return None
        brief = _brief_3lines(report, urls, hide_loopback=hide_loopback)
        seg_batches: list[list[dict[str, Any]]] = []
        fp_parts: list[str] = []
        for idx, png in enumerate(pngs):
            b64 = base64.b64encode(png).decode("ascii")
            segs: list[dict[str, Any]] = [{"type": "image", "data": {"file": f"base64://{b64}"}}]
            if idx == len(pngs) - 1:
                segs.append({"type": "text", "data": {"text": brief}})
            seg_batches.append(segs)
            fp_parts.append(f"img:{idx}:{hashlib.sha256(png).hexdigest()[:16]}:{len(brief)}")

        async def send_one(i: int, _fp: str) -> PartOutcome:
            return await self._send_segments(client, target, group, seg_batches[i])

        return await deliver_parts(DeliveryPlan(self, report, fp_parts, unit="张长图", interval=self.part_interval),
                                   send_one)

    async def _send_html_file(self, client: OneBotClient, target: str, group: bool, report: ReportPayload,
                              urls: dict[str, str | None], *, hide_loopback: bool) -> DeliveryResult:
        max_kb = max(64, int(delivery_cfg(self.ctx, "mobile_html.max_size_kb", 1536) or 1536))
        try:
            from bureau.pipeline.mobile_html import render_mobile_html

            html_str = render_mobile_html(report, max_size_kb=max_kb)
        except ImportError:
            html_str = basic_markdown_html(report.full_md or report.summary_md, report.title)
        html_str = sanitize_no_loopback(html_str, hide_loopback=hide_loopback)
        raw_bytes = html_str.encode("utf-8")
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        file_uri = f"base64://{b64}"
        filename = "report-mobile.html"
        brief = _brief_3lines(report, urls, hide_loopback=hide_loopback)
        fp_parts = [f"html:{hashlib.sha256(raw_bytes).hexdigest()[:16]}", f"brief:{brief}"]

        async def send_one(i: int, _fp: str) -> PartOutcome:
            if i == 0:
                action = "upload_group_file" if group else "upload_private_file"
                key = "group_id" if group else "user_id"
                try:
                    data = await client.call(action, timeout=30.0, **{key: target, "file": file_uri, "name": filename})
                    fid = (data or {}).get("file_id") if isinstance(data, dict) else None
                    return PartOutcome(external_id=str(fid) if fid is not None else None)
                except OneBotError as exc:
                    if exc.http_status == 404 or exc.retcode == 1404:
                        return await self._send_segments(
                            client, target, group,
                            [{"type": "file", "data": {"file": file_uri, "name": filename}}],
                        )
                    raise self._onebot_err(exc, group) from None
            return await self._send_segments(client, target, group, [{"type": "text", "data": {"text": brief}}])

        return await deliver_parts(DeliveryPlan(self, report, fp_parts, unit="条消息", interval=self.part_interval),
                                   send_one)

    async def send(self, report: ReportPayload) -> DeliveryResult:
        if is_confidential_report(report):
            return self.result(False, CONFIDENTIAL_BLOCK_MSG)
        errors = self.validate()
        if errors:
            return self.result(False, "；".join(errors))
        s = self.ctx.settings
        client = OneBotClient(str(s.get("base_url") or DEFAULT_BASE_URL),
                              str(self.ctx.secrets.get("token") or "") or None, transport=self.transport)
        target = str(s["target_id"]).strip()
        group = str(s.get("target_type") or "private") == "group"
        urls = resolve_channel_urls(self.ctx, report)
        hide_loopback = bool(delivery_cfg(self.ctx, "hide_loopback_links", True))
        max_netdisk = max(1, min(30, int(delivery_cfg(self.ctx, "embed_top_netdisk", 10) or 10)))
        style = self._qq_style()

        if style == "image_brief":
            img_res = await self._send_image_brief(
                client, target, group, report, urls, max_netdisk=max_netdisk, hide_loopback=hide_loopback,
            )
            if img_res is not None:
                return img_res
        elif style == "html_file":
            return await self._send_html_file(client, target, group, report, urls, hide_loopback=hide_loopback)

        text = sanitize_no_loopback(report_text(report), hide_loopback=hide_loopback)
        if report.title and not text.startswith(report.title):
            text = f"{report.title}\n\n{text}"
        if urls["best_url"] and urls["best_url"] not in text:
            text = text.rstrip() + f"\n\n直达链接：{urls['best_url']}"
        parts = plan_qq_parts(text, urls["best_url"])
        total = len(parts)

        async def send_one(i: int, body: str) -> PartOutcome:
            msg = body if total == 1 else f"[{i + 1}/{total}] {body}"
            try:
                data = await (client.send_group_msg(target, msg) if group else client.send_private_msg(target, msg))
            except OneBotError as exc:
                raise self._onebot_err(exc, group) from None
            mid = (data or {}).get("message_id") if isinstance(data, dict) else None
            return PartOutcome(external_id=str(mid) if mid is not None else None)

        return await deliver_parts(DeliveryPlan(self, report, parts, unit="条消息", interval=self.part_interval),
                                   send_one)