"""本地 Web 服务：托管 web/ 静态页面并提供真实文件上传解析、条款抽取与合规核验 API。

零额外第三方依赖（基于 Python 3.12 标准库 http.server + email.parser）。

启动方式:
    uv run python -m bidcheck.server
    uv run python -m bidcheck.server --port 8766
"""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from email.parser import BytesParser
from email.policy import default as email_default_policy
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from bidcheck.extract import extract_from_pages
from bidcheck.gold import (
    load_verified_requirements,
    match_clause,
    score_extraction_lists,
)
from bidcheck.judge import SUPPORTED_METHODS, run_judge_method
from bidcheck.llm import LLM, PROVIDERS, USD_PRICED_PROVIDERS, estimate_cost_usd
from bidcheck.parse import (
    SUPPORTED_SUFFIXES,
    is_ocr_available,
    merge_bid_volumes,
    parse_document,
    volume_sort_bucket,
)
from bidcheck.schema import Page, Requirement, TenderMeta
from bidcheck.taxonomy import ALL_CATEGORIES, normalize_category

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_DIR = REPO_ROOT / "web"
LABELS_DIR = REPO_ROOT / "data" / "labels"
RAW_DIR = REPO_ROOT / "data" / "raw"
PROGRESS_FILE = REPO_ROOT / "data" / "progress.json"
MAX_UPLOAD_BYTES = 160 * 1024 * 1024  # 160 MB（支持报价+商务+技术三分册扫描件联合上传）
_SAFE_DOC_ID_RE = re.compile(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+")
_DEFAULT_MAX_OCR_PAGES = 25
_JOB_STATUS_LOCK = threading.Lock()
_JOB_STATUS_MAP: dict[str, dict] = {}


def _update_job_status(job_id: str | None, stage: str) -> None:
    if not job_id:
        return
    with _JOB_STATUS_LOCK:
        _JOB_STATUS_MAP[job_id] = {"stage": stage, "ts": time.time()}
        if len(_JOB_STATUS_MAP) > 64:
            oldest = sorted(_JOB_STATUS_MAP.items(), key=lambda kv: kv[1]["ts"])[:16]
            for old_k, _ in oldest:
                _JOB_STATUS_MAP.pop(old_k, None)


def handle_job_status(job_id: str) -> dict:
    if not job_id:
        return {"stage": ""}
    with _JOB_STATUS_LOCK:
        item = _JOB_STATUS_MAP.get(job_id) or {}
        return {"stage": str(item.get("stage") or "")}


@dataclass
class UploadedFile:
    filename: str
    content: bytes


def parse_multipart_form_multi(
    content_type: str, body: bytes
) -> tuple[dict[str, str], dict[str, list[UploadedFile]]]:
    """使用标准库 email.parser 解析 multipart/form-data 请求体（支持同一字段上传多个分册文件）。"""
    if "multipart/form-data" not in content_type.lower():
        raise ValueError("请求 Content-Type 必须为 multipart/form-data")

    raw_mime = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode() + body
    msg = BytesParser(policy=email_default_policy).parsebytes(raw_mime)
    if not msg.is_multipart():
        raise ValueError("无法解析 multipart 表单数据")

    fields: dict[str, str] = {}
    files: dict[str, list[UploadedFile]] = {}

    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename is not None:
            files.setdefault(name, []).append(UploadedFile(filename=filename, content=payload))
        else:
            charset = part.get_content_charset() or "utf-8"
            fields[name] = payload.decode(charset, errors="replace").strip()

    return fields, files


def parse_multipart_form(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, UploadedFile]]:
    """兼容单文件字典接口：每个文件字段取最后一次上传项（单文件上传与旧测试零改动兼容）。"""
    fields, multi_files = parse_multipart_form_multi(content_type, body)
    single_files = {k: v[-1] for k, v in multi_files.items() if v}
    return fields, single_files


def _estimate_cost(
    provider: str, model: str, prompt_tokens: int, completion_tokens: int
) -> dict[str, float | None]:
    """按公开价格粗估，沿用各供应商的计价货币。"""
    if provider in USD_PRICED_PROVIDERS:
        return {"cost_usd": estimate_cost_usd(provider, model, prompt_tokens, completion_tokens)}
    if provider == "ollama":
        return {"cost_cny": 0.0}
    if provider == "zhipu":
        # 智谱轻量模型估算：输入 1 元/百万，输出 4 元/百万
        cost = (prompt_tokens * 1.0 + completion_tokens * 4.0) / 1_000_000
    else:
        # DeepSeek V3 标准价估算：输入 2 元/百万，输出 8 元/百万
        cost = (prompt_tokens * 2.0 + completion_tokens * 8.0) / 1_000_000
    return {"cost_cny": round(cost, 4)}


def _save_and_parse(
    upload: UploadedFile,
    *,
    doc_id: str,
    tmp_dir: Path,
    ocr_mode: str = "auto",
    max_ocr_pages: int | None = None,
    job_id: str | None = None,
    label: str = "",
) -> list[Page]:
    suffix = Path(upload.filename).suffix.lower()
    if suffix == ".doc":
        raise ValueError(f"暂不支持旧版二进制 .doc 文件（{upload.filename}），请先另存为 .docx 或 .pdf")
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"不支持的文件格式 {suffix or '(无后缀)'}，请上传 .pdf 或 .docx 文件")
    if not upload.content:
        raise ValueError(f"上传文件为空：{upload.filename}")

    safe_path = tmp_dir / f"{doc_id}{suffix}"
    safe_path.write_bytes(upload.content)
    orig_name = Path(upload.filename).name
    effective_mode = "off" if (doc_id == "T" and suffix == ".docx") else ocr_mode

    def _on_progress(cur: int, total: int, ocr_cnt: int) -> None:
        tag = label or orig_name
        ocr_s = f"，已离线OCR {ocr_cnt} 页" if ocr_cnt else ""
        _update_job_status(job_id, f"正在解析「{tag}」第 {cur}/{total} 页{ocr_s}…")

    _update_job_status(job_id, f"正在解析「{label or orig_name}」…")
    raw_pages = parse_document(
        safe_path,
        doc_id=doc_id,
        enable_ocr=(effective_mode != "off"),
        ocr_mode=effective_mode,
        max_ocr_pages=max_ocr_pages,
        progress_cb=_on_progress if suffix == ".pdf" else None,
    )
    pages = [
        pg.model_copy(update={"source_file": orig_name, "file_page_no": pg.file_page_no or pg.page_no})
        for pg in raw_pages
    ]
    if not any(pg.text.strip() for pg in pages):
        raise ValueError(
            f"文件「{upload.filename}」未提取到可识别文字（已自动尝试离线 OCR 仍无有效内容，请检查文件是否空白或加密）。"
        )
    return pages


def _resolve_bid_uploads(
    files: dict[str, UploadedFile],
    bid_files: list[UploadedFile] | None = None,
) -> list[UploadedFile]:
    if bid_files:
        return list(bid_files)
    if "bid" in files and files["bid"] is not None:
        raw = files["bid"]
        return list(raw) if isinstance(raw, list) else [raw]
    return []


def _save_and_parse_bid_volumes(
    bid_uploads: list[UploadedFile],
    *,
    tmp_dir: Path,
    job_id: str | None = None,
) -> tuple[list[Page], dict[str, str], list[dict], str, int]:
    """解析 1 份或多份投标分册（报价函 / 商务 / 技术），优先分配 OCR 预算给报价与商务分册并合并页空间。"""
    try:
        total_ocr_budget = max(0, int(os.getenv("BIDCHECK_MAX_OCR_PAGES", str(_DEFAULT_MAX_OCR_PAGES))))
    except ValueError:
        total_ocr_budget = _DEFAULT_MAX_OCR_PAGES

    # 预先按 报价 -> 商务 -> 技术 排序，确保有限 OCR 预算优先覆盖最关键的报价与商务证照页
    indexed_uploads = list(enumerate(bid_uploads))
    indexed_uploads.sort(key=lambda item: (volume_sort_bucket(Path(item[1].filename).name), item[0]))

    remaining_budget = total_ocr_budget
    parsed_vols: list[tuple[str, list[Page]]] = []
    total_vols = len(indexed_uploads)
    for idx, (_, up) in enumerate(indexed_uploads, start=1):
        orig_name = Path(up.filename).name
        bucket = volume_sort_bucket(orig_name)
        # 技术分册多为数百页施工组织设计、CAD 图与现场照片，仅对整页纯扫描页做 OCR，避免对长图文页插图爆刷 OCR
        vol_ocr_mode = "scan_only" if bucket == 2 else "auto"
        vol_pages = _save_and_parse(
            up,
            doc_id=f"B_vol{idx}",
            tmp_dir=tmp_dir,
            ocr_mode=vol_ocr_mode,
            max_ocr_pages=remaining_budget,
            job_id=job_id,
            label=f"投标分册 {idx}/{total_vols} · {orig_name}",
        )
        used_in_vol = sum(1 for pg in vol_pages if pg.ocr_used)
        remaining_budget = max(0, remaining_budget - used_in_vol)
        parsed_vols.append((orig_name, vol_pages))

    merged_pages, bid_labels = merge_bid_volumes(parsed_vols, doc_id="B")
    ocr_skipped = sum(1 for pg in merged_pages if "已达本次极速离线 OCR 上限" in pg.text)

    # 按合并后的实际顺序汇总各分册统计（页数区间、OCR 页数）
    vol_summaries: list[dict] = []
    for pg in merged_pages:
        vname = pg.source_file or "投标文件"
        if not vol_summaries or vol_summaries[-1]["name"] != vname:
            vol_summaries.append(
                {
                    "name": vname,
                    "pages": 1,
                    "ocr_pages": 1 if pg.ocr_used else 0,
                    "start_page": pg.page_no,
                    "end_page": pg.page_no,
                }
            )
        else:
            cur = vol_summaries[-1]
            cur["pages"] += 1
            cur["ocr_pages"] += 1 if pg.ocr_used else 0
            cur["end_page"] = pg.page_no

    ordered_names = [v["name"] for v in vol_summaries]
    display_name = ordered_names[0] if len(ordered_names) == 1 else " + ".join(ordered_names)
    return merged_pages, bid_labels, vol_summaries, display_name, ocr_skipped


def handle_health() -> dict:
    default_prov = os.getenv("BIDCHECK_PROVIDER", "deepseek")
    configured = [
        p for p in PROVIDERS if p == "ollama" or bool(os.getenv(f"{p.upper()}_API_KEY"))
    ]
    return {
        "ok": True,
        "default_provider": default_prov,
        "providers": list(PROVIDERS),
        "configured_providers": configured,
        "ocr_available": is_ocr_available(),
        "multi_bid_supported": True,
        "methods": [
            {"id": "long-context", "name": "长上下文基线 (long-context)", "ready": True},
            {"id": "rule+long-context", "name": "规则引擎 + 长上下文", "ready": True},
            {"id": "rag", "name": "混合检索 RAG + 规则", "ready": True},
            {"id": "agent", "name": "多步工具调用 Agent + 规则", "ready": True},
        ],
        "categories": [c.name for c in ALL_CATEGORIES],
    }


def handle_gold_list(*, labels_dir: Path | None = None) -> dict:
    """列出 data/labels/ 下可用于评测对比的真值/候选 JSON 文件（优先展示已核定 *_gold.json）。"""
    d = labels_dir or LABELS_DIR
    files_out: list[dict] = []
    if d.is_dir():
        paths = sorted(d.glob("*.json"), key=lambda x: (not x.name.endswith("_gold.json"), x.name))
        for p in paths:
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                reqs = data.get("requirements", []) if isinstance(data, dict) else []
                kept = sum(1 for r in reqs if isinstance(r, dict) and r.get("adopted", True))
                verified = bool(isinstance(data, dict) and data.get("verified_at")) or p.name.endswith("_gold.json")
                files_out.append({"name": p.name, "count": kept, "verified": verified})
            except (OSError, ValueError):
                continue
    return {"files": files_out}


def handle_gold_detail(
    name: str,
    *,
    labels_dir: Path | None = None,
    raw_dir: Path | None = None,
) -> dict:
    """读取单个真值/候选 JSON 详情；若 data/raw/ 下存在同名源标书则自动附上分页原文供对照。"""
    safe_name = Path(name).name
    if not safe_name.endswith(".json"):
        raise ValueError("仅支持读取 .json 文件")
    d = labels_dir or LABELS_DIR
    target = d / safe_name
    if not target.is_file():
        raise ValueError(f"文件不存在: {safe_name}")

    data = json.loads(target.read_text(encoding="utf-8"))
    pages_map: dict[str, str] = {}
    src_name = str(data.get("source_file") or "").strip() if isinstance(data, dict) else ""
    r_dir = raw_dir or RAW_DIR
    if src_name and r_dir.is_dir():
        matched_src = next((p for p in r_dir.rglob(Path(src_name).name) if p.is_file()), None)
        if matched_src is not None:
            try:
                parsed = parse_document(matched_src, doc_id="T")
                pages_map = {str(pg.page_no): pg.text for pg in parsed}
            except (OSError, ValueError):
                pages_map = {}

    return {"file_name": safe_name, "data": data, "pages": pages_map}


def handle_get_progress(*, progress_file: Path | None = None) -> dict:
    """读取持久化在磁盘上的项目进度表状态（防止浏览器更换 origin/清理缓存丢失）。"""
    pf = progress_file or PROGRESS_FILE
    if not pf.is_file():
        return {"exists": False, "state": None}
    try:
        data = json.loads(pf.read_text(encoding="utf-8"))
        return {"exists": True, "state": data}
    except (OSError, ValueError):
        return {"exists": False, "state": None}


def handle_save_progress(payload: dict, *, progress_file: Path | None = None) -> dict:
    """将项目进度表状态实时落盘至 data/progress.json。"""
    if not isinstance(payload, dict):
        raise TypeError("进度数据必须为 JSON 对象")
    pf = progress_file or PROGRESS_FILE
    pf.parent.mkdir(parents=True, exist_ok=True)
    clean_state = {
        "done": dict(payload.get("done") or {}),
        "hours": dict(payload.get("hours") or {}),
        "notes": dict(payload.get("notes") or {}),
        "logs": list(payload.get("logs") or []),
        "zoom": str(payload.get("zoom") or "dev"),
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    pf.write_text(json.dumps(clean_state, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "saved_path": str(pf.name), "updated_at": clean_state["updated_at"]}


def handle_save_gold_request(payload: dict, *, labels_dir: Path | None = None) -> dict:
    """将人工在网页端核对后的抽取条款保存为正式金标准 JSON（落盘至 data/labels/）。"""
    target_dir = labels_dir or LABELS_DIR
    raw_id = str(payload.get("doc_id") or "").strip() or "T_custom"
    safe_id = _SAFE_DOC_ID_RE.sub("_", raw_id).strip("_") or "T_custom"
    raw_reqs = payload.get("requirements")
    if not isinstance(raw_reqs, list) or not raw_reqs:
        raise ValueError("requirements 不能为空列表")

    normalized_items: list[dict] = []
    adopted_cnt = 0
    for idx, item in enumerate(raw_reqs, start=1):
        if not isinstance(item, dict):
            continue
        txt = str(item.get("text") or "").strip()
        if not txt:
            continue
        adopted = bool(item.get("adopted", True))
        if adopted:
            adopted_cnt += 1
        normalized_items.append(
            {
                "req_id": f"R{idx:02d}",
                "adopted": adopted,
                "category": normalize_category(str(item.get("category") or "")),
                "text": txt,
                "is_disqualifying": bool(item.get("is_disqualifying", True)),
                "source_page": max(1, int(item.get("source_page") or 1)),
                "section": str(item.get("section") or "").strip(),
                "note": str(item.get("note") or "").strip(),
            }
        )

    if adopted_cnt == 0:
        raise ValueError("至少需要保留 1 条采纳（adopted=true）的真值条款")

    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / f"{safe_id}_gold.json"
    doc_payload = {
        "doc_id": safe_id,
        "source_file": str(payload.get("source_file") or ""),
        "verified_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total_items": len(normalized_items),
        "adopted_count": adopted_cnt,
        "rejected_count": len(normalized_items) - adopted_cnt,
        "requirements": normalized_items,
    }
    out_path.write_text(json.dumps(doc_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "ok": True,
        "saved_path": str(out_path.relative_to(REPO_ROOT))
        if out_path.is_relative_to(REPO_ROOT)
        else str(out_path),
        "adopted_count": adopted_cnt,
        "rejected_count": len(normalized_items) - adopted_cnt,
    }


def handle_extract_request(
    fields: dict[str, str],
    files: dict[str, UploadedFile],
    *,
    llm: LLM | None = None,
) -> dict:
    if "tender" not in files:
        raise ValueError("请先上传招标文件（.pdf 或 .docx）")

    provider = fields.get("provider") or None
    job_id = fields.get("job_id") or ""
    t0 = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="bidcheck_") as tmp:
        tmp_dir = Path(tmp)
        tender_up = files["tender"]
        tender_pages = _save_and_parse(
            tender_up,
            doc_id="T",
            tmp_dir=tmp_dir,
            ocr_mode="scan_only",
            max_ocr_pages=12,
            job_id=job_id,
            label=f"招标文件 · {Path(tender_up.filename).name}",
        )
        _update_job_status(job_id, f"正在从招标文件（{len(tender_pages)} 页）抽取 18+1 类核验条款…")
        client = llm or LLM(provider)
        ext = extract_from_pages(
            tender_pages,
            llm=client,
            source_file=tender_up.filename,
        )

    elapsed = round(time.perf_counter() - t0, 1)
    tokens = ext.prompt_tokens + ext.completion_tokens
    page_map = {f"T-{pg.page_no}": pg.text for pg in tender_pages}
    tender_ocr_n = sum(1 for pg in tender_pages if pg.ocr_used)
    page_labels = {
        f"T-{pg.page_no}": f"{tender_up.filename} · 第 {pg.page_no} 页"
        + (" · 扫描OCR" if pg.ocr_used else "")
        for pg in tender_pages
    }
    notice = f"已对招标文件 {tender_ocr_n} 页扫描内容自动执行离线 OCR 识别。" if tender_ocr_n else ""

    return {
        "meta": {
            "mode": "extract_only",
            "tender_name": tender_up.filename,
            "bid_name": "",
            "tender_pages": len(tender_pages),
            "bid_pages": 0,
            "ocr_pages": tender_ocr_n,
            "tender_meta": ext.meta.model_dump(),
            "provider": ext.provider,
            "model": ext.model,
            "tokens": tokens,
            "prompt_tokens": ext.prompt_tokens,
            "completion_tokens": ext.completion_tokens,
            **_estimate_cost(ext.provider, ext.model, ext.prompt_tokens, ext.completion_tokens),
            "seconds": elapsed,
            "notice": notice,
        },
        "pages": page_map,
        "page_labels": page_labels,
        "requirements": [r.model_dump() for r in ext.requirements],
        "results": [],
    }


def handle_check_request(
    fields: dict[str, str],
    files: dict[str, UploadedFile],
    *,
    bid_files: list[UploadedFile] | None = None,
    llm: LLM | None = None,
) -> dict:
    bid_uploads = _resolve_bid_uploads(files, bid_files)
    if "tender" not in files or not bid_uploads:
        raise ValueError("核验模式需同时上传「招标文件」与至少 1 份「投标文件（支持报价/商务/技术三分册同传）」")

    provider = fields.get("provider") or None
    requested_method = fields.get("method") or "long-context"
    job_id = fields.get("job_id") or ""
    t0 = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="bidcheck_") as tmp:
        tmp_dir = Path(tmp)
        tender_up = files["tender"]
        tender_pages = _save_and_parse(
            tender_up,
            doc_id="T",
            tmp_dir=tmp_dir,
            ocr_mode="scan_only",
            max_ocr_pages=12,
            job_id=job_id,
            label=f"招标文件 · {Path(tender_up.filename).name}",
        )
        bid_pages, bid_labels, bid_volumes, bid_display_name, ocr_skipped = (
            _save_and_parse_bid_volumes(bid_uploads, tmp_dir=tmp_dir, job_id=job_id)
        )

        client = llm or LLM(provider)
        preset_raw = fields.get("preset_requirements") or ""
        if preset_raw:
            parsed_preset = json.loads(preset_raw)
            kept = [r for r in parsed_preset if isinstance(r, dict) and r.get("adopted", True)]
            reqs = [
                Requirement(
                    req_id=f"R{i:02d}",
                    category=normalize_category(str(r.get("category") or "")),
                    text=str(r["text"]),
                    is_disqualifying=bool(r.get("is_disqualifying", True)),
                    source_page=max(1, int(r.get("source_page") or 1)),
                    section=str(r.get("section") or ""),
                )
                for i, r in enumerate(kept, start=1)
                if str(r.get("text") or "").strip()
            ]
            ext_p_tok, ext_c_tok = 0, 0
            ext_provider, ext_model = client.provider, client.model
            ext_meta = TenderMeta()
        else:
            _update_job_status(job_id, f"正在从招标文件（{len(tender_pages)} 页）抽取 18+1 类核验条款…")
            ext = extract_from_pages(
                tender_pages,
                llm=client,
                source_file=tender_up.filename,
            )
            reqs = ext.requirements
            ext_p_tok, ext_c_tok = ext.prompt_tokens, ext.completion_tokens
            ext_provider, ext_model = ext.provider, ext.model
            ext_meta = ext.meta

        effective_req_method = (
            requested_method if requested_method in SUPPORTED_METHODS else "long-context"
        )
        _update_job_status(
            job_id,
            f"文档解析完成（招标 {len(tender_pages)} 页 / 投标 {len(bid_pages)} 页），正在用 [{effective_req_method} · {client.provider}] 逐条核验 {len(reqs)} 项要求…",
        )
        jdg = run_judge_method(
            effective_req_method,
            reqs,
            bid_pages,
            llm=client,
            tender_doc_id="T",
            bid_doc_id="B",
        )

    elapsed = round(time.perf_counter() - t0, 1)
    p_tok = ext_p_tok + jdg.prompt_tokens
    c_tok = ext_c_tok + jdg.completion_tokens
    ocr_total = sum(1 for pg in tender_pages if pg.ocr_used) + sum(
        1 for pg in bid_pages if pg.ocr_used
    )
    notices: list[str] = []
    if len(bid_volumes) > 1:
        vol_desc = " → ".join(f"{v['name']}({v['pages']}页)" for v in bid_volumes)
        notices.append(f"已按标准顺序联合解析 {len(bid_volumes)} 份投标分册：{vol_desc}。")
    if ocr_total > 0:
        notices.append(f"已对 {ocr_total} 页扫描件/证照贴图自动执行离线 OCR 识别。")
    if ocr_skipped > 0:
        notices.append(
            f"另有 {ocr_skipped} 页纯图扫描页因达到单次 {os.getenv('BIDCHECK_MAX_OCR_PAGES', str(_DEFAULT_MAX_OCR_PAGES))} 页极速 OCR 上限已跳过（可设 BIDCHECK_MAX_OCR_PAGES 调高）。"
        )
    if preset_raw:
        notices.append(f"已直接复用你刚才抽取并确认的 {len(reqs)} 条招标核验条款（跳过重复抽取）。")
    if requested_method not in SUPPORTED_METHODS:
        notices.append(f"未知核验方案「{requested_method}」，已回退至 long-context 基线。")
    if jdg.truncated_bid:
        notices.append("投标文件总字数超出长上下文安全窗口，末尾部分页面已被截断（建议切换 RAG 或 Agent 方案）。")

    page_map = {f"T-{pg.page_no}": pg.text for pg in tender_pages}
    page_map.update({f"B-{pg.page_no}": pg.text for pg in bid_pages})
    page_labels = {
        f"T-{pg.page_no}": f"{tender_up.filename} · 第 {pg.page_no} 页"
        + (" · 扫描OCR" if pg.ocr_used else "")
        for pg in tender_pages
    }
    page_labels.update(bid_labels)

    return {
        "meta": {
            "mode": "check",
            "tender_name": tender_up.filename,
            "bid_name": bid_display_name,
            "bid_volumes": bid_volumes,
            "tender_pages": len(tender_pages),
            "bid_pages": len(bid_pages),
            "ocr_pages": ocr_total,
            "ocr_skipped": ocr_skipped,
            "tender_meta": ext_meta.model_dump(),
            "provider": jdg.provider or ext_provider,
            "model": jdg.model or ext_model,
            "requested_method": requested_method,
            "effective_method": jdg.method,
            "tokens": p_tok + c_tok,
            "prompt_tokens": p_tok,
            "completion_tokens": c_tok,
            **_estimate_cost(ext_provider, ext_model, p_tok, c_tok),
            "seconds": elapsed,
            "notice": " ".join(notices),
        },
        "pages": page_map,
        "page_labels": page_labels,
        "requirements": [r.model_dump() for r in reqs],
        "results": [r.model_dump() for r in jdg.results],
    }


def _cluster_multi_model_extractions(
    model_reqs: list[tuple[str, list[Requirement]]],
) -> list[dict]:
    """将多个模型抽取出的条款按 v2 相似度聚类，标记每个簇被哪些模型抽到。"""
    clusters: list[dict] = []
    for run_id, reqs in model_reqs:
        for r in reqs:
            best_idx = -1
            best_sc = 0.0
            for idx, cl in enumerate(clusters):
                sc, kind = match_clause(cl["text"], r.text, threshold=0.85, allow_contain=True)
                if kind and sc > best_sc:
                    best_sc = sc
                    best_idx = idx
            if best_idx == -1:
                clusters.append(
                    {
                        "category": r.category,
                        "text": r.text,
                        "is_disqualifying": r.is_disqualifying,
                        "source_page": r.source_page,
                        "hits": {run_id: r.text},
                    }
                )
            else:
                target = clusters[best_idx]
                target["hits"].setdefault(run_id, r.text)
                if len(r.text) > len(target["text"]):
                    target["text"] = r.text
                target["is_disqualifying"] = target["is_disqualifying"] or r.is_disqualifying
                target["source_page"] = min(target["source_page"], r.source_page)

    clusters.sort(key=lambda c: (-len(c["hits"]), c["source_page"]))
    for i, c in enumerate(clusters, start=1):
        c["cluster_id"] = f"C{i:02d}"
        c["hit_count"] = len(c["hits"])
    return clusters


def handle_compare_request(
    fields: dict[str, str],
    files: dict[str, UploadedFile],
    *,
    bid_files: list[UploadedFile] | None = None,
    llms: dict[str, LLM] | None = None,
    labels_dir: Path | None = None,
) -> dict:
    """多模型 / 多方案横向对比接口：文档仅解析 1 次，复用给所有勾选组合。"""
    if "tender" not in files:
        raise ValueError("请至少上传「招标文件」")

    provs = [p.strip() for p in (fields.get("providers") or "").split(",") if p.strip()]
    if not provs:
        raise ValueError("请至少勾选 1 个要对比的模型")
    methods = [m.strip() for m in (fields.get("methods") or "long-context").split(",") if m.strip()]
    gold_name = Path(fields.get("gold_file") or "").name
    target_labels = labels_dir or LABELS_DIR

    gold_reqs: list[Requirement] | None = None
    if gold_name:
        gold_path = target_labels / gold_name
        if not gold_path.is_file():
            raise ValueError(f"找不到指定的真值文件: {gold_name}")
        gold_reqs = load_verified_requirements(gold_path)

    job_id = fields.get("job_id") or ""
    bid_uploads = _resolve_bid_uploads(files, bid_files)
    has_bid = len(bid_uploads) > 0
    bid_labels: dict[str, str] = {}
    bid_volumes: list[dict] = []
    bid_display_name = ""
    ocr_skipped = 0

    with tempfile.TemporaryDirectory(prefix="bidcheck_cmp_") as tmp:
        tmp_dir = Path(tmp)
        tender_up = files["tender"]
        tender_pages = _save_and_parse(
            tender_up,
            doc_id="T",
            tmp_dir=tmp_dir,
            ocr_mode="scan_only",
            max_ocr_pages=12,
            job_id=job_id,
            label=f"招标文件 · {Path(tender_up.filename).name}",
        )
        if has_bid:
            bid_pages, bid_labels, bid_volumes, bid_display_name, ocr_skipped = (
                _save_and_parse_bid_volumes(bid_uploads, tmp_dir=tmp_dir, job_id=job_id)
            )
        else:
            bid_pages = []

    page_map = {f"T-{pg.page_no}": pg.text for pg in tender_pages}
    page_map.update({f"B-{pg.page_no}": pg.text for pg in bid_pages})
    page_labels = {
        f"T-{pg.page_no}": f"{tender_up.filename} · 第 {pg.page_no} 页"
        + (" · 扫描OCR" if pg.ocr_used else "")
        for pg in tender_pages
    }
    page_labels.update(bid_labels)
    ocr_total = sum(1 for pg in tender_pages if pg.ocr_used) + sum(
        1 for pg in bid_pages if pg.ocr_used
    )

    # ---- 模式 A：单传招标文件 -> 多模型抽取横向对比 ----
    if not has_bid:
        runs: list[dict] = []
        extracted_sets: list[tuple[str, list[Requirement]]] = []
        gold_texts = [g.text for g in gold_reqs] if gold_reqs else None

        for idx_p, prov in enumerate(provs, start=1):
            run_id = prov
            _update_job_status(job_id, f"正在对比抽取效果 [{prov}] ({idx_p}/{len(provs)})…")
            try:
                client = (llms or {}).get(prov) or LLM(prov)
                ext = extract_from_pages(
                    tender_pages, llm=client, source_file=tender_up.filename
                )
                tok = ext.prompt_tokens + ext.completion_tokens
                row: dict = {
                    "run_id": run_id,
                    "provider": prov,
                    "model": ext.model,
                    "ok": True,
                    "count": len(ext.requirements),
                    "dq_count": sum(1 for r in ext.requirements if r.is_disqualifying),
                    "seconds": round(ext.latency_s, 2),
                    "tokens": tok,
                    **_estimate_cost(prov, ext.model, ext.prompt_tokens, ext.completion_tokens),
                }
                if gold_texts is not None:
                    row["score"] = score_extraction_lists(
                        gold_texts, [r.text for r in ext.requirements]
                    )
                runs.append(row)
                extracted_sets.append((run_id, ext.requirements))
            except Exception as exc:  # noqa: BLE001
                runs.append({"run_id": run_id, "provider": prov, "model": "-", "ok": False, "error": str(exc)})

        clusters = _cluster_multi_model_extractions(extracted_sets)
        return {
            "mode": "extract_compare",
            "tender_name": tender_up.filename,
            "tender_pages": len(tender_pages),
            "ocr_pages": ocr_total,
            "gold_file": gold_name,
            "gold_count": len(gold_reqs) if gold_reqs else 0,
            "runs": runs,
            "clusters": clusters,
            "pages": page_map,
            "page_labels": page_labels,
        }

    # ---- 模式 B：双传招投标文件 -> (核验方案 × 模型) 横向对比 ----
    if gold_reqs is not None:
        base_reqs = gold_reqs
        req_source = f"真值文件 {gold_name}（{len(base_reqs)} 条）"
    else:
        first_prov = provs[0]
        _update_job_status(
            job_id,
            f"文档解析完成（招标 {len(tender_pages)} 页 / 投标 {len(bid_pages)} 页），正在由 {first_prov} 抽取公共核验条款…",
        )
        base_client = (llms or {}).get(first_prov) or LLM(first_prov)
        ext = extract_from_pages(tender_pages, llm=base_client, source_file=tender_up.filename)
        base_reqs = ext.requirements
        req_source = f"{ext.provider}/{ext.model} 自动抽取（{len(base_reqs)} 条公共考题）"

    runs = []
    matrix_by_req: dict[str, dict[str, dict]] = {r.req_id: {} for r in base_reqs}
    total_combos = len(methods) * len(provs)
    combo_idx = 0

    for method in methods:
        for prov in provs:
            combo_idx += 1
            run_id = f"{method} · {prov}"
            _update_job_status(
                job_id,
                f"正在执行第 {combo_idx}/{total_combos} 组对比：[{run_id}]（共 {len(base_reqs)} 条，投标 {len(bid_pages)} 页）…",
            )
            try:
                client = (llms or {}).get(prov) or LLM(prov)
                jdg = run_judge_method(
                    method,
                    base_reqs,
                    bid_pages,
                    llm=client,
                    tender_doc_id="T",
                    bid_doc_id="B",
                )
                tok = jdg.prompt_tokens + jdg.completion_tokens
                pass_n = sum(1 for r in jdg.results if r.verdict.value == "满足")
                fail_n = sum(1 for r in jdg.results if r.verdict.value == "不满足")
                unk_n = sum(1 for r in jdg.results if r.verdict.value == "无法判断")
                dq_map = {r.req_id: r.is_disqualifying for r in base_reqs}
                dq_fail_n = sum(
                    1 for r in jdg.results if r.verdict.value == "不满足" and dq_map.get(r.req_id)
                )
                runs.append(
                    {
                        "run_id": run_id,
                        "method": method,
                        "effective_method": jdg.method,
                        "provider": prov,
                        "model": jdg.model,
                        "ok": True,
                        "pass_n": pass_n,
                        "fail_n": fail_n,
                        "unknown_n": unk_n,
                        "dq_fail_n": dq_fail_n,
                        "seconds": round(jdg.latency_s, 2),
                        "tokens": tok,
                        **_estimate_cost(prov, jdg.model, jdg.prompt_tokens, jdg.completion_tokens),
                    }
                )
                for r in jdg.results:
                    matrix_by_req.setdefault(r.req_id, {})[run_id] = r.model_dump()
            except Exception as exc:  # noqa: BLE001
                runs.append(
                    {
                        "run_id": run_id,
                        "method": method,
                        "provider": prov,
                        "model": "-",
                        "ok": False,
                        "error": str(exc),
                    }
                )

    ok_run_ids = [r["run_id"] for r in runs if r.get("ok")]
    items_out: list[dict] = []
    disagree_cnt = 0
    for req in base_reqs:
        cells = matrix_by_req.get(req.req_id, {})
        verdicts = {cells[rid]["verdict"] for rid in ok_run_ids if rid in cells}
        disagree = len(verdicts) > 1
        if disagree:
            disagree_cnt += 1
        items_out.append(
            {
                **req.model_dump(),
                "disagree": disagree,
                "cells": cells,
            }
        )

    return {
        "mode": "check_compare",
        "tender_name": tender_up.filename,
        "bid_name": bid_display_name,
        "bid_volumes": bid_volumes,
        "tender_pages": len(tender_pages),
        "bid_pages": len(bid_pages),
        "ocr_pages": ocr_total,
        "ocr_skipped": ocr_skipped,
        "req_source": req_source,
        "disagree_count": disagree_cnt,
        "runs": runs,
        "items": items_out,
        "pages": page_map,
        "page_labels": page_labels,
    }


class BidcheckHTTPHandler(SimpleHTTPRequestHandler):
    """同时提供 web/ 静态资源与 /api/* 接口。"""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, directory=str(WEB_DIR), **kwargs)

    def end_headers(self) -> None:
        if not self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _send_json(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed_url = urlparse(self.path)
        route = parsed_url.path
        if route == "/api/health":
            self._send_json(HTTPStatus.OK, handle_health())
            return
        if route == "/api/gold_list":
            self._send_json(HTTPStatus.OK, handle_gold_list())
            return
        if route == "/api/gold_detail":
            qs = parse_qs(parsed_url.query)
            fname = (qs.get("name") or [""])[0]
            try:
                self._send_json(HTTPStatus.OK, handle_gold_detail(fname))
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if route == "/api/progress":
            self._send_json(HTTPStatus.OK, handle_get_progress())
            return
        if route == "/api/job_status":
            qs = parse_qs(parsed_url.query)
            jid = (qs.get("id") or [""])[0]
            self._send_json(HTTPStatus.OK, handle_job_status(jid))
            return
        super().do_GET()

    def do_POST(self) -> None:
        route = self.path.split("?", 1)[0]
        if route not in ("/api/extract", "/api/check", "/api/save_gold", "/api/compare", "/api/progress"):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"未知接口: {route}"})
            return

        try:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                raise ValueError("请求体为空")
            if length > MAX_UPLOAD_BYTES:
                raise ValueError("上传文件总大小超过 160MB 上限")

            body = self.rfile.read(length)
            if route == "/api/save_gold":
                payload = json.loads(body.decode("utf-8"))
                self._send_json(HTTPStatus.OK, handle_save_gold_request(payload))
                return
            if route == "/api/progress":
                payload = json.loads(body.decode("utf-8"))
                self._send_json(HTTPStatus.OK, handle_save_progress(payload))
                return

            content_type = self.headers.get("Content-Type") or ""
            fields, multi_files = parse_multipart_form_multi(content_type, body)
            single_files = {k: v[-1] for k, v in multi_files.items() if v}
            bid_uploads = multi_files.get("bid") or []

            if route == "/api/extract":
                data = handle_extract_request(fields, single_files)
            elif route == "/api/compare":
                data = handle_compare_request(fields, single_files, bid_files=bid_uploads)
            else:
                data = handle_check_request(fields, single_files, bid_files=bid_uploads)
            self._send_json(HTTPStatus.OK, data)
        except (ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            # HTTP 顶层请求兜底：仅返回异常类型与安全摘要，绝不回显任何环境变量或密钥
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": f"服务端处理失败 ({type(exc).__name__}): {exc}"},
            )


def main() -> None:
    ap = argparse.ArgumentParser(description="启动 bidcheck 本地 Web 服务（支持文件上传与实时核验）")
    ap.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    ap.add_argument("--port", type=int, default=8766, help="监听端口（默认 8766）")
    args = ap.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), BidcheckHTTPHandler)
    url = f"http://{args.host}:{args.port}"
    print(f"🚀 bidcheck Web 服务已启动: {url}")
    print(f"📂 静态目录: {WEB_DIR}")
    print("💡 支持上传 .pdf / .docx：单传招标文件可「仅抽取条款」，双传可「开始核验」。按 Ctrl+C 停止。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n👋 服务已停止。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
