"""M2 链接金库（Schema v4 / 实时 NDA 双闸 / 120s 提取码防误绑 / 三源回填 / 媒体安全挖链）专项测试。"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import yaml

from bureau.contracts import Attachment, GroupInfo, MessageKind, Platform, RawMessage
from bureau.core.db import Database
from bureau.core.schema import LATEST_VERSION, SCHEMA_V1, SCHEMA_V2, SCHEMA_V3
from bureau.core.store import Store
from bureau.pipeline.link_vault import (
    backfill_three_sources,
    extract_manual_paste,
    load_tracks_config,
)
from bureau.pipeline.media_link_scanner import (
    qr_scanner_available,
    scan_document_for_links,
    scan_image_qr_for_links,
    scan_pending_public_media,
)

TZ = ZoneInfo("Asia/Shanghai")
BASE_TIME = datetime(2026, 12, 8, 10, 0, 0, tzinfo=TZ)


def _make_msg(
    native_id: str,
    text: str,
    *,
    group_id: str = "g_pub",
    group_name: str = "公开交流群",
    platform: Platform = Platform.WECHAT,
    sender_id: str | None = "u1",
    sender_name: str = "张三",
    offset_sec: int = 0,
    kind: MessageKind = MessageKind.TEXT,
    reply_to: str | None = None,
    quote_text: str | None = None,
    attachments: list[Attachment] | None = None,
) -> RawMessage:
    return RawMessage(
        platform=platform,
        group_native_id=group_id,
        group_name=group_name,
        native_id=native_id,
        sender_id=sender_id,
        sender_name=sender_name,
        sent_at=BASE_TIME + timedelta(seconds=offset_sec),
        kind=kind,
        text=text,
        reply_to=reply_to,
        quote_text=quote_text,
        attachments=attachments or [],
    )


# ---------------------------------------------------------------- 1. Schema v4 迁移与开源纯净

def test_schema_v4_incremental_migration_and_neutrality(paths):
    """验证从 v3 增量安全迁移到 v4，保留既有数据，全部新表与字段完整且开源中性。"""
    db_path = paths.db
    conn = sqlite3.connect(str(db_path))
    conn.executescript(SCHEMA_V1)
    conn.executescript(SCHEMA_V2)
    conn.executescript(SCHEMA_V3)
    conn.execute(
        "INSERT INTO groups(key, platform, native_id, name, whitelisted, confidential, created_at, updated_at) "
        "VALUES('wechat:old1', 'wechat', 'old1', '老群', 1, 0, '2026-12-01T00:00:00+08:00', '2026-12-01T00:00:00+08:00')"
    )
    conn.execute("PRAGMA user_version=3")
    conn.commit()
    conn.close()

    db = Database(db_path)
    try:
        assert LATEST_VERSION == 4
        assert db.user_version == 4
        tables = set(db.tables())
        assert {"extracted_links", "link_mentions", "message_media_map"} <= tables

        gcols = {r["name"] for r in db.query("PRAGMA table_info(groups)")}
        assert "export_safe" in gcols
        old_g = db.query_one("SELECT key, export_safe, confidential FROM groups WHERE key='wechat:old1'")
        assert old_g is not None and old_g["export_safe"] == 0 and old_g["confidential"] == 0

        el_cols = {r["name"] for r in db.query("PRAGMA table_info(extracted_links)")}
        expected_el = {
            "id", "norm_url_hash", "norm_url", "raw_url_first", "final_url", "host", "kind",
            "sub_kind", "provider", "passcode", "passcode_confidence", "share_token",
            "parent_link_id", "hop_depth", "title", "summary_cn", "meta_json", "license_spdx",
            "license_grade", "release_readiness", "commercial_fit", "risk_flag", "biz_tracks",
            "external_sync_json", "enrich_status", "enrich_tier", "retry_count", "next_retry_at",
            "handled_state", "mention_count", "first_seen_at", "last_seen_at",
        }
        assert expected_el <= el_cols

        lm_cols = {r["name"] for r in db.query("PRAGMA table_info(link_mentions)")}
        assert {
            "id", "link_id", "message_id", "group_key", "group_name", "platform",
            "sender_masked", "sent_at", "source_field", "extract_code", "share_token",
            "context_snippet", "confidential",
        } <= lm_cols

        mm_cols = {r["name"] for r in db.query("PRAGMA table_info(message_media_map)")}
        assert {
            "id", "message_id", "group_key", "media_sha", "file_name",
            "media_type", "confidential", "scanned_at",
        } <= mm_cols
    finally:
        db.close()

    # 校验 tracks.example.yaml 与 .gitignore 开源纯净性（仅含标准通用技术/内容赛道）
    example_yaml = paths.root / "config" / "tracks.example.yaml"
    assert example_yaml.is_file()
    raw_text = example_yaml.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw_text)
    assert isinstance(parsed.get("tracks"), list) and len(parsed["tracks"]) >= 4
    track_ids = {str(t.get("id") or "") for t in parsed["tracks"] if isinstance(t, dict)}
    assert track_ids == {
        "ai_tools",
        "dev_opensource",
        "design_creative",
        "content_growth",
        "knowledge_resources",
        "business_commerce",
    }
    gitignore_text = (paths.root / ".gitignore").read_text(encoding="utf-8")
    assert "config/tracks.yaml" in gitignore_text


# ---------------------------------------------------------------- 2. 实时 NDA 双闸 + 密级反转 + 30天删消息隔离

def test_realtime_nda_dual_gate_and_confidential_flip(paths):
    """验证 export_safe=0 拦截、涉密强拒授权、双群交集一票否决、密级 0→1 即时撤出与 30 天清消息隔离。"""
    db = Database(paths.db)
    store = Store(db)
    try:
        store.upsert_group(GroupInfo(platform=Platform.WECHAT, native_id="g_pub", name="AI 工具交流群"), whitelisted=True, confidential=False)
        store.upsert_group(GroupInfo(platform=Platform.WECHAT, native_id="g_vip", name="VIP 签约训练营"), whitelisted=True, confidential=False)
        store.upsert_group(GroupInfo(platform=Platform.WECHAT, native_id="g_nda", name="内部保密项目群"), whitelisted=True, confidential=True)

        # 涉密群严禁开启 export_safe
        with pytest.raises(ValueError, match="涉密群"):
            store.set_group_export_safe("wechat:g_nda", True)
        with pytest.raises(ValueError, match="涉密群"):
            store.update_group("wechat:g_nda", export_safe=True)

        # 插入三条链接：1) 仅公开群；2) 公开群+涉密群双出现；3) 仅涉密群
        store.insert_messages([
            _make_msg("m1", "推荐开源工具合集 https://pan.quark.cn/s/AbCd1234EfGh 提取码：q1w2", group_id="g_pub", offset_sec=10),
            _make_msg("m2", "跨群资料 https://pan.baidu.com/s/1SharedXyZ123 提取码 88ab", group_id="g_pub", offset_sec=20),
            _make_msg("m3", "内部同步 https://pan.baidu.com/s/1SharedXyZ123 提取码 88ab", group_id="g_nda", group_name="内部保密项目群", offset_sec=30),
            _make_msg("m4", "绝密方案 https://pan.quark.cn/s/OnlySecret9999", group_id="g_nda", group_name="内部保密项目群", offset_sec=40),
        ])

        # export_safe 默认均为 0：公开浏览仅见 m1（m2/m3 沾涉密、m4 纯涉密全被 NOT EXISTS 拦截）；可导出为 0！
        res_all = store.links.query_links()
        urls_all = {it["norm_url"] for it in res_all["items"]}
        assert "https://pan.quark.cn/s/AbCd1234EfGh" in urls_all
        assert "https://pan.baidu.com/s/1SharedXyZ123" not in urls_all
        assert "https://pan.quark.cn/s/OnlySecret9999" not in urls_all
        assert store.links.get_exportable_links() == []

        # 今日金矿应准确提示有 1 个未授权含网盘白名单公开群
        gold = store.links.get_today_gold()
        assert gold["stats"]["public_netdisk"] == 1
        assert gold["stats"]["exportable_netdisk"] == 0
        assert gold["stats"]["unauthorized_netdisk_groups"] == 1

        # 列表显示白名单群及高危提示词标红
        es_groups = store.links.list_export_safe_groups()
        by_key = {g["group_key"]: g for g in es_groups}
        assert by_key["wechat:g_pub"]["netdisk_count"] >= 1
        assert by_key["wechat:g_pub"]["high_risk_hint"] is False
        assert by_key["wechat:g_vip"]["high_risk_hint"] is True
        assert by_key["wechat:g_nda"]["confidential"] is True and by_key["wechat:g_nda"]["export_safe"] is False

        # 显式授权 g_pub 开启 export_safe=1：仅 m1 通过双闸，m2（沾涉密）与 m4（纯涉密）即便传 ID 也绝不放行！
        # 且当 m1 同时在未授权群 g_vip 出现时，导出视图的 source_groups 严禁泄露未授权群名
        store.insert_messages([
            _make_msg("m1_vip", "转发同链 https://pan.quark.cn/s/AbCd1234EfGh", group_id="g_vip", group_name="VIP 签约训练营", offset_sec=50),
        ])
        store.set_group_export_safe("wechat:g_pub", True)
        all_raw_ids = [int(r["id"]) for r in db.query("SELECT id FROM extracted_links")]
        exportable = store.links.get_exportable_links(link_ids=all_raw_ids)
        assert [it["norm_url"] for it in exportable] == ["https://pan.quark.cn/s/AbCd1234EfGh"]
        assert exportable[0]["source_group"] == "AI 工具交流群"
        assert "VIP 签约训练营" not in exportable[0]["source_groups"]

        # 测试 30 天清理旧消息：删除全部 messages 后，资产不丢失且 NDA 隔离依然 100% 准确！
        purged = store.purge_messages_before(BASE_TIME + timedelta(days=1))
        assert purged == 5
        assert db.scalar("SELECT COUNT(*) FROM messages") == 0
        assert db.scalar("SELECT COUNT(*) FROM link_mentions WHERE message_id IS NULL") >= 4
        assert [it["norm_url"] for it in store.links.get_exportable_links()] == ["https://pan.quark.cn/s/AbCd1234EfGh"]
        assert "https://pan.baidu.com/s/1SharedXyZ123" not in {it["norm_url"] for it in store.links.query_links()["items"]}
        assert "https://pan.quark.cn/s/OnlySecret9999" not in {it["norm_url"] for it in store.links.query_links()["items"]}

        # 测试群密级 0→1 反转：同事务级联 link_mentions.confidential=1 且重置 export_safe=0，瞬间撤出！
        store.update_group("wechat:g_pub", confidential=True)
        g_after = store.get_group("wechat:g_pub")
        assert g_after is not None and g_after["confidential"] is True and g_after["export_safe"] is False
        assert db.scalar("SELECT COUNT(*) FROM link_mentions WHERE group_key='wechat:g_pub' AND confidential=0") == 0
        assert store.links.get_exportable_links() == []
        assert store.links.query_links()["items"] == []
    finally:
        db.close()


# ---------------------------------------------------------------- 3. 120s 提取码防误绑、Base62、残链回查、manual_lead、tracks.yaml 与风控

def test_layer1_extraction_passcode_guard_quote_lead_and_tracks(paths):
    """验证 Base62 大小写、移动 #/、120s 提取码精准防误绑、quote_text 回查、manual_lead 与 tracks.yaml 外置风控。"""
    # 在临时 config 目录写入自定义 tracks.yaml 覆盖 example
    (paths.config / "tracks.yaml").write_text(
        yaml.safe_dump(
            {
                "tracks": [
                    {"id": "custom_ai", "name": "自定义AI", "keywords": ["comfyui", "workflow"]},
                ],
                "risk_keywords": ["注册机", "盗版激活"],
                "high_risk_group_keywords": ["VIP", "内部"],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    cfg = load_tracks_config(paths.config)
    assert [t["id"] for t in cfg["tracks"]] == ["custom_ai"]

    db = Database(paths.db)
    store = Store(db)
    try:
        store.upsert_group(GroupInfo(platform=Platform.WECHAT, native_id="g1", name="公开测试群"), whitelisted=True)
        store.upsert_group(GroupInfo(platform=Platform.WECHAT, native_id="g_off", name="未白名单群"), whitelisted=False)

        # 非白名单群不自动入库
        store.insert_messages([
            _make_msg("off1", "不该入库 https://pan.quark.cn/s/NotWhitelisted1", group_id="g_off"),
        ])
        assert db.scalar("SELECT COUNT(*) FROM extracted_links") == 0

        # Base62 大小写敏感 + 移动 #/ 路由保留 + 夸克口令
        store.insert_messages([
            _make_msg("b1", "版本A https://pan.baidu.com/s/1AbCdEfGh", group_id="g1", sender_id="s1", sender_name="甲", offset_sec=0),
            _make_msg("b2", "版本B https://pan.baidu.com/s/1abcdefgh", group_id="g1", sender_id="s2", sender_name="乙", offset_sec=5),
            _make_msg("b3", "移动盘 https://yun.139.com/shareweb/#/w/i/2i5AbCd#提取码:m9n8", group_id="g1", sender_id="s3", sender_name="丙", offset_sec=10),
            _make_msg("b4", "夸克口令合集 /~Ab12Cd34Ef~:/ ComfyUI workflow", group_id="g1", sender_id="s4", sender_name="丁", offset_sec=15),
        ])
        rows = {r["norm_url"]: r for r in db.query("SELECT * FROM extracted_links")}
        assert "https://pan.baidu.com/s/1AbCdEfGh" in rows
        assert "https://pan.baidu.com/s/1abcdefgh" in rows
        assert rows["https://yun.139.com/shareweb/#/w/i/2i5AbCd"]["passcode"] == "m9n8"
        assert "token://quark//~Ab12Cd34Ef~:/" in rows or any(
            r["share_token"] and "Ab12Cd34Ef" in r["share_token"] for r in rows.values()
        )

        # 120s 跨消息提取码绑定：正例（同发送人 ≤120s 裸 4 位标 inferred）+ 5 类负例
        store.insert_messages([
            # Case A: 同发送人 + 60s 内 + 裸 4 位有效码 -> inferred
            _make_msg("p1", "分享一套 ComfyUI 模型 https://pan.quark.cn/s/CaseA0001", group_id="g1", sender_id="uA", sender_name="小A", offset_sec=100),
            _make_msg("p2", "k7m9", group_id="g1", sender_id="uA", sender_name="小A", offset_sec=160),
            # Case B: 同发送人 + 超过 120s (121s) -> 禁止绑定
            _make_msg("p3", "超窗链接 https://pan.quark.cn/s/CaseB0002", group_id="g1", sender_id="uB", sender_name="小B", offset_sec=300),
            _make_msg("p4", "提取码：z8x9", group_id="g1", sender_id="uB", sender_name="小B", offset_sec=421),
            # Case C: 不同发送人 -> 禁止绑定
            _make_msg("p5", "别人发码 https://pan.quark.cn/s/CaseC0003", group_id="g1", sender_id="uC1", sender_name="小C1", offset_sec=600),
            _make_msg("p6", "提取码：c3d4", group_id="g1", sender_id="uC2", sender_name="小C2", offset_sec=620),
            # Case D: 中间被另一条网盘链打断 -> 绝不误绑到 p7，只绑到 p8
            _make_msg("p7", "第一链 https://pan.quark.cn/s/CaseD0004", group_id="g1", sender_id="uD1", sender_name="小D1", offset_sec=800),
            _make_msg("p8", "打断链 https://pan.quark.cn/s/CaseD0005", group_id="g1", sender_id="uD2", sender_name="小D2", offset_sec=810),
            _make_msg("p9", "提取码：d5e6", group_id="g1", sender_id="uD1", sender_name="小D1", offset_sec=820),
            # Case E: 裸 4 位是年份 2026 / 连号 6666 / 短词 test -> 严禁误绑
            _make_msg("p10", "防误伤裸码 https://pan.quark.cn/s/CaseE0006", group_id="g1", sender_id="uE", sender_name="小E", offset_sec=1000),
            _make_msg("p11", "2026", group_id="g1", sender_id="uE", sender_name="小E", offset_sec=1010),
            _make_msg("p12", "6666", group_id="g1", sender_id="uE", sender_name="小E", offset_sec=1020),
            _make_msg("p13", "test", group_id="g1", sender_id="uE", sender_name="小E", offset_sec=1030),
        ])
        by_url = {r["norm_url"]: r for r in db.query("SELECT * FROM extracted_links")}
        assert by_url["https://pan.quark.cn/s/CaseA0001"]["passcode"] == "k7m9"
        assert by_url["https://pan.quark.cn/s/CaseA0001"]["passcode_confidence"] == "inferred"
        assert by_url["https://pan.quark.cn/s/CaseB0002"]["passcode"] is None
        assert by_url["https://pan.quark.cn/s/CaseC0003"]["passcode"] is None
        assert by_url["https://pan.quark.cn/s/CaseD0004"]["passcode"] is None
        assert by_url["https://pan.quark.cn/s/CaseD0005"]["passcode"] is None
        assert by_url["https://pan.quark.cn/s/CaseE0006"]["passcode"] is None

        # quote_text 残链通过 reply_to 回查原消息补全（绝不写入截断残链）
        store.insert_messages([
            _make_msg("orig1", "原始分享 https://github.com/open-org/awesome-agent-kit 很好用", group_id="g1", sender_id="uQ", sender_name="原发", offset_sec=1200),
        ], extract_links=False)
        store.insert_messages([
            _make_msg(
                "rep1",
                "太赞了收藏",
                group_id="g1",
                sender_id="uR",
                sender_name="回复者",
                offset_sec=1230,
                kind=MessageKind.REPLY,
                reply_to="orig1",
                quote_text="原始分享 https://github.com/open-org/awes...",
            ),
        ])
        urls_now = {r["norm_url"] for r in db.query("SELECT norm_url FROM extracted_links")}
        assert "https://github.com/open-org/awesome-agent-kit" in urls_now
        assert not any("..." in u for u in urls_now)

        # 跨批次 insert_messages 回查：第 1 批网盘，第 2 批 40s 后同人补发裸 4 位码 -> inferred，第 3 批显式码升级为 explicit
        store.insert_messages([
            _make_msg("cb1", "分批链 https://pan.quark.cn/s/CrossBatch01", group_id="g1", sender_id="uCB", sender_name="分批君", offset_sec=2000),
        ])
        store.insert_messages([
            _make_msg("cb2", "r4t6", group_id="g1", sender_id="uCB", sender_name="分批君", offset_sec=2040),
        ])
        cb_row = db.query_one("SELECT passcode, passcode_confidence FROM extracted_links WHERE norm_url='https://pan.quark.cn/s/CrossBatch01'")
        assert cb_row is not None and cb_row["passcode"] == "r4t6" and cb_row["passcode_confidence"] == "inferred"
        # 用显式码覆写 inferred 应升级为 explicit；后续再传 inferred 绝不降级覆写 explicit
        lid_cb = db.scalar("SELECT id FROM extracted_links WHERE norm_url='https://pan.quark.cn/s/CrossBatch01'")
        store.upsert_extracted_link("https://pan.quark.cn/s/CrossBatch01", kind="netdisk", passcode="ex99", passcode_confidence="explicit", title="真实好标题")
        store.upsert_extracted_link("https://pan.quark.cn/s/CrossBatch01", kind="netdisk", passcode="zz11", passcode_confidence="inferred", title="夸克网盘 分享")
        cb_row2 = db.query_one("SELECT passcode, passcode_confidence, title FROM extracted_links WHERE id=?", (lid_cb,))
        assert cb_row2["passcode"] == "ex99" and cb_row2["passcode_confidence"] == "explicit"
        assert cb_row2["title"] == "真实好标题"

        # manual_lead 三类线索 + 违禁风控词 blocked
        store.insert_messages([
            _make_msg("l1", "点击小程序领取资料", group_id="g1", sender_id="uL", sender_name="线索君", offset_sec=1400, kind=MessageKind.CARD, attachments=[Attachment(kind="card", title="AI 资料库合集小程序")]),
            _make_msg("l2", "公众号回复 资料包 领夸克网盘合集", group_id="g1", sender_id="uL", sender_name="线索君", offset_sec=1410),
            _make_msg("l3", "下面发个百度网盘二维码截图", group_id="g1", sender_id="uL2", sender_name="图君", offset_sec=1500),
            _make_msg("l4", "[图片]", group_id="g1", sender_id="uL2", sender_name="图君", offset_sec=1510, kind=MessageKind.IMAGE, attachments=[Attachment(kind="image", title="qr.png")]),
            _make_msg("risk1", "免费破解版注册机合集 https://pan.quark.cn/s/BlockedCrack1", group_id="g1", sender_id="uK", sender_name="风险君", offset_sec=1600),
        ])
        leads = db.query("SELECT sub_kind FROM extracted_links WHERE kind='manual_lead'")
        assert {"miniprogram_card", "keyword_reply", "image_netdisk_hint"} <= {r["sub_kind"] for r in leads}
        blocked = db.query_one("SELECT risk_flag FROM extracted_links WHERE norm_url='https://pan.quark.cn/s/BlockedCrack1'")
        assert blocked is not None and blocked["risk_flag"] == "blocked"
        # blocked 默认不进入公开查询与导出
        store.set_group_export_safe("wechat:g1", True)
        assert "https://pan.quark.cn/s/BlockedCrack1" not in {it["norm_url"] for it in store.links.get_exportable_links()}

        # 手动粘贴正文挖链（支持 2-hop parent_link_id）
        mp = extract_manual_paste(
            store,
            "正文里藏着百度盘 https://pan.baidu.com/s/1ManualPasteA 提取码：ab12 和 github.com/demo-org/tool-cli",
            source_title="技术干货文章",
            source_url="https://mp.weixin.qq.com/s/AbCdEf123",
            config_dir=paths.config,
        )
        assert mp["count"] == 2
        assert all(it["hop_depth"] == 1 and it["parent_link_id"] is not None for it in mp["extracted"])

        # handled_state 切换与沉底
        first_id = mp["extracted"][0]["id"]
        updated = store.links.set_handled_state(first_id, "exported")
        assert updated["handled_state"] == "exported"
    finally:
        db.close()


# ---------------------------------------------------------------- 4. 三源历史回填与幂等性

def test_backfill_three_sources_idempotent_and_nda_safe(paths):
    """验证 messages + reports.v2_data.resources + kb_articles 三源 Keyset 微批回填、幂等性与涉密隔离。"""
    db = Database(paths.db)
    store = Store(db)
    try:
        store.upsert_group(GroupInfo(platform=Platform.WECHAT, native_id="g_ok", name="公开白名单群"), whitelisted=True, confidential=False)
        store.upsert_group(GroupInfo(platform=Platform.WECHAT, native_id="g_sec", name="涉密签约群"), whitelisted=True, confidential=True)
        store.upsert_group(GroupInfo(platform=Platform.WECHAT, native_id="g_no", name="非白名单群"), whitelisted=False, confidential=False)
        store.set_group_export_safe("wechat:g_ok", True)

        # 源 1：先关闭入库自动抽链，模拟历史存量消息（超过 batch_size 验证 Keyset 多微批）
        batch_msgs = [
            _make_msg(f"hm{i}", f"历史干货 {i} https://pan.quark.cn/s/HistMsg{i:04d} 提取码：a{i:03d}", group_id="g_ok", offset_sec=i * 10)
            for i in range(7)
        ] + [
            _make_msg("hm_sec", "涉密历史 https://pan.quark.cn/s/HistSecret01", group_id="g_sec", group_name="涉密签约群", offset_sec=200),
            _make_msg("hm_no", "非白名单 https://pan.quark.cn/s/HistNoWL01", group_id="g_no", group_name="非白名单群", offset_sec=210),
        ]
        store.insert_messages(batch_msgs, extract_links=False)
        assert db.scalar("SELECT COUNT(*) FROM extracted_links") == 0

        # 源 2：历史报告（模拟 30 天前消息已删，仅存在 reports.v2_data.resources 中）
        store.save_report(
            {
                "id": "rep-old-pub",
                "run_id": "run-1",
                "title": "历史公开日报",
                "date_label": "2026-10-01",
                "window_label": "24h",
                "window_start": "2026-10-01T00:00:00+08:00",
                "window_end": "2026-10-02T00:00:00+08:00",
                "confidential": 0,
                "v2_data": {
                    "resources": [
                        {
                            "kind": "netdisk",
                            "title": "30天前绝版合集",
                            "url": "https://pan.baidu.com/s/1RescuedOld99",
                            "code": "r9s8",
                            "group_name": "公开白名单群",
                            "shared_by": "王小明",
                            "sent_at": "2026-10-01T12:00:00+08:00",
                        },
                        {
                            "kind": "github",
                            "title": "rescue-org/old-repo",
                            "url": "https://github.com/rescue-org/old-repo",
                            "meta": {"stars": 2345, "language": "Python"},
                            "group_name": "公开白名单群",
                            "sent_at": "2026-10-01T13:00:00+08:00",
                        },
                    ]
                },
            },
            [],
        )
        store.save_report(
            {
                "id": "rep-old-sec",
                "run_id": "run-2",
                "title": "历史涉密内参",
                "date_label": "2026-10-01",
                "window_label": "24h",
                "window_start": "2026-10-01T00:00:00+08:00",
                "window_end": "2026-10-02T00:00:00+08:00",
                "confidential": 1,
                "v2_data": {
                    "resources": [
                        {
                            "kind": "netdisk",
                            "title": "涉密历史合集",
                            "url": "https://pan.baidu.com/s/1SecretReportOnly",
                            "code": "sec1",
                            "group_name": "涉密签约群",
                        }
                    ]
                },
            },
            [],
        )

        # 源 3：kb_articles（公开 + 涉密）
        store.kb_upsert(
            "live",
            {
                "title": "开源文档精华",
                "links": ["https://github.com/kb-org/kb-tool"],
                "body_md": "补充参考：https://docs.python.org/3/library/sqlite3.html",
                "sources": [{"group_name": "公开白名单群", "sender": "李四", "sent_at": "2026-11-01T10:00:00+08:00"}],
            },
            day="2026-11-01",
            report_id="rep-old-pub",
            confidential=0,
        )
        store.kb_upsert(
            "live",
            {
                "title": "涉密知识库",
                "links": ["https://github.com/secret-org/nda-repo"],
                "body_md": "严禁外泄",
                "sources": [{"group_name": "涉密签约群"}],
            },
            day="2026-11-01",
            report_id="rep-old-sec",
            confidential=1,
        )

        # 首次回填（小 batch_size=3 实测 Keyset 多批让锁）
        st1 = backfill_three_sources(store, batch_size=3, sleep_sec=0.0, config_dir=paths.config)
        assert st1["messages_scanned"] == 8  # 7 公开白名单 + 1 涉密白名单（非白名单被排除）
        assert st1["reports_scanned"] == 2
        assert st1["kb_scanned"] == 2
        assert st1["batches"] >= 4
        assert st1["links_created"] >= 11

        # 校验三源均成功抢救且涉密零泄漏
        pub_urls = {it["norm_url"] for it in store.links.query_links(limit=200)["items"]}
        assert "https://pan.quark.cn/s/HistMsg0000" in pub_urls
        assert "https://pan.quark.cn/s/HistMsg0006" in pub_urls
        assert "https://pan.baidu.com/s/1RescuedOld99" in pub_urls
        assert "https://github.com/rescue-org/old-repo" in pub_urls
        assert "https://github.com/kb-org/kb-tool" in pub_urls
        assert "https://docs.python.org/3/library/sqlite3.html" in pub_urls
        # 绝不混入非白名单群与任何涉密源
        assert "https://pan.quark.cn/s/HistNoWL01" not in pub_urls
        assert "https://pan.quark.cn/s/HistSecret01" not in pub_urls
        assert "https://pan.baidu.com/s/1SecretReportOnly" not in pub_urls
        assert "https://github.com/secret-org/nda-repo" not in pub_urls

        # 校验报告抢救的资产可走 NDA 导出且保留原标题与提取码
        exp_map = {it["norm_url"]: it for it in store.links.get_exportable_links()}
        assert exp_map["https://pan.baidu.com/s/1RescuedOld99"]["passcode"] == "r9s8"
        assert exp_map["https://pan.baidu.com/s/1RescuedOld99"]["title"] == "30天前绝版合集"

        count_links_before = db.scalar("SELECT COUNT(*) FROM extracted_links")
        count_mentions_before = db.scalar("SELECT COUNT(*) FROM link_mentions")

        # 二次回填：100% 幂等，0 新增链接、0 新增 mention
        st2 = backfill_three_sources(store, batch_size=3, sleep_sec=0.0, config_dir=paths.config)
        assert st2["links_created"] == 0
        assert st2["mentions_created"] == 0
        assert db.scalar("SELECT COUNT(*) FROM extracted_links") == count_links_before
        assert db.scalar("SELECT COUNT(*) FROM link_mentions") == count_mentions_before
    finally:
        db.close()


# ---------------------------------------------------------------- 5. 媒体安全挖链（无截断文档 + 可选 zxing-cpp + 严禁盲扫）

def test_media_scanner_untruncated_docs_and_nda_boundary(paths, tmp_path, monkeypatch):
    """验证 CSV >200 行、XLSX >50 行、DOCX 无截断抽链，以及严禁盲扫无归属/涉密文件。"""
    import docx
    import openpyxl

    # 1) 320 行 CSV（远超 documents.py CSV_MAX_ROWS=200）
    csv_path = tmp_path / "big_list.csv"
    csv_lines = ["序号,标题,链接,提取码"]
    for i in range(1, 320):
        if i == 315:
            csv_lines.append("315,深层资源,https://pan.quark.cn/s/CsvRow315Deep,提取码：c315")
        else:
            csv_lines.append(f"{i},普通行{i},无链接,")
    csv_path.write_text("\n".join(csv_lines), encoding="utf-8")
    r_csv = scan_document_for_links(csv_path, confidential=0)
    assert r_csv["status"] == "ok" and r_csv["rows_or_pages"] >= 320
    assert any(x["norm_url"] == "https://pan.quark.cn/s/CsvRow315Deep" and x["passcode"] == "c315" for x in r_csv["links"])

    # 2) 120 行 XLSX（远超 documents.py XLSX_MAX_ROWS=50）
    xlsx_path = tmp_path / "big_sheet.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    for i in range(1, 121):
        if i == 115:
            ws.append([i, "尾部百度盘", "https://pan.baidu.com/s/1XlsxRow115Tail", "提取码 x115"])
        else:
            ws.append([i, f"条目{i}", "", ""])
    wb.save(xlsx_path)
    wb.close()
    r_xlsx = scan_document_for_links(xlsx_path, confidential=0)
    assert r_xlsx["status"] == "ok" and r_xlsx["rows_or_pages"] >= 120
    assert any(x["norm_url"] == "https://pan.baidu.com/s/1XlsxRow115Tail" and x["passcode"] == "x115" for x in r_xlsx["links"])

    # 3) DOCX 含超 60 行表格尾部链接
    docx_path = tmp_path / "doc_links.docx"
    d = docx.Document()
    d.add_paragraph("正文链接 https://github.com/doc-org/doc-repo")
    tbl = d.add_table(rows=65, cols=2)
    tbl.cell(64, 0).text = "第65行资源"
    tbl.cell(64, 1).text = "https://pan.xunlei.com/s/DocxRow65Deep 提取码：d065"
    d.save(str(docx_path))
    r_docx = scan_document_for_links(docx_path, confidential=0)
    assert r_docx["status"] == "ok"
    found_docx = {x["norm_url"] for x in r_docx["links"]}
    assert "https://github.com/doc-org/doc-repo" in found_docx
    assert "https://pan.xunlei.com/s/DocxRow65Deep" in found_docx

    # 3b) HTML 属性链接流式提取
    html_path = tmp_path / "page.html"
    html_path.write_text(
        '<html><body><a href="https://pan.quark.cn/s/HtmlHrefLink9">下载点这里</a> 提取码：h9k8</body></html>',
        encoding="utf-8",
    )
    r_html = scan_document_for_links(html_path, confidential=0)
    assert r_html["status"] == "ok"
    assert any(x["norm_url"] == "https://pan.quark.cn/s/HtmlHrefLink9" for x in r_html["links"])

    # 4) 缺依赖时优雅跳过零报错
    monkeypatch.setattr("bureau.pipeline.media_link_scanner._load_optional_module", lambda name: None)
    r_missing = scan_document_for_links(xlsx_path, confidential=0)
    assert r_missing["ok"] is True and r_missing["status"] == "skipped_missing_dep" and r_missing["links"] == []
    monkeypatch.undo()

    # 5) 涉密文档硬拒绝（参数 confidential=1 或路径含 confidential/）
    assert scan_document_for_links(csv_path, confidential=1)["status"] == "skipped_confidential"
    conf_dir = tmp_path / "confidential" / "2026-12-08"
    conf_dir.mkdir(parents=True)
    conf_file = conf_dir / "leak.txt"
    conf_file.write_text("https://pan.quark.cn/s/MustNeverRead", encoding="utf-8")
    assert scan_document_for_links(conf_file, confidential=0)["status"] == "skipped_confidential"

    # 6) 通过 message_media_map 安全扫描：未登记的 orphan 文件、涉密文件、跨涉密共享 SHA 均绝不扫描
    db = Database(paths.db)
    store = Store(db)
    try:
        store.upsert_group(GroupInfo(platform=Platform.WECHAT, native_id="g_pub", name="公开群"), whitelisted=True, confidential=False)
        store.upsert_group(GroupInfo(platform=Platform.WECHAT, native_id="g_nda", name="涉密群"), whitelisted=True, confidential=True)

        media_dir = paths.media_cache / "2026-12-08"
        media_dir.mkdir(parents=True, exist_ok=True)

        def _put_file(content: str, ext: str = ".txt") -> str:
            raw = content.encode("utf-8")
            sha = hashlib.sha256(raw).hexdigest()
            (media_dir / f"{sha[:16]}{ext}").write_bytes(raw)
            return sha

        sha_pub = _put_file("公开文档链接 https://pan.quark.cn/s/PublicMappedDoc1 提取码：p001")
        sha_orphan = _put_file("无归属孤儿文件 https://pan.quark.cn/s/OrphanMustSkip")
        sha_shared = _put_file("同SHA跨涉密群文档 https://pan.quark.cn/s/SharedSecretSha")
        sha_sec = _put_file("纯涉密文档 https://pan.quark.cn/s/PureSecretDoc")
        assert sha_orphan  # 落盘但严禁进 message_media_map

        store.upsert_media_map(message_id=None, group_key="wechat:g_pub", media_sha=sha_pub, file_name="pub.txt", media_type="file", confidential=0)
        store.upsert_media_map(message_id=None, group_key="wechat:g_pub", media_sha=sha_shared, file_name="shared.txt", media_type="file", confidential=0)
        store.upsert_media_map(message_id=None, group_key="wechat:g_nda", media_sha=sha_shared, file_name="shared.txt", media_type="file", confidential=1)
        store.upsert_media_map(message_id=None, group_key="wechat:g_nda", media_sha=sha_sec, file_name="sec.txt", media_type="file", confidential=1)

        scan_stats = scan_pending_public_media(store, paths.media_cache, config_dir=paths.config)
        assert scan_stats["docs_scanned"] == 1
        found_urls = {r["norm_url"] for r in db.query("SELECT norm_url FROM extracted_links")}
        assert "https://pan.quark.cn/s/PublicMappedDoc1" in found_urls
        assert "https://pan.quark.cn/s/OrphanMustSkip" not in found_urls
        assert "https://pan.quark.cn/s/SharedSecretSha" not in found_urls
        assert "https://pan.quark.cn/s/PureSecretDoc" not in found_urls
    finally:
        db.close()


def test_optional_zxingcpp_qr_plugin_graceful_and_guarded(tmp_path, monkeypatch):
    """验证可选 zxing-cpp 二维码插件：未装零报错返回空，模拟安装后支持解码、大小/超时上限与涉密硬拦。"""
    from PIL import Image

    img_path = tmp_path / "qr_sample.png"
    Image.new("RGB", (120, 120), color=(255, 255, 255)).save(img_path)

    # 1) 未安装 zxingcpp 时零报错优雅提示未启用
    monkeypatch.setattr("bureau.pipeline.media_link_scanner._load_optional_module", lambda name: None if name == "zxingcpp" else __import__(name, fromlist=["*"]))
    assert qr_scanner_available() is False
    res_off = scan_image_qr_for_links(img_path, confidential=0)
    assert res_off["ok"] is True and res_off["enabled"] is False and res_off["status"] == "disabled_no_zxingcpp"
    assert res_off["links"] == []

    # 2) 模拟安装轻量 zxingcpp 成功解出网盘二维码
    fake_zxing = SimpleNamespace(
        read_barcodes=lambda _im: [SimpleNamespace(text="https://pan.quark.cn/s/QrDecoded999?pwd=qr12")]
    )
    orig_loader = __import__("bureau.pipeline.media_link_scanner", fromlist=["_load_optional_module"])._load_optional_module

    def _loader_with_fake(name: str):
        if name == "zxingcpp":
            return fake_zxing
        return orig_loader(name)

    monkeypatch.setattr("bureau.pipeline.media_link_scanner._load_optional_module", _loader_with_fake)
    assert qr_scanner_available() is True
    res_on = scan_image_qr_for_links(img_path, confidential=0)
    assert res_on["ok"] is True and res_on["enabled"] is True and res_on["status"] == "ok"
    assert len(res_on["links"]) == 1 and "QrDecoded999" in res_on["links"][0]["url"]

    # 3) 涉密图硬拦 & 单图超大小上限拦截
    assert scan_image_qr_for_links(img_path, confidential=1)["status"] == "skipped_confidential"
    assert scan_image_qr_for_links(img_path, confidential=0, max_image_bytes=10)["status"] == "skipped_too_large"

    # 4) 超时保护
    def _slow_read(_im):
        time.sleep(0.5)
        return []

    monkeypatch.setattr(fake_zxing, "read_barcodes", _slow_read)
    res_timeout = scan_image_qr_for_links(img_path, confidential=0, timeout_sec=0.1)
    assert res_timeout["ok"] is True and res_timeout["status"] == "timeout"
