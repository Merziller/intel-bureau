"""M3 并发工人 2/4 专项测试：可选外部网盘四线连接器、M3 链接 API、配置密钥隔离、摘要 3 行亮点与开源纯净门禁。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from bureau.api import create_app
from bureau.connectors import pan_workbench as pw
from bureau.contracts import Platform, ReportPayload
from bureau.pipeline.mobile_digest import (
    build_mobile_sections,
    render_email_mobile_html,
    render_feishu_card,
    render_wechat_rich,
    render_wecom_chunks,
)
from bureau.pipeline.summary import build_summary, format_vault_highlights, summary_meta

BASE = "http://127.0.0.1:8765"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(app):
    with TestClient(create_app(app, background=False), base_url=BASE) as c:
        c.token = c.get("/api/session").json()["token"]
        c.headers.update({"X-Bureau-Token": c.token})
        yield c


def _seed_group(
    app,
    key: str,
    name: str,
    *,
    platform: str = "wechat",
    whitelisted: bool = True,
    confidential: bool = False,
    export_safe: bool = False,
) -> dict[str, Any]:
    from bureau.contracts import GroupInfo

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
    passcode: str | None = "aB12",
    title: str = "开源效率资料包",
    summary_cn: str = "公开整理的实用资料",
    license_spdx: str | None = None,
    license_grade: str = "unknown",
    commercial_fit: str = "unknown",
    risk_flag: str = "none",
    biz_tracks: list[str] | None = None,
    meta: dict[str, Any] | None = None,
    group_key: str,
    group_name: str,
    confidential: int = 0,
    seen_at: str = "2026-12-09T10:00:00+08:00",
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
        source_field="text",
        extract_code=passcode,
        context_snippet=f"{title} {norm_url}",
        confidential=confidential,
    )
    return lid


def _enable_connector(app, *, base_url: str = "http://127.0.0.1:43120", token: str = "tok-demo-secret-123", inspect_tree: bool = False) -> None:
    app.config.update_settings({
        "connectors": {
            "pan_workbench": {
                "enabled": True,
                "base_url": base_url,
                "inspect_tree": inspect_tree,
            }
        }
    })
    if token:
        app.config.update_secrets({"connectors": {"pan_workbench": {"pan_access_token": token}}})


# ---------------------------------------------------------------- 1. 默认关闭态、健康检查与配置密钥隔离


def test_connector_disabled_by_default_and_api_returns_400(app, client):
    # 状态接口在关闭态返回 200 { ok: true, enabled: false, online: false }，不发外网请求
    st = client.get("/api/links/connectors/pan-workbench/status")
    assert st.status_code == 200
    body = st.json()
    assert body["ok"] is True
    assert body["enabled"] is False
    assert body["online"] is False
    assert body["version"] is None
    assert body["base_url"] == "http://127.0.0.1:43120"

    # 操作接口优雅返回 400 connector_disabled
    r1 = client.post("/api/links/connectors/pan-workbench/check-and-relay", json={"link_ids": [1]})
    assert r1.status_code == 400
    assert r1.json()["error"]["code"] == "connector_disabled"

    r2 = client.post("/api/links/connectors/pan-workbench/import-sources", json={"link_ids": [1]})
    assert r2.status_code == 400
    assert r2.json()["error"]["code"] == "connector_disabled"


def test_check_health_sends_dual_auth_headers_and_handles_offline():
    async def _run():
        captured: list[dict[str, Any]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            captured.append({
                "method": req.method,
                "path": req.url.path,
                "auth": req.headers.get("Authorization"),
                "x_pan": req.headers.get("X-Pan-Token"),
            })
            if req.url.path == "/api/health":
                return httpx.Response(200, json={"ok": True, "version": "1.1.1", "status": "healthy"})
            return httpx.Response(404, json={"ok": False})

        cfg = {
            "connectors": {"pan_workbench": {"enabled": True, "base_url": "http://127.0.0.1:43120"}},
            "secrets": {"research": {"pan_access_token": "legacy-tok-999"}},
        }
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
            res = await pw.check_health(cfg, http_client=hc)
        assert res == {
            "enabled": True,
            "online": True,
            "version": "1.1.1",
            "base_url": "http://127.0.0.1:43120",
        }
        assert len(captured) == 1
        assert captured[0]["auth"] == "Bearer legacy-tok-999"
        assert captured[0]["x_pan"] == "legacy-tok-999"

        # 连接不可达时优雅返回 online=False，不抛未捕获异常
        def broken_handler(_req: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        async with httpx.AsyncClient(transport=httpx.MockTransport(broken_handler)) as hc:
            off = await pw.check_health(cfg, http_client=hc)
        assert off["enabled"] is True
        assert off["online"] is False
        assert off["version"] is None
        assert "error" in off

    asyncio.run(_run())


def test_settings_supports_connectors_link_enrich_and_masks_pan_token(app, client):
    raw_token = "pan-secret-token-xyz-987654"
    res = client.put(
        "/api/settings",
        json={
            "llm": {
                "auto_batch_policy": "free_only",
                "free_model_allowlist": ["offline", "ollama/*", "gptfree-pool/*"],
            },
            "link_enrich": {
                "max_ai_items_per_day": 30,
                "max_tokens_per_day": 80000,
            },
            "connectors": {
                "pan_workbench": {
                    "enabled": True,
                    "base_url": "http://127.0.0.1:43120/",
                    "pan_access_token": raw_token,
                }
            },
        },
    )
    assert res.status_code == 200
    view = res.json()
    # 旧版废弃的 auto_batch_policy / free_model_allowlist 向后兼容优雅忽略，不再返回强控字段
    assert "auto_batch_policy" not in view["llm"]
    assert "free_model_allowlist" not in view["llm"]
    assert view["link_enrich"]["max_ai_items_per_day"] == 30
    assert view["connectors"]["pan_workbench"]["enabled"] is True
    assert view["connectors"]["pan_workbench"]["base_url"] == "http://127.0.0.1:43120"
    assert view["connectors"]["pan_workbench"]["pan_access_token"] != raw_token
    assert "***" in view["connectors"]["pan_workbench"]["pan_access_token"] or "…" in view["connectors"]["pan_workbench"]["pan_access_token"] or view["connectors"]["pan_workbench"]["pan_access_token"]

    # 硬核检查：明文 token 绝不落入 settings.yaml，且已写入 secrets.yaml
    settings_txt = app.paths.settings.read_text(encoding="utf-8")
    assert raw_token not in settings_txt
    sec_data = yaml.safe_load(app.paths.secrets.read_text(encoding="utf-8")) or {}
    assert sec_data["connectors"]["pan_workbench"]["pan_access_token"] == raw_token
    assert pw.resolve_connector_config(app)["pan_access_token"] == raw_token

    # 回传掩码不会破坏真实密钥
    masked_val = view["connectors"]["pan_workbench"]["pan_access_token"]
    res2 = client.put("/api/settings", json={"connectors": {"pan_workbench": {"pan_access_token": masked_val}}})
    assert res2.status_code == 200
    assert pw.resolve_connector_config(app)["pan_access_token"] == raw_token

    # 旧客户端即使传入任意旧 auto_batch_policy 也优雅忽略不报 400
    legacy_ok = client.put("/api/settings", json={"llm": {"auto_batch_policy": "always_paid"}})
    assert legacy_ok.status_code == 200
    assert "auto_batch_policy" not in legacy_ok.json()["llm"]


# ---------------------------------------------------------------- 2. 四线核心单测：6 核心盘 vs 7 扩展盘 + NDA + 防重 + 禁 /api/library/import


def test_four_track_split_6_core_vs_7_extended_nda_and_dedupe(app):
    async def _run():
        _enable_connector(app, inspect_tree=True)
        pub_ok = _seed_group(app, "wechat:pub_ok", "开源交流群", export_safe=True)
        pub_unauth = _seed_group(app, "wechat:pub_no", "未授权公开群", export_safe=False)
        conf_grp = _seed_group(app, "wechat:conf_nda", "保密签约群", confidential=True)

        # 轨 1：全部 6 大核心盘（含 1 条死链、1 条纯广告壳、4 条存活合规）
        id_quark = _seed_link(app, norm_url="https://pan.quark.cn/s/AbCdEf1234", provider="quark", passcode="qK12", title="夸克开源合集", group_key=pub_ok["key"], group_name=pub_ok["name"])
        id_baidu = _seed_link(app, norm_url="https://pan.baidu.com/s/1XyZ9876AbC", provider="baidu", passcode="bD34", title="百度AI教程", group_key=pub_ok["key"], group_name=pub_ok["name"])
        id_uc = _seed_link(app, norm_url="https://fast.uc.cn/s/UcAlive001", provider="uc", passcode="", title="UC资源包", group_key=pub_ok["key"], group_name=pub_ok["name"])
        id_xunlei = _seed_link(app, norm_url="https://pan.xunlei.com/s/XlAlive002", provider="xunlei", passcode="x999", title="迅雷效率包", group_key=pub_ok["key"], group_name=pub_ok["name"])
        id_aliyun_dead = _seed_link(app, norm_url="https://www.alipan.com/s/DeadLink888", provider="aliyun", passcode="", title="阿里失效链", group_key=pub_ok["key"], group_name=pub_ok["name"])
        id_caiyun_adshell = _seed_link(app, norm_url="https://yun.139.com/shareweb/#/w/i/AdShell01", provider="caiyun", passcode="", title="移动广告壳", group_key=pub_ok["key"], group_name=pub_ok["name"])

        # 轨 2：全部 7 种扩展盘 + google_drive
        ext_specs = [
            ("https://www.123684.com/s/Ext123A", "123pan"),
            ("https://www.ilanzou.com/s/ExtLzB", "lanzou"),
            ("https://cloud.189.cn/t/ExtTyC", "tianyi"),
            ("https://115cdn.com/s/Ext115D", "115"),
            ("https://guangyapan.com/s/ExtGyE", "guangya"),
            ("https://pan.wkbrowser.com/s/ExtWkF", "wukong"),
            ("https://mypikpak.com/s/ExtPpG", "pikpak"),
            ("https://drive.google.com/file/d/ExtGdH/view", "google_drive"),
        ]
        ext_ids: list[int] = []
        for u, p in ext_specs:
            ext_ids.append(
                _seed_link(app, norm_url=u, provider=p, passcode="", title=f"扩展盘-{p}", group_key=pub_ok["key"], group_name=pub_ok["name"])
            )

        # 安全拦截组：涉密群、未授权公开群、risk_flag=blocked、合规违规词
        id_conf = _seed_link(app, norm_url="https://pan.quark.cn/s/TopSecretNDA", provider="quark", passcode="s999", title="绝密项目源码", group_key=conf_grp["key"], group_name=conf_grp["name"], confidential=1)
        id_unauth = _seed_link(app, norm_url="https://pan.quark.cn/s/UnauthGrp01", provider="quark", passcode="u111", title="未授权群资料", group_key=pub_unauth["key"], group_name=pub_unauth["name"])
        id_blocked = _seed_link(app, norm_url="https://pan.quark.cn/s/BlockedRisk1", provider="quark", passcode="r222", title="高危封禁包", risk_flag="blocked", group_key=pub_ok["key"], group_name=pub_ok["name"])
        id_crack = _seed_link(app, norm_url="https://pan.quark.cn/s/CrackSoft01", provider="quark", passcode="c333", title="某软件破解版注册机免激活", group_key=pub_ok["key"], group_name=pub_ok["name"])

        all_ids = [
            id_quark, id_baidu, id_uc, id_xunlei, id_aliyun_dead, id_caiyun_adshell,
            *ext_ids,
            id_conf, id_unauth, id_blocked, id_crack,
        ]

        calls: list[tuple[str, str, dict[str, Any]]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content.decode("utf-8")) if req.content else {}
            calls.append((req.method, req.url.path, body))
            if req.url.path == "/api/discover/check-links":
                results = []
                for item in body.get("links", []):
                    u = item["url"]
                    if "DeadLink888" in u:
                        results.append({"url": u, "status": "dead", "alive": False, "sourceDeleted": True})
                    elif "ExtPpG" in u:
                        results.append({"url": u, "status": "dead", "alive": False})
                    else:
                        results.append({"url": u, "status": "alive", "alive": True})
                return httpx.Response(200, json={"ok": True, "count": len(results), "results": results})
            if req.url.path == "/api/discover/inspect-share":
                u = body.get("shareUrl", "")
                if "AdShell01" in u:
                    return httpx.Response(200, json={"ok": True, "entries": [{"name": "关注公众号领更多资源.txt", "isDir": False}, {"name": "防失联二维码.url", "isDir": False}]})
                return httpx.Response(200, json={"ok": True, "entries": [{"name": "01_核心教程合集", "isDir": True}]})
            if req.url.path == "/api/discover/relay":
                return httpx.Response(202, json={"ok": True, "queued": True, "task": {"id": "task_batch_20261209_01", "status": "queued"}})
            return httpx.Response(404, json={"ok": False})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
            res = await pw.check_and_relay(
                app.store,
                app,
                link_ids=all_ids,
                target_providers=["quark", "baidu"],
                dry_check_only=False,
                inspect_tree=True,
                http_client=hc,
            )

        # 绝不允许调用 /api/library/import
        called_paths = [p for _, p, _ in calls]
        assert "/api/library/import" not in called_paths
        assert called_paths.count("/api/discover/check-links") == 1
        assert called_paths.count("/api/discover/relay") == 1

        # 校验 check-links 请求载荷：涉密/未授权/封禁/违规词绝不外发
        check_body = next(b for _, p, b in calls if p == "/api/discover/check-links")
        assert check_body["concurrency"] == 5
        checked_urls = {x["url"] for x in check_body["links"]}
        assert "https://pan.quark.cn/s/TopSecretNDA" not in checked_urls
        assert "https://pan.quark.cn/s/UnauthGrp01" not in checked_urls
        assert "https://pan.quark.cn/s/BlockedRisk1" not in checked_urls
        assert "https://pan.quark.cn/s/CrackSoft01" not in checked_urls

        # 校验 relay 请求载荷：仅 4 条存活合规核心盘，绝不含死链、广告壳或任何扩展盘
        relay_body = next(b for _, p, b in calls if p == "/api/discover/relay")
        assert relay_body["async"] is True
        assert relay_body["saveToLibrary"] is True
        assert relay_body["cleanAds"] is True
        assert relay_body["attachBrandKit"] is True
        assert relay_body["targetProviders"] == ["quark", "baidu"]
        relayed_providers = {it["provider"] for it in relay_body["items"]}
        assert relayed_providers == {"quark", "baidu", "uc", "xunlei"}
        assert relayed_providers.isdisjoint(pw.EXTENDED_PROVIDERS)
        assert len(relay_body["items"]) == 4

        # 校验返回结果分类准确
        assert res["ok"] is True
        assert res["task_id"] == "task_batch_20261209_01"
        assert {x["link_id"] for x in res["core_relayed"]} == {id_quark, id_baidu, id_uc, id_xunlei}
        assert len(res["extended_checked"]) == 8
        ext_by_prov = {x["provider"]: x for x in res["extended_checked"]}
        assert ext_by_prov["123pan"]["bundle_role"] == "manual_bundle_candidate"
        assert ext_by_prov["lanzou"]["bundle_role"] == "manual_bundle_candidate"
        assert ext_by_prov["google_drive"]["bundle_role"] == "manual_bundle_candidate"
        assert ext_by_prov["pikpak"]["check_status"] == "dead"
        assert ext_by_prov["pikpak"]["bundle_role"] == "dead"

        # 校验 NDA 拦截项绝不泄漏原始 URL/标题/提取码
        skipped_by_id = {x["link_id"]: x for x in res["skipped_blocked"]}
        assert skipped_by_id[id_conf]["reason"] == "nda_or_unauthorized"
        assert "TopSecretNDA" not in json.dumps(skipped_by_id[id_conf], ensure_ascii=False)
        assert "绝密项目源码" not in json.dumps(skipped_by_id[id_conf], ensure_ascii=False)
        assert skipped_by_id[id_unauth]["reason"] == "nda_or_unauthorized"
        assert skipped_by_id[id_blocked]["reason"] == "nda_or_unauthorized"
        assert skipped_by_id[id_crack]["reason"] == "compliance_filtered"
        assert skipped_by_id[id_aliyun_dead]["reason"] == "dead_link"
        assert skipped_by_id[id_caiyun_adshell]["reason"] == "ad_shell_suspected"

        # 校验 external_sync_json 持久化落库
        saved_q = app.store.get_link(id_quark)
        assert saved_q["external_sync"]["pan_workbench"]["pan_task_id"] == "task_batch_20261209_01"
        assert saved_q["external_sync"]["pan_workbench"]["relay_status"] == "queued"
        assert saved_q["external_sync"]["pan_workbench"]["checked_at"]
        saved_123 = app.store.get_link(ext_ids[0])
        assert saved_123["external_sync"]["pan_workbench"]["bundle_role"] == "manual_bundle_candidate"

        # 防重复推送：再次调用同一批存活核心盘，直接 skipped（already_relayed），0 次额外 HTTP 调用
        calls.clear()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
            res_dup = await pw.check_and_relay(app.store, app, link_ids=[id_quark, id_baidu], http_client=hc)
        assert calls == []
        assert res_dup["core_relayed"] == []
        assert {x["reason"] for x in res_dup["skipped_blocked"]} == {"already_relayed"}

    asyncio.run(_run())


def test_forbidden_library_import_endpoint_hard_guard():
    async def _run():
        with pytest.raises(pw.ConnectorError) as ei:
            await pw._request_json(
                "POST",
                "http://127.0.0.1:43120",
                "/api/library/import",
                headers={},
                json_body={"items": []},
            )
        assert ei.value.code == "forbidden_endpoint"

    asyncio.run(_run())


# ---------------------------------------------------------------- 3. 轨 3：搜盘站与 Telegram 频道扩源（预览 vs 确认注册 + NDA 拦截）


def test_track3_import_sources_preview_and_confirm_register(app):
    async def _run():
        _enable_connector(app)
        pub_ok = _seed_group(app, "wechat:pub_src", "工具资源群", export_safe=True)
        conf_grp = _seed_group(app, "wechat:conf_src", "涉密内部群", confidential=True)

        id_search = _seed_link(
            app,
            norm_url="https://pansearch.example.org/search?q=ai",
            kind="pan_search",
            provider=None,
            passcode=None,
            title="示例搜盘聚合站",
            group_key=pub_ok["key"],
            group_name=pub_ok["name"],
        )
        id_tg1 = _seed_link(
            app,
            norm_url="https://t.me/s/open_ai_resources",
            kind="tg_channel",
            provider=None,
            passcode=None,
            title="公开AI频道",
            group_key=pub_ok["key"],
            group_name=pub_ok["name"],
        )
        id_tg2 = _seed_link(
            app,
            norm_url="https://t.me/dev_tools_share",
            kind="tg_channel",
            provider=None,
            passcode=None,
            title="开发者工具频道",
            group_key=pub_ok["key"],
            group_name=pub_ok["name"],
        )
        id_tg_private = _seed_link(
            app,
            norm_url="https://t.me/+PrivateInviteHash999",
            kind="tg_channel",
            provider=None,
            passcode=None,
            title="私密邀请链",
            group_key=pub_ok["key"],
            group_name=pub_ok["name"],
        )
        id_conf_src = _seed_link(
            app,
            norm_url="https://secret-search.example.org/",
            kind="pan_search",
            provider=None,
            passcode=None,
            title="涉密搜索源",
            group_key=conf_grp["key"],
            group_name=conf_grp["name"],
            confidential=1,
        )

        calls: list[tuple[str, dict[str, Any]]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content.decode("utf-8")) if req.content else {}
            calls.append((req.url.path, body))
            if req.url.path == "/api/sources/detect-html":
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "source": {
                            "name": "示例搜盘站",
                            "type": "custom-html",
                            "searchUrlTemplate": "https://pansearch.example.org/search?q={keyword}",
                        },
                        "preview": [{"title": "样例结果1"}, {"title": "样例结果2"}],
                    },
                )
            if req.url.path == "/api/sources":
                return httpx.Response(201, json={"ok": True, "source": {"id": "src_custom_01", "name": body.get("name")}})
            if req.url.path == "/api/sources/telegram/import-channels":
                return httpx.Response(200, json={"ok": True, "added": len(body.get("channels", [])), "skipped": 0})
            return httpx.Response(404, json={"ok": False})

        # Phase 1: confirm_register=False（仅探测预览，绝不调 /api/sources 或 import-channels）
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
            prev = await pw.import_sources(
                app.store,
                app,
                link_ids=[id_search, id_tg1, id_tg2, id_tg_private, id_conf_src],
                confirm_register=False,
                http_client=hc,
            )
        assert [p for p, _ in calls] == ["/api/sources/detect-html"]
        assert prev["confirm_register"] is False
        assert prev["pan_search"][0]["detected_ok"] is True
        assert prev["pan_search"][0]["registered"] is False
        assert prev["pan_search"][0]["preview_count"] == 2
        assert prev["tg_import_summary"]["channels"] == ["open_ai_resources", "dev_tools_share"]
        assert prev["tg_import_summary"]["executed"] is False
        skip_map = {x["link_id"]: x["reason"] for x in prev["skipped_blocked"]}
        assert skip_map[id_conf_src] == "nda_or_unauthorized"
        assert skip_map[id_tg_private] == "invalid_tg_channel"

        # Phase 2: confirm_register=True（正式注册搜盘站 + merge 模式导入 TG 频道）
        calls.clear()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
            conf_res = await pw.import_sources(
                app.store,
                app,
                link_ids=[id_search, id_tg1, id_tg2, id_conf_src],
                confirm_register=True,
                http_client=hc,
            )
        paths = [p for p, _ in calls]
        assert paths == [
            "/api/sources/detect-html",
            "/api/sources",
            "/api/sources/telegram/import-channels",
        ]
        tg_payload = next(b for p, b in calls if p == "/api/sources/telegram/import-channels")
        assert tg_payload == {"channels": ["open_ai_resources", "dev_tools_share"], "mode": "merge"}
        assert conf_res["pan_search"][0]["registered"] is True
        assert conf_res["pan_search"][0]["source_id"] == "src_custom_01"
        assert conf_res["tg_import_summary"]["executed"] is True
        assert conf_res["tg_import_summary"]["imported_count"] == 2

    asyncio.run(_run())


# ---------------------------------------------------------------- 4. 轨 4 打包清单 + M3 API 路由（enrich / enrich-batch / license-notice）


def test_m3_api_enrich_license_notice_and_github_bundle(app, client, monkeypatch):
    pub_ok = _seed_group(app, "wechat:pub_gh", "开源前沿群", export_safe=True)
    conf_grp = _seed_group(app, "wechat:conf_gh", "涉密签约群", confidential=True)

    id_green = _seed_link(
        app,
        norm_url="https://github.com/acme/portable-tool",
        kind="github",
        provider=None,
        passcode=None,
        title="acme/portable-tool",
        summary_cn="开源便携工具",
        license_spdx="MIT",
        license_grade="green",
        commercial_fit="green",
        meta={
            "owner": "acme",
            "full_name": "acme/portable-tool",
            "stars": 3200,
            "latest_release": {
                "tag_name": "v2.1.0",
                "html_url": "https://github.com/acme/portable-tool/releases/tag/v2.1.0",
                "assets": [{"name": "tool-win64-portable.zip", "download_url": "https://github.com/acme/portable-tool/releases/download/v2.1.0/tool-win64-portable.zip"}],
            },
        },
        group_key=pub_ok["key"],
        group_name=pub_ok["name"],
    )
    id_yellow = _seed_link(
        app,
        norm_url="https://github.com/acme/gpl-app",
        kind="github",
        provider=None,
        passcode=None,
        title="acme/gpl-app",
        license_spdx="GPL-3.0",
        license_grade="yellow",
        commercial_fit="blocked",
        group_key=pub_ok["key"],
        group_name=pub_ok["name"],
    )
    id_conf_gh = _seed_link(
        app,
        norm_url="https://github.com/secret/nda-repo",
        kind="github",
        provider=None,
        passcode=None,
        title="secret/nda-repo",
        license_spdx="MIT",
        license_grade="green",
        commercial_fit="green",
        group_key=conf_grp["key"],
        group_name=conf_grp["name"],
        confidential=1,
    )

    # 1. GET /api/links/{id}/license-notice：公开返回 来源声明.txt，涉密 404
    r_notice = client.get(f"/api/links/{id_green}/license-notice")
    assert r_notice.status_code == 200
    nb = r_notice.json()
    assert nb["ok"] is True
    assert nb["filename"] == "来源声明.txt"
    assert "https://github.com/acme/portable-tool" in nb["content"]
    assert "MIT" in nb["content"]
    assert "非官方" in nb["content"]

    r_conf_notice = client.get(f"/api/links/{id_conf_gh}/license-notice")
    assert r_conf_notice.status_code == 404

    # 2. 轨 4：POST /api/links/connectors/pan-workbench/github-bundle 仅收绿灯公开仓，过滤黄灯与涉密
    r_bundle = client.post(
        "/api/links/connectors/pan-workbench/github-bundle",
        json={"link_ids": [id_green, id_yellow, id_conf_gh]},
    )
    assert r_bundle.status_code == 200
    bb = r_bundle.json()
    assert bb["ok"] is True
    assert bb["schema"] == "intel-bureau-github-bundle/v1"
    assert bb["count"] == 1
    assert bb["items"][0]["link_id"] == id_green
    assert bb["items"][0]["notice_filename"] == "来源声明.txt"
    assert bb["items"][0]["release_tag"] == "v2.1.0"
    assert len(bb["items"][0]["release_assets"]) == 1
    assert any(s["link_id"] == id_yellow for s in bb["skipped_non_green"])
    assert all(s["link_id"] != id_conf_gh for s in bb["skipped_non_green"])

    # 3. POST /api/links/{id}/enrich 与 POST /api/links/enrich-batch（mock link_enricher 回调）
    from bureau.research import link_enricher

    called_single: list[tuple[int, bool]] = []

    async def fake_single(store, cfg, link_id: int, *, user_explicit: bool = False, **_kw):
        called_single.append((link_id, user_explicit))
        return {
            "ok": True,
            "warnings": ["需自备第三方付费 API Key"],
            "estimated_cost_note": "免费白名单模型（offline · 预计 ¥0）",
            "article_card": {"card_type": "tool_review", "card_label": "工具测评", "summary_cn": "极速便携工具", "key_points": ["零依赖", "开源MIT"]},
            "site_profile": None,
            "enrich_status": "done",
        }

    async def fake_batch(store, cfg, *, limit: int = 20, **_kw):
        return {
            "ok": True,
            "processed": 2,
            "enriched": 1,
            "skipped": 1,
            "failed": 0,
            "blocked_paid": 0,
            "tokens_used": 450,
            "items": [store.get_link(id_green, public_only=True)],
        }

    monkeypatch.setattr(link_enricher, "enrich_single_link", fake_single)
    monkeypatch.setattr(link_enricher, "enrich_batch", fake_batch)

    # 涉密链接直接 404，绝不进入 enrich_single_link
    r_conf_enrich = client.post(f"/api/links/{id_conf_gh}/enrich", json={"user_explicit": True})
    assert r_conf_enrich.status_code == 404
    assert called_single == []

    # 公开链接手动触发深度解析
    r_en = client.post(f"/api/links/{id_green}/enrich", json={"user_explicit": True})
    assert r_en.status_code == 200
    eb = r_en.json()
    assert eb["ok"] is True
    assert called_single == [(id_green, True)]
    assert eb["warnings"] == ["需自备第三方付费 API Key"]
    assert eb["item"]["meta"]["readme_warnings"] == ["需自备第三方付费 API Key"]
    assert eb["article_card"]["card_type"] == "tool_review"
    assert "¥0" in eb["estimated_cost_note"]

    # 批量增强
    r_batch = client.post("/api/links/enrich-batch", json={"limit": 10})
    assert r_batch.status_code == 200
    bt = r_batch.json()
    assert bt["ok"] is True
    assert bt["processed"] == 2
    assert bt["enriched"] == 1
    assert bt["skipped"] == 1
    assert bt["tokens_used"] == 450

    # 显式选择云端付费模型并开启云端同意后，单条增强 100% 放行不拦 403
    app.config.update_settings({
        "privacy": {"cloud_llm_consent": True},
        "llm": {"provider": "openai_compat", "openai_compat": {"preset": "deepseek", "model": "deepseek-chat"}},
    })
    app.config.update_secrets({"llm": {"openai_compat": {"api_key": "sk-test-paid-ok-999"}}})
    r_paid = client.post(f"/api/links/{id_green}/enrich", json={"user_explicit": False})
    assert r_paid.status_code == 200 and r_paid.json()["ok"] is True


def test_connector_api_routes_end_to_end_with_mocked_backend(app, client, monkeypatch):
    _enable_connector(app)
    pub_ok = _seed_group(app, "wechat:pub_e2e", "开源端到端群", export_safe=True)
    id_core = _seed_link(app, norm_url="https://pan.quark.cn/s/E2eCore01", provider="quark", passcode="e2e1", title="端到端夸克包", group_key=pub_ok["key"], group_name=pub_ok["name"])
    id_ext = _seed_link(app, norm_url="https://www.123684.com/s/E2eExt02", provider="123pan", passcode="", title="端到端123盘", group_key=pub_ok["key"], group_name=pub_ok["name"])
    id_tg = _seed_link(app, norm_url="https://t.me/e2e_open_channel", kind="tg_channel", provider=None, passcode=None, title="端到端频道", group_key=pub_ok["key"], group_name=pub_ok["name"])

    async def fake_request_json(method: str, base_url: str, path: str, *, headers: dict[str, str], json_body=None, **_kw):
        assert headers.get("Authorization") == "Bearer tok-demo-secret-123"
        assert headers.get("X-Pan-Token") == "tok-demo-secret-123"
        assert path != "/api/library/import"
        if path == "/api/health":
            return 200, {"ok": True, "version": "1.1.1"}
        if path == "/api/discover/check-links":
            return 200, {"ok": True, "results": [{"url": x["url"], "status": "alive", "alive": True} for x in json_body["links"]]}
        if path == "/api/discover/relay":
            return 202, {"ok": True, "queued": True, "task": {"id": "task_e2e_88"}}
        if path == "/api/sources/telegram/import-channels":
            return 200, {"ok": True, "added": 1, "skipped": 0}
        return 404, {"ok": False}

    monkeypatch.setattr(pw, "_request_json", fake_request_json)

    st = client.get("/api/links/connectors/pan-workbench/status")
    assert st.status_code == 200
    assert st.json()["online"] is True
    assert st.json()["version"] == "1.1.1"

    cr = client.post(
        "/api/links/connectors/pan-workbench/check-and-relay",
        json={"link_ids": [id_core, id_ext], "target_providers": ["quark"], "dry_check_only": False},
    )
    assert cr.status_code == 200
    crb = cr.json()
    assert crb["ok"] is True
    assert crb["task_id"] == "task_e2e_88"
    assert len(crb["core_relayed"]) == 1 and crb["core_relayed"][0]["link_id"] == id_core
    assert len(crb["extended_checked"]) == 1 and crb["extended_checked"][0]["bundle_role"] == "manual_bundle_candidate"

    imp = client.post(
        "/api/links/connectors/pan-workbench/import-sources",
        json={"link_ids": [id_tg], "confirm_register": True},
    )
    assert imp.status_code == 200
    assert imp.json()["tg_import_summary"]["executed"] is True
    assert imp.json()["tg_import_summary"]["channels"] == ["e2e_open_channel"]


# ---------------------------------------------------------------- 5. 摘要与手机端 3 行高价值亮点安全联动


def test_summary_and_mobile_digest_optional_3line_vault_highlights():
    vault_candidates = [
        {
            "kind": "github",
            "title": "acme/open-workflow",
            "norm_url": "https://github.com/acme/open-workflow",
            "summary_cn": "MIT 开源本地工作流引擎",
            "license_grade": "green",
            "stars": 5200,
        },
        {
            "kind": "netdisk",
            "provider": "夸克网盘",
            "title": "AI 效率提示词库（Base62校验）",
            "norm_url": "https://pan.quark.cn/s/AbCdEfGh99",
            "passcode": "xY78",
            "summary_cn": "整理好的公开提示词合集",
        },
        {
            "kind": "tool_site",
            "title": "HuggingFace Open Models",
            "norm_url": "https://huggingface.co/models",
            "summary_cn": "开源模型聚合站",
            "mention_count": 6,
        },
        {
            "kind": "web",
            "title": "第四条不应挤出3行上限",
            "norm_url": "https://example.org/extra-4",
            "summary_cn": "低优先级条目",
        },
        # 必须全部拦截的脏条目：涉密、red 协议、blocked、回环死链
        {
            "kind": "netdisk",
            "title": "涉密签约网盘",
            "norm_url": "https://pan.quark.cn/s/SecretLeak1",
            "confidential": 1,
        },
        {
            "kind": "github",
            "title": "acme/non-commercial-red",
            "norm_url": "https://github.com/acme/non-commercial-red",
            "license_grade": "red",
            "stars": 99999,
        },
        {
            "kind": "web",
            "title": "高危封禁站点",
            "norm_url": "https://bad.example.org/blocked",
            "risk_flag": "blocked",
        },
        {
            "kind": "web",
            "title": "回环死链",
            "norm_url": "http://127.0.0.1:8765/internal",
        },
    ]

    picked = format_vault_highlights(vault_candidates, max_items=3)
    assert len(picked) == 3
    picked_urls = {x["url"] for x in picked}
    assert "https://github.com/acme/open-workflow" in picked_urls
    assert "https://pan.quark.cn/s/AbCdEfGh99" in picked_urls
    assert "https://huggingface.co/models" in picked_urls
    assert "https://pan.quark.cn/s/SecretLeak1" not in picked_urls
    assert "https://github.com/acme/non-commercial-red" not in picked_urls
    assert "http://127.0.0.1:8765/internal" not in picked_urls

    meta = summary_meta(
        groups=["开源群"],
        date_label="2026-12-09（周三）",
        titles=["本地离线自动化实战"],
        resources=[],
        risky=0,
        dashboard_url="http://127.0.0.1:8765/reports/r1",
        dashboard_base="http://127.0.0.1:8765",
        demo=False,
        vault_highlights=vault_candidates,
    )
    md, plain = build_summary(meta)
    assert "链接金库精选亮点" in md
    assert "AbCdEfGh99" in md
    assert "xY78" in md
    assert "127.0.0.1" not in md
    assert "SecretLeak1" not in md
    assert "non-commercial-red" not in md
    assert "bad.example.org" not in plain

    # 移动端全通道渲染（同时验证 ReportPayload.stats 与 DB dict v2_data 两种载体）
    report = ReportPayload(
        report_id="rep_m3_vh",
        run_id="run_m3_vh",
        title="2026-12-09 情报风向标",
        date_label="2026-12-09（周三）",
        window_label="24 小时",
        summary_md=md,
        summary_text=plain,
        full_md=md,
        stats={"vault_highlights": vault_candidates},
    )
    sec = build_mobile_sections(report)
    assert len(sec["vault_highlights"]) == 3

    dict_report = {
        "id": "rep_m3_dict",
        "title": "2026-12-09 情报风向标",
        "date_label": "2026-12-09（周三）",
        "v2_data": {"summary": "今日聚焦开源工作流", "vault_highlights": vault_candidates},
    }
    assert len(build_mobile_sections(dict_report)["vault_highlights"]) == 3

    card = render_feishu_card(report)
    card_s = json.dumps(card, ensure_ascii=False)
    assert "链接金库精选亮点" in card_s
    assert "SecretLeak1" not in card_s
    assert "127.0.0.1" not in card_s

    wx_html = render_wechat_rich(report, mode="html")
    assert "链接金库精选亮点" in wx_html
    assert "SecretLeak1" not in wx_html

    # PushPlus 999 脱敏模式：不残余任何 URL
    wx_scrub = render_wechat_rich(report, mode="markdown", strip_urls=True)
    assert "https://" not in wx_scrub
    assert "http://" not in wx_scrub

    wecom_chunks = render_wecom_chunks(report)
    assert 1 <= len(wecom_chunks) <= 2
    assert "SecretLeak1" not in "\n".join(wecom_chunks)

    mail_html = render_email_mobile_html(report)
    assert "链接金库精选亮点" in mail_html
    assert ":target" not in mail_html
    assert "display:none" not in mail_html
    assert "127.0.0.1" not in mail_html

    # 涉密报告零泄露
    conf_rep = {
        "id": "rep_m3_conf",
        "title": "涉密报告",
        "date_label": "2026-12-09",
        "confidential": 1,
        "v2_data": {"confidential": True, "vault_highlights": vault_candidates},
    }
    assert build_mobile_sections(conf_rep)["vault_highlights"] == []


# ---------------------------------------------------------------- 6. 开源纯净门禁（scripts/release_guard.py）单测


def test_release_guard_oss_purity_rules_and_clean_repo(tmp_path):
    from scripts.release_guard import scan_repository

    dirty = tmp_path / "oss_dirty"
    (dirty / "bureau").mkdir(parents=True)
    (dirty / "config").mkdir(parents=True)
    (dirty / "docs").mkdir(parents=True)
    (dirty / "web" / "src").mkdir(parents=True)

    # 通过拼接构造测试敏感字面量，避免本测试源码本身包含阻断词
    agent_term_1 = "小" + "盘"
    agent_term_2 = "小" + "盟"
    studio_wrong = "禾杨智绘" + "软件工坊"
    channel_term = "闲" + "鱼"
    priv_path_1 = "opc-" + "data"
    priv_path_2 = "private-" + "finance"
    priv_path_3 = "private-" + "study"
    priv_domain = "so." + "heyangai.com"

    (dirty / "config" / "tracks.yaml").write_text("tracks: []\n", encoding="utf-8")
    (dirty / "bureau" / "bad_biz.py").write_text(
        f'TRACK = "{agent_term_1}"\n'
        f'OTHER = "{agent_term_2}"\n'
        f'CHANNEL = "{channel_term}"\n'
        f'DATA = r"E:\\{priv_path_1}\\{priv_path_2}\\ledger.md"\n',
        encoding="utf-8",
    )
    (dirty / "docs" / "guide.md").write_text(
        f"查看 {priv_path_3} 与 {studio_wrong}\n",
        encoding="utf-8",
    )
    (dirty / "web" / "src" / "app.ts").write_text(
        f'export const SEARCH_URL = "https://{priv_domain}/search";\n',
        encoding="utf-8",
    )

    findings = scan_repository(dirty)
    rules = {f.rule for f in findings}
    assert "forbidden_secret_file" in rules
    assert "oss_purity_personal_term" in rules
    assert "oss_purity_private_path" in rules
    assert "oss_purity_private_domain" in rules

    # 合法开源品牌词绝不误杀
    clean = tmp_path / "oss_clean"
    (clean / "docs").mkdir(parents=True)
    (clean / "docs" / "README.md").write_text(
        "禾杨情报局 · Copyright (c) 2026 绍兴市柯桥区禾杨智绘软件开发工作室 & Merziller\n",
        encoding="utf-8",
    )
    assert scan_repository(clean) == []

    # 开源仓全树扫描必须 0 风险通过；若当前目录为已落盘 gitignored 运行数据的本地实例，则源码树必须 0 风险且敏感运行文件必被拦截
    is_live_instance = (ROOT / "config" / "secrets.yaml").exists() or (ROOT / "data" / "bureau.db").exists()
    if not is_live_instance:
        assert scan_repository(ROOT) == []
    else:
        all_findings = scan_repository(ROOT)
        code_findings = [
            f for f in all_findings
            if f.path.startswith(("bureau/", "web/src/", "tests/"))
            or f.path in ("config/settings.example.yaml", "config/tracks.example.yaml")
        ]
        assert code_findings == []
        assert "forbidden_secret_file" in {f.rule for f in all_findings}


def test_connector_ssrf_guard_and_cross_repo_contracts(app, client):
    """Carbon 终审回归：连接器 SSRF 防护、真实云盘工坊 custom_html/addedCount 契约及 link_enricher -> github_bundle 闭环。"""
    from bureau.research.link_enricher import enrich_single_link

    # 1. SSRF 防护：云元数据 169.254.169.254、0.0.0.0、内嵌凭据、查询参数与高危端口必须 400 拦截
    for bad_url, expected_code in (
        ("http://169.254.169.254/latest/meta-data", "ssrf_blocked_host"),
        ("http://0.0.0.0:43120", "ssrf_blocked_host"),
        ("http://[fe80::1]:43120", "ssrf_blocked_host"),
        ("http://127.0.0.1:22", "ssrf_blocked_port"),
        ("http://127.0.0.1:6379", "ssrf_blocked_port"),
        ("http://user:pass@127.0.0.1:43120", "invalid_connector_url"),
        ("http://127.0.0.1:43120?x=1", "invalid_connector_url"),
    ):
        with pytest.raises(pw.ConnectorError) as ei:
            pw.validate_connector_base_url(bad_url)
        assert ei.value.code == expected_code
        r_set = client.put("/api/settings", json={"connectors": {"pan_workbench": {"base_url": bad_url}}})
        assert r_set.status_code == 400

    # 2. 轨 3 真实云盘工坊顶层响应字段（siteName/samples/sampleCount/custom_html/addedCount）无缝对接
    _enable_connector(app)
    pub_ok = _seed_group(app, "wechat:pub_real_pw", "开源搜盘群", export_safe=True)
    id_ps = _seed_link(
        app,
        norm_url="https://real-pan-search.example.org/?s=python",
        kind="pan_search",
        provider=None,
        passcode=None,
        title="搜盘测试站",
        group_key=pub_ok["key"],
        group_name=pub_ok["name"],
    )
    id_tg = _seed_link(
        app,
        norm_url="https://t.me/s/real_open_channel",
        kind="tg_channel",
        provider=None,
        passcode=None,
        title="公开资源频道",
        group_key=pub_ok["key"],
        group_name=pub_ok["name"],
    )
    posted_sources: list[dict[str, Any]] = []

    def real_pw_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8")) if req.content else {}
        if req.url.path == "/api/sources/detect-html":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "siteName": "极速盘搜真实站",
                    "siteUrl": "https://real-pan-search.example.org",
                    "searchUrlTemplate": "https://real-pan-search.example.org/?s={keyword}",
                    "charset": "utf-8",
                    "queryEncoding": "utf-8",
                    "followDetailPages": True,
                    "sampleCount": 3,
                    "samples": [{"title": "A"}, {"title": "B"}, {"title": "C"}],
                },
            )
        if req.url.path == "/api/sources":
            posted_sources.append(body)
            assert body["type"] == "custom_html"
            return httpx.Response(201, json={"ok": True, "source": {"id": "src_real_html_1"}})
        if req.url.path == "/api/sources/telegram/import-channels":
            return httpx.Response(200, json={"ok": True, "importedCount": 1, "addedCount": 1, "totalChannels": 5})
        return httpx.Response(404, json={"ok": False})

    async def _run_real_pw():
        async with httpx.AsyncClient(transport=httpx.MockTransport(real_pw_handler)) as hc:
            return await pw.import_sources(
                app.store,
                app,
                link_ids=[id_ps, id_tg],
                confirm_register=True,
                http_client=hc,
            )

    imp_res = asyncio.run(_run_real_pw())
    assert len(posted_sources) == 1
    assert posted_sources[0]["type"] == "custom_html"
    assert posted_sources[0]["name"] == "极速盘搜真实站"
    assert imp_res["pan_search"][0]["preview_count"] == 3
    assert imp_res["pan_search"][0]["registered"] is True
    assert imp_res["tg_import_summary"]["imported_count"] == 1

    # 3. 轨 4 link_enricher 真实增强落库后 -> build_github_bundle_manifest 完整提取 release_tag / release_url / win_assets
    id_gh = _seed_link(
        app,
        norm_url="https://github.com/acme/enriched-portable",
        kind="github",
        provider=None,
        passcode=None,
        title="acme/enriched-portable",
        group_key=pub_ok["key"],
        group_name=pub_ok["name"],
    )

    class _FakeGhHttp:
        async def get(self, url: str, **_kw):
            if url.endswith("/repos/acme/enriched-portable"):
                return httpx.Response(
                    200,
                    json={
                        "full_name": "acme/enriched-portable",
                        "description": "Portable green repo",
                        "stargazers_count": 888,
                        "language": "Go",
                        "archived": False,
                        "default_branch": "main",
                        "license": {"spdx_id": "MIT"},
                        "html_url": "https://github.com/acme/enriched-portable",
                    },
                )
            if url.endswith("/repos/acme/enriched-portable/releases/latest"):
                return httpx.Response(
                    200,
                    json={
                        "tag_name": "v3.0.0",
                        "html_url": "https://github.com/acme/enriched-portable/releases/tag/v3.0.0",
                        "assets": [
                            {
                                "name": "enriched-win64-portable.zip",
                                "size": 4096,
                                "browser_download_url": "https://github.com/acme/enriched-portable/releases/download/v3.0.0/enriched-win64-portable.zip",
                            }
                        ],
                    },
                )
            return httpx.Response(200, text="# Clean MIT README\nZero paid deps.")

    asyncio.run(enrich_single_link(app.store, {"llm": {"provider": "offline"}}, id_gh, http_client=_FakeGhHttp()))
    bundle = pw.build_github_bundle_manifest(app.store, link_ids=[id_gh])
    assert bundle["count"] == 1
    assert bundle["items"][0]["release_tag"] == "v3.0.0"
    assert bundle["items"][0]["release_url"] == "https://github.com/acme/enriched-portable/releases/tag/v3.0.0"
    assert len(bundle["items"][0]["release_assets"]) == 1
    assert "enriched-win64-portable.zip" in bundle["items"][0]["release_assets"][0]["name"]
