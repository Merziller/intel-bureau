"""wechat.wda：health、列群、order=desc 分页回溯、消息映射（假 WDA 本地 API）。"""

from __future__ import annotations

import httpx

from bureau.collectors.wechat_wda import SECURITY_NOTE, WdaCollector
from bureau.contracts import GroupInfo, Health, MessageKind, Platform

from .helpers import MockHTTP, collector_ctx, dt, ok_json, refuse, run, ts

ACCOUNTS_OK = {"status": "success", "accounts": ["wxid_me"], "default_account": "wxid_me",
               "default_switchable_account": "wxid_me",
               "accountInfos": [{"account": "wxid_me", "realtimeAvailable": True, "hasDecryptedDbs": True}]}
GROUP = GroupInfo(platform=Platform.WECHAT, native_id="1234@chatroom", name="AI 创作群")


def msg(i: int, when: str, rt: str = "text", **kw):
    base = {"id": f"message_0:Msg_x:{i}", "localId": i, "serverId": 9000 + i, "serverIdStr": str(9000 + i),
            "type": 1, "createTime": ts(when), "renderType": rt, "senderUsername": f"wxid_{i}",
            "senderDisplayName": f"群昵称{i}", "isSent": False, "content": f"消息{i}"}
    base.update(kw)
    return base


PAGES = [
    [msg(10, "2026-10-28 08:00"), msg(9, "2026-10-28 07:59", "link", title="Claude Code 教程",
                                         content="一篇好文章", url="https://mp.weixin.qq.com/s/abc", linkType="mp")],
    [msg(8, "2026-10-28 07:30", "quote", content="同意", quoteServerId="9007", quoteTitle="群昵称7", quoteContent="原话"),
     msg(7, "2026-10-28 07:00", "image", content="[图片]", imageUrl="http://127.0.0.1:10392/api/chat/media/image?x")],
    [msg(6, "2026-10-27 09:00", "file", content="[文件] 方案.pdf", title="方案.pdf", fileSize="1024"),
     msg(5, "2026-10-27 08:30", "system", content="张三 撤回了一条消息", serverId=0, serverIdStr=""),
     msg(4, "2026-10-27 06:00")],
]


def handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/api/chat/accounts":
        return ok_json(ACCOUNTS_OK)
    if path == "/api/chat/sessions":
        return ok_json({"status": "success", "sessions": [
            {"id": "1234@chatroom", "username": "1234@chatroom", "name": "AI 创作群", "isGroup": True,
             "avatar": "http://127.0.0.1:10392/api/chat/avatar?u=1"},
            {"id": "wxid_friend", "username": "wxid_friend", "name": "朋友", "isGroup": False}]})
    if path == "/api/chat/messages":
        assert request.url.params["order"] == "desc" and request.url.params["account"] == "wxid_me"
        page = int(request.url.params["offset"]) // 2
        return ok_json({"status": "success", "hasMore": page < 2, "messages": PAGES[page] if page < 3 else []})
    if path == "/api/chat/realtime/sync":
        return ok_json({"status": "success"})
    return httpx.Response(404, json={"detail": "Not Found"})


def make(tmp_path, h=handler, **settings):
    http = MockHTTP(h)
    return WdaCollector(collector_ctx(tmp_path, "wechat", settings), transport=http.transport), http


def test_health_ok_and_security_note(tmp_path):
    c, _ = make(tmp_path)
    h = run(c.health())
    assert h.ok and h.state is Health.OK and "wxid_me" in h.detail and SECURITY_NOTE in h.hint


def test_health_down_when_not_running(tmp_path):
    c, _ = make(tmp_path, refuse)
    h = run(c.health())
    assert not h.ok and h.state is Health.DOWN and "连不上" in h.detail
    assert "10392" in h.hint and SECURITY_NOTE in h.hint


def test_health_degraded_without_accounts(tmp_path):
    c, _ = make(tmp_path, lambda r: ok_json({"status": "error", "accounts": [],
                                            "message": "No chat accounts found. Please decrypt first."}))
    h = run(c.health())
    assert h.state is Health.DEGRADED and "解密" in h.detail


def test_list_groups_only_chatrooms(tmp_path):
    c, _ = make(tmp_path)
    groups = run(c.list_groups())
    assert [g.native_id for g in groups] == ["1234@chatroom"]
    assert groups[0].name == "AI 创作群" and groups[0].avatar_url is None   # 本机地址不外传


def test_fetch_pages_back_to_since_and_maps(tmp_path):
    c, http = make(tmp_path)
    res = run(c.fetch_messages(GROUP, dt("2026-10-27 08:00"), dt("2026-10-28 08:00")))
    offsets = [int(r.url.params["offset"]) for r in http.requests if r.url.path == "/api/chat/messages"]
    assert offsets == [0, 2, 4]                       # 回溯到早于 since 的那一页就停
    assert [m.native_id for m in res.messages] == [f"l5-{ts('2026-10-27 08:30')}", "9006", "9007", "9008", "9009"]
    assert res.complete
    by = {m.native_id: m for m in res.messages}
    assert by["9009"].kind is MessageKind.LINK and "https://mp.weixin.qq.com/s/abc" in by["9009"].text
    assert by["9009"].attachments[0].url == "https://mp.weixin.qq.com/s/abc"
    assert by["9008"].kind is MessageKind.REPLY and by["9008"].reply_to == "9007"
    assert by["9008"].quote_text == "群昵称7：原话"
    assert by["9007"].kind is MessageKind.IMAGE and by["9007"].attachments[0].url is None
    assert by["9006"].kind is MessageKind.FILE and by["9006"].attachments[0].title == "方案.pdf"
    assert by[f"l5-{ts('2026-10-27 08:30')}"].kind is MessageKind.RECALL
    assert all(m.sender_name.startswith("群昵称") for m in res.messages if m.kind is not MessageKind.RECALL)
    assert res.messages == sorted(res.messages, key=lambda m: m.sent_at)
    assert all(m.sent_at.utcoffset().total_seconds() == 8 * 3600 for m in res.messages)


def test_fetch_limit_keeps_latest(tmp_path):
    c, _ = make(tmp_path)
    res = run(c.fetch_messages(GROUP, dt("2026-10-27 08:00"), dt("2026-10-28 08:00"), limit=2))
    assert not res.complete and [m.native_id for m in res.messages] == ["9008", "9009"]


def test_sync_before_fetch_failure_is_warning(tmp_path):
    def h(request):
        if request.url.path == "/api/chat/realtime/sync":
            return httpx.Response(400, json={"detail": "WCDB realtime not available"})
        return handler(request)
    c, http = make(tmp_path, h, sync_before_fetch=True, source="decrypted")
    res = run(c.fetch_messages(GROUP, dt("2026-10-28 07:00"), dt("2026-10-28 08:00")))
    assert any(r.url.path == "/api/chat/realtime/sync" and r.method == "POST" for r in http.requests)
    assert res.warnings and "同步失败" in res.warnings[0]
    assert all(r.url.params.get("source") == "decrypted" for r in http.requests if r.url.path == "/api/chat/messages")


def test_fetch_error_is_readable(tmp_path):
    c, _ = make(tmp_path, refuse, account="wxid_me")
    try:
        run(c.fetch_messages(GROUP, dt("2026-10-27 08:00"), dt("2026-10-28 08:00")))
    except RuntimeError as exc:
        assert "WeChatDataAnalysis" in str(exc)
    else:
        raise AssertionError("应抛出中文异常")


EXPIRED_REASON = "Native core get sessions failed: This wechatdb native build has reached its fixed expiration time."
FAKE_HEX_KEY = "a1b2c3d4" * 8


def _expired_wda_handler(*, decrypt_ok: bool = True, has_key: bool = True, failed_files: list[str] | None = None,
                         after_restart: bool = False):
    state = {"decrypted": False, "decrypt_calls": 0, "session_calls": 0}

    def h(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/chat/accounts":
            info = {
                "account": "wxid_me",
                "realtimeAvailable": not after_restart,
                "hasDecryptedDbs": True,
                "dbKeyPresent": has_key,
                "dbStoragePath": r"D:\mock_xwechat\wxid_me\db_storage",
                "realtime": {"error": EXPIRED_REASON if after_restart else ""},
                "dataSourceStatus": {"fallbackActive": after_restart, "reason": EXPIRED_REASON if after_restart else ""},
            }
            return ok_json({"status": "success", "accounts": ["wxid_me"], "default_account": "wxid_me",
                            "default_switchable_account": "wxid_me", "accountInfos": [info]})
        if path == "/api/chat/sessions":
            state["session_calls"] += 1
            return ok_json({
                "status": "success",
                "account": "wxid_me",
                "source": "decrypted",
                "sourceRequested": "auto",
                "sourceFallback": True,
                "sourceFallbackReason": EXPIRED_REASON,
                "sourceFallbackMessage": "实时更新暂时不可用",
                "sessions": [{"id": "1234@chatroom", "username": "1234@chatroom", "name": "AI 创作群", "isGroup": True}],
            })
        if path == "/api/keys":
            if not has_key:
                return ok_json({"status": "success", "account": "wxid_me", "keys": {"db_key": ""}})
            return ok_json({
                "status": "success",
                "account": "wxid_me",
                "keys": {
                    "db_key": FAKE_HEX_KEY,
                    "db_key_source_db_storage_path": r"D:\mock_xwechat\wxid_me\db_storage",
                },
            })
        if path == "/api/decrypt":
            state["decrypt_calls"] += 1
            if not decrypt_ok:
                return httpx.Response(400, json={"detail": "解密失败：密钥校验未通过"})
            state["decrypted"] = True
            fails = list(failed_files or [])
            return ok_json({
                "status": "completed",
                "total_databases": 21,
                "success_count": 21 - len(fails),
                "failure_count": len(fails),
                "processed_files": [r"C:\mock\message_2.db"],
                "failed_files": fails,
                "message": f"解密完成: 成功 {21 - len(fails)}/21",
            })
        if path == "/api/chat/messages":
            src = request.url.params.get("source")
            if src != "decrypted":
                # 复现 WDA v2.10.0 真实 Bug：native build 过期时 /api/chat/messages 返回假成功 0 条
                return ok_json({"status": "success", "source": "realtime", "sourceFallback": False,
                                "total": 0, "hasMore": False, "messages": []})
            if not state["decrypted"]:
                return ok_json({"status": "success", "source": "decrypted", "total": 0, "hasMore": False, "messages": []})
            return ok_json({"status": "success", "source": "decrypted", "hasMore": False,
                            "messages": [msg(99, "2026-10-28 07:30", content="解密快照里的新微信群消息")]})
        return httpx.Response(404, json={"detail": "Not Found"})

    return h, state


def test_health_detects_expired_native_build_not_fake_green(tmp_path):
    h_fn, _ = _expired_wda_handler(after_restart=False)
    c, _ = make(tmp_path, h_fn)
    res = run(c.health())
    assert not res.ok and res.state is Health.DEGRADED
    assert "45 天有效期" in res.detail and "自动刷新解密快照兜底" in res.detail
    assert res.data["realtime"] is False and res.data["auto_decrypt_fallback"] is True


def test_health_detects_expired_native_build_after_restart(tmp_path):
    h_fn, _ = _expired_wda_handler(after_restart=True)
    c, _ = make(tmp_path, h_fn)
    res = run(c.health())
    assert not res.ok and res.state is Health.DEGRADED
    assert "45 天有效期" in res.detail and res.data["realtime"] is False


def test_fetch_auto_decrypt_fallback_once_under_concurrency(tmp_path):
    import asyncio

    h_fn, state = _expired_wda_handler()
    c, http = make(tmp_path, h_fn)
    groups = [GroupInfo(platform=Platform.WECHAT, native_id=f"1000{i}@chatroom", name=f"微信群{i}") for i in range(3)]

    async def go():
        return await asyncio.gather(*(c.fetch_messages(g, dt("2026-10-28 00:00"), dt("2026-10-28 08:00")) for g in groups))

    results = run(go())
    assert state["session_calls"] == 1
    assert state["decrypt_calls"] == 1
    assert all(len(r.messages) == 1 and "新微信群消息" in r.messages[0].text for r in results)
    assert c.fallback_notice and "45 天有效期" in c.fallback_notice and "21/21" in c.fallback_notice
    assert FAKE_HEX_KEY not in (c.fallback_notice or "")
    msg_reqs = [r for r in http.requests if r.url.path == "/api/chat/messages"]
    assert msg_reqs and all(r.url.params.get("source") == "decrypted" for r in msg_reqs)


def test_fetch_expired_raises_when_fallback_disabled_or_forced_realtime(tmp_path):
    for cfg in ({"auto_decrypt_fallback": False}, {"source": "realtime"}):
        h_fn, state = _expired_wda_handler()
        c, _ = make(tmp_path, h_fn, **cfg)
        try:
            run(c.fetch_messages(GROUP, dt("2026-10-28 00:00"), dt("2026-10-28 08:00")))
        except RuntimeError as exc:
            assert "45 天有效期" in str(exc)
            assert state["decrypt_calls"] == 0
        else:
            raise AssertionError(f"配置 {cfg} 下不应静默返回空消息")


def test_fetch_expired_raises_when_key_missing_or_core_msg_db_fails(tmp_path):
    h_nokey, _ = _expired_wda_handler(has_key=False)
    c1, _ = make(tmp_path, h_nokey)
    try:
        run(c1.fetch_messages(GROUP, dt("2026-10-28 00:00"), dt("2026-10-28 08:00")))
    except RuntimeError as exc:
        assert "密钥" in str(exc) and FAKE_HEX_KEY not in str(exc)
    else:
        raise AssertionError("缺少密钥时应报错而非静默空采")

    h_badmsg, _ = _expired_wda_handler(failed_files=[r"D:\mock\message_2.db"])
    c2, _ = make(tmp_path, h_badmsg)
    try:
        run(c2.fetch_messages(GROUP, dt("2026-10-28 00:00"), dt("2026-10-28 08:00")))
    except RuntimeError as exc:
        assert "message_2.db" in str(exc)
    else:
        raise AssertionError("核心消息库解密失败时应中止而非静默漏采")

    # 非核心库（如 sns.db）失败仍放行并写明提示
    h_noncore, _ = _expired_wda_handler(failed_files=[r"D:\mock\sns.db"])
    c3, _ = make(tmp_path, h_noncore)
    r3 = run(c3.fetch_messages(GROUP, dt("2026-10-28 00:00"), dt("2026-10-28 08:00")))
    assert len(r3.messages) == 1 and "非核心库" in (c3.fallback_notice or "")


def test_fetch_refuses_auto_decrypt_on_non_loopback_base_url(tmp_path):
    h_fn, state = _expired_wda_handler()
    c, _ = make(tmp_path, h_fn, base_url="http://192.168.1.99:10392")
    try:
        run(c.fetch_messages(GROUP, dt("2026-10-28 00:00"), dt("2026-10-28 08:00")))
    except RuntimeError as exc:
        assert "回环" in str(exc) and state["decrypt_calls"] == 0
    else:
        raise AssertionError("非回环地址严禁触发 /api/keys 与 /api/decrypt")


def test_fetch_recovers_mid_run_when_messages_returns_source_fallback(tmp_path):
    state = {"decrypted": False, "decrypt_calls": 0}

    def h(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/chat/accounts":
            return ok_json(ACCOUNTS_OK)
        if path == "/api/chat/sessions":
            return ok_json({"status": "success", "sessions": []})  # 首次探测时还未过期
        if path == "/api/keys":
            return ok_json({"status": "success", "keys": {"db_key": FAKE_HEX_KEY,
                                                          "db_key_source_db_storage_path": r"D:\mock\db_storage"}})
        if path == "/api/decrypt":
            state["decrypted"] = True
            state["decrypt_calls"] += 1
            return ok_json({"status": "completed", "total_databases": 5, "success_count": 5, "failure_count": 0})
        if path == "/api/chat/messages":
            if request.url.params.get("source") != "decrypted":
                return ok_json({"status": "success", "source": "decrypted", "sourceFallback": True,
                                "sourceFallbackReason": EXPIRED_REASON, "messages": []})
            return ok_json({"status": "success", "source": "decrypted", "hasMore": False,
                            "messages": [msg(101, "2026-10-28 07:45", content="中途回退后恢复的消息")]})
        return httpx.Response(404, json={"detail": "Not Found"})

    c, _ = make(tmp_path, h)
    res = run(c.fetch_messages(GROUP, dt("2026-10-28 00:00"), dt("2026-10-28 08:00")))
    assert state["decrypt_calls"] == 1
    assert len(res.messages) == 1 and "中途回退后恢复的消息" in res.messages[0].text


def test_source_auto_normalized_and_health_accurate_messages(tmp_path):
    # source="auto" / "AUTO" 与缺省空串行为完全一致
    for src_val in ("auto", "AUTO"):
        h_fn, _ = _expired_wda_handler(after_restart=False)
        c, _ = make(tmp_path, h_fn, source=src_val)
        h = run(c.health())
        assert not h.ok and h.state is Health.DEGRADED
        assert h.data["auto_decrypt_fallback"] is True
        assert "自动刷新解密快照兜底" in h.detail

    # 关闭 auto_decrypt_fallback 且有密钥时，不应误报「未检测到密钥」
    h_fn, _ = _expired_wda_handler(after_restart=False, has_key=True)
    c_off, _ = make(tmp_path, h_fn, auto_decrypt_fallback=False)
    h_off = run(c_off.health())
    assert not h_off.ok and h_off.state is Health.DEGRADED
    assert "已关闭自动解密快照兜底" in h_off.detail
    assert "未检测到可用的自动解密密钥" not in h_off.detail

    # 非回环地址且有密钥时，应明确提示非回环限制而非「未检测到密钥」
    h_fn2, _ = _expired_wda_handler(after_restart=False, has_key=True)
    c_remote, _ = make(tmp_path, h_fn2, base_url="http://192.168.1.99:10392")
    h_remote = run(c_remote.health())
    assert not h_remote.ok and h_remote.state is Health.DEGRADED
    assert "非本机回环地址" in h_remote.detail
    assert "未检测到可用的自动解密密钥" not in h_remote.detail


def test_health_catches_fallback_active_without_reason_and_probe_timeout(tmp_path):
    # fallbackActive=True 但 reason 为空、仅 message 非空时，绝不能假绿
    def h_fb_msg(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat/accounts":
            return ok_json({
                "status": "success", "accounts": ["wxid_me"], "default_account": "wxid_me",
                "accountInfos": [{
                    "account": "wxid_me", "realtimeAvailable": False, "hasDecryptedDbs": True,
                    "dbKeyPresent": True, "dbStoragePath": r"D:\mock\db_storage",
                    "realtime": {"error": "", "failureReason": ""},
                    "dataSourceStatus": {"fallbackActive": True, "reason": "", "message": "实时更新暂时不可用"},
                }],
            })
        return httpx.Response(404, json={"detail": "Not Found"})

    c1, _ = make(tmp_path, h_fb_msg)
    r1 = run(c1.health())
    assert not r1.ok and r1.state is Health.DEGRADED and "实时读取已失效" in r1.detail

    # /api/chat/sessions 探测超时时应诚实报告探测失败，而非谎称已自动兜底
    def h_timeout(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat/accounts":
            return ok_json(ACCOUNTS_OK)
        if request.url.path == "/api/chat/sessions":
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(404, json={"detail": "Not Found"})

    c2, _ = make(tmp_path, h_timeout)
    r2 = run(c2.health())
    assert not r2.ok and r2.state is Health.DEGRADED
    assert "实时读取探测失败" in r2.detail and "自动刷新解密快照兜底" not in r2.detail
    assert "probe_error" in r2.data


def test_decrypted_only_imported_account_health_and_fetch_consistent(tmp_path):
    def h_imported(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/chat/accounts":
            return ok_json({
                "status": "success", "accounts": ["wxid_imp"], "default_account": "wxid_imp",
                "accountInfos": [{
                    "account": "wxid_imp", "realtimeAvailable": False, "hasDecryptedDbs": True,
                    "dbKeyPresent": False, "realtime": {}, "dataSourceStatus": {},
                }],
            })
        if path == "/api/chat/sessions":
            return ok_json({"status": "success", "source": "decrypted", "sourceRequested": "auto",
                            "sourceFallback": False, "sessions": []})
        if path == "/api/chat/messages":
            return ok_json({"status": "success", "source": "decrypted", "hasMore": False,
                            "messages": [msg(201, "2026-10-28 07:30", content="导入解密库里的消息")]})
        return httpx.Response(404, json={"detail": "Not Found"})

    c, _ = make(tmp_path, h_imported)
    h = run(c.health())
    assert h.ok and h.state is Health.OK
    res = run(c.fetch_messages(GROUP, dt("2026-10-28 00:00"), dt("2026-10-28 08:00")))
    assert len(res.messages) == 1 and "导入解密库里的消息" in res.messages[0].text


def test_list_groups_auto_refreshes_snapshot_when_realtime_expired(tmp_path):
    state = {"decrypted": False, "decrypt_calls": 0}

    def h(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/chat/accounts":
            return ok_json({
                "status": "success", "accounts": ["wxid_me"], "default_account": "wxid_me",
                "accountInfos": [{"account": "wxid_me", "realtimeAvailable": True, "hasDecryptedDbs": True,
                                  "dbKeyPresent": True, "dbStoragePath": r"D:\mock\db_storage"}],
            })
        if path == "/api/keys":
            return ok_json({"status": "success", "keys": {"db_key": FAKE_HEX_KEY,
                                                          "db_key_source_db_storage_path": r"D:\mock\db_storage"}})
        if path == "/api/decrypt":
            state["decrypted"] = True
            state["decrypt_calls"] += 1
            return ok_json({"status": "completed", "total_databases": 21, "success_count": 21, "failure_count": 0})
        if path == "/api/chat/sessions":
            if request.url.params.get("source") != "decrypted":
                return ok_json({
                    "status": "success", "source": "decrypted", "sourceRequested": "auto",
                    "sourceFallback": True, "sourceFallbackReason": EXPIRED_REASON,
                    "sessions": [{"id": "1001@chatroom", "username": "1001@chatroom", "name": "老群", "isGroup": True}],
                })
            return ok_json({
                "status": "success", "source": "decrypted", "sourceFallback": False,
                "sessions": [
                    {"id": "1001@chatroom", "username": "1001@chatroom", "name": "老群", "isGroup": True},
                    {"id": "2002@chatroom", "username": "2002@chatroom", "name": "新加入微信群", "isGroup": True},
                ],
            })
        return httpx.Response(404, json={"detail": "Not Found"})

    c, _ = make(tmp_path, h)
    groups = run(c.list_groups())
    assert state["decrypt_calls"] == 1
    assert [g.native_id for g in groups] == ["1001@chatroom", "2002@chatroom"]


def test_failed_files_variants_and_mid_run_silent_decrypted_fallback(tmp_path):
    # 1) failed_files 带错误后缀、dict 结构、或单分片 message.db 时，都必须拦截核心消息库失败
    for bad_entry in (
        r"D:\mock\message_0.db: file locked",
        {"file": r"D:\mock\message_1.db", "error": "permission denied"},
        r"D:\mock\message.db",
    ):
        h_fn, _ = _expired_wda_handler(failed_files=[bad_entry])
        c, _ = make(tmp_path, h_fn)
        try:
            run(c.fetch_messages(GROUP, dt("2026-10-28 00:00"), dt("2026-10-28 08:00")))
        except RuntimeError as exc:
            assert "关键微信消息库" in str(exc)
        else:
            raise AssertionError(f"核心消息库失败条目 {bad_entry!r} 不应被放行")

    # 2) 非核心库（biz_message_0.db / chatbot_message.db / message_fts.db）失败且 failure_count 漏报为 0 时，仍放行并提示
    def h_noncore_zero_cnt(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/decrypt":
            return ok_json({
                "status": "completed", "total_databases": 21, "success_count": 18, "failure_count": 0,
                "failed_files": [r"D:\mock\biz_message_0.db", r"D:\mock\chatbot_message.db", r"D:\mock\message_fts.db"],
            })
        return base_h(request)

    base_h, state = _expired_wda_handler()
    c_nc, _ = make(tmp_path, h_noncore_zero_cnt)
    # 标记 state["decrypted"] = True 以便 /api/chat/messages 返回消息
    orig = h_noncore_zero_cnt

    def h_nc_wrap(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/decrypt":
            state["decrypted"] = True
        return orig(req)

    c_nc, _ = make(tmp_path, h_nc_wrap)
    res_nc = run(c_nc.fetch_messages(GROUP, dt("2026-10-28 00:00"), dt("2026-10-28 08:00")))
    assert len(res_nc.messages) == 1 and "3 个非核心库" in (c_nc.fallback_notice or "")

    # 3) 中途 /api/chat/messages 无 sourceFallback 标志但 source=decrypted + sourceRequested=auto 时，同样自动兜底
    st3 = {"decrypt_calls": 0}

    def h_silent_fb(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/chat/accounts":
            return ok_json(ACCOUNTS_OK)
        if path == "/api/chat/sessions":
            return ok_json({"status": "success", "source": "realtime", "sessions": []})
        if path == "/api/keys":
            return ok_json({"status": "success", "keys": {"db_key": FAKE_HEX_KEY,
                                                          "db_key_source_db_storage_path": r"D:\mock\db_storage"}})
        if path == "/api/decrypt":
            st3["decrypt_calls"] += 1
            return ok_json({"status": "completed", "total_databases": 5, "success_count": 5, "failure_count": 0})
        if path == "/api/chat/messages":
            if request.url.params.get("source") != "decrypted":
                return ok_json({"status": "success", "source": "decrypted", "sourceRequested": "auto",
                                "sourceFallback": False, "messages": []})
            return ok_json({"status": "success", "source": "decrypted", "hasMore": False,
                            "messages": [msg(301, "2026-10-28 07:50", content="静默回退后恢复的消息")]})
        return httpx.Response(404, json={"detail": "Not Found"})

    c3, _ = make(tmp_path, h_silent_fb)
    r3 = run(c3.fetch_messages(GROUP, dt("2026-10-28 00:00"), dt("2026-10-28 08:00")))
    assert st3["decrypt_calls"] == 1 and len(r3.messages) == 1 and "静默回退后恢复的消息" in r3.messages[0].text


def test_ensure_source_ready_recovers_single_blip_and_fails_fast_when_down(tmp_path):
    # 1) 单次闪断超时后，下一群应能自动恢复
    calls = {"sessions": 0}

    def h_blip(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat/sessions":
            calls["sessions"] += 1
            if calls["sessions"] == 1:
                raise httpx.ReadTimeout("transient blip")
        return handler(request)

    c1, _ = make(tmp_path, h_blip)
    try:
        run(c1.fetch_messages(GROUP, dt("2026-10-28 07:00"), dt("2026-10-28 08:00")))
    except RuntimeError:
        pass
    else:
        raise AssertionError("首次超时应抛错")
    res_ok = run(c1.fetch_messages(GROUP, dt("2026-10-28 07:00"), dt("2026-10-28 08:00")))
    assert len(res_ok.messages) > 0

    # 2) WDA 持续连不上时，连续 2 次失败后快速失败，不再把 10 个群逐个撞满超时
    hits = {"count": 0}

    def h_always_down(request: httpx.Request) -> httpx.Response:
        hits["count"] += 1
        raise httpx.ConnectError("connection refused")

    c2, _ = make(tmp_path, h_always_down, account="wxid_me")
    for i in range(10):
        g = GroupInfo(platform=Platform.WECHAT, native_id=f"990{i}@chatroom", name=f"群{i}")
        try:
            run(c2.fetch_messages(g, dt("2026-10-28 07:00"), dt("2026-10-28 08:00")))
        except RuntimeError:
            pass
        else:
            raise AssertionError("WDA 不可达时应报错")
    assert hits["count"] == 2


def test_auto_stop_disabled_by_default_never_starts_or_stops(tmp_path):
    events = {"started": 0, "stopped": 0}
    fake_exe = tmp_path / "WeChatDataAnalysis.exe"
    fake_exe.write_bytes(b"MZ")

    http = MockHTTP(handler)
    c = WdaCollector(
        collector_ctx(tmp_path, "wechat", {}),
        transport=http.transport,
        exe_finder=lambda **_: fake_exe,
        process_launcher=lambda exe, **_: events.__setitem__("started", events["started"] + 1),
        process_stopper=lambda: events.__setitem__("stopped", events["stopped"] + 1) or {"ok": True},
        startup_poll_interval=0.01,
    )
    assert c.auto_stop_after_collect is False
    res = run(c.fetch_messages(GROUP, dt("2026-10-27 08:00"), dt("2026-10-28 08:00")))
    assert len(res.messages) > 0
    run(c.aclose())
    assert events == {"started": 0, "stopped": 0}


def test_auto_stop_on_demand_starts_when_down_and_stops_after_collect(tmp_path):
    state = {"running": False, "started_with": None, "stop_calls": 0}
    fake_exe = tmp_path / "WeChatDataAnalysis.exe"
    fake_exe.write_bytes(b"MZ")

    def on_demand_handler(request: httpx.Request) -> httpx.Response:
        if not state["running"]:
            raise httpx.ConnectError("connection refused")
        return handler(request)

    def fake_launch(exe, **_):
        state["started_with"] = exe
        state["running"] = True

    def fake_stop():
        state["stop_calls"] += 1
        state["running"] = False
        return {"attempted": ["WeChatDataAnalysis.exe", "wechat-backend.exe", "wechatdb_broker.exe"], "ok": True}

    http = MockHTTP(on_demand_handler)
    c = WdaCollector(
        collector_ctx(tmp_path, "wechat", {"auto_stop_after_collect": True}),
        transport=http.transport,
        exe_finder=lambda **_: fake_exe,
        process_launcher=fake_launch,
        process_stopper=fake_stop,
        startup_poll_interval=0.01,
    )
    res = run(c.fetch_messages(GROUP, dt("2026-10-27 08:00"), dt("2026-10-28 08:00")))
    assert state["started_with"] == fake_exe
    assert c._started_by_collector is True
    assert len(res.messages) > 0
    assert state["stop_calls"] == 0
    run(c.aclose())
    assert state["stop_calls"] == 1
    assert state["running"] is False
    # 幂等：再次 aclose 不重复停
    run(c.aclose())
    assert state["stop_calls"] == 1


def test_auto_stop_stops_already_running_wda_after_collect(tmp_path):
    events = {"started": 0, "stopped": 0}
    fake_exe = tmp_path / "WeChatDataAnalysis.exe"
    fake_exe.write_bytes(b"MZ")

    http = MockHTTP(handler)
    c = WdaCollector(
        collector_ctx(tmp_path, "wechat", {"auto_stop_after_collect": True}),
        transport=http.transport,
        exe_finder=lambda **_: fake_exe,
        process_launcher=lambda exe, **_: events.__setitem__("started", events["started"] + 1),
        process_stopper=lambda: events.__setitem__("stopped", events["stopped"] + 1) or {"ok": True},
        startup_poll_interval=0.01,
    )
    res = run(c.fetch_messages(GROUP, dt("2026-10-27 08:00"), dt("2026-10-28 08:00")))
    assert len(res.messages) > 0
    run(c.aclose())
    assert events["started"] == 0
    assert events["stopped"] == 1


def test_auto_stop_health_is_standby_and_never_starts_or_stops(tmp_path):
    events = {"started": 0, "stopped": 0}
    fake_exe = tmp_path / "WeChatDataAnalysis.exe"
    fake_exe.write_bytes(b"MZ")

    http = MockHTTP(refuse)
    c = WdaCollector(
        collector_ctx(tmp_path, "wechat", {"auto_stop_after_collect": True}),
        transport=http.transport,
        exe_finder=lambda **_: fake_exe,
        process_launcher=lambda exe, **_: events.__setitem__("started", events["started"] + 1),
        process_stopper=lambda: events.__setitem__("stopped", events["stopped"] + 1) or {"ok": True},
        startup_poll_interval=0.01,
    )
    h = run(c.health())
    run(c.aclose())
    assert h.ok and h.state is Health.OK
    assert h.data.get("standby") is True and h.data.get("on_demand") is True
    assert "按需启停待命中" in h.detail
    assert events == {"started": 0, "stopped": 0}


def test_auto_stop_refuses_non_loopback_process_control(tmp_path):
    events = {"started": 0, "stopped": 0}
    fake_exe = tmp_path / "WeChatDataAnalysis.exe"
    fake_exe.write_bytes(b"MZ")

    http = MockHTTP(handler)
    c = WdaCollector(
        collector_ctx(tmp_path, "wechat", {"base_url": "http://192.168.1.99:10392", "auto_stop_after_collect": True}),
        transport=http.transport,
        exe_finder=lambda **_: fake_exe,
        process_launcher=lambda exe, **_: events.__setitem__("started", events["started"] + 1),
        process_stopper=lambda: events.__setitem__("stopped", events["stopped"] + 1) or {"ok": True},
        startup_poll_interval=0.01,
    )
    res = run(c.fetch_messages(GROUP, dt("2026-10-27 08:00"), dt("2026-10-28 08:00")))
    assert len(res.messages) > 0
    run(c.aclose())
    assert events == {"started": 0, "stopped": 0}


def test_auto_stop_defer_and_concurrent_leases(tmp_path):
    stop_calls = []

    def fake_stop():
        stop_calls.append(1)
        return {"ok": True}

    http1 = MockHTTP(handler)
    http2 = MockHTTP(handler)
    c1 = WdaCollector(
        collector_ctx(tmp_path, "wechat", {"auto_stop_after_collect": True}),
        transport=http1.transport,
        defer_auto_stop=True,
        process_stopper=fake_stop,
    )
    c2 = WdaCollector(
        collector_ctx(tmp_path, "wechat", {"auto_stop_after_collect": True}),
        transport=http2.transport,
        process_stopper=fake_stop,
    )
    run(c1.fetch_messages(GROUP, dt("2026-10-28 07:00"), dt("2026-10-28 08:00")))
    run(c2.fetch_messages(GROUP, dt("2026-10-28 07:00"), dt("2026-10-28 08:00")))

    # c1 延迟回收：aclose 不停止，且 c1 仍持租约
    run(c1.aclose())
    assert len(stop_calls) == 0
    # c2 结束时 c1 仍在租约中（模拟 compose 取图进行中），不得误杀
    run(c2.aclose())
    assert len(stop_calls) == 0
    # c1 完成媒体取回后调用 finalize_deferred_stop，租约归零并统一回收
    run(c1.finalize_deferred_stop())
    assert len(stop_calls) == 1
    # 幂等再调不重复触发
    run(c1.finalize_deferred_stop())
    assert len(stop_calls) == 1


def test_stop_wda_processes_graceful_then_force_never_touches_wechat():
    import subprocess
    from bureau.collectors.wechat_wda import WDA_PROCESS_NAMES, stop_wda_processes

    calls: list[list[str]] = []
    tasklist_round = {"n": 0}

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[0] == "tasklist":
            tasklist_round["n"] += 1
            # 第 1 次检查（优雅关闭后）仍残留 wechat-backend.exe，触发 /T /F 兜底后第 2 次检查清空
            if tasklist_round["n"] == 1:
                return subprocess.CompletedProcess(cmd, 0, '"wechat-backend.exe","1234","Console","1","900,000 K"\n', "")
            return subprocess.CompletedProcess(cmd, 0, '"WeChat.exe","999","Console","1","120,000 K"\n', "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    res = stop_wda_processes(graceful_wait_sec=0.0, run_fn=fake_run, sleep_fn=lambda _: None)
    assert res["ok"] is True
    assert res["forced"] is True
    # 严禁触碰 WeChat.exe / Weixin.exe / WeChatAppEx.exe
    flat = " ".join(" ".join(c) for c in calls).lower()
    assert "wechat.exe" not in flat and "weixin.exe" not in flat and "wechatappex" not in flat
    # 优雅阶段必须先尝试全部 3 类 WDA 进程（不带 /F）
    for pname in WDA_PROCESS_NAMES:
        assert ["taskkill", "/IM", pname] in calls
    # 强制兜底仅针对残留进程
    assert ["taskkill", "/T", "/F", "/IM", "wechat-backend.exe"] in calls


def test_settings_example_and_platforms_auto_stop_wiring(tmp_path):
    from pathlib import Path
    import yaml
    from bureau.core.app import AppContext
    from bureau.core.paths import resolve_paths
    from bureau.core.platforms import collector_context, save_platform_config

    example_path = Path(__file__).resolve().parents[2] / "config" / "settings.example.yaml"
    example_cfg = yaml.safe_load(example_path.read_text(encoding="utf-8"))
    assert example_cfg["sources"]["wechat"]["auto_stop_after_collect"] is False

    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "settings.example.yaml").write_text(example_path.read_text(encoding="utf-8"), encoding="utf-8")
    paths = resolve_paths(root=tmp_path, data=tmp_path / "data", config=cfg_dir)
    app = AppContext(paths)
    try:
        # 默认 false
        ctx0 = collector_context(app, "wechat", "wechat.wda")
        assert ctx0.settings.get("auto_stop_after_collect") is False

        # 顶层 sources.wechat.auto_stop_after_collect=True 透传给 wechat.wda
        app.config.update_settings({"sources": {"wechat": {"auto_stop_after_collect": True}}})
        ctx1 = collector_context(app, "wechat", "wechat.wda")
        assert ctx1.settings.get("auto_stop_after_collect") is True

        # 通过 save_platform_config 切回 False 同步更新顶层键
        save_platform_config(app, "wechat", {"config": {"auto_stop_after_collect": False}})
        assert app.config.get("sources.wechat.auto_stop_after_collect") is False
    finally:
        app.close()
