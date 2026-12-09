"""M2 工人 3/4 专项测试：链接金库 API、NDA 双闸导出、原子写 manifest、CSV 防误判与通用异步 WDA 单日切片补采。"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from bureau.api import create_app
from bureau.collectors.base import CollectorContext
from bureau.collectors.wechat_wda import WdaCollector
from bureau.contracts import GroupInfo, Platform

BASE = "http://127.0.0.1:8765"
TZ8 = timezone(timedelta(hours=8))
FAKE_HEX_KEY = "abcd1234" * 8


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=TZ8)


def _ts(s: str) -> int:
    return int(_dt(s).timestamp())


def _wda_msg(i: int, when: str, text: str = "") -> dict[str, Any]:
    return {
        "id": f"message_0:Msg:{i}",
        "localId": i,
        "serverId": 50000 + i,
        "serverIdStr": str(50000 + i),
        "type": 1,
        "createTime": _ts(when),
        "renderType": "text",
        "senderUsername": f"wxid_sender_{i % 5}",
        "senderDisplayName": f"测试群友{i % 5}",
        "isSent": False,
        "content": text or f"消息内容-{i}",
    }


@pytest.fixture
def client(app):
    with TestClient(create_app(app, background=False), base_url=BASE) as c:
        c.token = c.get("/api/session").json()["token"]
        c.headers.update({"X-Bureau-Token": c.token})
        yield c


def _seed_group(app, key: str, name: str, *, platform: str = "wechat", whitelisted: bool = True,
                confidential: bool = False, export_safe: bool = False) -> dict[str, Any]:
    plat = Platform(platform)
    nid = key.split(":", 1)[1] if ":" in key else key
    g, _ = app.store.upsert_group(
        GroupInfo(platform=plat, native_id=nid, name=name),
        whitelisted=whitelisted,
        confidential=confidential,
    )
    if export_safe and not confidential:
        g = app.store.set_group_export_safe(g["key"], True)
    return g


def _seed_link(
    app,
    *,
    norm_url: str,
    kind: str = "netdisk",
    provider: str | None = "quark",
    passcode: str | None = "ab12",
    title: str = "开源资产包",
    summary_cn: str = "测试摘要",
    license_spdx: str | None = None,
    license_grade: str = "unknown",
    commercial_fit: str = "unknown",
    risk_flag: str = "none",
    biz_tracks: list[str] | None = None,
    meta: dict[str, Any] | None = None,
    group_key: str,
    group_name: str,
    confidential: int = 0,
    seen_at: str = "2026-12-06T12:00:00+08:00",
    source_field: str = "text",
) -> int:
    lid, _ = app.store.upsert_extracted_link(
        norm_url,
        kind=kind,
        provider=provider,
        passcode=passcode,
        passcode_confidence="explicit" if passcode else "none",
        title=title,
        summary_cn=summary_cn,
        license_spdx=license_spdx,
        license_grade=license_grade,
        commercial_fit=commercial_fit,
        risk_flag=risk_flag,
        biz_tracks=biz_tracks or ["ai_tools"],
        meta=meta or {},
        seen_at=seen_at,
    )
    app.store.upsert_link_mention(
        lid,
        group_key=group_key,
        group_name=group_name,
        platform=group_key.split(":", 1)[0] if ":" in group_key else "wechat",
        sender_masked="群***友",
        sent_at=seen_at,
        source_field=source_field,
        extract_code=passcode,
        context_snippet=f"{title} {norm_url}",
        confidential=confidential,
    )
    return lid


# ================================================================
# 1. WDA 单日切片 fetch_window_sliced
# ================================================================

def test_wda_fetch_window_sliced_bypasses_total_cap_and_triggers_decrypt(tmp_path):
    """6 天跨天多页超过单次 total cap 时全部保留，且实时过期时提前探测并刷新 /api/decrypt。"""
    # 构造 6 天（2026-11-01 ~ 2026-11-06），每天 4 条消息，共 24 条；
    # 先加 2 条超出窗口的新消息（11-07）验证 seek 跳过，以及 1 条早于窗口的老消息（10-31）验证终止。
    all_msgs: list[dict[str, Any]] = [
        _wda_msg(902, "2026-11-07 10:00", "窗口后消息2"),
        _wda_msg(901, "2026-11-07 09:00", "窗口后消息1"),
    ]
    seq = 100
    for day in range(6, 0, -1):
        for hh in ("21:00", "16:00", "11:00", "08:00"):
            seq += 1
            all_msgs.append(_wda_msg(seq, f"2026-11-0{day} {hh}", f"day{day}-msg-{seq}"))
    all_msgs.append(_wda_msg(1, "2026-10-31 23:00", "窗口前老消息"))

    state = {"decrypted": False, "decrypt_calls": 0}
    page_size_mock = 3

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/chat/accounts":
            return httpx.Response(200, json={
                "status": "success",
                "accounts": ["wxid_test"],
                "default_account": "wxid_test",
                "accountInfos": [{
                    "account": "wxid_test",
                    "realtimeAvailable": True,
                    "hasDecryptedDbs": True,
                    "dbKeyPresent": True,
                    "dbStoragePath": r"D:\mock\db_storage",
                }],
            })
        if path == "/api/chat/sessions":
            return httpx.Response(200, json={
                "status": "success",
                "source": "decrypted",
                "sourceRequested": "auto",
                "sourceFallback": True,
                "sourceFallbackReason": "Native core fixed expiration time",
                "sessions": [],
            })
        if path == "/api/keys":
            return httpx.Response(200, json={
                "status": "success",
                "keys": {"db_key": FAKE_HEX_KEY, "db_key_source_db_storage_path": r"D:\mock\db_storage"},
            })
        if path == "/api/decrypt":
            state["decrypt_calls"] += 1
            state["decrypted"] = True
            return httpx.Response(200, json={
                "status": "completed",
                "total_databases": 8,
                "success_count": 8,
                "failure_count": 0,
                "failed_files": [],
            })
        if path == "/api/chat/messages":
            assert request.url.params.get("source") == "decrypted"
            off = int(request.url.params.get("offset", "0"))
            chunk = all_msgs[off : off + page_size_mock]
            return httpx.Response(200, json={
                "status": "success",
                "source": "decrypted",
                "hasMore": off + page_size_mock < len(all_msgs),
                "messages": chunk,
            })
        return httpx.Response(404, json={"detail": "not found"})

    http = httpx.MockTransport(handler)
    ctx = CollectorContext(platform=Platform.WECHAT, settings={}, secrets={}, data_dir=tmp_path)
    collector = WdaCollector(ctx, transport=http)
    try:
        # 若使用旧 fetch_messages(..., limit=5)，会被 5 条硬截断；
        old_res = asyncio.run(
            collector.fetch_messages(
                GroupInfo(platform=Platform.WECHAT, native_id="100001@chatroom", name="测试群"),
                _dt("2026-11-01 00:00:00"),
                _dt("2026-11-07 00:00:00"),
                limit=5,
            )
        )
        assert len(old_res.messages) == 5 and old_res.complete is False

        # 使用单日切片 fetch_window_sliced(max_per_day=5, max_pages_per_day=30)：
        # 6 天 * 4 条 = 24 条 > 5，全部无损拉回且 complete=True！
        sliced_res = asyncio.run(
            collector.fetch_window_sliced(
                "100001@chatroom",
                _dt("2026-11-01 00:00:00"),
                _dt("2026-11-07 00:00:00"),
                max_per_day=5,
                max_pages_per_day=30,
                group_name="测试群",
            )
        )
        assert state["decrypt_calls"] == 1
        assert sliced_res.complete is True
        assert len(sliced_res.messages) == 24
        assert sliced_res.messages[0].sent_at < sliced_res.messages[-1].sent_at
    finally:
        asyncio.run(collector.aclose())


def test_wda_fetch_window_sliced_per_day_cap_does_not_drop_earlier_days(tmp_path):
    """某天消息超单日 max_per_day 上限时仅截断当天，更早日期仍完整保留；超 max_pages_per_day 安全终止。"""
    msgs = [
        _wda_msg(10, "2026-11-03 20:00", "d3-a"),
        _wda_msg(9, "2026-11-03 18:00", "d3-b"),
        _wda_msg(8, "2026-11-03 16:00", "d3-c"),
        _wda_msg(7, "2026-11-02 15:00", "d2-a"),
        _wda_msg(6, "2026-11-02 10:00", "d2-b"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat/accounts":
            return httpx.Response(200, json={"status": "success", "accounts": ["wxid_me"], "default_account": "wxid_me"})
        if request.url.path == "/api/chat/sessions":
            return httpx.Response(200, json={"status": "success", "sessions": []})
        if request.url.path == "/api/chat/messages":
            off = int(request.url.params.get("offset", "0"))
            chunk = msgs[off : off + 1]
            return httpx.Response(200, json={"status": "success", "hasMore": off + 1 < len(msgs), "messages": chunk})
        return httpx.Response(404)

    c = WdaCollector(CollectorContext(platform=Platform.WECHAT, settings={}, secrets={}, data_dir=tmp_path),
                     transport=httpx.MockTransport(handler))
    try:
        res = asyncio.run(c.fetch_window_sliced("100001@chatroom", _dt("2026-11-02 00:00"), _dt("2026-11-04 00:00"),
                                                max_per_day=2, max_pages_per_day=10))
        assert res.complete is False
        assert any("2026-11-03" in w for w in res.warnings)
        texts = [m.text for m in res.messages]
        # 11-03 仅保留最新 2 条（d3-a, d3-b），但 11-02 的两条全部保留！
        assert "d3-a" in texts and "d3-b" in texts and "d3-c" not in texts
        assert "d2-a" in texts and "d2-b" in texts
    finally:
        asyncio.run(c.aclose())


# ================================================================
# 2. 链接金库 API、NDA 双闸与安全导出
# ================================================================

def test_links_query_today_gold_and_state(client, app):
    g_safe = _seed_group(app, "wechat:100001001@chatroom", "开源工具公开群", export_safe=True)
    g_unauth = _seed_group(app, "wechat:100002002@chatroom", "普通交流未授权群", export_safe=False)
    g_conf = _seed_group(app, "wechat:100003003@chatroom", "签约涉密群", confidential=True)

    now_iso = app.store.now_iso()
    id_nd = _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/PackSafe01",
        kind="netdisk",
        provider="quark",
        passcode="qk11",
        title="公开网盘高热资源",
        biz_tracks=["ai_tools"],
        group_key=g_safe["key"],
        group_name=g_safe["name"],
        seen_at=now_iso,
    )
    id_unauth = _seed_link(
        app,
        norm_url="https://pan.baidu.com/s/1UnauthPack02",
        kind="netdisk",
        provider="baidu",
        passcode="bd22",
        title="未授权群公开网盘",
        biz_tracks=["dev_opensource"],
        group_key=g_unauth["key"],
        group_name=g_unauth["name"],
        seen_at=now_iso,
    )
    id_gh = _seed_link(
        app,
        norm_url="https://github.com/example/open-kit",
        kind="github",
        provider=None,
        passcode=None,
        title="example/open-kit",
        license_spdx="MIT",
        license_grade="green",
        commercial_fit="green",
        biz_tracks=["dev_opensource"],
        meta={"stars": 12500, "language": "Python", "has_win_release": True},
        group_key=g_safe["key"],
        group_name=g_safe["name"],
        seen_at=now_iso,
    )
    id_conf = _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/SecretOnly99",
        kind="netdisk",
        provider="quark",
        passcode="9999",
        title="涉密内部资料",
        group_key=g_conf["key"],
        group_name=g_conf["name"],
        confidential=1,
        seen_at=now_iso,
    )

    # 公开接口禁止传入 confidential=1
    assert client.get("/api/links", params={"confidential": "1"}).status_code == 403
    assert client.get("/api/links/today-gold", params={"confidential": "1"}).status_code == 403

    # 查询全量：涉密链接绝不出现
    r = client.get("/api/links", params={"limit": 50})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    got_ids = {x["id"] for x in body["items"]}
    assert {id_nd, id_unauth, id_gh} <= got_ids
    assert id_conf not in got_ids
    assert body["counts"]["netdisk"] == 2
    assert body["counts"]["github"] == 1
    assert isinstance(body["tracks"], list) and len(body["tracks"]) >= 1

    # exportable_only=true 仅返回来自 export_safe=1 公开群的资源
    r_exp = client.get("/api/links", params={"exportable_only": "true"})
    exp_ids = {x["id"] for x in r_exp.json()["items"]}
    assert {id_nd, id_gh} == exp_ids
    assert id_unauth not in exp_ids

    # 今日金矿
    gold = client.get("/api/links/today-gold").json()
    assert gold["ok"] is True
    assert [x["id"] for x in gold["netdisk_top10"]] and id_conf not in [x["id"] for x in gold["netdisk_top10"]]
    assert [x["id"] for x in gold["github_top5"]] == [id_gh]
    assert gold["stats"]["public_netdisk"] == 2
    assert gold["stats"]["exportable_netdisk"] == 1
    assert gold["stats"]["unauthorized_netdisk_groups"] == 1

    # 详情接口（含 mentions & 涉密 404 隔离）
    d_ok = client.get(f"/api/links/{id_nd}")
    assert d_ok.status_code == 200 and len(d_ok.json()["item"]["mentions"]) == 1
    assert client.get(f"/api/links/{id_conf}").status_code == 404

    # 状态更新后今日金矿自动排除
    st = client.post(f"/api/links/{id_nd}/state", json={"handled_state": "exported"})
    assert st.status_code == 200 and st.json() == {"ok": True, "link_id": id_nd, "handled_state": "exported"}
    gold2 = client.get("/api/links/today-gold").json()
    assert id_nd not in [x["id"] for x in gold2["netdisk_top10"]]
    assert client.post("/api/links/999999/state", json={"handled_state": "ignored"}).status_code == 404
    assert client.post(f"/api/links/{id_nd}/state", json={"handled_state": "bad"}).status_code == 400


def test_export_safe_groups_nda_and_high_risk_hint(client, app):
    g_normal = _seed_group(app, "wechat:100001001@chatroom", "Python 开源交流群")
    g_vip = _seed_group(app, "wechat:100002002@chatroom", "实战训练营 VIP 内部群")
    g_conf = _seed_group(app, "wechat:100003003@chatroom", "客户签约保密群", confidential=True)

    _seed_link(app, norm_url="https://pan.quark.cn/s/VipPack01", group_key=g_vip["key"], group_name=g_vip["name"])
    _seed_link(app, norm_url="https://pan.quark.cn/s/VipPack02", group_key=g_vip["key"], group_name=g_vip["name"])
    _seed_link(app, norm_url="https://pan.quark.cn/s/NormPack01", group_key=g_normal["key"], group_name=g_normal["name"])

    res = client.get("/api/links/export-safe-groups")
    assert res.status_code == 200
    groups = res.json()["groups"]
    by_key = {g["group_key"]: g for g in groups}

    # 按含网盘条数降序排列（VIP 2 条在前，普通 1 条在后）
    keys_order = [g["group_key"] for g in groups]
    assert keys_order.index(g_vip["key"]) < keys_order.index(g_normal["key"])
    assert by_key[g_vip["key"]]["high_risk_hint"] is True
    assert by_key[g_normal["key"]]["high_risk_hint"] is False
    assert by_key[g_conf["key"]]["confidential"] is True

    # 严禁一键全选放行参数
    for bad_key in ("all", "select_all", "allow_all", "enable_all"):
        r_bad = client.put("/api/links/export-safe-groups", json={bad_key: True, "updates": []})
        assert r_bad.status_code == 400 and r_bad.json()["error"]["code"] == "bulk_export_safe_forbidden"

    # 对 confidential=1 涉密群强拒设 export_safe=1 返回 400
    r_conf = client.put(
        "/api/links/export-safe-groups",
        json={"updates": [{"group_key": g_conf["key"], "export_safe": True}]},
    )
    assert r_conf.status_code == 400
    assert r_conf.json()["error"]["code"] == "CONFIDENTIAL_EXPORT_FORBIDDEN"

    # 逐群显式放行公开群正常生效
    r_ok = client.put(
        "/api/links/export-safe-groups",
        json={"updates": [{"group_key": g_normal["key"], "export_safe": True}]},
    )
    assert r_ok.status_code == 200 and r_ok.json()["updated"] == 1
    assert app.store.get_group(g_normal["key"])["export_safe"] is True


def test_export_formats_nda_gate_csv_cleaning_atomic_manifest_and_bundle_md(client, app):
    g_safe = _seed_group(app, "wechat:100001001@chatroom", "公开已授权群", export_safe=True)
    g_unauth = _seed_group(app, "wechat:100002002@chatroom", "公开未授权群", export_safe=False)
    g_conf = _seed_group(app, "wechat:100003003@chatroom", "涉密群", confidential=True)

    # 1) 合法可导出网盘（故意带“链接：”字样测试 CSV 清洗）
    id_safe_nd = _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/SafeCaseAaBb",
        kind="netdisk",
        provider="quark",
        passcode="qk78",
        title="链接：高效工作流包",
        summary_cn="含链接：详情见下方说明\n第二行简介",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )
    # 2) 未授权群网盘
    id_unauth_nd = _seed_link(
        app,
        norm_url="https://pan.baidu.com/s/1UnauthOnly",
        kind="netdisk",
        provider="baidu",
        passcode="bd11",
        title="未授权网盘",
        group_key=g_unauth["key"],
        group_name=g_unauth["name"],
    )
    # 3) 跨群污染：既在公开授权群出现，也在涉密群出现 -> NDA 一票否决绝不导出！
    id_mixed = _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/MixedSecret01",
        kind="netdisk",
        provider="quark",
        passcode="mx00",
        title="跨群涉密污染链接",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
        confidential=0,
    )
    app.store.upsert_link_mention(
        id_mixed,
        group_key=g_conf["key"],
        group_name=g_conf["name"],
        platform="wechat",
        sender_masked="内***部",
        sent_at=app.store.now_iso(),
        source_field="text",
        confidential=1,
    )
    # 4) 绿灯可商用 GitHub 与黄灯 GPL GitHub
    id_gh_green = _seed_link(
        app,
        norm_url="https://github.com/org/mit-tool",
        kind="github",
        provider=None,
        passcode=None,
        title="org/mit-tool",
        summary_cn="MIT 绿灯小工具",
        license_spdx="MIT",
        license_grade="green",
        commercial_fit="green",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )
    id_gh_yellow = _seed_link(
        app,
        norm_url="https://github.com/org/gpl-tool",
        kind="github",
        provider=None,
        passcode=None,
        title="org/gpl-tool",
        summary_cn="GPLv3 黄灯项目",
        license_spdx="GPL-3.0",
        license_grade="yellow",
        commercial_fit="yellow",
        group_key=g_safe["key"],
        group_name=g_safe["name"],
    )

    # A. 仅选涉密/未授权条目导出 -> NDA 双闸拦截 400
    r_blk = client.post("/api/links/export", json={"format": "manifest_json", "link_ids": [id_unauth_nd, id_mixed]})
    assert r_blk.status_code == 400 and r_blk.json()["error"]["code"] == "nda_export_blocked"

    # B. 混传 id_safe_nd + id_mixed + id_unauth_nd -> 后端强制双闸，仅导出 id_safe_nd，原子写 netdisk_manifest.json
    r_man = client.post(
        "/api/links/export",
        json={
            "format": "manifest_json",
            "link_ids": [id_safe_nd, id_mixed, id_unauth_nd],
            "write_local_manifest": True,
        },
    )
    assert r_man.status_code == 200
    d_man = r_man.json()
    assert d_man["count"] == 1
    manifest = d_man["manifest"]
    assert manifest["schema"] == "intel-bureau-netdisk-manifest/v1"
    assert len(manifest["items"]) == 1
    m_item = manifest["items"][0]
    assert set(m_item.keys()) == {
        "title", "shareUrl", "passcode", "provider", "category", "aliases",
        "tags", "summary", "sourceGroup", "mentionCount", "licenseGrade", "discoveredAt",
    }
    assert m_item["shareUrl"] == "https://pan.quark.cn/s/SafeCaseAaBb"
    assert m_item["passcode"] == "qk78"

    disk_path = app.paths.data / "exports" / "netdisk_manifest.json"
    assert disk_path.is_file()
    assert json.loads(disk_path.read_text(encoding="utf-8")) == manifest
    # 确认同目录无残留 .tmp 临时文件
    assert not list((app.paths.data / "exports").glob("*.tmp"))

    # C. CSV 防 Excel 乱码 UTF-8 BOM + 中文友好表头 & 清洗“链接：”防误判；并验证 csv_raw 兼容英文表头
    r_csv = client.post("/api/links/export", json={"format": "csv", "link_ids": [id_safe_nd]})
    assert r_csv.status_code == 200
    csv_text = r_csv.json()["content"]
    assert csv_text.startswith("\ufeff")
    assert "链接：" not in csv_text and "链接:" not in csv_text
    rows = list(csv.reader(io.StringIO(csv_text.lstrip("\ufeff"))))
    assert rows[0] == [
        "标题", "链接地址", "提取码", "来源平台", "分类", "标签",
        "别名", "中文简介", "来源群", "开源许可", "发现时间",
    ]
    assert rows[1][0] == "高效工作流包"
    assert rows[1][1] == "https://pan.quark.cn/s/SafeCaseAaBb"
    assert rows[1][2] == "qk78"

    r_csv_raw = client.post("/api/links/export", json={"format": "csv_raw", "link_ids": [id_safe_nd]})
    assert r_csv_raw.status_code == 200
    raw_rows = list(csv.reader(io.StringIO(r_csv_raw.json()["content"])))
    assert raw_rows[0] == [
        "title", "share_url", "passcode", "provider", "category", "tags",
        "aliases", "summary", "source_group", "license_grade", "discovered_at",
    ]

    # D. TXT 格式（含分类、中文简介、链接/提取码与来源群）
    r_txt = client.post("/api/links/export", json={"format": "txt", "link_ids": [id_safe_nd]})
    assert r_txt.status_code == 200
    txt_content = r_txt.json()["content"]
    assert txt_content.startswith("[夸克网盘] 链接：高效工作流包 — 含链接：详情见下方说明 第二行简介\n")
    assert "https://pan.quark.cn/s/SafeCaseAaBb 提取码：qk78" in txt_content
    assert "来源群：公开已授权群" in txt_content

    # E. bundle_md：开源协议绿灯合规过滤 + 声明 + mark_exported 仅标记真正导出项
    r_md = client.post(
        "/api/links/export",
        json={"format": "bundle_md", "link_ids": [id_gh_green, id_gh_yellow], "mark_exported": True},
    )
    assert r_md.status_code == 200
    d_md = r_md.json()
    assert d_md["count"] == 1
    assert d_md["skipped_non_green"] == 1
    md_text = d_md["content"]
    assert "https://github.com/org/mit-tool" in md_text
    assert "MIT" in md_text
    assert "开源代整理非官方出品" in md_text
    assert "gpl-tool" not in md_text
    assert app.store.get_link(id_gh_green)["handled_state"] == "exported"
    assert app.store.get_link(id_gh_yellow)["handled_state"] == "new"


# ================================================================
# 3. 通用异步 WDA 空白窗补采端点（分片让锁、不污染 cursors、不触发报告）
# ================================================================

def test_async_backfill_window_chunks_and_preserves_cursors_and_reports(client, app, monkeypatch):
    g_pub = _seed_group(app, "wechat:100001001@chatroom", "公开群")
    g_conf = _seed_group(app, "wechat:100003003@chatroom", "涉密群", confidential=True)

    # 预先写入正常增量游标，验证补采绝不篡改 cursors！
    app.store.set_cursor(
        g_pub["key"],
        last_ts="2026-12-08T08:00:00+08:00",
        last_native_id="cursor_keep_pub",
        collector_cursor="c_pub_v1",
    )
    app.store.set_cursor(
        g_conf["key"],
        last_ts="2026-12-08T09:00:00+08:00",
        last_native_id="cursor_keep_conf",
        collector_cursor="c_conf_v1",
    )

    # 构造公开群与涉密群各自 1,100 条消息，测试 500 条分片写入（500 + 500 + 100）及自动 link_vault 抽链 + NDA 隔离
    pub_pool = [
        _wda_msg(i, "2026-12-03 10:00", f"公开补采消息 {i} https://pan.quark.cn/s/PubBf{i % 5}")
        for i in range(1, 1101)
    ]
    conf_pool = [
        _wda_msg(i, "2026-12-03 10:00", f"涉密补采消息 {i} https://pan.quark.cn/s/ConfBf{i % 5}")
        for i in range(1, 1101)
    ]

    def wda_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/chat/accounts":
            return httpx.Response(200, json={"status": "success", "accounts": ["wxid_me"], "default_account": "wxid_me"})
        if path == "/api/chat/sessions":
            return httpx.Response(200, json={"status": "success", "sessions": []})
        if path == "/api/chat/messages":
            off = int(request.url.params.get("offset", "0"))
            uname = request.url.params.get("username", "")
            pool = conf_pool if uname == "100003003@chatroom" else pub_pool
            chunk = pool[off : off + 500]
            return httpx.Response(200, json={"status": "success", "hasMore": off + 500 < len(pool), "messages": chunk})
        return httpx.Response(404)

    monkeypatch.setattr(
        "bureau.api.routes_sources.create_collector",
        lambda ctx, platform, adapter_key=None: WdaCollector(
            CollectorContext(platform=Platform.WECHAT, settings={}, secrets={}, data_dir=ctx.paths.data, tz=ctx.tz),
            transport=httpx.MockTransport(wda_handler),
        ),
    )

    insert_batches: list[int] = []
    orig_insert = app.store.insert_messages

    def spy_insert(msgs, *, source="collect"):
        batch = list(msgs)
        insert_batches.append(len(batch))
        return orig_insert(batch, source=source)

    monkeypatch.setattr(app.store, "insert_messages", spy_insert)

    # 监听公开事件发布（记录所有 bus.publish 调用，验证不泄漏涉密群名且标了 confidential=1 隔离）
    published_events: list[tuple[str, Any, int]] = []
    orig_publish = app.bus.publish

    def spy_publish(type_: str, data: Any = None, *, confidential: int | bool = 0) -> None:
        published_events.append((type_, data, 1 if confidential else 0))
        orig_publish(type_, data, confidential=confidential)

    monkeypatch.setattr(app.bus, "publish", spy_publish)

    # 参数校验
    assert client.post("/api/sources/backfill-window", json={"source_type": "qq.onebot", "start_date": "2026-12-01", "end_date": "2026-12-05"}).status_code == 400
    assert client.post("/api/sources/backfill-window", json={"source_type": "wechat.wda", "start_date": "2026-12-05", "end_date": "2026-12-01"}).status_code == 400
    assert client.post("/api/sources/backfill-window", json={"source_type": "wechat.wda", "start_date": "bad-date", "end_date": "2026-12-05"}).status_code == 400
    assert client.get("/api/sources/backfill-window/not-exists").status_code == 404

    r_start = client.post(
        "/api/sources/backfill-window",
        json={"source_type": "wechat.wda", "start_date": "2026-12-02", "end_date": "2026-12-04"},
    )
    assert r_start.status_code == 202
    job_id = r_start.json()["job_id"]

    snap = None
    for _ in range(100):
        poll = client.get(f"/api/sources/backfill-window/{job_id}")
        assert poll.status_code == 200
        snap = poll.json()
        if snap["status"] in ("done", "failed"):
            break
        time.sleep(0.03)

    assert snap is not None and snap["status"] == "done"
    assert snap["groups_total"] == 2 and snap["groups_done"] == 2
    assert snap["messages_fetched"] == 2200
    assert snap["messages_inserted"] == 2200
    assert snap["progress"] == 100
    # 500 条分片写库（每个群 500, 500, 100 -> 共 6 批）
    assert insert_batches == [500, 500, 100, 500, 500, 100]

    # 游标 100% 保持原样，未受补采污染！
    cur_pub = app.store.get_cursor(g_pub["key"])
    cur_conf = app.store.get_cursor(g_conf["key"])
    assert cur_pub["last_ts"] == "2026-12-08T08:00:00+08:00" and cur_pub["last_native_id"] == "cursor_keep_pub"
    assert cur_conf["last_ts"] == "2026-12-08T09:00:00+08:00" and cur_conf["last_native_id"] == "cursor_keep_conf"

    # 绝不触发报告或流水线运行
    runs, total_runs = app.store.list_runs(limit=10, offset=0)
    assert total_runs == 0 and runs == []
    reports, total_reports = app.store.list_reports(limit=10, offset=0)
    assert total_reports == 0 and reports == []

    # 检查公开 SSE 事件中不含涉密群真实名，且涉密群进度事件带 confidential=1 隔离
    public_events = [json.dumps(d, ensure_ascii=False) for _, d, c in published_events if c == 0]
    assert "涉密群" not in "\n".join(public_events)
    assert "100003003@chatroom" not in "\n".join(public_events)

    # 验证补采自动触发 link_vault 抽链，且公开链接可见、涉密链接严格隔离
    assert snap["links_extracted"] >= 10
    links_res = client.get("/api/links", params={"kind": "netdisk", "limit": 50}).json()
    urls = {x["norm_url"] for x in links_res["items"]}
    assert "https://pan.quark.cn/s/PubBf0" in urls
    assert "https://pan.quark.cn/s/ConfBf0" not in urls


def test_manual_paste_and_three_source_backfill_endpoints(client, app):
    # 1. 手动贴正文参数校验
    assert client.post("/api/links/manual-paste", json={"text": "   "}).status_code == 400
    assert client.post(
        "/api/links/manual-paste",
        json={"text": "https://pan.quark.cn/s/AbCd", "source_url": "javascript:alert(1)"},
    ).status_code == 400

    # 2. 手动贴正文一键挖出网盘 + 提取码 + 夸克口令 + GitHub + 精品站（confidential=0, source_field='manual_paste'）
    paste_text = (
        "推荐这套自动化合集：\n"
        "1) 夸克资源 https://pan.quark.cn/s/MpQuarkCase9 提取码：mp99\n"
        "2) 夸克口令 /~MpTokenCase1~:/ 提取码：tk11\n"
        "3) 开源仓库 https://github.com/astral-sh/uv\n"
        "4) 工具站 https://huggingface.co/spaces/demo/app\n"
    )
    r_mp = client.post(
        "/api/links/manual-paste",
        json={
            "text": paste_text,
            "source_title": "精选效率文章",
            "source_url": "https://mp.weixin.qq.com/s/manualTestPost1",
        },
    )
    assert r_mp.status_code == 200
    d_mp = r_mp.json()
    assert d_mp["ok"] is True and d_mp["count"] >= 4
    by_url = {x["norm_url"]: x for x in d_mp["extracted"]}
    assert by_url["https://pan.quark.cn/s/MpQuarkCase9"]["passcode"] == "mp99"
    assert "https://github.com/astral-sh/uv" in by_url
    assert "https://huggingface.co/spaces/demo/app" in by_url
    # 验证写入了 source_field='manual_paste' 与 confidential=0
    lid = by_url["https://pan.quark.cn/s/MpQuarkCase9"]["id"]
    mentions = app.store.get_link_mentions(lid, public_only=True)
    assert mentions and mentions[0]["source_field"] == "manual_paste" and int(mentions[0]["confidential"]) == 0

    # 3. 三源回填：准备 1 个白名单群历史消息 + 1 个历史报告资源 + 1 条知识库链接
    g_pub = _seed_group(app, "wechat:100001001@chatroom", "回填测试群")
    from bureau.contracts import MessageKind, RawMessage

    app.store.insert_messages(
        [
            RawMessage(
                platform=Platform.WECHAT,
                group_native_id="100001001@chatroom",
                group_name="回填测试群",
                native_id="bf_m1",
                sender_id="u1",
                sender_name="张三",
                sent_at=_dt("2026-12-01 10:00:00"),
                kind=MessageKind.TEXT,
                text="历史群消息网盘 https://pan.baidu.com/s/1HistMsgAaBb 提取码 hist",
            )
        ],
        source="import",
    )
    app.db.execute(
        "INSERT INTO reports(id, run_id, title, date_label, window_label, window_start, window_end, "
        "is_demo, dry_run, items_total, headlines, judgments, stats, full_md, summary_md, summary_text, "
        "files, v2_data, confidential, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "rep-bf-1",
            "run-bf-1",
            "历史报告",
            "2026-11-20",
            "11-19 ~ 11-20",
            "2026-11-19T00:00:00+08:00",
            "2026-11-20T00:00:00+08:00",
            0,
            0,
            1,
            "[]",
            "[]",
            "{}",
            "",
            "",
            "",
            "{}",
            json.dumps(
                {
                    "resources": [
                        {
                            "url": "https://drive.uc.cn/s/HistReportUc01",
                            "title": "历史报告抢救 UC 网盘",
                            "code": "uc88",
                            "group_name": g_pub["name"],
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            0,
            "2026-11-20T08:00:00+08:00",
        ),
    )
    app.db.execute(
        "INSERT INTO kb_articles(id, scope, title, category, tags, hook, risk_flags, fingerprint, keywords, "
        "links, body_md, sources, first_day, last_day, confidential, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "kb-bf-1",
            "live",
            "历史知识库工具汇总",
            "效率工具",
            "[]",
            "",
            "[]",
            "fp-kb-bf-1",
            "[]",
            json.dumps(["https://github.com/fastapi/fastapi"]),
            "文档内附 https://pan.xunlei.com/s/HistKbXl01",
            json.dumps([{"group_name": g_pub["name"]}], ensure_ascii=False),
            "2026-11-18",
            "2026-11-18",
            0,
            "2026-11-18T10:00:00+08:00",
            "2026-11-18T10:00:00+08:00",
        ),
    )

    r_bf = client.post("/api/links/backfill", json={})
    assert r_bf.status_code == 200
    bf_body = r_bf.json()
    assert bf_body["ok"] is True
    assert bf_body["stats"]["messages_scanned"] >= 1
    assert bf_body["stats"]["reports_scanned"] >= 1
    assert bf_body["stats"]["kb_scanned"] >= 1

    all_urls = {x["norm_url"] for x in client.get("/api/links", params={"limit": 100}).json()["items"]}
    assert "https://pan.baidu.com/s/1HistMsgAaBb" in all_urls
    assert "https://drive.uc.cn/s/HistReportUc01" in all_urls
    assert "https://github.com/fastapi/fastapi" in all_urls
    assert "https://pan.xunlei.com/s/HistKbXl01" in all_urls


def test_nda_flip_purges_local_manifest_and_blocks_state_sidechannel_and_manual_paste_taint(client, app):
    """验证涉密反转/撤权同步清理已落盘 local_manifest、state 接口防涉密侧信道越权、manual_paste 导出与涉密污染一票否决。"""
    g_a = _seed_group(app, "wechat:100008001@chatroom", "公开群A", export_safe=True)
    g_b = _seed_group(app, "wechat:100008002@chatroom", "公开群B", export_safe=True)
    g_sec = _seed_group(app, "wechat:100008003@chatroom", "保密群C", confidential=True)

    id_a = _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/FlipGroupA01",
        passcode="fa01",
        title="群A网盘",
        group_key=g_a["key"],
        group_name=g_a["name"],
    )
    id_b = _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/KeepGroupB02",
        passcode="kb02",
        title="群B网盘",
        group_key=g_b["key"],
        group_name=g_b["name"],
    )
    id_sec = _seed_link(
        app,
        norm_url="https://pan.quark.cn/s/SecretState99",
        passcode="sc99",
        title="涉密网盘",
        group_key=g_sec["key"],
        group_name=g_sec["name"],
        confidential=1,
    )

    # 1) POST /api/links/{id}/state 严禁探测或篡改涉密链接状态（必须返回一致 404）
    r_state_sec = client.post(f"/api/links/{id_sec}/state", json={"handled_state": "ignored"})
    assert r_state_sec.status_code == 404
    assert app.db.scalar("SELECT handled_state FROM extracted_links WHERE id=?", (id_sec,)) == "new"

    # 2) POST /api/links/export 严禁外部传入自定义输出路径参数
    r_bad_path = client.post(
        "/api/links/export",
        json={"format": "manifest_json", "link_ids": [id_a], "write_local_manifest": True, "manifest_path": "../evil.json"},
    )
    assert r_bad_path.status_code == 400 and r_bad_path.json()["error"]["code"] == "custom_manifest_path_forbidden"

    # 3) 手动贴正文入库的公开链接可直接导出；写入 local_manifest 包含 id_a, id_b 与 id_mp
    mp_res = client.post(
        "/api/links/manual-paste",
        json={"text": "手动收录 https://pan.quark.cn/s/ManualSafe03 提取码：mp03", "source_title": "手动精选专栏"},
    ).json()
    id_mp = mp_res["extracted"][0]["id"]
    assert mp_res["extracted"][0]["exportable"] is True

    r_exp = client.post(
        "/api/links/export",
        json={"format": "manifest_json", "link_ids": [id_a, id_b, id_mp], "write_local_manifest": True},
    )
    assert r_exp.status_code == 200 and r_exp.json()["count"] == 3
    disk_path = app.paths.data / "exports" / "netdisk_manifest.json"
    saved1 = json.loads(disk_path.read_text(encoding="utf-8"))
    assert {x["shareUrl"] for x in saved1["items"]} == {
        "https://pan.quark.cn/s/FlipGroupA01",
        "https://pan.quark.cn/s/KeepGroupB02",
        "https://pan.quark.cn/s/ManualSafe03",
    }

    # 4) 将公开群A 的 confidential 0 -> 1 反转（经 PATCH /api/groups/{key}）：已落盘 netdisk_manifest.json 必须立即自动抹除群A条目！
    r_patch = client.patch(f"/api/groups/{g_a['key']}", json={"confidential": True})
    assert r_patch.status_code == 200
    saved2 = json.loads(disk_path.read_text(encoding="utf-8"))
    assert {x["shareUrl"] for x in saved2["items"]} == {
        "https://pan.quark.cn/s/KeepGroupB02",
        "https://pan.quark.cn/s/ManualSafe03",
    }

    # 5) 若手动粘贴链接后来在涉密群C中也被提及 -> 涉密一票否决立即生效，且磁盘 netdisk_manifest.json 同步自动剔除！
    app.store.upsert_link_mention(
        id_mp,
        group_key=g_sec["key"],
        group_name=g_sec["name"],
        platform="wechat",
        sender_masked="密***员",
        sent_at=app.store.now_iso(),
        source_field="text",
        confidential=1,
    )
    saved3 = json.loads(disk_path.read_text(encoding="utf-8"))
    assert [x["shareUrl"] for x in saved3["items"]] == ["https://pan.quark.cn/s/KeepGroupB02"]

    # 6) 撤回群B 的 export_safe 授权 -> 磁盘 netdisk_manifest.json 同步自动清空为 items: []
    r_revoke = client.put(
        "/api/links/export-safe-groups",
        json={"updates": [{"group_key": g_b["key"], "export_safe": False}]},
    )
    assert r_revoke.status_code == 200
    saved4 = json.loads(disk_path.read_text(encoding="utf-8"))
    assert saved4["items"] == []
