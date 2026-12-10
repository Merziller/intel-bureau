"""Stage 5.5 宏观总编聚类规划（Editorial Planner）。

核心设计：
1. 物理先分轨：所有入口强制校验 confidential_scope ∈ {0, 1}，严禁混轨聚类（违者抛 ConfidentialIsolationError）；
2. 本地确定性预压：将同轨候选簇压缩至 <= 80 个紧凑节点，单次 Prompt 严格 <= 6k tokens；
3. Editorial Planner（Pydantic 强校验）：
   - 动态收敛 K = clamp(round(sqrt(N) * 1.8), 6, 15) 个跨群宏观专题（涉密轨独立上限 confidential_max_features=8）；
   - 输出 macro_trends（3~4 条宏观风向速览）、features（双段式标题 + 2~4 个叙事 H2 大纲 + 一句话结论）、
     memo_cids（收口进文末固定 1 篇《今日社群实战排障与技巧备忘录》）、drop_cids（剔除识别码/口令/水聊/会议邀请）。
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from bureau.core.constants import RISK_ILLEGAL
from bureau.core.nlp import NLP_INSTANCE, overlap
from bureau.core.textutil import truncate
from bureau.core.timeutil import window_label
from bureau.llm.base import LLMError, parse_json_text
from bureau.llm.cache import LLMCache, cache_key
from bureau.llm.prompts import render_prompt
from bureau.llm.schemas import EditorialPlanOut, PLANNER_SCHEMA
from bureau.pipeline.models import Candidate, FailClosedAbort, RunContext

MAX_PRECOMPRESS_NODES = 80
MAX_PLANNER_PROMPT_CHARS = 11000   # 严格控制 <= 6k tokens
MEMO_TITLE = "今日社群实战排障与技巧备忘录"
MEMO_CATEGORY = "01 工具与资源"

# 噪声识别：纯识别码 / 纯口令 / 会议邀请 / 无实质单句水聊
_NOISE_MEETING_RE = re.compile(
    r"(?:腾讯会议|飞书会议|钉钉会议|zoom\.us|meeting\.tencent\.com|会议号|入会链接|邀请您参加.*会议|预定会议)",
    re.I,
)
_NOISE_CODE_RE = re.compile(
    r"^(?:[A-Za-z0-9_-]{4,24}|(?:识别码|口令|暗号|验证码|邀请码|打卡|签到)[：:\s]*[A-Za-z0-9\u4e00-\u9fff_-]{1,24})$"
)

# 备忘录 6 个实战子类
MEMO_SUBCATEGORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("工具配置与报错排查", ("报错", "错误", "失败", "配置", "安装", "环境", "端口", "代理", "超时", "冲突", "版本", "依赖", "修复", "排查")),
    ("提示词与出图调优", ("提示词", "prompt", "出图", "绘画", "模型", "生图", "风格", "参数", "种子", "lora", "分镜", "一致", "视频")),
    ("工作流与脚本技巧", ("脚本", "代码", "自动化", "工作流", "api", "python", "node", "mcp", "skill", "cli", "插件", "命令", "批量")),
    ("账号与合规避坑", ("封号", "风控", "限流", "违规", "避坑", "踩坑", "规则", "审核", "版权", "防封", "养号", "权限")),
    ("资源与效率技巧", ("网盘", "链接", "下载", "开源", "github", "工具", "模板", "快捷", "免费", "替代", "效率", "技巧")),
    ("其他实战问答", ()),
)


class ConfidentialIsolationError(RuntimeError):
    """公开轨（confidential=0）与涉密轨（confidential=1）发生混轨串扰时抛出的硬性安全异常。"""


@dataclass
class PlannedFeatureSpec:
    points: list[list[int]]
    title: str = ""
    category: str = ""
    outline: list[str] = field(default_factory=list)
    one_liner: str = ""
    is_memo: bool = False
    memo_groups: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


@dataclass
class TrackPlanResult:
    confidential_scope: int
    features: list[PlannedFeatureSpec] = field(default_factory=list)
    memo: PlannedFeatureSpec | None = None
    briefs: list[list[list[int]]] = field(default_factory=list)
    macro_trends: list[dict[str, Any]] = field(default_factory=list)
    dropped_count: int = 0
    precompressed_from: int = 0
    precompressed_to: int = 0
    source: str = "deterministic"


def assert_cluster_confidential_isolation(
    cluster: list[Candidate],
    *,
    expected_scope: int | None = None,
) -> int:
    """硬断言：单个聚类簇内严禁混入不同密级的候选（违者立即抛 ConfidentialIsolationError）。"""
    if not cluster:
        return int(expected_scope or 0)
    levels = {1 if int(getattr(c, "confidential", 0)) else 0 for c in cluster}
    if len(levels) != 1:
        raise ConfidentialIsolationError(
            f"涉密隔离断言失败：同一聚类簇混入了多个密级 {sorted(levels)}，已阻断合并"
        )
    level = next(iter(levels))
    if expected_scope is not None:
        exp = 1 if int(expected_scope) else 0
        if level != exp:
            raise ConfidentialIsolationError(
                f"涉密隔离断言失败：轨道作用域为 confidential={exp}，但收到 confidential={level} 的候选"
            )
    return level


def target_feature_count(n_clusters: int, *, min_k: int = 6, max_k: int = 15) -> int:
    """动态专题数公式：K = clamp(round(sqrt(N) * 1.8), min_k, max_k)。"""
    n = max(0, int(n_clusters))
    if n == 0:
        return 0
    hi = max(1, int(max_k))
    lo = min(max(1, int(min_k)), hi)
    if n <= lo:
        return n
    k = int(round(math.sqrt(n) * 1.8))
    return max(lo, min(hi, k))


def _cluster_cands(cands: list[Candidate], topic_pts: list[list[int]]) -> list[Candidate]:
    return [cands[i] for p in topic_pts for i in p]


def _is_special_cluster(cs: list[Candidate]) -> bool:
    return any(RISK_ILLEGAL in c.risk_flags or bool(getattr(c, "privacy", False)) for c in cs)


def _cluster_density_hint(cs: list[Candidate]) -> float:
    """面向预压与规划的候选簇信息密度粗分。"""
    steps_n = sum(len(c.steps) + len(c.sop_steps) for c in cs)
    prompts_n = sum(len(c.prompts) for c in cs)
    data_n = sum(len(c.data_points) for c in cs)
    tool_notes_n = sum(len(c.tool_notes) for c in cs)
    links_n = sum(len(c.links) for c in cs)
    ev_n = sum(len(c.evidence) for c in cs)
    groups_n = len({c.group_key for c in cs if c.group_key})
    parts_n = len({p for c in cs for p in c.participants if p})
    max_sum_len = max((len((c.summary or "").strip()) for c in cs), default=0)
    score = 0.0
    if steps_n >= 2:
        score += 3.0
    elif steps_n == 1:
        score += 1.2
    if prompts_n >= 1:
        score += 2.5
    if data_n >= 1:
        score += 2.0
    if tool_notes_n >= 1:
        score += 1.2
    if groups_n >= 2:
        score += 2.0
    if parts_n >= 2:
        score += 1.0
    if ev_n >= 2:
        score += 1.5
    if links_n >= 2:
        score += 1.2
    elif links_n == 1:
        score += 0.8
    if max_sum_len >= 60:
        score += 1.0
    return round(score, 2)


def is_noise_cluster(cs: list[Candidate]) -> bool:
    """识别应直接丢弃的纯识别码 / 纯口令 / 会议邀请 / 单句水聊簇。"""
    if not cs or _is_special_cluster(cs):
        return False
    if len(cs) >= 2:
        return False
    c = cs[0]
    if c.steps or c.sop_steps or c.prompts or c.data_points or c.tool_notes:
        return False
    joined = f"{c.title} {c.hook} {c.summary}".strip()
    ev_joined = " ".join(e.get("quote", "") for e in c.evidence).strip()
    full_txt = f"{joined} {ev_joined}".strip()
    if _NOISE_MEETING_RE.search(full_txt) and len(full_txt) < 180:
        return True
    if _NOISE_CODE_RE.match((c.title or "").strip()) and len(c.summary or "") < 40 and not c.links:
        return True
    # 极短单句水聊（既无链接也无步骤，正文不足 18 字且仅 1 人 1 证据）
    if not c.links and len(c.evidence) <= 1 and len(c.participants) <= 1 and len(joined) < 18:
        return True
    return False


def _node_tokens(cs: list[Candidate]) -> set[str]:
    toks: set[str] = set()
    for c in cs:
        toks |= NLP_INSTANCE.token_set(c.topic, c.title) | {t.lower() for t in c.tags} | {t.lower() for t in c.tools}
    return {t for t in toks if len(t) >= 2}


def precompress_clusters(
    cands: list[Candidate],
    topic_clusters: list[list[list[int]]],
    *,
    max_nodes: int = MAX_PRECOMPRESS_NODES,
    max_points: int = 20,
    confidential_scope: int = 0,
) -> list[list[list[int]]]:
    """本地确定性预压：保证每个簇满足涉密隔离硬断言，并将普通簇压至 <= max_nodes（80）。"""
    exp_scope = 1 if int(confidential_scope) else 0
    for pts in topic_clusters:
        assert_cluster_confidential_isolation(_cluster_cands(cands, pts), expected_scope=exp_scope)

    if len(topic_clusters) <= max_nodes:
        return [list(pts) for pts in topic_clusters]

    # 按信息密度降序，贪心二轮确定性预压（同大类 + 工具/核心词重叠 >= 0.25）
    enriched = []
    for pts in topic_clusters:
        cs = _cluster_cands(cands, pts)
        cat = Counter(c.category for c in cs).most_common(1)[0][0] if cs else ""
        enriched.append({
            "pts": [list(p) for p in pts],
            "tokens": _node_tokens(cs),
            "tools": {t.lower() for c in cs for t in c.tools if t},
            "cat": cat,
            "density": _cluster_density_hint(cs),
            "special": _is_special_cluster(cs),
        })
    enriched.sort(key=lambda x: (-x["density"], -len(x["pts"])))

    merged: list[dict[str, Any]] = []
    for item in enriched:
        if item["special"]:
            merged.append(item)
            continue
        best = None
        best_sim = 0.0
        for target in merged:
            if target["special"] or len(target["pts"]) + len(item["pts"]) > max_points:
                continue
            same_cat = bool(target["cat"] and target["cat"] == item["cat"])
            if not same_cat:
                continue
            shared_tools = target["tools"] & item["tools"]
            # 使用 Jaccard 避免 overlap(min 分母) 随 tokens 扩张引发黑洞滚雪球
            union_n = len(item["tokens"] | target["seed_tokens"])
            sim = (len(item["tokens"] & target["seed_tokens"]) / union_n) if union_n else 0.0
            if shared_tools:
                sim = max(sim, 0.5)
            if sim > best_sim:
                best, best_sim = target, sim
        if best is not None and best_sim >= 0.35:
            best["pts"].extend(item["pts"])
            best["tools"] |= item["tools"]
            best["density"] = max(best["density"], item["density"])
        else:
            item["seed_tokens"] = set(item["tokens"])
            merged.append(item)

    if len(merged) <= max_nodes:
        return [m["pts"] for m in merged]

    # 若仍超过 max_nodes：保留全部特殊簇与最高密度前 (max_nodes - special_n) 个簇，剩余低密度合并进同大类最末簇或丢弃超额
    specials = [m for m in merged if m["special"]]
    normals = sorted((m for m in merged if not m["special"]), key=lambda x: (-x["density"], -len(x["pts"])))
    keep_n = max(1, max_nodes - len(specials))
    kept = normals[:keep_n]
    overflow = normals[keep_n:]
    by_cat: dict[str, dict[str, Any]] = {}
    for k in reversed(kept):
        if k["cat"]:
            by_cat.setdefault(k["cat"], k)
    for ov in overflow:
        dst = by_cat.get(ov["cat"]) or kept[-1]
        if len(dst["pts"]) + len(ov["pts"]) <= max_points:
            dst["pts"].extend(ov["pts"])
    return [m["pts"] for m in specials] + [m["pts"] for m in kept]


def _build_node_summary(cid: str, cs: list[Candidate], rc: RunContext) -> dict[str, Any]:
    rep = max(cs, key=lambda c: c.scores.get("credibility", 0) + 0.5 * len(c.evidence) + c.scores.get("actionability", 0))
    groups = list(dict.fromkeys(
        (rc.by_ref[r].group_name if r in rc.by_ref else c.group_key)
        for c in cs for r in (c.refs or [e["msg"] for e in c.evidence])[:2]
    ))[:4]
    tools = list(dict.fromkeys(t for c in cs for t in c.tools))[:5]
    return {
        "cid": cid,
        "title": truncate(rep.topic or rep.title, 36),
        "category": rep.category,
        "tools": tools,
        "groups": groups,
        "n_cands": len(cs),
        "density": _cluster_density_hint(cs),
        "has_steps": bool(any(c.steps or c.sop_steps for c in cs)),
        "has_prompt": bool(any(c.prompts for c in cs)),
        "has_data": bool(any(c.data_points for c in cs)),
        "has_links": bool(any(c.links for c in cs)),
        "brief": truncate(rep.hook or rep.summary, 90),
    }


def build_planner_prompt_json(nodes: list[dict[str, Any]], *, max_chars: int = MAX_PLANNER_PROMPT_CHARS) -> str:
    """序列化节点给 Planner，严格将长度控在 <= max_chars（保证 Prompt <= 6k tokens）。"""
    work = [dict(n) for n in nodes[:MAX_PRECOMPRESS_NODES]]
    for brief_lim in (90, 55, 30, 0):
        for n in work:
            if brief_lim == 0:
                n.pop("brief", None)
            else:
                n["brief"] = truncate(str(n.get("brief") or ""), brief_lim)
        txt = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
        if len(txt) <= max_chars:
            return txt
    # 极端兜底：继续裁剪非关键字段
    slim = [{"cid": n["cid"], "title": truncate(str(n["title"]), 24), "category": n["category"],
             "tools": (n.get("tools") or [])[:3], "density": n.get("density", 0)} for n in work]
    return json.dumps(slim, ensure_ascii=False, separators=(",", ":"))[:max_chars]


def _classify_memo_subcat(c: Candidate) -> str:
    txt = f"{c.title} {c.hook} {c.summary} {' '.join(c.tools)} {' '.join(c.tags)}".lower()
    for label, kws in MEMO_SUBCATEGORIES[:-1]:
        if any(k in txt for k in kws):
            return label
    return MEMO_SUBCATEGORIES[-1][0]


def _build_memo_spec(
    cands: list[Candidate],
    memo_clusters: list[list[list[int]]],
    rc: RunContext,
    *,
    confidential_scope: int,
) -> PlannedFeatureSpec | None:
    if not memo_clusters:
        return None
    all_pts: list[list[int]] = []
    memo_groups: dict[str, list[dict[str, Any]]] = {}
    for pts in memo_clusters:
        cs = _cluster_cands(cands, pts)
        assert_cluster_confidential_isolation(cs, expected_scope=confidential_scope)
        all_pts.extend(pts)
        rep = cs[0]
        subcat = _classify_memo_subcat(rep)
        ev0 = rep.evidence[0] if rep.evidence else {}
        mref = rc.by_ref.get(ev0.get("msg", ""))
        memo_groups.setdefault(subcat, []).append({
            "title": rep.title,
            "summary": truncate(rep.hook or rep.summary, 140),
            "steps": list(rep.sop_steps or rep.steps)[:3],
            "tools": list(rep.tools)[:4],
            "links": list(rep.links)[:2],
            "group_name": mref.group_name if mref is not None else rep.group_key,
            "sender": mref.sender if mref is not None else (rep.participants[0] if rep.participants else ""),
            "sent_at": mref.sent_at if mref is not None else "",
        })
    if not all_pts:
        return None
    # 按预定义顺序保留非空实战子类（5~6 个以内）
    ordered_groups = {
        label: memo_groups[label]
        for label, _ in MEMO_SUBCATEGORIES
        if memo_groups.get(label)
    }
    return PlannedFeatureSpec(
        points=all_pts,
        title=MEMO_TITLE,
        category=MEMO_CATEGORY,
        outline=list(ordered_groups.keys())[:6],
        one_liner=f"收口整理 {len(memo_clusters)} 条社群高频排障与实战小技巧，按场景分类速查。",
        is_memo=True,
        memo_groups=ordered_groups,
    )


def _default_outline(cs: list[Candidate]) -> list[str]:
    out = ["核心脉络与跨群观察"]
    if any(c.sop_steps or c.steps for c in cs):
        out.append("实操步骤与关键做法")
    if any(c.tool_notes or c.data_points for c in cs):
        out.append("实测表现与数据边界")
    if any(c.risk_flags for c in cs) and len(out) < 4:
        out.append("踩坑复盘与合规提醒")
    if len(out) < 2:
        out.append("关键要点与落地建议")
    return out[:4]


def _make_dual_title(rep: Candidate, cs: list[Candidate]) -> str:
    raw = (rep.title or "").strip()
    if any(sep in raw for sep in ("：", ":", "｜", "|", "—")):
        return raw[:36]
    topic = (rep.topic or "").strip()
    if topic and topic not in raw and len(topic) + len(raw) <= 32:
        return f"{topic}：{raw}"
    return raw[:36]


def deterministic_plan(
    rc: RunContext,
    *,
    cands: list[Candidate],
    normal_clusters: list[list[list[int]]],
    special_clusters: list[list[list[int]]],
    confidential_scope: int,
    max_k: int,
    min_k: int,
) -> TrackPlanResult:
    """离线/兜底确定性规划：噪声剔除 + 动态 K 专题收敛 + 低密度实战碎片收口备忘录 + 3~4 条宏观速览。"""
    exp_scope = 1 if int(confidential_scope) else 0
    dropped = 0
    valid: list[tuple[float, list[list[int]], list[Candidate]]] = []
    for pts in normal_clusters:
        cs = _cluster_cands(cands, pts)
        assert_cluster_confidential_isolation(cs, expected_scope=exp_scope)
        if is_noise_cluster(cs):
            dropped += 1
            continue
        valid.append((_cluster_density_hint(cs), pts, cs))

    valid.sort(key=lambda x: (-x[0], -len(x[2])))
    target_k = target_feature_count(len(valid), min_k=min_k, max_k=max_k) if max_k > 0 else len(valid)
    substantive_n = sum(1 for d, _pts, _cs in valid if d >= 0.8)
    if max_k > 0 and len(valid) <= max_k and substantive_n >= target_k:
        eff_k = min(max_k, substantive_n)
    else:
        eff_k = min(target_k, max_k) if max_k > 0 else len(valid)

    # 选主专题：高密度优先成篇；超出上限或低密度碎片归入备忘录
    feat_rows = valid[:eff_k]
    rest_rows = valid[eff_k:]

    features: list[PlannedFeatureSpec] = []
    for _d, pts, cs in feat_rows:
        rep = max(cs, key=lambda c: c.scores.get("credibility", 0) + 0.5 * len(c.evidence) + c.scores.get("actionability", 0))
        features.append(PlannedFeatureSpec(
            points=pts,
            title=_make_dual_title(rep, cs),
            category=rep.category,
            outline=_default_outline(cs),
            one_liner=truncate(rep.hook or rep.summary, 60),
            is_memo=False,
        ))

    # 仅将适合排障/技巧备忘的剩余零散条目收口成 1 篇备忘录（且至少 2 条碎片时成备忘录，1 条则归快讯）
    memo_cand_clusters: list[list[list[int]]] = []
    brief_clusters: list[list[list[int]]] = list(special_clusters)
    for d, pts, cs in rest_rows:
        if d >= 1.0 and len(memo_cand_clusters) < 18:
            memo_cand_clusters.append(pts)
        else:
            brief_clusters.append(pts)

    memo_spec: PlannedFeatureSpec | None = None
    if len(memo_cand_clusters) >= 2:
        memo_spec = _build_memo_spec(cands, memo_cand_clusters, rc, confidential_scope=exp_scope)
    else:
        brief_clusters.extend(memo_cand_clusters)

    macro_trends: list[dict[str, Any]] = []
    for idx, f in enumerate(features[:4]):
        cs = _cluster_cands(cands, f.points)
        groups = list(dict.fromkeys(
            (rc.by_ref[r].group_name if r in rc.by_ref else c.group_key)
            for c in cs for r in (c.refs or [e["msg"] for e in c.evidence])[:1]
        ))[:3]
        macro_trends.append({
            "text": f"{f.title}",
            "basis": f"{'、'.join(groups) or '跨群讨论'}：{f.one_liner or '详见对应专题'}",
            "feature_indices": [idx],
            "item_ids": [],
        })

    return TrackPlanResult(
        confidential_scope=exp_scope,
        features=features,
        memo=memo_spec,
        briefs=brief_clusters,
        macro_trends=macro_trends[:4],
        dropped_count=dropped,
        source="deterministic",
    )


async def plan_track(
    rc: RunContext,
    *,
    cands: list[Candidate],
    topic_clusters: list[list[list[int]]],
    provider: Any,
    confidential_scope: int,
    max_features_override: int | None = None,
) -> TrackPlanResult:
    """Stage 5.5 宏观总编聚类规划入口（必须显式指定 confidential_scope ∈ {0, 1}，物理隔离双轨）。"""
    if confidential_scope not in (0, 1):
        raise ConfidentialIsolationError(f"非法 confidential_scope：{confidential_scope}，只能为 0 或 1")
    exp_scope = int(confidential_scope)

    # 入口强断言：全轨候选密级必须严格等于 confidential_scope
    assert_cluster_confidential_isolation(cands, expected_scope=exp_scope)
    for pts in topic_clusters:
        assert_cluster_confidential_isolation(_cluster_cands(cands, pts), expected_scope=exp_scope)

    special_clusters: list[list[list[int]]] = []
    normal_raw: list[list[list[int]]] = []
    for pts in topic_clusters:
        cs = _cluster_cands(cands, pts)
        if _is_special_cluster(cs):
            special_clusters.append(pts)
        else:
            normal_raw.append(pts)

    precompressed_from = len(normal_raw)
    normal_clusters = precompress_clusters(
        cands,
        normal_raw,
        max_nodes=MAX_PRECOMPRESS_NODES,
        confidential_scope=exp_scope,
    )
    precompressed_to = len(normal_clusters)

    if exp_scope == 1:
        max_k = max(1, int(rc.cfg("pipeline.confidential_max_features", 8) or 8))
        min_k = min(3, max_k)
    else:
        if max_features_override is not None and max_features_override > 0:
            max_k = min(200, int(max_features_override))
            min_k = min(6, max_k)
        else:
            max_k = 15
            min_k = 6

    if not normal_clusters:
        return TrackPlanResult(
            confidential_scope=exp_scope,
            briefs=special_clusters,
            precompressed_from=precompressed_from,
            precompressed_to=precompressed_to,
            source="deterministic",
        )

    use_llm = (
        provider is not None
        and getattr(provider, "name", "offline") != "offline"
        and len(normal_clusters) >= 2
        and not getattr(rc, "llm_circuit_open", False)
    )
    if not use_llm:
        res = deterministic_plan(
            rc,
            cands=cands,
            normal_clusters=normal_clusters,
            special_clusters=special_clusters,
            confidential_scope=exp_scope,
            max_k=max_k,
            min_k=min_k,
        )
        res.precompressed_from = precompressed_from
        res.precompressed_to = precompressed_to
        return res

    # 进入 planner 阶段预算分桶（10%）
    rc.enter_budget_bucket("planner")
    if rc.budget_exhausted(bucket="planner")[0]:
        why = rc.budget_reason(bucket="planner") or "planner 阶段预算已用尽"
        rc.log.warn("STRATEGIST", f"Stage 5.5 总编规划跳过 LLM（{why}），改用本地确定性规划", "merge",
                    confidential=bool(exp_scope))
        res = deterministic_plan(
            rc, cands=cands, normal_clusters=normal_clusters, special_clusters=special_clusters,
            confidential_scope=exp_scope, max_k=max_k, min_k=min_k,
        )
        res.precompressed_from = precompressed_from
        res.precompressed_to = precompressed_to
        return res

    cid_to_pts: dict[str, list[list[int]]] = {}
    nodes: list[dict[str, Any]] = []
    for idx, pts in enumerate(normal_clusters, start=1):
        cid = f"c{idx:02d}"
        cs = _cluster_cands(cands, pts)
        assert_cluster_confidential_isolation(cs, expected_scope=exp_scope)
        cid_to_pts[cid] = pts
        nodes.append(_build_node_summary(cid, cs, rc))

    target_k = target_feature_count(len(nodes), min_k=min_k, max_k=max_k)
    data_json = build_planner_prompt_json(nodes, max_chars=MAX_PLANNER_PROMPT_CHARS)
    system, user = render_prompt(rc.app.paths.prompts, "planner", {
        "window": window_label(rc.start, rc.end, rc.tz),
        "target_features": target_k,
        "min_features": min(min_k, len(nodes)),
        "max_features": max_k,
        "data": data_json,
    })

    cache = LLMCache(rc.app.paths.llm_cache, enabled=bool(rc.cfg("llm.cache", True)))
    active_cache = LLMCache(cache.dir / "confidential", enabled=cache.enabled) if exp_scope else cache
    ckey = cache_key("planner_v3", f"conf:{exp_scope}", provider.name, provider.model, system, user)
    plan_out: EditorialPlanOut | None = None
    hit = active_cache.get(ckey)
    if hit is not None:
        try:
            plan_out = EditorialPlanOut.model_validate(hit["parsed"])
        except (ValidationError, KeyError, TypeError):
            plan_out = None

    if plan_out is None:
        prompt = user
        cb = rc.get_circuit_breaker(provider.name)
        fail_closed_on = bool(rc.cfg("llm.fail_closed_on_circuit_break", True)) and not rc.demo
        for attempt in range(2):
            if rc.budget_exhausted(bucket="planner")[0]:
                break
            try:
                res_llm = await provider.complete_json(
                    system, prompt, PLANNER_SCHEMA,
                    max_tokens=min(4096, int(rc.cfg("llm.max_tokens", 4096))),
                    temperature=0.2,
                    task="planner",
                )
                rc.add_usage(
                    res_llm.usage.get("input_tokens", 0),
                    res_llm.usage.get("output_tokens", 0),
                    res_llm.cost,
                    bucket="planner",
                )
                parsed = res_llm.parsed if res_llm.parsed is not None else parse_json_text(res_llm.text)
                plan_out = EditorialPlanOut.model_validate(parsed)
                cb.record_success()
                active_cache.put(ckey, {
                    "parsed": plan_out.model_dump(),
                    "provider": provider.name,
                    "confidential": exp_scope,
                })
                break
            except (ValidationError, ValueError, TypeError) as exc:
                if attempt == 0:
                    prompt = user + f"\n\n你上一次的输出校验未通过：{str(exc)[:260]}\n请严格按 JSON Schema 重新输出。"
                    continue
                rc.log.warn("STRATEGIST", f"Stage 5.5 总编规划两次校验失败，改用本地确定性规划：{exc}", "merge",
                            confidential=bool(exp_scope))
            except LLMError as exc:
                tripped = cb.record_failure(str(exc))
                if tripped and fail_closed_on:
                    alert = rc.trip_fail_closed(provider.name, cb.reason, "planner")
                    rc.log.error("STRATEGIST", alert, "merge", confidential=bool(exp_scope))
                    raise FailClosedAbort(alert) from exc
                rc.log.warn("STRATEGIST", f"Stage 5.5 总编规划调用失败，改用本地确定性规划：{exc}", "merge",
                            confidential=bool(exp_scope))
                break

    if plan_out is None or not plan_out.features:
        res = deterministic_plan(
            rc, cands=cands, normal_clusters=normal_clusters, special_clusters=special_clusters,
            confidential_scope=exp_scope, max_k=max_k, min_k=min_k,
        )
        res.precompressed_from = precompressed_from
        res.precompressed_to = precompressed_to
        return res

    # 将强校验后的 EditorialPlanOut 精确映射回同轨簇，严防跨轨/重复/遗漏（归一化 C1/c1/1 → c01）
    cid_lower_map = {k.lower(): k for k in cid_to_pts}

    def _norm_cid(raw_cid: Any) -> str | None:
        s = str(raw_cid or "").strip()
        if not s:
            return None
        if s in cid_to_pts:
            return s
        low = s.lower()
        if low in cid_lower_map:
            return cid_lower_map[low]
        m = re.fullmatch(r"c?0*(\d+)", low)
        if m:
            cand = f"c{int(m.group(1)):02d}"
            if cand in cid_to_pts:
                return cand
            cand_raw = f"c{int(m.group(1))}"
            if cand_raw in cid_lower_map:
                return cid_lower_map[cand_raw]
        return None

    assigned: set[str] = set()
    planned_features: list[PlannedFeatureSpec] = []
    for pf in plan_out.features[:max_k]:
        merged_pts: list[list[int]] = []
        valid_cids: list[str] = []
        for raw_cid in pf.cids:
            cid = _norm_cid(raw_cid)
            if cid and cid in cid_to_pts and cid not in assigned:
                assigned.add(cid)
                valid_cids.append(cid)
                merged_pts.extend(cid_to_pts[cid])
        if not merged_pts:
            continue
        cs = _cluster_cands(cands, merged_pts)
        assert_cluster_confidential_isolation(cs, expected_scope=exp_scope)
        planned_features.append(PlannedFeatureSpec(
            points=merged_pts,
            title=pf.title.strip(),
            category=pf.category.strip() or (cs[0].category if cs else ""),
            outline=list(pf.outline)[:4] or _default_outline(cs),
            one_liner=pf.one_liner.strip() or truncate(cs[0].hook or cs[0].summary, 60),
            is_memo=False,
        ))

    # 若模型全部 cid 均为幻觉导致 0 篇专题，立刻回退确定性规划，绝不静默产出 0 专题
    if not planned_features and normal_clusters:
        rc.log.warn(
            "STRATEGIST",
            "Stage 5.5 总编规划返回的 cid 全部无法映射到候选节点，已自动回退本地确定性规划",
            "merge",
            confidential=bool(exp_scope),
        )
        res = deterministic_plan(
            rc, cands=cands, normal_clusters=normal_clusters, special_clusters=special_clusters,
            confidential_scope=exp_scope, max_k=max_k, min_k=min_k,
        )
        res.precompressed_from = precompressed_from
        res.precompressed_to = precompressed_to
        return res

    memo_pts_list: list[list[list[int]]] = []
    for raw_cid in plan_out.memo_cids:
        cid = _norm_cid(raw_cid)
        if cid and cid in cid_to_pts and cid not in assigned:
            assigned.add(cid)
            memo_pts_list.append(cid_to_pts[cid])
    memo_spec = _build_memo_spec(cands, memo_pts_list, rc, confidential_scope=exp_scope)

    dropped_count = 0
    for raw_cid in plan_out.drop_cids:
        cid = _norm_cid(raw_cid)
        if cid and cid in cid_to_pts and cid not in assigned:
            assigned.add(cid)
            dropped_count += 1

    # 未被分配的剩余合法簇保留进 briefs（不静默丢失重要情报）
    briefs: list[list[list[int]]] = list(special_clusters)
    for cid, pts in cid_to_pts.items():
        if cid not in assigned:
            cs = _cluster_cands(cands, pts)
            if is_noise_cluster(cs):
                dropped_count += 1
            else:
                briefs.append(pts)

    macro_trends = [
        {
            "text": t.text,
            "basis": t.basis,
            "feature_indices": list(t.feature_indices),
            "item_ids": [],
        }
        for t in plan_out.macro_trends[:4]
    ]

    return TrackPlanResult(
        confidential_scope=exp_scope,
        features=planned_features,
        memo=memo_spec,
        briefs=briefs,
        macro_trends=macro_trends,
        dropped_count=dropped_count,
        precompressed_from=precompressed_from,
        precompressed_to=precompressed_to,
        source=f"llm:{provider.name}",
    )
