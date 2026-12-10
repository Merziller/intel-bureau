"""compose 子步骤 1：媒体。下载被引用的图片和文件（B2 的 bureau.media.fetch_media），图片 OCR，文档解析出正文后提炼要点。

B2 模块不可用时：只列出被引用的媒体（文件名、出处、为什么有用），标「未取回」，不中断流水线。
OCR 选 llm（视觉模型）时需要云端同意，否则跳过 OCR 并在日志说明。违法高危话题的媒体不处理。
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import re
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

from bureau.core.textutil import truncate
from bureau.pipeline.b2 import media_api, scoped_secrets
from bureau.pipeline.models import RunContext
from bureau.pipeline.risk import is_illegal
from bureau.pipeline.score import report_day

FETCH_TIMEOUT = 90.0
DEFAULT_MIN_IMAGE_KB = 15.0
DEFAULT_MIN_IMAGE_PX = 200
DEFAULT_MAX_IMAGES = 90
DEFAULT_PER_ARTICLE_MAX_IMAGES = 6
DEFAULT_MAX_VIDEOS = 10
DHASH_MAX_HAMMING = 6


def compute_dhash(path: Path) -> int | None:
    """计算 64-bit 差异感知哈希（dHash，纯 Pillow 零外部依赖），用于跨群二次压缩图去重。"""
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as im:
            gray = im.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
            pixels = list(gray.tobytes())
        bits = 0
        for row in range(8):
            offset = row * 9
            for col in range(8):
                bits = (bits << 1) | (1 if pixels[offset + col] > pixels[offset + col + 1] else 0)
        return bits
    except Exception:  # noqa: BLE001
        return None


def hamming_distance(a: int, b: int) -> int:
    return (int(a) ^ int(b)).bit_count()


def compute_md5(path: Path) -> str:
    try:
        return hashlib.md5(path.read_bytes()).hexdigest()  # noqa: S324 — 媒体内容去重指纹
    except OSError:
        return ""


def check_image_quality(
    path: Path,
    *,
    size: int | None = None,
    width: int | None = None,
    height: int | None = None,
    min_kb: float = DEFAULT_MIN_IMAGE_KB,
    min_px: int = DEFAULT_MIN_IMAGE_PX,
) -> tuple[bool, str]:
    """图片质量漏斗：过滤 <15KB 或 <200px 的表情包/缩略垃圾图。"""
    fsize = int(size or 0)
    if fsize <= 0:
        try:
            fsize = path.stat().st_size
        except OSError:
            fsize = 0
    if min_kb > 0 and fsize > 0 and fsize < int(min_kb * 1024):
        return False, f"体积过小（{fsize / 1024:.1f}KB < {min_kb:g}KB，疑似表情包/垃圾图）"
    w, h = width, height
    if (not w or not h) and path.is_file():
        try:
            from PIL import Image
            with Image.open(path) as im:
                w, h = int(im.width), int(im.height)
        except Exception:  # noqa: BLE001
            pass
    if min_px > 0 and w and h and (int(w) < min_px or int(h) < min_px):
        return False, f"分辨率过小（{w}×{h} < {min_px}px，疑似表情包/图标）"
    return True, ""


def select_images_by_article_quota(
    images: list[dict[str, Any]],
    *,
    per_article_max: int = DEFAULT_PER_ARTICLE_MAX_IMAGES,
    global_max: int = DEFAULT_MAX_IMAGES,
) -> list[dict[str, Any]]:
    """按宏观专题动态配额挑选图片（每专题 3~6 张，全局上限 80~100 张），避免热门单专题吃光全部配额。"""
    if global_max <= 0 or not images:
        return []
    per_cap = max(1, int(per_article_max or DEFAULT_PER_ARTICLE_MAX_IMAGES))
    by_item: dict[str, list[dict[str, Any]]] = defaultdict(list)
    order: list[str] = []
    for e in images:
        iid = str(e.get("item_id") or "")
        if iid not in by_item:
            order.append(iid)
        by_item[iid].append(e)
    picked: list[dict[str, Any]] = []
    # 轮询式按层取图：先保证每个专题都能拿到前几张，再补满至 per_cap，直至 global_max
    for slot in range(per_cap):
        for iid in order:
            if len(picked) >= global_max:
                return picked
            bucket = by_item[iid]
            if slot < len(bucket):
                picked.append(bucket[slot])
    return picked


def extract_video_keyframe_and_meta(
    video_path: Path,
    poster_path: Path,
    *,
    ffmpeg_bin: str | None = None,
    ffprobe_bin: str | None = None,
) -> dict[str, Any]:
    """调用本机 FFmpeg / FFprobe 抽取视频关键帧缩略图与时长/分辨率；缺失 FFmpeg 时优雅降级不报错。"""
    result: dict[str, Any] = {
        "poster_path": None,
        "duration_sec": None,
        "width": None,
        "height": None,
        "ffmpeg_available": False,
        "note": "",
    }
    vp = Path(video_path)
    if not vp.is_file():
        result["note"] = "视频文件不存在"
        return result
    ffprobe = ffprobe_bin if ffprobe_bin is not None else shutil.which("ffprobe")
    ffmpeg = ffmpeg_bin if ffmpeg_bin is not None else shutil.which("ffmpeg")
    cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    if ffprobe:
        try:
            proc = subprocess.run(
                [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(vp)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=20, creationflags=cflags,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                info = json.loads(proc.stdout)
                fmt = info.get("format") or {}
                if fmt.get("duration") not in (None, ""):
                    try:
                        result["duration_sec"] = round(float(fmt["duration"]), 1)
                    except (TypeError, ValueError):
                        pass
                for st in info.get("streams") or []:
                    if st.get("codec_type") == "video":
                        if st.get("width") and st.get("height"):
                            result["width"] = int(st["width"])
                            result["height"] = int(st["height"])
                        if result["duration_sec"] is None and st.get("duration") not in (None, ""):
                            try:
                                result["duration_sec"] = round(float(st["duration"]), 1)
                            except (TypeError, ValueError):
                                pass
                        break
        except Exception:  # noqa: BLE001
            pass

    if not ffmpeg:
        result["note"] = "本机未检测到 FFmpeg，已保留原视频文件（未抽关键帧缩略图）"
        return result

    result["ffmpeg_available"] = True
    poster_path.parent.mkdir(parents=True, exist_ok=True)
    # 优先截取第 1 秒关键帧（避免纯黑首帧），失败回退第 0 秒
    for seek in ("00:00:01", "00:00:00"):
        try:
            proc = subprocess.run(
                [ffmpeg, "-y", "-ss", seek, "-i", str(vp), "-frames:v", "1", "-q:v", "3", str(poster_path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=30, creationflags=cflags,
            )
            if proc.returncode == 0 and poster_path.is_file() and poster_path.stat().st_size > 0:
                result["poster_path"] = str(poster_path)
                break
        except Exception:  # noqa: BLE001
            continue
    if not result["poster_path"]:
        result["note"] = "FFmpeg 抽帧失败，已优雅降级保留视频文件"
    return result


def key_lines(text: str, n: int = 5, width: int = 60) -> list[str]:
    """提炼要点（抽取式，不改写）：取前几行有信息量的文字。"""
    out: list[str] = []
    for ln in re.split(r"[\r\n]+", text or ""):
        s = re.sub(r"\s+", " ", ln).strip(" ·•-—|#*")
        if len(s) >= 6 and s not in out:
            out.append(truncate(s, width))
        if len(out) >= n:
            break
    return out


def collect_refs(rc: RunContext) -> list[dict[str, Any]]:
    """被引用的媒体（按话题排名），每条消息只处理一次，严格携带 confidential 密级标签。"""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for it in sorted(rc.items, key=lambda x: x.rank):
        if is_illegal(it):
            continue
        it_conf = 1 if int(getattr(it, "confidential", 0)) else 0
        for r in it.media_refs:
            if r["msg"] in seen:
                continue
            seen.add(r["msg"])
            msg_conf = 1 if int(getattr(rc.by_ref.get(r["msg"]), "confidential", 0)) else 0
            cval = 1 if (it_conf or msg_conf) else 0
            out.append({"ref": r["msg"], "kind": r["kind"], "name": r.get("name") or "", "why": r.get("why") or "",
                        "sender": r["sender"], "group_name": r["group_name"], "group_key": r["group_key"],
                        "platform": r["platform"], "sent_at": r["sent_at"], "message_id": r["message_id"],
                        "attachment": r.get("attachment") or {}, "item_id": it.id, "article_seq": it.seq or None,
                        "confidential": cval,
                        "ok": False, "path": None, "ocr_text": "", "summary": "", "points": [], "note": ""})
    return out


def demo_local(rc: RunContext, entries: list[dict[str, Any]]) -> int:
    """媒体模块不可用时的演示兜底：只认 data_dir/demo_media/ 下、extra.fetch.type=local 的演示素材，
    直接引用文件（不复制以外的处理，不做 OCR 和文档解析）。真实运行不走这里。"""
    root = rc.app.paths.demo_media.resolve()
    n = 0
    for e in entries:
        f = (e.get("attachment") or {}).get("extra", {}).get("fetch") or {}
        if f.get("type") != "local" or not f.get("path"):
            continue
        p = Path(str(f["path"])).resolve()
        if root not in p.parents or not p.is_file():
            continue
        e.update(ok=True, path=str(p), size=p.stat().st_size, name=e.get("name") or p.name,
                 note="演示素材（媒体模块不可用，未做 OCR / 文档解析）")
        n += 1
    return n


def _attach(rc: RunContext, entries: list[dict[str, Any]]) -> None:
    by_id = {it.id: it for it in rc.items}
    for e in entries:
        it = by_id.get(e["item_id"])
        if it is not None and e not in it.media:
            it.media.append(e)


async def run_media(rc: RunContext) -> dict[str, Any]:
    entries = collect_refs(rc)
    stats = {
        "refs": len(entries), "fetched": 0, "ocr": 0, "docs": 0, "videos": 0,
        "filtered_low_quality": 0, "deduped": 0, "failed": 0, "skipped": "",
    }
    rc.media = entries
    _attach(rc, entries)
    if not entries:
        return stats
    if not rc.cfg("media.enabled", True):
        stats["skipped"] = "media.enabled=false"
        for e in entries:
            e["note"] = "未取回（设置里关闭了媒体处理）"
        rc.log.info("WRITER", f"媒体处理已关闭：{len(entries)} 个被引用的媒体只列出处", "compose")
        return stats
    mod, why = media_api()
    if mod is None:
        stats["skipped"] = why
        local = demo_local(rc, entries) if rc.demo else 0
        for e in entries:
            e["note"] = e.get("note") or "未取回（媒体模块不可用）"
        stats["fetched"] = local
        rc.log.warn("WRITER", f"跳过媒体子步骤：{why}；{len(entries)} 个被引用的媒体只列出处"
                    + (f"（演示素材 {local} 个按本地路径直接引用，不做 OCR 和文档解析）" if local else ""), "compose")
        return stats
    max_img = int(rc.cfg("media.max_images", DEFAULT_MAX_IMAGES) or 0)
    per_art_img = int(rc.cfg("media.per_article_max_images", DEFAULT_PER_ARTICLE_MAX_IMAGES) or DEFAULT_PER_ARTICLE_MAX_IMAGES)
    min_img_kb = float(rc.cfg("media.min_image_kb", DEFAULT_MIN_IMAGE_KB) or 0)
    min_img_px = int(rc.cfg("media.min_image_px", DEFAULT_MIN_IMAGE_PX) or 0)
    max_file = int(rc.cfg("media.max_files", 15) or 0)
    max_video = int(rc.cfg("media.max_videos", DEFAULT_MAX_VIDEOS) or 0)
    max_bytes = int(float(rc.cfg("media.max_file_mb", 20) or 20) * 1024 * 1024)
    # Windows 自带 OCR 只在 Windows 上可用；视觉模型默认跟随上方主模型或自定义覆盖（不可用时自动降级回退本机 Windows OCR）
    ocr_mode = str(rc.cfg("media.ocr", "windows" if os.name == "nt" else "off") or "off")
    if ocr_mode == "windows" and os.name != "nt":
        rc.log.warn("WRITER", "Windows 自带 OCR 在当前系统不可用：本次跳过 OCR（可把「设置 → 媒体 → OCR」改成 llm 或 off）",
                    "compose")
        ocr_mode = "off"
    if ocr_mode == "llm":
        from bureau.llm.factory import resolve_vision_provider

        v_res = resolve_vision_provider(rc.app)
        if v_res.blocked_by_consent:
            rc.log.warn("WRITER", f"OCR 选了视觉模型，但{v_res.reason}：将自动降级回退本机免费 Windows OCR", "compose")
        elif not v_res.ready or v_res.provider.name == "offline":
            rc.log.info("WRITER", f"OCR 选了视觉模型，但当前不可用（{v_res.reason}）：将自动降级回退本机免费 Windows OCR", "compose")

    all_images = [e for e in entries if e["kind"] == "image"]
    images = select_images_by_article_quota(all_images, per_article_max=per_art_img, global_max=max_img)
    videos = [e for e in entries if e["kind"] == "video"][:max_video]
    files = [e for e in entries if e["kind"] == "file"][:max_file]
    selected_ids = {id(x) for x in images + videos + files}
    for e in entries:
        if id(e) not in selected_ids:
            e["note"] = "未取回（超过本次运行的数量配额上限）"
    day = report_day(rc)
    pub_dest = rc.app.paths.media_cache / day
    conf_dest = rc.app.paths.media_cache / "confidential" / day
    selected = images + videos + files
    if any(not int(e.get("confidential") or 0) for e in selected):
        pub_dest.mkdir(parents=True, exist_ok=True)
    if any(int(e.get("confidential") or 0) for e in selected):
        conf_dest.mkdir(parents=True, exist_ok=True)
    app_cfg = rc.settings
    secrets = scoped_secrets(rc.app.config.secrets_tree(), "sources", "llm", "media")
    sem = asyncio.Semaphore(3)
    # 跨群图片去重表（按密级隔离，严禁跨密级共享指纹）
    seen_md5: dict[int, dict[str, str]] = {0: {}, 1: {}}
    seen_dhash: dict[int, list[tuple[int, str]]] = {0: [], 1: []}
    dedupe_lock = asyncio.Lock()

    async def one(e: dict[str, Any]) -> None:
        cval = 1 if int(e.get("confidential") or 0) else 0
        is_conf = bool(cval)
        target_dest = conf_dest if is_conf else pub_dest
        # 涉密四闸隔离：涉密媒体严禁外发云端视觉模型 OCR（硬禁 ocr_mode="llm"）
        item_ocr_mode = "off" if (is_conf and ocr_mode == "llm") else ocr_mode
        async with sem:
            try:
                res = await asyncio.wait_for(mod.fetch_media(app_cfg, secrets, e["platform"], e["attachment"], target_dest),
                                             FETCH_TIMEOUT)
            except Exception as exc:                                 # noqa: BLE001
                e["note"] = f"取回失败：{exc or '超时'}"
                stats["failed"] += 1
                return
            if not getattr(res, "ok", False) or not getattr(res, "path", None):
                e["note"] = f"取回失败：{getattr(res, 'error', None) or '未知原因'}"
                stats["failed"] += 1
                return
            if res.size and res.size > max_bytes:
                e["note"] = f"文件超过 {max_bytes // 1024 // 1024} MB，未处理"
                stats["failed"] += 1
                return
            local_path = Path(str(res.path))
            # 图片质量漏斗 + MD5 / 感知哈希跨群去重（演示模式不误杀合成小图）
            if e["kind"] == "image":
                if not rc.demo and bool(rc.cfg("media.quality_filter", True)):
                    q_ok, q_why = await asyncio.to_thread(
                        check_image_quality,
                        local_path,
                        size=res.size,
                        width=res.width,
                        height=res.height,
                        min_kb=min_img_kb,
                        min_px=min_img_px,
                    )
                    if not q_ok:
                        e["filtered"] = True
                        e["note"] = f"质量漏斗过滤：{q_why}"
                        stats["filtered_low_quality"] += 1
                        return
                md5_hex = await asyncio.to_thread(compute_md5, local_path)
                dhash_val = await asyncio.to_thread(compute_dhash, local_path)
                async with dedupe_lock:
                    dup_of: str | None = None
                    if md5_hex and md5_hex in seen_md5[cval]:
                        dup_of = seen_md5[cval][md5_hex]
                    elif dhash_val is not None:
                        for prev_h, prev_ref in seen_dhash[cval]:
                            if hamming_distance(dhash_val, prev_h) <= DHASH_MAX_HAMMING:
                                dup_of = prev_ref
                                break
                    if dup_of is not None:
                        e["filtered"] = True
                        e["deduped_of"] = dup_of
                        e["note"] = f"跨群重复图片（与 {dup_of} 一致），已去重"
                        stats["deduped"] += 1
                        return
                    if md5_hex:
                        seen_md5[cval][md5_hex] = e["ref"]
                    if dhash_val is not None:
                        seen_dhash[cval].append((dhash_val, e["ref"]))
                e["md5"] = md5_hex
                if dhash_val is not None:
                    e["dhash"] = f"{dhash_val:016x}"

            e.update(ok=True, path=str(local_path), mime=res.mime, size=res.size, width=res.width, height=res.height,
                     name=e["name"] or res.filename or local_path.name)
            stats["fetched"] += 1
            try:
                if e["kind"] == "image" and is_conf and ocr_mode == "llm":
                    e["note"] = "涉密媒体严禁外发云端视觉模型 OCR，已强制跳过"
                    rc.log.warn("WRITER", f"涉密图片 {e['ref']} 已阻断云端视觉模型 OCR", "compose", confidential=1)
                elif e["kind"] == "image" and item_ocr_mode != "off":
                    ocr_kw: dict[str, Any] = {"mode": item_ocr_mode, "settings": app_cfg, "secrets": secrets}
                    try:
                        sig = inspect.signature(mod.ocr_image)
                        if "tmp_dir" in sig.parameters or any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                        ):
                            ocr_kw["tmp_dir"] = rc.app.paths.tmp
                    except (TypeError, ValueError):
                        pass
                    text = await asyncio.wait_for(mod.ocr_image(local_path, **ocr_kw), FETCH_TIMEOUT)
                    e["ocr_text"] = (text or "").strip()[:4000]
                    e["points"] = key_lines(e["ocr_text"], 4)
                    stats["ocr"] += bool(e["ocr_text"])
                elif e["kind"] == "video":
                    poster_file = target_dest / f"{e['ref']}_{local_path.stem}_poster.jpg"
                    vmeta = await asyncio.to_thread(extract_video_keyframe_and_meta, local_path, poster_file)
                    if vmeta.get("poster_path"):
                        e["poster_path"] = vmeta["poster_path"]
                    if vmeta.get("duration_sec") is not None:
                        e["duration_sec"] = vmeta["duration_sec"]
                    if vmeta.get("width") and vmeta.get("height"):
                        e["width"] = vmeta["width"]
                        e["height"] = vmeta["height"]
                    if vmeta.get("note") and not e.get("note"):
                        e["note"] = vmeta["note"]
                    stats["videos"] += 1
                elif e["kind"] == "file":
                    text = await asyncio.wait_for(mod.extract_document(local_path, max_chars=20000), FETCH_TIMEOUT)
                    e["text"] = (text or "").strip()
                    e["points"] = key_lines(e["text"], 6)
                    e["summary"] = "；".join(e["points"][:3])
                    stats["docs"] += bool(e["text"])
                    if not e["text"]:
                        e["note"] = "没有读出正文（格式不支持或是扫描件）"
            except Exception as exc:                                 # noqa: BLE001
                e["note"] = f"解析失败：{exc or '超时'}"

    await asyncio.gather(*(one(e) for e in selected))
    # 被质量漏斗或去重过滤掉的媒体从条目有效媒体中移除，不污染正文版面
    rc.media = [e for e in entries if not e.get("filtered")]
    for it in rc.items:
        it.media = [e for e in it.media if not e.get("filtered")]
    rc.log.info(
        "WRITER",
        f"媒体：被引用 {stats['refs']} 个，取回 {stats['fetched']} 个，OCR {stats['ocr']} 张，"
        f"视频 {stats['videos']} 个，解析文档 {stats['docs']} 个，"
        f"质量过滤 {stats['filtered_low_quality']} 张，去重 {stats['deduped']} 张，失败 {stats['failed']} 个",
        "compose",
    )
    return stats
