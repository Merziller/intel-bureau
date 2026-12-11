"""公开群聊「每日求资源 Top 10 缺货热词榜」旁路分析引擎（100% 开源中性，零私有词/零硬编码群号）。

职责与红线：
1. 严格执行涉密四闸物理隔离：SQL 硬锁 `m.confidential = 0 AND g.confidential = 0 AND g.is_demo = 0 AND g.whitelisted = 1`。
2. 独立于 `netdisk_feed.py`（发链供给流）与重型 AI 日报 `planner.py`，直接旁路扫描 `messages` 原始表：
   - 抽取群友显式「求/找/有没有/谁有/想要/蹲一个 + 作品或资料名」；
   - 解析 `reply_to`、内联 `[CQ:reply,id=...]` 与 `quote_text`，将引用回复中的 `+1 / 同求 / 蹲 / 也想要 / 求一份`
     热度准确累加回原需求条目（按发帖人去重防单人刷屏）。
3. 可选只读比对《外部网盘工作台》（`connectors.pan_workbench`）公开资料库 `/api/library`，标注 `missing`（缺货待备）
   或 `in_stock`（库内已有）；工作台未开启或离线时优雅降级 `unknown`，绝不阻断统计。
"""

from __future__ import annotations

import ipaddress
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from bureau.connectors.pan_workbench import (
    ConnectorError,
    _assert_connector_dns_safe,
    validate_connector_base_url,
)
from bureau.core.textutil import desensitize
from bureau.core.timeutil import iso

MAX_SCAN_ROWS = 20000

_PII_KINDS = ["phone", "email", "idcard", "bankcard", "wechat_id"]

_CQ_REPLY_RE = re.compile(r"\[CQ:reply,[^\]]*?\bid=([^,\]]+)", re.IGNORECASE)
_CQ_TAG_RE = re.compile(r"\[CQ:[^\]]+\]")
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]{0,60}>")
_AT_PREFIX_RE = re.compile(r"@[^\s，,。！？!?：:]{1,28}[ \t]*")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_BOOK_TITLE_RE = re.compile(r"《([^《》\r\n]{2,36})》")

_SHARE_CARD_PREFIX_RE = re.compile(r"^\[(?:链接|小程序|公众号|视频号|转发|聊天记录|卡片)\]")

_REQUEST_INTENT_RE = re.compile(
    r"(?:(?<![需追要征请谋力探恳寻])跪?求(?!问|教|助|指教|指点|解答)(?:一份|一个|个|分享|资源|链接|补档?|补链)?|"
    r"谁有|有没有人有|有没有|有没(?!有)|哪位(?:大佬|老哥|兄弟|朋友)?有|"
    r"想找|找一下|帮忙?找|想要|来一份|求分享|蹲一个|蹲个|能发一下|发一下|求发)",
    re.IGNORECASE,
)

_REQUEST_CAPTURE_RE = re.compile(
    r"(?:(?<![需追要征请谋力探恳寻])跪?求(?!问|教|助|指教|指点|解答)(?:一份|一个|个|分享|补档?|补链)?|"
    r"谁有|有没有人有|有没有|有没(?!有)|哪位(?:大佬|老哥|兄弟|朋友)?有|"
    r"帮忙?找一下?|想找|找一下|想要|来一份|求分享|蹲一个|蹲个|求发)"
    r"[ \t:：,，]*(?:一下|一份|一个|个|点|些)?[ \t:：,，]*([^\r\n，,。！？!?;；|｜<>]{2,42})",
    re.IGNORECASE,
)

_ECHO_BOOST_RE = re.compile(
    r"^(?:\+\s*1|1+|同求(?:一份|一个)?|同问|同蹲|同上|蹲(?:一个|个|一下)?|求(?:一份|一个|同款|带|发|拉)?|"
    r"我也(?:想要|要|求|蹲)|也(?:想要|求|蹲)|我也要|带我一个|一起求|顶(?:一下)?|插眼|留名|mark|me\s*too)"
    r"[!！。.~～\s😊🙏👍]*$",
    re.IGNORECASE,
)

_LEADING_FILLERS_RE = re.compile(
    r"^(?:一下|一份|一个|个|大佬们?|群主|管理|管理员|版主|大家|各位|兄弟们?|老哥们?|朋友|请问|问一下|问下|麻烦|帮我|帮忙|"
    r"关于|有关|最新的?|完整的?|全套的?|高清的?|免费的?|那个|这个|有没有|谁有|想要|求)+\s*",
    re.IGNORECASE,
)

_TRAILING_FILLERS_RE = re.compile(
    r"(?:\s*(?:的?(?:网盘|云盘|夸克|百度|迅雷|阿里|UC|移动)?(?:资源|资料|链接|分享|地址|提取码|口令|压缩包|安装包|合集|全集|打包|网盘|云盘)?|"
    r"吗|嘛|么|呀|啊|呢|吧|哈|哦|噢|谢谢(?:大佬|群主)?|感谢(?:大佬|群主)?|大佬|老哥|兄弟|在线等|急|挺急的|"
    r"可以吗|行吗|有吗|有没有|发一下|发我|私我|私发|分享一下|求分享|谢谢啦|拜托了?))+$",
    re.IGNORECASE,
)

_STOP_TOPICS: frozenset[str] = frozenset({
    "资源", "资料", "链接", "网盘", "云盘", "文件", "合集", "全集", "教程", "视频", "软件", "工具",
    "夸克", "百度", "迅雷", "阿里", "移动", "uc", "群", "群号", "一下", "一份", "一个", "东西", "内容",
    "这个", "那个", "什么", "大佬", "群主", "谢谢", "感谢", "帮忙", "帮我", "分享", "提取码", "口令",
    "最新", "完整", "免费", "高清", "电子书", "文档", "课程", "安装包", "网站", "地址", "软件吗",
    "skill", "skills", "api", "token", "空", "时间", "经验", "建议", "办法", "方法", "问题", "意思",
    "有用", "效果", "作用", "用处", "帮助", "区别", "差异", "冲突", "风险", "原因", "道理", "机会",
})

_CONVERSATIONAL_PREFIX_RE = re.compile(
    r"^(?:人[接做用试懂知会看说买卖招收能要问聊搞弄]|过(?:这|那|一|吗|的)?|哪(?:里|儿|个|做|家|种)?|"
    r"觉得|遇到|发现|懂|会|知道|听过|看过|用过|试过|经历|必要|可能|意思|问题|情况|大佬知道|"
    r"是不是|能不能|怎么|为啥|为何|空帮|空看|空聊|设置|配置|开启|关闭|打开|取消)",
    re.IGNORECASE,
)

_QUESTION_FRAGMENT_RE = re.compile(
    r"(?:[?？<>]|怎么(?:做的|办|弄|搞|解决)|为什么|为啥|我也想要)",
    re.IGNORECASE,
)


def _strip_noise(raw: str) -> str:
    txt = _CQ_TAG_RE.sub(" ", str(raw or ""))
    txt = _HTML_TAG_RE.sub(" ", txt)
    txt = _URL_RE.sub(" ", txt)
    txt = _AT_PREFIX_RE.sub(" ", txt)
    txt = txt.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.split("\n")]
    return "\n".join(ln for ln in lines if ln).strip()


def extract_cq_reply_id(raw: str) -> str | None:
    m = _CQ_REPLY_RE.search(str(raw or ""))
    return m.group(1).strip() if m else None


def is_demand_echo(raw: str) -> bool:
    cleaned = _strip_noise(raw)
    if not cleaned or len(cleaned) > 28:
        return False
    return bool(_ECHO_BOOST_RE.match(cleaned))


def _clean_candidate(raw: str) -> str:
    s = str(raw or "").strip()
    s = s.strip("《》「」『』【】[]()（）\"'“”‘’·•-_—~～:：,，.。!！?？ ")
    # 剥离多轮首尾礼貌/修饰废词
    for _ in range(3):
        prev = s
        s = _LEADING_FILLERS_RE.sub("", s).strip(" :：,，.。!！?？-_—")
        s = _TRAILING_FILLERS_RE.sub("", s).strip(" :：,，.。!！?？-_—")
        if s == prev:
            break
    s = re.sub(r"[ \t]+", " ", s).strip()
    if len(s) < 2 or len(s) > 36:
        return ""
    # 超过 2 个空格的通常是多句拼接闲聊，不是单个资源/作品词条
    if s.count(" ") > 2:
        return ""
    if _QUESTION_FRAGMENT_RE.search(s) or _CONVERSATIONAL_PREFIX_RE.search(s):
        return ""
    low = s.lower()
    if low in _STOP_TOPICS:
        return ""
    if re.fullmatch(r"[\d\W_]+", s):
        return ""
    return s


def normalize_topic_key(topic: str) -> str:
    s = re.sub(r"[\s\-_·•—–:：/\\|]+", "", str(topic or "").strip().lower())
    return s


def extract_demand_topics(raw: str) -> list[str]:
    """从单条消息中提取群友显式求取的资源/作品词条（零 LLM、确定性规则）。"""
    cleaned = _strip_noise(raw)
    if not cleaned or len(cleaned) < 3:
        return []
    if _SHARE_CARD_PREFIX_RE.match(cleaned):
        return []
    if not _REQUEST_INTENT_RE.search(cleaned):
        return []

    found: list[str] = []
    seen: set[str] = set()

    def _add(cand: str) -> None:
        c = _clean_candidate(cand)
        if not c:
            return
        k = normalize_topic_key(c)
        if not k or k in seen:
            return
        seen.add(k)
        found.append(c)

    # 1. 优先提取书名号内明确片名/书名/课程名
    for m in _BOOK_TITLE_RE.finditer(cleaned):
        _add(m.group(1))

    # 2. 兜底提取「求 / 有没有 / 谁有 + 宾语」短语（跳过长篇转发公告/营销长文或原始 HTML 代码片段）
    if not found and len(cleaned) <= 140 and not _HTML_TAG_RE.search(str(raw or "")):
        for m in _REQUEST_CAPTURE_RE.finditer(cleaned):
            seg = m.group(1)
            # 若同一句里用顿号/斜杠列了 2~3 个目标，拆开分别统计
            parts = re.split(r"[、/和与及]", seg) if len(seg) <= 36 else [seg]
            for part in parts[:3]:
                _add(part)

    return found


@dataclass
class _TopicBucket:
    key: str
    display_counter: Counter[str] = field(default_factory=Counter)
    direct_mentions: int = 0
    reply_boosts: int = 0
    requesters: set[str] = field(default_factory=set)
    direct_requesters: set[str] = field(default_factory=set)
    reply_requesters: set[str] = field(default_factory=set)
    groups: Counter[str] = field(default_factory=Counter)
    samples: list[dict[str, Any]] = field(default_factory=list)
    first_ts: int = 0
    last_ts: int = 0

    def touch(self, display: str, ts: int, group_label: str, requester: str, *, count_hit: bool = True) -> None:
        if count_hit and display:
            self.display_counter[display] += 1
        if requester:
            self.requesters.add(requester)
        if count_hit and group_label:
            self.groups[group_label] += 1
        if ts:
            if not self.first_ts or ts < self.first_ts:
                self.first_ts = ts
            if ts > self.last_ts:
                self.last_ts = ts

    def best_title(self) -> str:
        if not self.display_counter:
            return self.key
        return self.display_counter.most_common(1)[0][0]

    def heat_score(self) -> int:
        # 人数权重更高（防单人刷屏）+ 按人去重后的直提人数 + 按人去重后的引用跟帖 +1 人数
        return len(self.requesters) * 2 + self.direct_mentions + self.reply_boosts


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").strip().lower()
    except Exception:
        return False
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _extract_library_terms(row: Any) -> tuple[str, list[str]]:
    """从资料库条目（字符串或 /api/library 字典）提取主标题及可匹配的 aliases / subItems 词条。"""
    if isinstance(row, str):
        t = row.strip()
        return (t, [t]) if t else ("", [])
    if not isinstance(row, dict):
        return "", []

    title = str(row.get("title") or "").strip()
    terms: list[str] = []
    seen: set[str] = set()

    def _push(val: Any) -> None:
        s = str(val or "").strip()
        if not s:
            return
        k = normalize_topic_key(s)
        if k and k not in seen:
            seen.add(k)
            terms.append(s)

    if title:
        _push(title)

    raw_aliases = row.get("aliases")
    if isinstance(raw_aliases, str):
        for part in re.split(r"[,，;\n|]+", raw_aliases):
            _push(part)
    elif isinstance(raw_aliases, (list, tuple, set)):
        for a in raw_aliases:
            _push(a)

    raw_subs = row.get("subItems")
    if raw_subs is None:
        raw_subs = row.get("sub_items")
    if isinstance(raw_subs, (list, tuple)):
        for sub in raw_subs:
            if isinstance(sub, str):
                _push(sub)
            elif isinstance(sub, dict):
                for field_name in ("title", "name", "label", "text"):
                    if sub.get(field_name):
                        _push(sub.get(field_name))
                        break

    display = title or (terms[0] if terms else "")
    return display, terms


def _fetch_pan_library_titles(app: Any, *, timeout_sec: float = 3.0) -> tuple[bool, list[dict[str, Any]]]:
    """可选只读查询外部网盘工作台公开资料库条目（含 title/aliases/subItems），执行 SSRF 校验；不可达时静默降级。"""
    cm = getattr(app, "config", None)
    if cm is None or not hasattr(cm, "get"):
        return False, []
    block = cm.get("connectors.pan_workbench", {}) or {}
    if not isinstance(block, dict):
        return False, []
    enabled = bool(block.get("enabled", False))
    raw_base_url = str(block.get("base_url") or "").strip().rstrip("/")
    if not enabled or not raw_base_url:
        return False, []

    try:
        base_url = validate_connector_base_url(raw_base_url)
        _assert_connector_dns_safe(base_url)
    except ConnectorError:
        return False, []

    headers: dict[str, str] = {"Accept": "application/json"}
    if hasattr(cm, "secret"):
        try:
            tok = str(
                cm.secret("connectors.pan_workbench.pan_access_token")
                or cm.secret("connectors.pan_workbench.access_token")
                or ""
            ).strip()
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
                headers["X-Pan-Token"] = tok
        except Exception:
            pass

    try:
        with httpx.Client(
            timeout=timeout_sec,
            trust_env=not _is_loopback_url(base_url),
            follow_redirects=False,
        ) as client:
            resp = client.get(f"{base_url}/api/library", params={"limit": 200}, headers=headers)
            if resp.status_code != 200:
                return False, []
            payload = resp.json()
    except Exception:
        return False, []

    rows = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return False, []

    entries: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        display, terms = _extract_library_terms(row)
        if display and terms:
            entries.append({
                "title": display,
                "aliases": row.get("aliases") or [],
                "subItems": row.get("subItems") if row.get("subItems") is not None else (row.get("sub_items") or []),
            })
    return True, entries


def _match_stock_status(
    topic: str,
    pan_checked: bool,
    library_titles: list[str | dict[str, Any]],
) -> tuple[str, list[str]]:
    if not pan_checked:
        return "unknown", []
    key = normalize_topic_key(topic)
    if not key:
        return "missing", []
    matched: list[str] = []
    seen_labels: set[str] = set()
    for entry in library_titles:
        display, terms = _extract_library_terms(entry)
        if not display or not terms:
            continue
        hit_term: str | None = None
        for term in terms:
            nt = normalize_topic_key(term)
            if not nt:
                continue
            if key in nt or (len(nt) >= 4 and nt in key):
                hit_term = term
                break
        if hit_term is not None:
            label = display if normalize_topic_key(hit_term) == normalize_topic_key(display) else f"{display}（{hit_term}）"
            if label not in seen_labels:
                seen_labels.add(label)
                matched.append(label)
                if len(matched) >= 3:
                    break
    return ("in_stock", matched) if matched else ("missing", [])


def query_demand_radar(
    app: Any,
    *,
    hours: int = 24,
    limit: int = 10,
    platform: str = "qq",
    group_keys: list[str] | None = None,
    check_stock: bool = True,
    pan_library_titles: list[str | dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """查询公开白名单群的「求资源 Top N 缺货热词榜」。

    硬性安全红线：始终锁定 `m.confidential = 0 AND g.confidential = 0 AND g.is_demo = 0 AND g.whitelisted = 1`。
    """
    win_hours = max(1, min(int(hours or 24), 744))
    lim = max(1, min(int(limit or 10), 50))
    plat = (platform or "qq").strip().lower()

    now_ts = int(time.time())
    since_ts = now_ts - win_hours * 3600
    # 向前多看 24h 以便解析「今天引用回复昨天那条求资源消息」的父消息
    parent_lookback_ts = since_ts - 24 * 3600

    where = [
        "m.confidential = 0",
        "g.confidential = 0",
        "g.is_demo = 0",
        "g.whitelisted = 1",
        "m.ts >= ?",
    ]
    params: list[Any] = [parent_lookback_ts]

    if plat and plat != "all":
        where.append("m.platform = ?")
        params.append(plat)

    clean_gkeys = [str(k).strip() for k in (group_keys or []) if str(k).strip()]
    if clean_gkeys:
        ph = ",".join("?" for _ in clean_gkeys)
        where.append(f"m.group_key IN ({ph})")
        params.extend(clean_gkeys)

    # 先倒序取最新 MAX_SCAN_ROWS（+1 用于精确判定是否发生截断），再按时间正序还原，防止大群截断丢掉最新消息
    scan_limit = max(1, int(MAX_SCAN_ROWS))
    sql = f"""
        SELECT * FROM (
            SELECT m.id, m.group_key, m.platform, m.native_id, m.sender_id, m.sender_name,
                   m.sent_at, m.ts, m.text, m.reply_to, m.quote_text,
                   g.name AS group_name, g.alias AS group_alias, g.tags AS group_tags
            FROM messages m
            JOIN groups g ON g.key = m.group_key
            WHERE {' AND '.join(where)}
            ORDER BY m.ts DESC, m.id DESC
            LIMIT ?
        ) sub
        ORDER BY ts ASC, id ASC
    """

    rows = app.db.query(sql, [*params, scan_limit + 1])
    truncated = len(rows) > scan_limit
    if truncated:
        rows = rows[-scan_limit:]

    # 建立 (group_key, native_id) -> 需求词条索引（覆盖前 24h 历史父消息）
    parent_topics: dict[tuple[str, str], list[str]] = {}
    for r in rows:
        topics = extract_demand_topics(r.get("text") or "")
        if topics and r.get("native_id"):
            parent_topics[(str(r["group_key"]), str(r["native_id"]))] = topics

    buckets: dict[str, _TopicBucket] = {}
    scanned_in_window = 0
    request_msgs_in_window = 0
    reply_boost_msgs = 0

    for r in rows:
        ts = int(r.get("ts") or 0)
        if ts < since_ts:
            continue
        scanned_in_window += 1

        gkey = str(r.get("group_key") or "")
        glabel = str(r.get("group_alias") or r.get("group_name") or gkey).strip()
        raw_sender = str(r.get("sender_id") or r.get("sender_name") or f"anon_{r.get('id')}").strip()
        requester_id = f"{gkey}:{raw_sender}"
        raw_text = str(r.get("text") or "")

        direct_topics = extract_demand_topics(raw_text)
        if direct_topics:
            request_msgs_in_window += 1
            safe_snippet, _ = desensitize(_strip_noise(raw_text)[:120], _PII_KINDS)
            for topic in direct_topics:
                tkey = normalize_topic_key(topic)
                b = buckets.setdefault(tkey, _TopicBucket(key=tkey))
                is_new_direct = requester_id not in b.direct_requesters
                if is_new_direct:
                    b.direct_requesters.add(requester_id)
                    b.direct_mentions = len(b.direct_requesters)
                b.touch(topic, ts, glabel, requester_id, count_hit=is_new_direct)
                if is_new_direct and len(b.samples) < 3 and safe_snippet:
                    b.samples.append({
                        "group": glabel,
                        "sent_at": str(r.get("sent_at") or ""),
                        "text": safe_snippet,
                        "kind": "request",
                    })
            continue

        # 阶段 2：识别「+1 / 同求 / 蹲一个」引用跟帖，把热度按 (topic_key, requester_id) 去重叠加回父需求
        if is_demand_echo(raw_text):
            ref_id = str(r.get("reply_to") or "").strip() or (extract_cq_reply_id(raw_text) or "")
            boosted_topics: list[str] = []
            if ref_id and (gkey, ref_id) in parent_topics:
                boosted_topics = parent_topics[(gkey, ref_id)]
            elif r.get("quote_text"):
                boosted_topics = extract_demand_topics(str(r.get("quote_text") or ""))

            if boosted_topics:
                any_new_boost = False
                for topic in boosted_topics:
                    tkey = normalize_topic_key(topic)
                    b = buckets.setdefault(tkey, _TopicBucket(key=tkey))
                    is_new_reply = requester_id not in b.reply_requesters
                    if is_new_reply:
                        b.reply_requesters.add(requester_id)
                        b.reply_boosts = len(b.reply_requesters)
                        any_new_boost = True
                    b.touch(topic, ts, glabel, requester_id, count_hit=is_new_reply)
                if any_new_boost:
                    reply_boost_msgs += 1

    # 阶段 3：可选只读比对外部网盘工作台公开资料库，标注是否缺货
    if pan_library_titles is not None:
        pan_checked = True
        lib_titles: list[str | dict[str, Any]] = list(pan_library_titles)
    elif check_stock:
        pan_checked, fetched = _fetch_pan_library_titles(app)
        lib_titles = list(fetched)
    else:
        pan_checked, lib_titles = False, []

    ranked: list[dict[str, Any]] = []
    for b in buckets.values():
        title = b.best_title()
        stock_status, matched_titles = _match_stock_status(title, pan_checked, lib_titles)
        ranked.append({
            "topic": title,
            "topic_key": b.key,
            "heat_score": b.heat_score(),
            "direct_mentions": b.direct_mentions,
            "reply_boosts": b.reply_boosts,
            "unique_requesters": len(b.requesters),
            "stock_status": stock_status,
            "matched_library_titles": matched_titles,
            "groups": [{"name": k, "count": v} for k, v in b.groups.most_common(5)],
            "samples": b.samples,
            "last_seen_ts": b.last_ts,
        })

    ranked.sort(
        key=lambda x: (
            x["heat_score"],
            x["unique_requesters"],
            1 if x["stock_status"] == "missing" else 0,
            x["last_seen_ts"],
        ),
        reverse=True,
    )

    top_items = ranked[:lim]
    missing_count = sum(1 for x in top_items if x["stock_status"] == "missing")
    return {
        "ok": True,
        "hours": win_hours,
        "platform": plat,
        "generated_at": iso(app.now(), app.tz),
        "truncated": truncated,
        "total_messages_scanned": scanned_in_window,
        "total_request_messages": request_msgs_in_window,
        "total_reply_boosts": reply_boost_msgs,
        "total_topics_found": len(ranked),
        "pan_stock_checked": pan_checked,
        "missing_in_top": missing_count,
        "items": top_items,
    }


def format_demand_radar_text(result: dict[str, Any]) -> str:
    """将缺货热词榜渲染为人类可读的精简中文简报（供 CLI 与定时简报使用）。"""
    items = result.get("items") or []
    hours = result.get("hours", 24)
    plat = result.get("platform", "qq")
    plat_label = "QQ 公开白名单群" if plat == "qq" else ("全部公开白名单群" if plat == "all" else f"{plat} 公开白名单群")
    trunc_note = "（已按最新扫描上限截断）" if result.get("truncated") else ""
    lines = [
        f"【求资源缺货热词榜 · 近 {hours} 小时 · {plat_label}】",
        f"扫描消息 {result.get('total_messages_scanned', 0)} 条 | 显式求资源 {result.get('total_request_messages', 0)} 条 | 引用 +1/同求加权 {result.get('total_reply_boosts', 0)} 次{trunc_note}",
    ]
    if not items:
        lines.append("当前时间窗内暂未命中有效求资源记录（如尚未启用 QQ 群只读采集，请先在「情报源 → QQ」接入并勾选白名单群）。")
        return "\n".join(lines)

    status_map = {"missing": "[缺货待备]", "in_stock": "[库内已有]", "unknown": "[未连库存]"}
    for idx, it in enumerate(items, start=1):
        st = status_map.get(str(it.get("stock_status")), "[未连库存]")
        grp = (it.get("groups") or [{}])[0].get("name", "")
        grp_tag = f" · 来源：{grp}" if grp else ""
        lines.append(
            f"{idx}. {st} {it['topic']} — 热度 {it['heat_score']}（{it['unique_requesters']} 人求 · 直提 {it['direct_mentions']} + 引用跟帖 {it['reply_boosts']}）{grp_tag}"
        )
    return "\n".join(lines)
