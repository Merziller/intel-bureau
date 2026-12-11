"""命令行：python -m bureau serve | run | doctor | demo seed | demo clear | groups refresh | init"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
import threading
import time
import webbrowser
from typing import Any

STATUS_ICON = {"ok": "✔ 正常", "degraded": "▲ 降级", "down": "✘ 故障", "disabled": "○ 停用", "unconfigured": "◌ 未就绪"}
STAGE_ICON = {"done": "✔", "failed": "✘", "skipped": "–", "running": "▶"}


def setup_stdio() -> None:
    """控制台是 GBK 时也输出 UTF-8；pythonw 下没有标准输出时重定向到空设备。"""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _app(console: bool = False, port: int | None = None) -> Any:
    from bureau.core.app import AppContext

    return AppContext(port=port, console_log=console)


# ---------------------------------------------------------------- serve
def validate_serve_binding(ctx: Any, cli_host: str | None = None) -> str:
    """Fail-Closed 启动校验：未设 ≥10 位远程口令时，严禁启用非 local_only 模式或绑定非回环地址。"""
    from bureau.core.security import is_loopback

    remote_mode = ctx.remote_mode() if hasattr(ctx, "remote_mode") else str(
        ctx.config.get("remote.mode", "local_only") or "local_only"
    ).strip().lower()
    has_pw = ctx.has_remote_password() if hasattr(ctx, "has_remote_password") else bool(
        str(ctx.config.secret("remote.access_password_hash") or "").strip().startswith("pbkdf2_sha256$")
    )

    if remote_mode != "local_only" and not has_pw:
        raise ValueError(
            f"Fail-Closed 安全拦截：remote.mode={remote_mode} 但未设置 ≥10 位远程访问口令，拒绝启动。"
            "请先将 remote.mode 改回 local_only，或通过工作台设置 ≥10 位远程访问口令后再启动。"
        )

    cfg_host = str(ctx.config.get("app.host", "127.0.0.1") or "127.0.0.1").strip()
    if cli_host and str(cli_host).strip():
        bind_host = str(cli_host).strip()
    elif cfg_host not in ("", "127.0.0.1", "localhost"):
        bind_host = cfg_host
    elif remote_mode in ("lan", "tailnet"):
        bind_host = "0.0.0.0"
    else:
        bind_host = "127.0.0.1"

    if not is_loopback(bind_host) and (not has_pw or remote_mode == "local_only"):
        raise ValueError(
            f"Fail-Closed 安全拦截：禁止在 local_only 模式或无 ≥10 位访问口令时绑定非回环地址（{bind_host}）。"
        )
    return bind_host


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from bureau.api import create_app

    ctx = _app(console=True, port=args.port)
    try:
        host = validate_serve_binding(ctx, getattr(args, "host", None))
    except ValueError as exc:
        print(str(exc), file=sys.stderr, flush=True)
        ctx.close()
        return 1
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    with socket.socket() as s:
        if s.connect_ex((probe_host, ctx.port)) == 0:
            print(f"端口 {ctx.port} 已被占用：工作台可能已经在运行。浏览器打开 http://{probe_host}:{ctx.port}")
            ctx.close()
            return 1
    url = f"http://{probe_host}:{ctx.port}"
    print(f"情报局工作台启动中：{url}（监听 {host}:{ctx.port}，按 Ctrl+C 停止）", flush=True)
    if args.open:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    config = uvicorn.Config(create_app(ctx), host=host, port=ctx.port, log_config=None, access_log=False,
                            log_level="warning", lifespan="on")
    server = uvicorn.Server(config)
    idle = float(getattr(args, "exit_when_idle", 0) or 0)
    if idle > 0:
        _start_idle_watch(ctx, server, idle)
    server.run()
    ctx.close()
    return 0


def _start_idle_watch(ctx: Any, server: Any, idle_after: float, *, startup_grace: float = 120.0,
                      poll: float = 2.0) -> threading.Thread:
    """所有大屏页面都关掉、也没有任务在跑，持续 idle_after 秒后让服务正常退出（隐藏方式启动时用）。"""
    import logging

    from bureau.core.presence import should_exit

    log = logging.getLogger("bureau.serve")

    def watch() -> None:
        while not server.should_exit:
            time.sleep(poll)
            try:
                busy = bool(ctx.runner.busy)
            except Exception:                                   # noqa: BLE001
                busy = False
            if should_exit(ctx.presence, idle_after=idle_after, startup_grace=startup_grace, busy=busy):
                log.info("大屏页面已全部关闭，且没有任务在运行，工作台退出")
                server.should_exit = True
                return

    t = threading.Thread(target=watch, name="idle-exit", daemon=True)
    t.start()
    return t


# ---------------------------------------------------------------- run
async def _run(args: argparse.Namespace) -> int:
    from bureau.core.constants import STAGE_LABELS, STAGES
    from bureau.pipeline.runner import RunBusyError, RunRequest

    ctx = _app()
    platforms = [p.strip() for p in (args.platforms or "").split(",") if p.strip()]
    req = RunRequest(trigger="manual", platforms=platforms, window_hours=args.window_hours,
                     window_mode="fixed_hours" if args.window_hours else "since_last", dry_run=args.dry_run,
                     demo=args.demo, channel_ids=None)
    sub = ctx.bus.subscribe(maxsize=2000)
    printed_running: set[str] = set()

    async def printer() -> None:
        while True:
            ev = await sub.get()
            if ev is None:
                continue
            if ev.type == "run.stage":
                st = ev.data["stage"]
                name, status = st["name"], st["status"]
                idx = STAGES.index(name) + 1
                if status == "running":
                    if name not in printed_running:
                        printed_running.add(name)
                        print(f"[{idx:02d}/12] ▶ {STAGE_LABELS[name]}（{name}）…", flush=True)
                    continue
                dur = f"{st.get('duration_ms', 0) / 1000:.1f}s" if st.get("duration_ms") is not None else ""
                print(f"[{idx:02d}/12] {STAGE_ICON.get(status, '?')} {STAGE_LABELS[name]:<4} {status:<8} {dur:>6}  "
                      f"{st.get('message', '')}", flush=True)
            elif ev.type == "run.log" and ev.data.get("level") in ("warn", "error"):
                print(f"        ⚠ {ev.data['source']}：{ev.data['message']}", flush=True)

    task = asyncio.create_task(printer())
    try:
        dto = await ctx.runner.run(req)
    except RunBusyError as exc:
        print(f"无法开始：{exc}")
        return 2
    finally:
        await asyncio.sleep(0.05)
        task.cancel()
        sub.close()
    t = dto["totals"]
    print(f"\n运行 {dto['id']}：{ {'success': '成功', 'partial': '部分成功', 'failed': '失败', 'cancelled': '已取消'}[dto['status']] }"
          + (f"（{dto['error']}）" if dto.get("error") else ""))
    print(f"窗口 {dto['window_start']} ~ {dto['window_end']}；原始 {t['messages_raw']:,} → 有效 {t['messages_clean']:,}；"
          f"块 {t['chunks']}；候选 {t['candidates']}；情报 {t['items']}；引擎 {t['llm_provider'] or '—'}")
    if dto.get("report_id"):
        r = ctx.store.get_report(dto["report_id"])
        if r:
            print(f"报告：{r['title']}")
            for k, v in (r.get("files") or {}).items():
                print(f"  {k:<4} {v}")
    ctx.close()
    return 0 if dto["status"] in ("success", "partial") else 1


def cmd_run(args: argparse.Namespace) -> int:
    return asyncio.run(_run(args))


# ---------------------------------------------------------------- doctor
def print_table(rows: list[dict[str, Any]]) -> None:
    from bureau.core.textutil import display_width, pad

    w_status = 8
    w_title = min(30, max(display_width(r["title"]) for r in rows) + 2)
    line = "─" * (w_status + w_title + 60)
    print(line)
    print(pad("状态", w_status + 2) + pad("检查项", w_title) + "说明")
    print(line)
    for r in rows:
        print(pad(STATUS_ICON.get(r["status"], r["status"]), w_status + 2) + pad(r["title"], w_title) + r["detail"])
        if r.get("hint"):
            print(" " * (w_status + 2 + w_title) + f"↳ {r['hint']}")
    print(line)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print("合计：" + "，".join(f"{STATUS_ICON[k].split(' ')[1]} {v}" for k, v in counts.items() if k in STATUS_ICON))


def cmd_doctor(args: argparse.Namespace) -> int:
    from bureau.core.doctor import run_checks

    ctx = _app()
    rows = asyncio.run(run_checks(ctx))
    print_table(rows)
    ctx.close()
    return 0


# ---------------------------------------------------------------- demo / groups / init
def cmd_demo(args: argparse.Namespace) -> int:
    from bureau.demo import clear_demo, seed_demo

    ctx = _app()
    if args.action == "seed":
        res = seed_demo(ctx, reset=not args.keep, scale=args.scale)
        print(f"演示数据已写入：{res['groups']} 个群（微信 4 · QQ 3 · 飞书 2），共 {res['messages']:,} 条消息（7 天）")
        print("下一步：python -m bureau run --demo --dry-run")
    else:
        res = clear_demo(ctx)
        print(f"演示数据已清除：{res['groups']} 个群，{res['reports']} 份报告")
    ctx.close()
    return 0


def cmd_groups(args: argparse.Namespace) -> int:
    from bureau.api.errors import ApiError
    from bureau.api.routes_sources import refresh_groups
    from bureau.core.constants import ALL_LIVE_PLATFORMS
    from bureau.pipeline.collect import prune_stale_whitelisted_groups

    ctx = _app()
    if args.action == "prune-stale":
        res = asyncio.run(prune_stale_whitelisted_groups(
            ctx,
            platform=args.platform,
            probe=bool(getattr(args, "probe", False)),
            name_suffix=(getattr(args, "name_suffix", None) or None),
            dry_run=not bool(getattr(args, "apply", False)),
        ))
        mode = "正式执行" if not res["dry_run"] else "预览(dry-run)"
        print(f"废旧群清理 [{mode}]：检查 {res['checked']} 群，命中 {res['matched']} 群，归档移出 {res['archived']} 群")
        for c in res["candidates"]:
            print(f"  - [{c['platform']}] {c['name']} ({c['key']}) -> {c['reason']}")
        for p, err in (res.get("probe_errors") or {}).items():
            print(f"  ! 平台 {p} 探测失败：{err}")
        ctx.close()
        return 0
    platforms = [args.platform] if args.platform else [p for p in ALL_LIVE_PLATFORMS if ctx.config.get(f"sources.{p}.enabled")]
    if not platforms:
        print(f"没有启用的平台。用 --platform {'|'.join(ALL_LIVE_PLATFORMS)} 指定，或先在「情报源」页面启用。")
    code = 0
    for p in platforms:
        try:
            res = asyncio.run(refresh_groups(ctx, p))
            print(f"{p}：新增 {res['added']}，更新 {res['updated']}，共 {res['total']} 个群")
        except ApiError as exc:
            code = 1
            print(f"{p}：{exc.message}" + (f"（{exc.hint}）" if exc.hint else ""))
    ctx.close()
    return code


def cmd_init(args: argparse.Namespace) -> int:
    ctx = _app()
    print("初始化完成：")
    print(f"  设置   {ctx.paths.settings}")
    print(f"  密钥   {ctx.paths.secrets}（访问令牌已生成，不会显示在这里）")
    print(f"  数据库 {ctx.paths.db}（版本 {ctx.db.user_version}）")
    print(f"  默认通道：{'、'.join(c['name'] for c in ctx.store.list_channels()) or '无'}；"
          f"定时任务：{'、'.join(s['name'] + ' ' + s['cron'] for s in ctx.store.list_schedules()) or '无'}")
    ctx.close()
    return 0


def cmd_demand_radar(args: argparse.Namespace) -> int:
    from bureau.core.demand_radar import format_demand_radar_text, query_demand_radar

    ctx = _app()
    try:
        gkeys = [x.strip() for x in (args.group_keys or "").split(",") if x.strip()] or None
        res = query_demand_radar(
            ctx,
            hours=args.hours,
            limit=args.limit,
            platform=args.platform,
            group_keys=gkeys,
            check_stock=not args.no_stock,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(format_demand_radar_text(res))
        return 0
    finally:
        ctx.close()


def build_parser() -> argparse.ArgumentParser:
    from bureau.core.constants import ALL_LIVE_PLATFORMS

    p = argparse.ArgumentParser(prog="python -m bureau", description="情报局工作台")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="启动工作台服务（默认 127.0.0.1）")
    s.add_argument("--host", default=None, help="监听地址（绑定非回环地址前须开启远程模式并设置 ≥10 位口令）")
    s.add_argument("--port", type=int, default=None)
    s.add_argument("--open", action="store_true", help="启动后打开浏览器")
    s.add_argument("--exit-when-idle", type=float, default=0, metavar="秒",
                   help="所有大屏页面都关闭、且没有任务在运行，持续这么多秒后自动退出（0 = 一直运行）")
    s.set_defaults(func=cmd_serve)
    r = sub.add_parser("run", help="立即运行一次流水线")
    r.add_argument("--demo", action="store_true", help="使用演示数据")
    r.add_argument("--dry-run", action="store_true", help="只生成报告，不投递")
    r.add_argument("--platforms", default="", help=f"逗号分隔：{','.join(ALL_LIVE_PLATFORMS)}")
    r.add_argument("--window-hours", type=int, default=None, help="窗口小时数（默认自上次成功运行起）")
    r.set_defaults(func=cmd_run)
    d = sub.add_parser("doctor", help="体检")
    d.set_defaults(func=cmd_doctor)
    dm = sub.add_parser("demo", help="演示数据")
    dm.add_argument("action", choices=["seed", "clear"])
    dm.add_argument("--keep", action="store_true", help="seed 时保留已有演示数据的时间锚点")
    dm.add_argument("--scale", type=float, default=None, help="数据量倍数（默认 1.0）")
    dm.set_defaults(func=cmd_demo)
    g = sub.add_parser("groups", help="群列表与废旧群自愈")
    g.add_argument("action", choices=["refresh", "prune-stale"])
    g.add_argument("--platform", choices=list(ALL_LIVE_PLATFORMS), default=None)
    g.add_argument("--probe", action="store_true", help="prune-stale 时实时比对平台群列表")
    g.add_argument("--name-suffix", default=None, help="prune-stale 时仅过滤特定名称后缀的失效群")
    g.add_argument("--apply", action="store_true", help="prune-stale 时正式落盘（默认仅 dry-run 预览）")
    g.set_defaults(func=cmd_groups)
    i = sub.add_parser("init", help="初始化配置与数据库")
    i.set_defaults(func=cmd_init)
    dr = sub.add_parser("demand-radar", help="公开白名单群求资源 Top N 缺货热词榜（含引用 +1 权重）")
    dr.add_argument("--hours", type=int, default=24, help="回溯小时数（1~744，默认 24）")
    dr.add_argument("--limit", type=int, default=10, help="返回 Top 条数（1~50，默认 10）")
    dr.add_argument("--platform", default="qq", help="平台过滤（qq / all / wechat / feishu 等，默认 qq）")
    dr.add_argument("--group-keys", default="", help="可选：逗号分隔的群 key 白名单子集")
    dr.add_argument("--no-stock", action="store_true", help="跳过外部网盘工作台库存比对")
    dr.add_argument("--json", action="store_true", help="输出 JSON 格式（供脚本或自动化调用）")
    dr.set_defaults(func=cmd_demand_radar)
    return p


def main(argv: list[str] | None = None) -> int:
    setup_stdio()
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("已中断")
        return 130
