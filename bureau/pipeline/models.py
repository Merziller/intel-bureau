"""流水线内部数据结构与运行上下文。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from bureau.core.logging import RunLogger


@dataclass
class CleanMsg:
    id: int                      # 数据库 id
    ref: str                     # 本次运行内的编号，如 m123
    group_key: str
    group_name: str
    platform: str
    native_id: str
    sender: str
    sent_at: str                 # ISO
    ts: int
    kind: str
    text: str                    # 清洗、脱敏后的文本（证据校验以它为准）
    urls: list[str] = field(default_factory=list)
    reply_to: str | None = None  # 被引用消息的 native_id
    reply_ref: str | None = None
    spread_groups: list[str] = field(default_factory=list)   # 同一段文本出现过的其它群 key
    dup_count: int = 0
    group_weight: float = 1.0
    thread_id: str = ""
    raw_text: str = ""           # v2：数据库原文（未脱敏），提示词原文、提取码从这里截取
    media: dict[str, Any] | None = None     # v2：图片 / 文件候选 {kind, name, attachment}
    confidential: int = 0        # 0=公开群, 1=涉密签约群（NDA）

    @property
    def source_text(self) -> str:
        return self.text + ("\n" + "\n".join(self.urls) if self.urls else "")

    def as_offline(self) -> dict[str, Any]:
        return {"ref": self.ref, "text": self.text, "sender": self.sender, "ts": self.ts, "urls": self.urls,
                "reply_ref": self.reply_ref, "thread_id": self.thread_id,
                "media": (self.media or {}).get("kind"), "raw_text": self.raw_text or self.text}


@dataclass
class Thread:
    id: str
    group_key: str
    msgs: list[CleanMsg] = field(default_factory=list)

    @property
    def speakers(self) -> int:
        return len({m.sender for m in self.msgs})

    @property
    def chars(self) -> int:
        return sum(len(m.text) for m in self.msgs)


@dataclass
class Chunk:
    id: str
    group_key: str
    group_name: str
    platform: str
    msgs: list[CleanMsg]
    text: str
    hash: str
    priority: float = 0.0
    route: str = "llm"           # llm / offline
    confidential: int = 0        # 0=公开群, 1=涉密签约群（NDA）


@dataclass
class Candidate:
    chunk_id: str
    group_key: str
    title: str
    hook: str
    summary: str
    category: str
    kind: str
    steps: list[str]
    tools: list[str]
    links: list[dict[str, str]]
    evidence: list[dict[str, str]]          # [{msg: ref, quote}]
    participants: list[str]
    scores: dict[str, float]
    risk_flags: list[str]
    tags: list[str]
    refs: list[str] = field(default_factory=list)
    provider: str = ""
    # ---- v2（§4 extract 的扩展字段） ----
    topic: str = ""
    sop_steps: list[str] = field(default_factory=list)
    prompts: list[dict[str, Any]] = field(default_factory=list)       # [{msg, excerpt, purpose}]
    data_points: list[dict[str, Any]] = field(default_factory=list)   # [{label, value, unit, msg, self_reported}]
    quotes: list[dict[str, Any]] = field(default_factory=list)        # [{msg, quote}]
    tool_notes: list[dict[str, Any]] = field(default_factory=list)    # [{tool, scene, verdict, msg}]
    media_refs: list[dict[str, Any]] = field(default_factory=list)    # [{msg, why}]
    privacy: bool = False
    confidential: int = 0        # 0=公开群, 1=涉密签约群（NDA）


@dataclass
class Item:
    id: str
    title: str
    hook: str
    summary: str
    category: str
    kind: str
    steps: list[str]
    tools: list[str]
    links: list[dict[str, str]]
    evidence: list[dict[str, str]]          # 先是 {msg, quote}，核验后补全为 Evidence DTO
    participants: list[str]
    llm_scores: dict[str, float]
    risk_flags: list[str]
    tags: list[str]
    refs: set[str] = field(default_factory=set)
    candidates: int = 1
    scores: dict[str, float] = field(default_factory=dict)
    score: float = 0.0
    trend: str = "new"
    memory_id: int | None = None
    memory_title: str | None = None
    memory_first_seen: str | None = None
    rank: int = 0
    is_headline: bool = False
    is_feature: bool = False
    unverified: list[str] = field(default_factory=list)
    heat_raw: dict[str, float] = field(default_factory=dict)
    sources: list[dict[str, Any]] = field(default_factory=list)
    feature: dict[str, Any] = field(default_factory=dict)
    keywords: set[str] = field(default_factory=set)       # 全部词（关联上升信号、计算新信息比例）
    core: list[str] = field(default_factory=list)         # 核心词（TF-IDF 前 12 + 标签 + 工具），存入话题记忆
    # ---- v2：一个 Item 是跨群合并后的一个话题 ----
    topic: str = ""
    points: list[dict[str, Any]] = field(default_factory=list)       # 话题下的各个要点 {title, hook, summary, group_key}
    sop_steps: list[str] = field(default_factory=list)
    prompts: list[dict[str, Any]] = field(default_factory=list)      # 核验后：{text, msg, sender, sent_at, ...}
    data_points: list[dict[str, Any]] = field(default_factory=list)
    quotes: list[dict[str, Any]] = field(default_factory=list)
    tool_notes: list[dict[str, Any]] = field(default_factory=list)
    media_refs: list[dict[str, Any]] = field(default_factory=list)
    privacy: bool = False
    seq: int = 0                                         # 专题序号（从 1 开始，由代码决定）
    article: dict[str, Any] = field(default_factory=dict)            # compose 写出的专题（结构化 + body_md）
    research: list[dict[str, Any]] = field(default_factory=list)     # [{n, title, url, excerpt}]
    media: list[dict[str, Any]] = field(default_factory=list)        # 取回并处理后的媒体（MediaDTO 雏形）
    kb_id: str | None = None
    confidential: int = 0                                            # 0=公开群, 1=涉密签约群（NDA）
    arbitrage_score: float = 0.0                                     # 商业价值热度（0~100，与合规风险分离）
    compliance_risk_score: float = 0.0                               # 合规风险雷达分（0~100，不归零）
    # ---- v3（Stage 5.5 Editorial Planner 扩展字段） ----
    is_memo: bool = False                                            # 是否为文末实战排障与技巧备忘录（硬禁入知识库）
    outline: list[str] = field(default_factory=list)                 # Planner 输出的 2~4 个叙事驱动 H2 大纲
    one_liner: str = ""                                              # Planner 输出的一句话结论
    density: float = 0.0                                             # 量化信息密度分
    memo_groups: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # 备忘录按实战子类分组条目


@dataclass
class StageResult:
    metrics: dict[str, Any] = field(default_factory=dict)
    message: str = ""
    status: str = "done"         # done / skipped


class StopPipeline(Exception):
    """阶段要求提前结束（如窗口内没有消息）；后续阶段标为 skipped，运行仍算成功。"""


class FailClosedAbort(RuntimeError):
    """同一 LLM provider 连续失败/超时触发熔断，严格 Fail-Closed：0 篇正式专题、0 入库、跳过推送并告警。"""


@dataclass
class ProviderCircuitBreaker:
    """同一 LLM 提供方连续真错/超时快速熔断器。"""

    provider_name: str
    max_consecutive: int = 3
    early_window: int = 5
    early_ratio: float = 0.6
    consecutive_failures: int = 0
    total_attempts: int = 0
    total_failures: int = 0
    last_error: str = ""
    tripped: bool = False
    reason: str = ""

    def record_success(self) -> None:
        self.total_attempts += 1
        self.consecutive_failures = 0

    def record_failure(self, error: str) -> bool:
        """记录一次真错/超时。返回是否触发（或已处于）熔断态。"""
        self.total_attempts += 1
        self.total_failures += 1
        self.consecutive_failures += 1
        self.last_error = str(error or "未知错误")[:240]
        if self.tripped:
            return True
        if self.max_consecutive > 0 and self.consecutive_failures >= self.max_consecutive:
            self.tripped = True
            self.reason = (
                f"提供方 {self.provider_name} 连续失败/超时 {self.consecutive_failures} 次"
                f"（最近错误：{self.last_error}）"
            )
            return True
        if (
            self.early_window > 0
            and self.total_attempts >= self.early_window
            and self.total_failures / max(1, self.total_attempts) >= self.early_ratio
        ):
            rate = int(round(100.0 * self.total_failures / max(1, self.total_attempts)))
            self.tripped = True
            self.reason = (
                f"提供方 {self.provider_name} 前 {self.total_attempts} 次调用失败 {self.total_failures} 次"
                f"（失败率 {rate}% >= {int(round(self.early_ratio * 100))}%；最近错误：{self.last_error}）"
            )
            return True
        return False


@dataclass
class RunContext:
    app: Any
    run_id: str
    trigger: str
    schedule_id: str | None
    dry_run: bool
    demo: bool
    start: datetime
    end: datetime
    platforms: list[str]
    group_keys: list[str]
    channel_ids: list[str] | None
    top_n: int
    settings: dict[str, Any]
    log: RunLogger
    progress: Callable[[str, dict[str, Any], str | None], None] = lambda *_: None
    # ---- 产出 ----
    groups: list[dict[str, Any]] = field(default_factory=list)
    raw: list[dict[str, Any]] = field(default_factory=list)
    clean: list[CleanMsg] = field(default_factory=list)
    by_ref: dict[str, CleanMsg] = field(default_factory=dict)
    stats: dict[str, Any] = field(default_factory=dict)
    stats_internal: dict[str, Any] = field(default_factory=dict)
    threads: list[Thread] = field(default_factory=list)
    chunks: list[Chunk] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)
    judgments: list[dict[str, Any]] = field(default_factory=list)
    report: dict[str, Any] = field(default_factory=dict)
    payload: Any = None
    deliveries: list[dict[str, Any]] = field(default_factory=list)
    llm_provider: str = "offline"
    llm_reason: str = ""
    totals: dict[str, Any] = field(default_factory=dict)
    failed_groups: list[str] = field(default_factory=list)
    collect_warnings: list[str] = field(default_factory=list)
    collect_notices: list[str] = field(default_factory=list)
    budget_capped: int = 0               # 因达到单次费用/token/时长护栏而改用离线提取的块数
    budget_warned: bool = False
    started_monotonic: float = field(default_factory=time.monotonic)
    # ---- 阶段预算分桶与熔断状态（extract 55% / planner 10% / compose 35%） ----
    stage_started_monotonic: dict[str, float] = field(default_factory=dict)
    stage_tokens: dict[str, int] = field(default_factory=dict)
    stage_cost: dict[str, float] = field(default_factory=dict)
    stage_budget_warned: set[str] = field(default_factory=set)
    current_budget_bucket: str | None = None
    circuit_breakers: dict[str, ProviderCircuitBreaker] = field(default_factory=dict)
    llm_circuit_open: bool = False
    llm_circuit_provider: str = ""
    llm_circuit_reason: str = ""
    fail_closed_alert: str = ""
    # ---- v2 ----
    media: list[dict[str, Any]] = field(default_factory=list)       # 被引用的图片与文档（处理后）
    resources: list[dict[str, Any]] = field(default_factory=list)   # 资源库条目（ResourceDTO）
    digests: list[dict[str, Any]] = field(default_factory=list)     # 分群摘要（GroupDigestDTO）
    v2: dict[str, Any] = field(default_factory=dict)                # 其它 v2 中间结果（overview 摘要、计数、跳过原因）
    confidential_report: dict[str, Any] = field(default_factory=dict)   # 涉密签约群独立红锁水印内参报告
    confidential_stats: dict[str, Any] = field(default_factory=dict)    # 涉密签约群独立统计（严禁与公开 rc.stats 混用）
    macro_trends: list[dict[str, Any]] = field(default_factory=list)    # Stage 5.5 公开轨宏观风向速览
    confidential_macro_trends: list[dict[str, Any]] = field(default_factory=list)  # Stage 5.5 涉密轨独立速览

    @property
    def tz(self) -> str:
        return self.app.tz

    @property
    def scope(self) -> str:
        return "demo" if self.demo else "live"

    def cfg(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.settings
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def stage_budget_ratio(self, bucket: str) -> float:
        defaults = {"extract": 0.55, "planner": 0.10, "compose": 0.35}
        raw_map = self.cfg("pipeline.stage_budget_ratios", {}) or {}
        if isinstance(raw_map, dict) and bucket in raw_map:
            try:
                v = float(raw_map[bucket])
                if 0.0 < v <= 1.0:
                    return v
            except (TypeError, ValueError):
                pass
        return defaults.get(bucket, 1.0)

    def enter_budget_bucket(self, bucket: str) -> None:
        self.current_budget_bucket = bucket
        self.stage_started_monotonic.setdefault(bucket, time.monotonic())
        self.stage_tokens.setdefault(bucket, 0)
        self.stage_cost.setdefault(bucket, 0.0)

    def get_circuit_breaker(self, provider_name: str) -> ProviderCircuitBreaker:
        cb = self.circuit_breakers.get(provider_name)
        if cb is None:
            cb = ProviderCircuitBreaker(
                provider_name=provider_name,
                max_consecutive=int(self.cfg("llm.fail_fast_consecutive", 3) or 3),
                early_window=int(self.cfg("llm.fail_fast_early_window", 5) or 5),
                early_ratio=float(self.cfg("llm.fail_fast_early_ratio", 0.6) or 0.6),
            )
            self.circuit_breakers[provider_name] = cb
        return cb

    def trip_fail_closed(self, provider_name: str, reason: str, stage: str) -> str:
        self.llm_circuit_open = True
        self.llm_circuit_provider = provider_name
        self.llm_circuit_reason = reason
        alert = (
            f"【Fail-Closed 熔断告警】阶段 {stage} 调用模型 {provider_name} 触发快速熔断（{reason}）。"
            "已中止剩余块，本次严格 0 篇正式专题、0 条写入知识库与话题记忆、跳过正式对外推送，请检查模型服务或超时配置后重跑该窗口。"
        )
        self.fail_closed_alert = alert
        self.totals["circuit_broken"] = 1
        self.v2["fail_closed_alert"] = alert
        return alert

    def budget_reason(self, bucket: str | None = None) -> str | None:
        """检查费用（llm.max_cost_cny）、单轮 token（pipeline.max_tokens_per_run）与时长（pipeline.max_duration_sec）护栏。
        传入 bucket（extract/planner/compose）时先查该阶段分桶预算（55%/10%/35%），再查全局预算。"""
        try:
            cost_cap = float(self.cfg("llm.max_cost_cny", 0) or 0)
        except (TypeError, ValueError):
            cost_cap = 0.0
        try:
            tok_raw = self.cfg("pipeline.max_tokens_per_run", None)
            if tok_raw is None:
                tok_raw = self.cfg("llm.max_tokens_per_run", 0)
            tok_cap = int(tok_raw or 0)
        except (TypeError, ValueError):
            tok_cap = 0
        try:
            dur_raw = self.cfg("pipeline.max_duration_sec", None)
            if dur_raw is None:
                dur_raw = self.cfg("llm.max_duration_sec", 0)
            dur_cap = float(dur_raw or 0)
        except (TypeError, ValueError):
            dur_cap = 0.0

        # codex_cli 激活时按 timeout_sec 自动保底时长分桶，避免 600s 单次超时与 180s/630s 分桶冲突引发半途静默降级
        active_prov = str(self.llm_provider or self.cfg("llm.provider", "") or "").strip().lower()
        cli_floor_dur = 0.0
        if active_prov == "codex_cli":
            try:
                cli_timeout = float(self.cfg("llm.codex_cli.timeout_sec", 600) or 600)
            except (TypeError, ValueError):
                cli_timeout = 600.0
            cli_floor_dur = max(600.0, cli_timeout * 2.0)

        if bucket:
            ratio = self.stage_budget_ratio(bucket)
            b_cost_cap = cost_cap * ratio if cost_cap > 0 else 0.0
            if b_cost_cap > 0 and float(self.stage_cost.get(bucket, 0.0)) >= b_cost_cap:
                return f"阶段 {bucket} 费用分桶已达上限 ¥{b_cost_cap:.2f}（占比 {int(round(ratio * 100))}%）"
            b_tok_cap = int(tok_cap * ratio) if tok_cap > 0 else 0
            if b_tok_cap > 0 and int(self.stage_tokens.get(bucket, 0)) >= b_tok_cap:
                return f"阶段 {bucket} token 分桶已达上限 {b_tok_cap:,}（占比 {int(round(ratio * 100))}%）"
            b_dur_cap = dur_cap * ratio if dur_cap > 0 else 0.0
            if b_dur_cap > 0 and cli_floor_dur > 0:
                b_dur_cap = max(b_dur_cap, cli_floor_dur)
            b_start = self.stage_started_monotonic.get(bucket)
            if b_dur_cap > 0 and b_start is not None and (time.monotonic() - b_start) >= b_dur_cap:
                return f"阶段 {bucket} 时长分桶已达上限 {b_dur_cap:.0f} 秒（占比 {int(round(ratio * 100))}%）"

        if cost_cap > 0 and float(self.totals.get("cost_cny", 0.0)) >= cost_cap:
            return f"费用已达上限 ¥{cost_cap:g}"
        used_tokens = int(self.totals.get("tokens_in", 0)) + int(self.totals.get("tokens_out", 0))
        if tok_cap > 0 and used_tokens >= tok_cap:
            return f"单轮 token 消耗已达上限 {tok_cap:,}"
        eff_total_dur = max(dur_cap, cli_floor_dur * 2.0) if (dur_cap > 0 and cli_floor_dur > 0) else dur_cap
        if eff_total_dur > 0 and (time.monotonic() - self.started_monotonic) >= eff_total_dur:
            return f"单轮运行耗时已达上限 {eff_total_dur:g} 秒"
        return None

    def budget_exhausted(self, bucket: str | None = None) -> tuple[bool, bool]:
        """单次运行或指定阶段分桶是否触发预算护栏（费用 / token / 时长）。返回 (是否触发, 是否首次发现)。"""
        if self.budget_reason(bucket=bucket) is None:
            return False, False
        if bucket:
            first = bucket not in self.stage_budget_warned
            self.stage_budget_warned.add(bucket)
            return True, first
        first = not self.budget_warned
        self.budget_warned = True
        return True, first

    def add_usage(self, tokens_in: int, tokens_out: int, cost: float, *, bucket: str | None = None) -> None:
        ti, to, c = int(tokens_in), int(tokens_out), float(cost)
        self.totals["tokens_in"] = int(self.totals.get("tokens_in", 0)) + ti
        self.totals["tokens_out"] = int(self.totals.get("tokens_out", 0)) + to
        self.totals["cost_cny"] = round(float(self.totals.get("cost_cny", 0.0)) + c, 4)
        b = bucket or self.current_budget_bucket
        if b:
            self.stage_tokens[b] = int(self.stage_tokens.get(b, 0)) + ti + to
            self.stage_cost[b] = round(float(self.stage_cost.get(b, 0.0)) + c, 4)
