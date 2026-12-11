"""公开群聊「求资源 Top 10 缺货热词榜」全链路单测。"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from bureau.api.app import create_app
from bureau.core import demand_radar as demand_radar_mod
from bureau.core.app import AppContext
from bureau.core.demand_radar import (
    _fetch_pan_library_titles,
    extract_demand_topics,
    format_demand_radar_text,
    is_demand_echo,
    query_demand_radar,
)


def _seed_group(
    ctx: AppContext,
    key: str,
    platform: str,
    name: str,
    *,
    whitelisted: int = 1,
    confidential: int = 0,
    is_demo: int = 0,
) -> None:
    now_iso = "2026-12-11T08:00:00+08:00"
    ctx.db.execute(
        """INSERT OR REPLACE INTO groups
           (key, platform, native_id, name, whitelisted, confidential, is_demo, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [key, platform, key.split(":", 1)[-1], name, whitelisted, confidential, is_demo, now_iso, now_iso],
    )


def _seed_msg(
    ctx: AppContext,
    group_key: str,
    platform: str,
    native_id: str,
    sender_id: str,
    text: str,
    *,
    ts: int,
    reply_to: str | None = None,
    quote_text: str | None = None,
    confidential: int = 0,
) -> None:
    now_iso = "2026-12-11T08:00:00+08:00"
    ctx.db.execute(
        """INSERT INTO messages
           (group_key, platform, native_id, sender_id, sender_name, sent_at, ts, kind, text,
            reply_to, quote_text, confidential, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'text', ?, ?, ?, ?, ?)""",
        [
            group_key,
            platform,
            native_id,
            sender_id,
            f"用户{sender_id}",
            now_iso,
            ts,
            text,
            reply_to,
            quote_text,
            confidential,
            now_iso,
        ],
    )


def test_extract_demand_topics_and_echo_detection() -> None:
    assert extract_demand_topics("大佬们求《Python自动化实战》的夸克网盘资源谢谢") == ["Python自动化实战"]
    assert extract_demand_topics("有没有 ComfyUI 整合包 的网盘链接呀？") == ["ComfyUI 整合包"]
    assert extract_demand_topics("有没有视频自动上传到视频号草稿箱的skill") == ["视频自动上传到视频号草稿箱的skill"]
    assert extract_demand_topics("今天天气真不错，早上好") == []
    assert extract_demand_topics("求资源谢谢大佬") == []  # 纯泛词被过滤
    # 口语闲聊与普通引号不应误判为求资源词条
    assert extract_demand_topics("有没有人接单做这个页面") == []
    assert extract_demand_topics("大家有没有过这种时候啊") == []
    assert extract_demand_topics("有人问「怎么做的？我也想要」") == []
    assert extract_demand_topics("有没有skill啊") == []
    assert extract_demand_topics("求问这个报错怎么解决") == []
    assert extract_demand_topics("这个工具到底有没有用呀") == []
    assert extract_demand_topics("有没有 <p>hello</p> 这种写法") == []
    assert extract_demand_topics("想要做好创业项目，" + "这是一段很长的转发鸡汤文章" * 15) == []
    assert extract_demand_topics("做项目要先测需求、算清启动成本和回本账再动手") == []
    assert extract_demand_topics("[链接] AI副业合集：教你先测需求、算清成本") == []

    assert is_demand_echo("+1") is True
    assert is_demand_echo("同求一份") is True
    assert is_demand_echo("[CQ:reply,id=1001] 蹲一个") is True
    assert is_demand_echo("求《深度学习入门》谢谢") is False


def test_demand_radar_reply_boost_dedup_nda_and_stock(app: AppContext) -> None:
    ctx = app
    now = int(time.time())
    _seed_group(ctx, "qq:10001", "qq", "效率资料交流群", whitelisted=1, confidential=0)
    _seed_group(ctx, "qq:99999", "qq", "内部签约保密群", whitelisted=1, confidential=1)
    _seed_group(ctx, "wechat:20001", "wechat", "AI交流群", whitelisted=1, confidential=0)

    # 1. 主需求 + 3 个不同人引用回复 +1/同求/蹲（覆盖 reply_to、内联 CQ:reply、quote_text 三种形态）
    _seed_msg(ctx, "qq:10001", "qq", "m1", "u1", "跪求《Python全栈实战课》夸克网盘链接", ts=now - 600)
    _seed_msg(ctx, "qq:10001", "qq", "m2", "u2", "+1", ts=now - 500, reply_to="m1")
    _seed_msg(ctx, "qq:10001", "qq", "m3", "u3", "[CQ:reply,id=m1] 同求一份", ts=now - 400)
    _seed_msg(ctx, "qq:10001", "qq", "m4", "u4", "蹲一个", ts=now - 300, quote_text="求《Python全栈实战课》")
    # 同一发帖人重复刷屏不应增加 unique_requesters
    _seed_msg(ctx, "qq:10001", "qq", "m5", "u1", "求《Python全栈实战课》", ts=now - 200)

    # 2. 第二个低热度需求（库内已有）
    _seed_msg(ctx, "qq:10001", "qq", "m6", "u5", "有没有《Office全家桶效率模板》的资料呀", ts=now - 100)

    # 3. 涉密群金丝雀词条（严禁出现在公开榜单）
    _seed_msg(ctx, "qq:99999", "qq", "s1", "u9", "求《CANARY_NDA_991绝密源码》网盘链接", ts=now - 50, confidential=1)

    # 4. 微信群需求（platform='qq' 时不应混入，platform='all' 时可见）
    _seed_msg(ctx, "wechat:20001", "wechat", "w1", "u8", "谁有《提示词工程手册》分享一下", ts=now - 80)

    res = query_demand_radar(
        ctx,
        hours=24,
        limit=10,
        platform="qq",
        pan_library_titles=["2026 Office全家桶效率模板合集 2.4GB"],
    )
    assert res["ok"] is True
    assert res["truncated"] is False
    assert res["pan_stock_checked"] is True
    assert res["total_reply_boosts"] == 3
    topics = [it["topic"] for it in res["items"]]
    assert "CANARY_NDA_991绝密源码" not in json.dumps(res, ensure_ascii=False)
    assert "提示词工程手册" not in topics
    assert topics[0] == "Python全栈实战课"
    top0 = res["items"][0]
    assert top0["unique_requesters"] == 4
    assert top0["direct_mentions"] == 1  # u1 重复刷屏按 (topic_key, requester_id) 去重
    assert top0["reply_boosts"] == 3
    assert top0["stock_status"] == "missing"

    top1 = res["items"][1]
    assert top1["topic"] == "Office全家桶效率模板"
    assert top1["stock_status"] == "in_stock"
    assert len(top1["matched_library_titles"]) == 1

    # platform='all' 应包含微信群，但仍 0 涉密泄露
    res_all = query_demand_radar(ctx, hours=24, limit=10, platform="all", check_stock=False)
    all_topics = [it["topic"] for it in res_all["items"]]
    assert "提示词工程手册" in all_topics
    assert "CANARY_NDA_991" not in json.dumps(res_all, ensure_ascii=False)

    text_out = format_demand_radar_text(res)
    assert "[缺货待备] Python全栈实战课" in text_out
    assert "[库内已有] Office全家桶效率模板" in text_out


def test_demand_radar_api_auth_and_confidential_gate(app: AppContext) -> None:
    ctx = app
    now = int(time.time())
    _seed_group(ctx, "qq:10002", "qq", "开源资料群", whitelisted=1, confidential=0)
    _seed_msg(ctx, "qq:10002", "qq", "a1", "u1", "求《FastAPI实战教程》链接", ts=now - 60)

    with TestClient(create_app(ctx, background=False), base_url="http://127.0.0.1:8765") as client:
        token = ctx.config.token

        # 未携带 token 被拒
        r_unauth = client.get("/api/v2/demand-radar")
        assert r_unauth.status_code == 401

        # 请求 confidential=1 被公开锁拒绝
        r_conf = client.get(
            "/api/v2/demand-radar?confidential=1",
            headers={"X-Bureau-Token": token},
        )
        assert r_conf.status_code in (400, 403)

        # 正常查询通过
        r_ok = client.get(
            "/api/v2/demand-radar?hours=24&limit=10&platform=qq&check_stock=false",
            headers={"X-Bureau-Token": token},
        )
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["ok"] is True
        assert body["truncated"] is False
        assert body["items"][0]["topic"] == "FastAPI实战教程"


def test_demand_radar_reverse_truncation_keeps_newest(app: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """大群消息超过扫描上限时，先倒序保留最新 N 条再正序扫描，不丢失最新需求并标记 truncated=True。"""
    ctx = app
    now = int(time.time())
    _seed_group(ctx, "qq:30001", "qq", "超活跃资料大群", whitelisted=1, confidential=0)

    # 写入 3 条较早的旧需求 + 5 条最新消息（含 1 条新主需求 + 1 条引用 +1 + 3 条闲聊）
    _seed_msg(ctx, "qq:30001", "qq", "old1", "u1", "求《远古旧资源A》链接", ts=now - 5000)
    _seed_msg(ctx, "qq:30001", "qq", "old2", "u2", "求《远古旧资源B》链接", ts=now - 4900)
    _seed_msg(ctx, "qq:30001", "qq", "old3", "u3", "求《远古旧资源C》链接", ts=now - 4800)

    _seed_msg(ctx, "qq:30001", "qq", "new1", "u4", "跪求《最新AI智能体手册》夸克网盘", ts=now - 500)
    _seed_msg(ctx, "qq:30001", "qq", "new2", "u5", "+1", ts=now - 400, reply_to="new1")
    _seed_msg(ctx, "qq:30001", "qq", "new3", "u6", "早上好大家", ts=now - 300)
    _seed_msg(ctx, "qq:30001", "qq", "new4", "u7", "今天真热闹", ts=now - 200)
    _seed_msg(ctx, "qq:30001", "qq", "new5", "u8", "收到谢谢", ts=now - 100)

    monkeypatch.setattr(demand_radar_mod, "MAX_SCAN_ROWS", 5)
    res = query_demand_radar(ctx, hours=24, limit=10, platform="qq", check_stock=False)
    assert res["ok"] is True
    assert res["truncated"] is True
    assert res["total_messages_scanned"] == 5
    topics = [it["topic"] for it in res["items"]]
    assert "AI智能体手册" in topics
    assert "远古旧资源A" not in topics
    assert "远古旧资源B" not in topics
    assert "远古旧资源C" not in topics
    assert res["items"][0]["reply_boosts"] == 1
    assert "截断" in format_demand_radar_text(res)

    # 上限足够覆盖全部 8 条时 truncated 应为 False
    monkeypatch.setattr(demand_radar_mod, "MAX_SCAN_ROWS", 8)
    res_full = query_demand_radar(ctx, hours=24, limit=10, platform="qq", check_stock=False)
    assert res_full["truncated"] is False
    assert res_full["total_messages_scanned"] == 8


def test_demand_radar_anti_spam_single_user_dedup(app: AppContext) -> None:
    """同一发帖人连发多条重复求词或连刷 10 条 +1，direct_mentions 与 reply_boosts 均按 (topic_key, requester_id) 去重。"""
    ctx = app
    now = int(time.time())
    _seed_group(ctx, "qq:30002", "qq", "防刷屏测试群", whitelisted=1, confidential=0)

    # u1 连刷 5 条相同求词
    for idx in range(5):
        _seed_msg(ctx, "qq:30002", "qq", f"req_{idx}", "u1", "求《Rust并发编程指南》资源", ts=now - 900 + idx * 10)

    # u2 针对主贴连刷 10 条 +1 / 同求
    for idx in range(10):
        echo_txt = "+1" if idx % 2 == 0 else "同求一份"
        _seed_msg(
            ctx,
            "qq:30002",
            "qq",
            f"echo_{idx}",
            "u2",
            echo_txt,
            ts=now - 500 + idx * 10,
            reply_to="req_0",
        )

    res = query_demand_radar(ctx, hours=24, limit=10, platform="qq", check_stock=False)
    assert res["ok"] is True
    assert len(res["items"]) == 1
    it = res["items"][0]
    assert it["topic"] == "Rust并发编程指南"
    assert it["unique_requesters"] == 2
    assert it["direct_mentions"] == 1
    assert it["reply_boosts"] == 1
    assert it["heat_score"] == 2 * 2 + 1 + 1
    assert res["total_reply_boosts"] == 1


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://169.254.169.254/latest/meta-data",
        "http://0.0.0.0:43120",
        "http://127.0.0.1:6379",
        "http://user:pass@127.0.0.1:43120",
        "file:///etc/passwd",
        "http://127.0.0.1:43120?foo=bar",
    ],
)
def test_demand_radar_pan_connector_ssrf_blocked(
    app: AppContext,
    monkeypatch: pytest.MonkeyPatch,
    bad_url: str,
) -> None:
    """外部连接器 base_url 必须经 validate_connector_base_url SSRF 校验，非法地址直接拦截不发网络请求。"""
    app.config.update_settings({"connectors": {"pan_workbench": {"enabled": True, "base_url": bad_url}}})

    def _forbid_http(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"SSRF 校验未生效，不应发起 HTTP 请求: {bad_url}")

    monkeypatch.setattr(demand_radar_mod.httpx, "Client", _forbid_http)
    checked, entries = _fetch_pan_library_titles(app)
    assert checked is False
    assert entries == []


def test_demand_radar_stock_matches_aliases_and_subitems(
    app: AppContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """库存比对不仅匹配 title，还能命中 aliases 与 subItems（合集子项），减少误报 missing。"""
    ctx = app
    now = int(time.time())
    _seed_group(ctx, "qq:30003", "qq", "资料比对群", whitelisted=1, confidential=0)

    _seed_msg(ctx, "qq:30003", "qq", "s1", "u1", "求《Docker容器实战》夸克链接", ts=now - 300)
    _seed_msg(ctx, "qq:30003", "qq", "s2", "u2", "有没有《Flux线稿工作流》资源呀", ts=now - 200)
    _seed_msg(ctx, "qq:30003", "qq", "s3", "u3", "跪求《SQL性能调优手册》", ts=now - 150)
    _seed_msg(ctx, "qq:30003", "qq", "s4", "u4", "谁有《Linux内核排错笔记》", ts=now - 120)
    _seed_msg(ctx, "qq:30003", "qq", "s5", "u5", "谁有《量子计算原理导论》", ts=now - 100)

    mock_payload = {
        "ok": True,
        "items": [
            {
                "title": "云原生运维大合集",
                "aliases": ["Docker容器实战课", "K8s入门"],
                "subItems": [
                    {"title": "SQL性能调优手册（2026精校版）"},
                    "Linux内核排错笔记",
                ],
            },
            {
                "title": "AI绘图节点工具箱",
                "aliases": "扩散模型包, 节点预设",
                "subItems": [
                    {"name": "Flux线稿工作流 v2"},
                ],
            },
        ],
    }

    ctx.config.update_settings({"connectors": {"pan_workbench": {"enabled": True, "base_url": "http://127.0.0.1:43120"}}})

    def _handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/library"
        return httpx.Response(200, json=mock_payload)

    real_client = httpx.Client

    def _mock_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(_handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(demand_radar_mod.httpx, "Client", _mock_client)

    res = query_demand_radar(ctx, hours=24, limit=10, platform="qq", check_stock=True)
    assert res["ok"] is True
    assert res["pan_stock_checked"] is True

    by_topic = {it["topic"]: it for it in res["items"]}
    # aliases 命中
    assert by_topic["Docker容器实战"]["stock_status"] == "in_stock"
    assert any("云原生运维大合集" in m for m in by_topic["Docker容器实战"]["matched_library_titles"])
    # subItems dict.name 命中
    assert by_topic["Flux线稿工作流"]["stock_status"] == "in_stock"
    assert any("AI绘图节点工具箱" in m for m in by_topic["Flux线稿工作流"]["matched_library_titles"])
    # subItems dict.title 命中
    assert by_topic["SQL性能调优手册"]["stock_status"] == "in_stock"
    assert any("云原生运维大合集" in m for m in by_topic["SQL性能调优手册"]["matched_library_titles"])
    # subItems 纯字符串命中
    assert by_topic["Linux内核排错笔记"]["stock_status"] == "in_stock"
    assert any("云原生运维大合集" in m for m in by_topic["Linux内核排错笔记"]["matched_library_titles"])
    # 未命中仍报 missing
    assert by_topic["量子计算原理导论"]["stock_status"] == "missing"
    assert res["missing_in_top"] == 1
