"""实事求是的媒体安全挖链器（文档无截断流式抽链 + 可选轻量 zxing-cpp 二维码解码）。

安全铁律：
1. 严禁盲扫无归属 `cache/media`！必须经由 `message_media_map` 校验归属，仅扫描
   `confidential = 0` 且所属群 `confidential = 0` 且同 SHA 未沾染涉密群的已落盘媒体；
2. 物理路径双重隔离：任何位于 `confidential/` 子目录下的文件一律硬拒绝；
3. 文档流式提取完全不受 `bureau/media/documents.py` 的 50/200 行与 20000 字截断限制，
   缺第三方解析库（`openpyxl`/`python-docx`/`pypdf`）时零报错优雅跳过；
4. 图片二维码解码仅作为可选轻量插件（`try: import zxingcpp`），带单图大小与耗时上限保护，
   未安装时零报错优雅返回空并提示未启用，绝不引入 OpenCV / pyzbar。
"""

from __future__ import annotations

import concurrent.futures
import csv
import importlib
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Iterable

from bureau.pipeline.link_vault import (
    _call_canonicalize_url,
    _call_extract_passcode,
    _call_extract_share_tokens,
    _call_extract_urls,
    _is_ignored_or_truncated_url,
    _upsert_token_record,
    _upsert_url_record,
    load_tracks_config,
    mask_sender_name,
    safe_context_snippet,
)

log = logging.getLogger("bureau.media_link_scanner")

MAX_DOC_BYTES = 50 * 1024 * 1024
MAX_UNZIPPED_BYTES = 300 * 1024 * 1024
MAX_IMAGE_BYTES = 10 * 1024 * 1024
DEFAULT_QR_TIMEOUT_SEC = 3.0
MAX_QR_IMAGE_DIM = 2048
MAX_LINKS_PER_FILE = 5000

_TEXT_EXTS = frozenset({".txt", ".md", ".markdown", ".json", ".log", ".yaml", ".yml"})
_CSV_EXTS = frozenset({".csv", ".tsv"})
_HTML_EXTS = frozenset({".html", ".htm", ".xhtml"})
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"})
_HREF_RE = re.compile(r"""(?:href|src)\s*=\s*["']([^"'\s<>]+)["']""", re.I)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _load_optional_module(name: str) -> Any | None:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def qr_scanner_available() -> bool:
    """探测可选轻量二维码库 zxing-cpp 是否已安装。"""
    return _load_optional_module("zxingcpp") is not None


def _is_in_confidential_dir(path: Path) -> bool:
    return any(part.lower() == "confidential" for part in path.parts)


def _sniff_doc_ext(path: Path) -> str:
    ext = path.suffix.lower()
    if ext:
        return ext
    try:
        with path.open("rb") as fh:
            head = fh.read(8)
    except OSError:
        return ""
    if head.startswith(b"%PDF"):
        return ".pdf"
    if head.startswith(b"PK"):
        try:
            with zipfile.ZipFile(path) as zf:
                names = set(zf.namelist())
        except (zipfile.BadZipFile, OSError):
            return ""
        if "word/document.xml" in names:
            return ".docx"
        if "xl/workbook.xml" in names:
            return ".xlsx"
    return ".txt"


def _zip_safe(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as zf:
            total = sum(info.file_size for info in zf.infolist())
    except (zipfile.BadZipFile, OSError):
        return False
    return total <= MAX_UNZIPPED_BYTES


def _extract_ooxml_rel_urls(path: Path, rel_prefix: str) -> list[str]:
    """从 docx / xlsx 的 .rels 关系文件中提取外部超链接（不受正文截断影响）。"""
    urls: list[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if not (name.startswith(rel_prefix) and name.endswith(".rels")):
                    continue
                try:
                    root = ET.fromstring(zf.read(name))
                except ET.ParseError:
                    continue
                for elem in root.iter():
                    if not elem.tag.endswith("Relationship"):
                        continue
                    mode = str(elem.attrib.get("TargetMode") or "").lower()
                    target = str(elem.attrib.get("Target") or "").strip()
                    if (mode == "external" or target.lower().startswith(("http://", "https://"))) and target:
                        if not _is_ignored_or_truncated_url(target) and target not in urls:
                            urls.append(target)
    except (zipfile.BadZipFile, OSError):
        return []
    return urls


def _detect_text_encoding(path: Path) -> str:
    try:
        with path.open("rb") as fh:
            sample = fh.read(16384)
    except OSError:
        return "utf-8"
    if sample.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    for enc in ("utf-8", "gb18030"):
        try:
            sample.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue
    return "utf-8"


class _Collector:
    """流式链接/口令收集器，按规范化 URL 去重并设置单文件安全上限。"""

    def __init__(self, max_links: int = MAX_LINKS_PER_FILE) -> None:
        self.max_links = max(1, int(max_links))
        self.links: list[dict[str, Any]] = []
        self.tokens: list[dict[str, Any]] = []
        self._seen_urls: dict[str, int] = {}
        self._seen_tokens: set[tuple[str, str]] = set()
        self.truncated = False

    def feed_text(self, text: str, *, context_override: str | None = None) -> None:
        if not text:
            return
        ctx = context_override if context_override is not None else text
        for raw_u in _call_extract_urls(text):
            if _is_ignored_or_truncated_url(raw_u):
                continue
            self.add_url(raw_u, ctx)
        for tok in _call_extract_share_tokens(text):
            key = (str(tok.get("provider") or ""), str(tok.get("token") or ""))
            if key in self._seen_tokens:
                continue
            if len(self.links) + len(self.tokens) >= self.max_links:
                self.truncated = True
                return
            self._seen_tokens.add(key)
            self.tokens.append({
                "provider": key[0],
                "token": key[1],
                "raw": str(tok.get("raw") or key[1]),
                "context": safe_context_snippet(ctx, 240),
            })

    def add_url(self, raw_u: str, ctx: str) -> None:
        norm = _call_canonicalize_url(raw_u)
        code, _ = _call_extract_passcode(ctx, strict_bare=False)
        existing_idx = self._seen_urls.get(norm)
        if existing_idx is not None:
            if code and not self.links[existing_idx].get("passcode"):
                self.links[existing_idx]["passcode"] = code
            return
        if len(self.links) + len(self.tokens) >= self.max_links:
            self.truncated = True
            return
        self._seen_urls[norm] = len(self.links)
        self.links.append({
            "url": raw_u,
            "norm_url": norm,
            "passcode": code,
            "context": safe_context_snippet(ctx, 240),
        })


def _scan_text_stream(path: Path, col: _Collector) -> int:
    enc = _detect_text_encoding(path)
    lines = 0
    prev_line = ""
    with path.open("r", encoding=enc, errors="replace") as fh:
        for line in fh:
            lines += 1
            cur = line.strip()
            if cur:
                # 携带上一行短上下文以便捕获换行写的提取码
                window = f"{prev_line} {cur}".strip() if prev_line else cur
                col.feed_text(cur, context_override=window)
                # 若上一行刚抓到网盘链接而本行是提取码，回补给上一行链接
                if prev_line and col.links:
                    code, _ = _call_extract_passcode(cur, strict_bare=False)
                    if code and not col.links[-1].get("passcode"):
                        col.links[-1]["passcode"] = code
            prev_line = cur[:200]
            if col.truncated:
                break
    return lines


def _scan_csv_stream(path: Path, col: _Collector, *, ext: str) -> int:
    enc = _detect_text_encoding(path)
    rows = 0
    with path.open("r", encoding=enc, errors="replace", newline="") as fh:
        sample = fh.read(4096)
        fh.seek(0)
        if ext == ".tsv":
            delimiter = "\t"
        else:
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
                delimiter = dialect.delimiter
            except csv.Error:
                delimiter = ","
        reader = csv.reader(fh, delimiter=delimiter)
        for row in reader:
            rows += 1
            line = " ".join(c.strip() for c in row if c and c.strip())
            if line:
                col.feed_text(line)
            if col.truncated:
                break
    return rows


def _scan_html_stream(path: Path, col: _Collector) -> int:
    enc = _detect_text_encoding(path)
    lines = 0
    with path.open("r", encoding=enc, errors="replace") as fh:
        for line in fh:
            lines += 1
            if not line.strip():
                continue
            for m in _HREF_RE.finditer(line):
                href = m.group(1).strip()
                if href.lower().startswith(("http://", "https://")) and not _is_ignored_or_truncated_url(href):
                    col.add_url(href, _HTML_TAG_RE.sub(" ", line))
            plain = _HTML_TAG_RE.sub(" ", line)
            col.feed_text(plain)
            if col.truncated:
                break
    return lines


def _scan_docx_stream(path: Path, col: _Collector) -> tuple[str, int]:
    docx_mod = _load_optional_module("docx")
    if docx_mod is None:
        return "skipped_missing_dep", 0
    if not _zip_safe(path):
        return "error", 0
    doc = docx_mod.Document(str(path))
    units = 0
    for p in doc.paragraphs:
        units += 1
        t = (p.text or "").strip()
        if t:
            col.feed_text(t)
        if col.truncated:
            break
    if not col.truncated:
        for tbl in doc.tables:
            for row in tbl.rows:
                units += 1
                line = " ".join((c.text or "").strip() for c in row.cells if (c.text or "").strip())
                if line:
                    col.feed_text(line)
                if col.truncated:
                    break
            if col.truncated:
                break
    if not col.truncated:
        for u in _extract_ooxml_rel_urls(path, "word/_rels/"):
            col.add_url(u, path.name)
    return "ok", units


def _scan_xlsx_stream(path: Path, col: _Collector) -> tuple[str, int]:
    openpyxl = _load_optional_module("openpyxl")
    if openpyxl is None:
        return "skipped_missing_dep", 0
    if not _zip_safe(path):
        return "error", 0
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    rows = 0
    try:
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                rows += 1
                line = " ".join(str(v).strip() for v in row if v is not None and str(v).strip())
                if line:
                    col.feed_text(line)
                if col.truncated:
                    break
            if col.truncated:
                break
    finally:
        wb.close()
    if not col.truncated:
        for u in _extract_ooxml_rel_urls(path, "xl/worksheets/_rels/"):
            col.add_url(u, path.name)
    return "ok", rows


def _scan_pdf_stream(path: Path, col: _Collector) -> tuple[str, int]:
    pypdf = _load_optional_module("pypdf")
    if pypdf is None:
        return "skipped_missing_dep", 0
    reader = pypdf.PdfReader(str(path))
    if reader.is_encrypted:
        try:
            ok = reader.decrypt("")
        except Exception:  # noqa: BLE001
            ok = 0
        if not ok:
            return "skipped_encrypted", 0
    pages = 0
    for page in reader.pages:
        pages += 1
        txt = (page.extract_text() or "").strip()
        if txt:
            col.feed_text(txt)
        try:
            annots = page.get("/Annots") or []
            for annot in annots:
                obj = annot.get_object() if hasattr(annot, "get_object") else annot
                if not isinstance(obj, dict):
                    continue
                action = obj.get("/A")
                if hasattr(action, "get_object"):
                    action = action.get_object()
                if isinstance(action, dict) and action.get("/URI"):
                    uri = str(action.get("/URI")).strip()
                    if not _is_ignored_or_truncated_url(uri):
                        col.add_url(uri, txt[:200] or path.name)
        except Exception:  # noqa: BLE001
            pass
        if col.truncated:
            break
    return "ok", pages


def scan_document_for_links(
    path: Path | str,
    *,
    confidential: int | bool = 0,
    max_bytes: int = MAX_DOC_BYTES,
    max_links: int = MAX_LINKS_PER_FILE,
) -> dict[str, Any]:
    """无行数截断流式提取已落盘公开文档中的全部 URL、网盘提取码与口令。"""
    p = Path(path)
    if int(bool(confidential)) != 0 or _is_in_confidential_dir(p):
        return {
            "ok": False,
            "status": "skipped_confidential",
            "kind": p.suffix.lower(),
            "rows_or_pages": 0,
            "links": [],
            "tokens": [],
            "reason": "涉密文档严禁进入公开挖链通道",
        }
    if not p.is_file():
        return {
            "ok": False,
            "status": "not_found",
            "kind": p.suffix.lower(),
            "rows_or_pages": 0,
            "links": [],
            "tokens": [],
            "reason": "文件不存在",
        }
    try:
        size = p.stat().st_size
    except OSError:
        size = 0
    if size > max_bytes:
        return {
            "ok": False,
            "status": "skipped_too_large",
            "kind": p.suffix.lower(),
            "rows_or_pages": 0,
            "links": [],
            "tokens": [],
            "reason": f"文件超过大小上限（{max_bytes // (1024 * 1024)} MB）",
        }

    ext = _sniff_doc_ext(p)
    col = _Collector(max_links=max_links)
    try:
        if ext in _TEXT_EXTS:
            units = _scan_text_stream(p, col)
            status = "ok"
        elif ext in _CSV_EXTS:
            units = _scan_csv_stream(p, col, ext=ext)
            status = "ok"
        elif ext in _HTML_EXTS:
            units = _scan_html_stream(p, col)
            status = "ok"
        elif ext in (".docx", ".docm"):
            status, units = _scan_docx_stream(p, col)
        elif ext in (".xlsx", ".xlsm"):
            status, units = _scan_xlsx_stream(p, col)
        elif ext == ".pdf":
            status, units = _scan_pdf_stream(p, col)
        else:
            return {
                "ok": True,
                "status": "skipped_unsupported",
                "kind": ext,
                "rows_or_pages": 0,
                "links": [],
                "tokens": [],
                "reason": f"不支持的文档格式：{ext or '未知'}",
            }
    except Exception as exc:  # noqa: BLE001 — 解析失败绝不中断流水线
        log.warning("文档流式抽链失败 %s：%s", p.name, type(exc).__name__)
        return {
            "ok": False,
            "status": "error",
            "kind": ext,
            "rows_or_pages": 0,
            "links": [],
            "tokens": [],
            "reason": f"解析失败：{type(exc).__name__}",
        }

    return {
        "ok": status in ("ok", "skipped_missing_dep", "skipped_encrypted"),
        "status": status,
        "kind": ext,
        "rows_or_pages": units,
        "links": col.links,
        "tokens": col.tokens,
        "truncated": col.truncated,
        "reason": "缺少可选文档解析依赖，已优雅跳过" if status == "skipped_missing_dep" else "",
    }


def _decode_qr_sync(path: Path, zxingcpp: Any) -> list[str]:
    pil_image = _load_optional_module("PIL.Image")
    if pil_image is None:
        return []
    with pil_image.open(str(path)) as im:
        img = im.convert("RGB")
        if max(img.width, img.height) > MAX_QR_IMAGE_DIM:
            img.thumbnail((MAX_QR_IMAGE_DIM, MAX_QR_IMAGE_DIM))
        results = zxingcpp.read_barcodes(img)
    texts: list[str] = []
    for item in results or []:
        txt = str(getattr(item, "text", "") or "").strip()
        if txt and txt not in texts:
            texts.append(txt)
    return texts


def scan_image_qr_for_links(
    path: Path | str,
    *,
    confidential: int | bool = 0,
    max_image_bytes: int = MAX_IMAGE_BYTES,
    timeout_sec: float = DEFAULT_QR_TIMEOUT_SEC,
) -> dict[str, Any]:
    """可选轻量二维码解码插件（依赖 `zxing-cpp`，未安装零报错优雅返回空；单图大小与耗时双重保护）。"""
    p = Path(path)
    if int(bool(confidential)) != 0 or _is_in_confidential_dir(p):
        return {
            "ok": False,
            "enabled": False,
            "status": "skipped_confidential",
            "texts": [],
            "links": [],
            "tokens": [],
            "reason": "涉密图片严禁进入公开二维码解码",
        }

    zxingcpp = _load_optional_module("zxingcpp")
    if zxingcpp is None:
        return {
            "ok": True,
            "enabled": False,
            "status": "disabled_no_zxingcpp",
            "texts": [],
            "links": [],
            "tokens": [],
            "reason": "未安装可选轻量依赖 zxing-cpp，图片二维码解码未启用",
        }

    if not p.is_file():
        return {
            "ok": False,
            "enabled": True,
            "status": "not_found",
            "texts": [],
            "links": [],
            "tokens": [],
            "reason": "图片不存在",
        }
    try:
        size = p.stat().st_size
    except OSError:
        size = 0
    if size > max_image_bytes:
        return {
            "ok": True,
            "enabled": True,
            "status": "skipped_too_large",
            "texts": [],
            "links": [],
            "tokens": [],
            "reason": f"图片超过单图大小上限（{max_image_bytes // (1024 * 1024)} MB）",
        }

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    fut = pool.submit(_decode_qr_sync, p, zxingcpp)
    try:
        texts = fut.result(timeout=max(0.1, float(timeout_sec)))
    except concurrent.futures.TimeoutError:
        fut.cancel()
        return {
            "ok": True,
            "enabled": True,
            "status": "timeout",
            "texts": [],
            "links": [],
            "tokens": [],
            "reason": f"单图二维码解码超过耗时上限（{timeout_sec:.1f}s），已跳过",
        }
    except Exception as exc:  # noqa: BLE001
        log.warning("二维码解码失败 %s：%s", p.name, type(exc).__name__)
        return {
            "ok": False,
            "enabled": True,
            "status": "error",
            "texts": [],
            "links": [],
            "tokens": [],
            "reason": f"二维码解码异常：{type(exc).__name__}",
        }
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    col = _Collector(max_links=200)
    for t in texts:
        col.feed_text(t)
    return {
        "ok": True,
        "enabled": True,
        "status": "ok",
        "texts": texts,
        "links": col.links,
        "tokens": col.tokens,
        "reason": "",
    }


def _find_public_cached_media(media_cache_dir: Path, media_sha: str, file_name: str = "") -> Path | None:
    """按 media_sha 在 media_cache_dir 内定位已落盘公开媒体，严格跳过 confidential/ 子目录。"""
    root = Path(media_cache_dir)
    if not root.is_dir():
        return None
    sha_prefix = (media_sha or "").strip().lower()[:16]
    if len(sha_prefix) < 8:
        return None
    for cand in root.rglob(f"{sha_prefix}*"):
        if not cand.is_file():
            continue
        rel = cand.relative_to(root)
        if _is_in_confidential_dir(rel):
            continue
        return cand
    if file_name:
        safe_name = Path(file_name).name
        for cand in root.rglob(safe_name):
            if not cand.is_file():
                continue
            rel = cand.relative_to(root)
            if _is_in_confidential_dir(rel):
                continue
            return cand
    return None


def scan_pending_public_media(
    store: Any,
    media_cache_dir: Path | str,
    *,
    limit: int = 100,
    enable_qr: bool = True,
    config_dir: Path | str | None = None,
) -> dict[str, Any]:
    """严格经由 `message_media_map` 扫描未处理的公开群已落盘文档与（可选）图片二维码并入库。"""
    root = Path(media_cache_dir)
    tracks_cfg = load_tracks_config(config_dir)
    rows = store.list_unscanned_public_media(limit=limit)
    stats: dict[str, Any] = {
        "media_checked": 0,
        "docs_scanned": 0,
        "images_scanned": 0,
        "qr_enabled": qr_scanner_available() if enable_qr else False,
        "missing_files": 0,
        "links_created": 0,
        "links_updated": 0,
        "mentions_created": 0,
    }

    for row in rows:
        stats["media_checked"] += 1
        path = _find_public_cached_media(root, str(row.get("media_sha") or ""), str(row.get("file_name") or ""))
        if path is None:
            stats["missing_files"] += 1
            store.mark_media_scanned(int(row["id"]))
            continue

        mtype = str(row.get("media_type") or "file").lower()
        is_image = mtype == "image" or path.suffix.lower() in _IMAGE_EXTS

        if is_image:
            if not enable_qr:
                continue
            res = scan_image_qr_for_links(path, confidential=0)
            if not res.get("enabled"):
                # 未装 zxing-cpp 时不强行标为 scanned，待用户未来装上可选插件后可自动生效；也不报错
                continue
            stats["images_scanned"] += 1
            source_field = "media_qr"
        else:
            res = scan_document_for_links(path, confidential=0)
            stats["docs_scanned"] += 1
            source_field = "media_doc"

        # 查关联消息上下文（若消息未过 30 天清理）
        msg_id = int(row["message_id"]) if row.get("message_id") is not None else None
        sent_at = store.now_iso()
        sender_masked = ""
        if msg_id is not None:
            mrow = store.db.query_one("SELECT sender_name, sent_at FROM messages WHERE id=?", (msg_id,))
            if mrow:
                sender_masked = mask_sender_name(str(mrow.get("sender_name") or ""))
                sent_at = str(mrow.get("sent_at") or sent_at)

        gkey = str(row.get("group_key") or "")
        gname = str(row.get("group_name") or gkey)
        platform = str(row.get("platform") or "")
        fname = str(row.get("file_name") or path.name)

        for item in res.get("links") or []:
            _, lc, mc, _, _ = _upsert_url_record(
                store,
                str(item["url"]),
                context_text=f"{fname} {item.get('context') or ''}".strip(),
                message_id=msg_id,
                group_key=gkey,
                group_name=gname,
                platform=platform,
                sender_masked=sender_masked,
                sent_at=sent_at,
                source_field=source_field,
                confidential=0,
                tracks_cfg=tracks_cfg,
                explicit_code=item.get("passcode"),
            )
            stats["links_created" if lc else "links_updated"] += 1
            stats["mentions_created"] += int(mc)

        for tok in res.get("tokens") or []:
            _, lc, mc, _ = _upsert_token_record(
                store,
                tok,
                context_text=f"{fname} {tok.get('context') or ''}".strip(),
                message_id=msg_id,
                group_key=gkey,
                group_name=gname,
                platform=platform,
                sender_masked=sender_masked,
                sent_at=sent_at,
                source_field=source_field,
                confidential=0,
                tracks_cfg=tracks_cfg,
            )
            stats["links_created" if lc else "links_updated"] += 1
            stats["mentions_created"] += int(mc)

        store.mark_media_scanned(int(row["id"]))

    return stats


__all__ = [
    "DEFAULT_QR_TIMEOUT_SEC",
    "MAX_DOC_BYTES",
    "MAX_IMAGE_BYTES",
    "qr_scanner_available",
    "scan_document_for_links",
    "scan_image_qr_for_links",
    "scan_pending_public_media",
]
