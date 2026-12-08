"""金标准（抽取真值）迁移对齐、多源候选合并与抽取 F1 评测模块。

核心能力：
1. 继承旧工程 `score_extraction.py` 的 v2 匹配口径（全半角/序号归一化 + 0.85 模糊匹配 + 分号截断 contain 检测），
   可直接给任意模型的抽取结果计算 Precision / Recall / F1 与截断率。
2. 跨标书范本迁移（`align_legacy_gold`）：读取历史人工精校金标准中 `采纳=true` 的通用条款，
   在新的公开招标文件各页中做术语等价匹配（兼容「应答/采购」↔「投标/招标」），
   命中后**直接提取新公开标书中的原文句子与真实页码**，实现零涉密残留地复用历史标注成果。
3. 多源并集建库（`build_gold_candidate`）：将「历史金标准命中项」与「大模型新抽专属项」按相似度聚类合并，
   标注来源置信度，人工只需花几分钟核对项目专属增量即可定稿 `T01_gold.json`。

命令行用法:
    # 仅本地离线对齐（0 Token，秒出范本通用命中结果）
    uv run python -m bidcheck.gold target.docx --legacy-dir ~/DEV/ai-tender-project/data/gold/12E202采购文件 --offline

    # 历史金标准迁移 + DeepSeek 补齐项目专属条款，输出候选真值文件
    uv run python -m bidcheck.gold target.docx --legacy-dir ~/DEV/ai-tender-project/data/gold/12E202采购文件 \
        --providers deepseek --out data/labels/T01_candidate.json
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from bidcheck.extract import extract_from_pages
from bidcheck.llm import LLM
from bidcheck.parse import parse_document
from bidcheck.schema import Page, Requirement
from bidcheck.taxonomy import FALLBACK_CATEGORY, get_category_spec, normalize_category

DEFAULT_THRESHOLD = 0.85
CONTAIN_MIN_CHARS = 15

_FULL2HALF = {chr(code): chr(code - 0xFEE0) for code in range(0xFF01, 0xFF5F)}
_FULL2HALF["　"] = " "

_LEADING_NUM_RE = re.compile(
    r"^[\s★*▲●◆▪•\-—]+|"
    r"^[\s(（【\[]*(?:[0-9]+|[一二三四五六七八九十]+|[①②③④⑤⑥⑦⑧⑨⑩])[)）】\]\.、．\s]+"
)
_EDGE_PUNCT_RE = re.compile(r"^[\s。；;，,、.:：\-—]+|[\s。；;，,、.:：\-—]+$")
_WS_RE = re.compile(r"\s+")

# 竞争性谈判范本（2025应答人 / 2026响应供应商）↔ 公开招标范本常见同义术语归一化
_TERM_EQUIV_PAIRS: tuple[tuple[str, str], ...] = (
    ("响应供应商", "投标人"),
    ("应答人", "投标人"),
    ("响应文件", "投标文件"),
    ("应答文件", "投标文件"),
    ("采购文件", "招标文件"),
    ("采购人", "招标人"),
    ("采购代理机构", "招标代理机构"),
    ("评审委员会", "评标委员会"),
    ("响应保证金", "投标保证金"),
    ("应答保证金", "投标保证金"),
    ("响应有效期", "投标有效期"),
    ("应答有效期", "投标有效期"),
    ("首次应答截止", "投标截止"),
    ("响应截止", "投标截止"),
    ("应答截止", "投标截止"),
    ("响应报价", "投标报价"),
    ("应答报价", "投标报价"),
    ("响应价格", "投标价格"),
    ("应答价格", "投标价格"),
    ("串通应答", "串通投标"),
    ("否决其响应", "否决其投标"),
    ("否决其应答", "否决其投标"),
)

# 历史无细分类金标准 → 18+1 类启发式映射规则（按特异性从高到低排列）
_CATEGORY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("投标保证金", ("保证金", "银行保函", "保证保险")),
    ("投标有效期", ("投标有效期", "应答有效期", "有效期不足")),
    ("报价限价", ("最高限价", "最高投标限价", "拦标价", "两个或多个报价", "后一轮报价高于", "报价低于成本")),
    ("报价算术与大小写", ("算术", "大写金额与小写金额", "工作量清单", "工程量清单", "报价明细表", "已标价")),
    ("工期与交货期", ("计划工期", "交货期", "服务期限", "完工日期")),
    ("质保与缺陷责任期", ("缺陷责任期", "质量保证期", "质保期", "免费维保")),
    ("付款与结算响应", ("付款方式", "结算办法", "免征增值税", "税率填写")),
    ("联合体与分包限制", ("联合体", "分包", "转包")),
    (
        "关联关系与廉洁承诺",
        (
            "利害关系",
            "单位负责人为同一人",
            "控股、管理关系",
            "系统人员关系",
            "串通",
            "围标",
            "行贿",
            "不正当利益",
            "廉洁",
            "同一台电脑",
            "MAC地址",
        ),
    ),
    (
        "信誉与无重大违法",
        (
            "信用中国",
            "失信",
            "重大违法",
            "骗取中标",
            "重大质量问题",
            "安全事故",
            "暂停或取消",
            "被责令停产停业",
            "吊销",
            "破产",
            "财产被接管",
        ),
    ),
    ("项目经理与关键人员", ("项目经理", "项目负责人", "主要人员", "注册建造师", "安全考核", "B证", "社保证明", "项目团队")),
    ("财务要求", ("财务状况", "审计", "资产负债", "财务会计报表")),
    ("类似业绩", ("类似项目", "类似业绩", "业绩要求", "实施经验", "中标通知书")),
    ("营业执照与主体资格", ("营业执照", "事业单位法人证书", "税务登记", "名称与营业执照", "基本存款账户")),
    ("资质与许可证书", ("资质", "安全生产许可证", "生产许可证", "强制性认证", "能力核查")),
    ("签章与授权委托", ("身份证明", "授权委托书", "签字", "盖章", "单位章", "公章", "有效身份证件")),
    ("★号实质性技术条款", ("★", "技术参数", "检测报告", "型式试验")),
    (
        "偏离表与承诺函完整性",
        (
            "偏离",
            "格式文件进行实质性修改",
            "不能接受的条件",
            "内容不全",
            "字迹模糊",
            "两份或多份",
            "逾期送达",
            "未按规定加密",
            "虚假",
        ),
    ),
)


def normalize_clause(text: str, *, term_equiv: bool = False) -> str:
    """将条款文本归一化为可比形态（全转半、去单元格换行符↵、去序号星号、去首尾标点与空白）。"""
    if not text:
        return ""
    s = text.replace("↵", " ")
    s = "".join(_FULL2HALF.get(ch, ch) for ch in s)
    for _ in range(3):
        nxt = _LEADING_NUM_RE.sub("", s)
        if nxt == s:
            break
        s = nxt
    s = _EDGE_PUNCT_RE.sub("", s)
    s = _WS_RE.sub("", s)
    if term_equiv:
        for src, dst in _TERM_EQUIV_PAIRS:
            s = s.replace(src, dst)
    return s.lower()


def infer_category(text: str) -> str:
    """根据条款关键词推断所属 18+1 标准核验类别。"""
    for cat_name, keywords in _CATEGORY_RULES:
        if any(kw in text for kw in keywords):
            return cat_name
    return FALLBACK_CATEGORY.name


def match_clause(
    a: str,
    b: str,
    *,
    threshold: float = DEFAULT_THRESHOLD,
    allow_contain: bool = True,
    contain_min_chars: int = CONTAIN_MIN_CHARS,
    term_equiv: bool = False,
) -> tuple[float, str | None]:
    """比较两条款是否命中，返回 (相似度得分, 命中类型: exact | fuzzy | contain | None)。"""
    na = normalize_clause(a, term_equiv=term_equiv)
    nb = normalize_clause(b, term_equiv=term_equiv)
    if not na and not nb:
        return 1.0, "exact"
    if not na or not nb:
        return 0.0, None
    if na == nb:
        return 1.0, "exact"
    ratio = SequenceMatcher(None, na, nb).ratio()
    if ratio >= threshold:
        return ratio, "fuzzy"
    if allow_contain:
        shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
        if len(shorter) >= contain_min_chars and shorter in longer:
            return ratio, "contain"
    return ratio, None


def score_extraction_lists(
    gold_texts: list[str],
    pred_texts: list[str],
    *,
    threshold: float = DEFAULT_THRESHOLD,
    allow_contain: bool = True,
) -> dict:
    """一对一贪心对齐金标准与模型抽取列表，输出 P / R / F1 与漏报、误报、截断明细。"""
    candidates: list[tuple[float, int, int, str]] = []
    for gi, g in enumerate(gold_texts):
        for pi, p in enumerate(pred_texts):
            sc, kind = match_clause(g, p, threshold=threshold, allow_contain=allow_contain)
            if kind:
                candidates.append((sc, gi, pi, kind))
    candidates.sort(key=lambda x: (x[3] != "contain", x[0]), reverse=True)

    used_g: set[int] = set()
    used_p: set[int] = set()
    matched: list[tuple[int, int, float, str]] = []
    for sc, gi, pi, kind in candidates:
        if gi in used_g or pi in used_p:
            continue
        used_g.add(gi)
        used_p.add(pi)
        matched.append((gi, pi, round(sc, 3), kind))

    tp = len(matched)
    gn, pn = len(gold_texts), len(pred_texts)
    precision = tp / pn if pn else 0.0
    recall = tp / gn if gn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    truncated = [(gold_texts[gi], pred_texts[pi]) for gi, pi, _, k in matched if k == "contain"]

    return {
        "gold_n": gn,
        "pred_n": pn,
        "hit": tp,
        "truncated": len(truncated),
        "miss": gn - tp,
        "extra": pn - tp,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "missed_items": [gold_texts[i] for i in range(gn) if i not in used_g],
        "extra_items": [pred_texts[i] for i in range(pn) if i not in used_p],
        "truncated_pairs": truncated,
    }


def load_legacy_gold_items(paths: list[Path]) -> list[dict]:
    """读取旧工程金标准 JSON（如 废标条款.json、资格要求.json），仅保留 采纳=true 的条款。"""
    adopted: list[dict] = []
    seen_norm: set[str] = set()

    for p in paths:
        data = json.loads(p.read_text(encoding="utf-8"))
        raw_items = data.get("条款", data) if isinstance(data, dict) else data
        if not isinstance(raw_items, list):
            continue
        for it in raw_items:
            if not isinstance(it, dict) or not it.get("采纳", True):
                continue
            txt = str(it.get("条款内容") or it.get("要求内容") or it.get("content") or "").strip()
            if not txt:
                continue
            fp = normalize_clause(txt)
            if not fp or fp in seen_norm:
                continue
            seen_norm.add(fp)
            adopted.append(
                {
                    "text": txt,
                    "legacy_section": str(it.get("原文位置") or "").strip(),
                    "legacy_note": str(it.get("备注") or "").strip(),
                    "legacy_file": p.name,
                }
            )
    return adopted


@dataclass
class _DocSegment:
    page_no: int
    text: str
    norm_equiv: str


def _extract_doc_segments(pages: list[Page]) -> list[_DocSegment]:
    """将目标标书每页切分为行/单元格候选片段，用于定位真实原文与页码。"""
    segs: list[_DocSegment] = []
    for pg in pages:
        if not pg.text.strip():
            continue
        for raw_line in pg.text.splitlines():
            line = raw_line.strip()
            if not line or line == "[表格]":
                continue
            # 表格行按竖线切出各列单元格，单元格内并列项按 ↵ 切开
            cells = [c.strip() for c in line.split("|")] if "|" in line else [line]
            for cell in cells:
                sub_items = [s.strip() for s in cell.split("↵")] if "↵" in cell else [cell]
                for sub in sub_items:
                    if len(sub) < 8:
                        continue
                    ne = normalize_clause(sub, term_equiv=True)
                    if len(ne) >= 8:
                        segs.append(_DocSegment(page_no=pg.page_no, text=sub, norm_equiv=ne))
    return segs


def align_legacy_gold_to_pages(
    legacy_items: list[dict],
    pages: list[Page],
    *,
    fuzzy_threshold: float = 0.80,
) -> tuple[list[dict], list[dict]]:
    """将旧金标准条款对齐到新标书页面，返回 (命中并替换为新标书原文的列表, 未在新标书中出现的列表)。"""
    segments = _extract_doc_segments(pages)
    page_norms = [(pg.page_no, normalize_clause(pg.text, term_equiv=True)) for pg in pages if pg.text.strip()]

    matched_out: list[dict] = []
    unmatched_out: list[dict] = []

    for item in legacy_items:
        q_norm = normalize_clause(item["text"], term_equiv=True)
        if not q_norm:
            continue

        best_seg: _DocSegment | None = None
        best_score = 0.0
        best_kind = ""

        for seg in segments:
            if q_norm == seg.norm_equiv:
                best_seg = seg
                best_score = 1.0
                best_kind = "exact"
                break
            # 若目标单元格完整包含该条款（且长度接近），直接高分优先
            if len(q_norm) >= 14 and q_norm in seg.norm_equiv:
                ratio = len(q_norm) / len(seg.norm_equiv)
                score = max(0.88, ratio)
                if score > best_score and len(seg.text) <= len(item["text"]) * 1.6:
                    best_seg = seg
                    best_score = score
                    best_kind = "substring_seg"
                continue
            # 长度差距过大则跳过 SequenceMatcher 加速匹配
            if abs(len(q_norm) - len(seg.norm_equiv)) > max(len(q_norm), len(seg.norm_equiv)) * 0.45:
                continue
            r = SequenceMatcher(None, q_norm, seg.norm_equiv).ratio()
            if r >= fuzzy_threshold and r > best_score:
                best_seg = seg
                best_score = r
                best_kind = "fuzzy"

        if best_seg is not None:
            cat = infer_category(best_seg.text)
            matched_out.append(
                {
                    "category": cat,
                    "text": best_seg.text,
                    "is_disqualifying": get_category_spec(cat).default_disqualifying,
                    "source_page": best_seg.page_no,
                    "section": "",
                    "align_kind": best_kind,
                    "align_score": round(best_score, 3),
                    "sources": ["legacy_gold"],
                }
            )
            continue

        # 兜底检查：整页归一化文本中是否完整包含（处理跨行断句的长条款）
        hit_page = next((pno for pno, pnorm in page_norms if len(q_norm) >= 18 and q_norm in pnorm), None)
        if hit_page is not None:
            # 将术语适配为目标标书风格（若目标标书用「投标人」则同步替换）
            full_sample = "".join(pg.text[:2000] for pg in pages[:5])
            adapted_text = item["text"]
            if "投标人" in full_sample and "应答人" not in full_sample:
                for src, dst in _TERM_EQUIV_PAIRS:
                    adapted_text = adapted_text.replace(src, dst)
            cat = infer_category(adapted_text)
            matched_out.append(
                {
                    "category": cat,
                    "text": adapted_text,
                    "is_disqualifying": get_category_spec(cat).default_disqualifying,
                    "source_page": hit_page,
                    "section": "",
                    "align_kind": "page_span",
                    "align_score": 0.95,
                    "sources": ["legacy_gold"],
                }
            )
        else:
            unmatched_out.append(item)

    return matched_out, unmatched_out


@dataclass
class GoldCandidateCluster:
    category: str
    text: str
    is_disqualifying: bool
    source_page: int
    section: str = ""
    sources: list[str] = field(default_factory=list)
    align_kind: str = ""
    review_hint: str = ""
    adopted: bool = True


def build_gold_candidate(
    pages: list[Page],
    *,
    source_file: str = "",
    legacy_paths: list[Path] | None = None,
    providers: list[str] | None = None,
    llms: dict[str, LLM] | None = None,
    threshold: float = 0.85,
) -> dict:
    """融合「历史金标准跨标书对齐」与「多模型新抽结果」，生成供人工快速定稿的候选金标准。"""
    doc_id = pages[0].doc_id if pages else "T01"
    clusters: list[GoldCandidateCluster] = []
    legacy_total = 0
    legacy_hit = 0
    legacy_unmatched = 0

    if legacy_paths:
        legacy_items = load_legacy_gold_items(legacy_paths)
        legacy_total = len(legacy_items)
        matched, unmatched = align_legacy_gold_to_pages(legacy_items, pages)
        legacy_hit = len(matched)
        legacy_unmatched = len(unmatched)
        for m in matched:
            _merge_into_clusters(
                clusters,
                category=m["category"],
                text=m["text"],
                is_dq=m["is_disqualifying"],
                page_no=m["source_page"],
                section=m["section"],
                source_tag="legacy_gold",
                align_kind=m["align_kind"],
                threshold=threshold,
            )

    model_stats: list[dict] = []
    for prov in providers or []:
        client = (llms or {}).get(prov) or LLM(prov)
        ext = extract_from_pages(pages, llm=client, source_file=source_file)
        tag = f"{ext.provider}:{ext.model}"
        model_stats.append(
            {
                "provider": ext.provider,
                "model": ext.model,
                "extracted_n": len(ext.requirements),
                "tokens": ext.prompt_tokens + ext.completion_tokens,
                "latency_s": ext.latency_s,
            }
        )
        for r in ext.requirements:
            _merge_into_clusters(
                clusters,
                category=r.category,
                text=r.text,
                is_dq=r.is_disqualifying,
                page_no=r.source_page,
                section=r.section,
                source_tag=tag,
                align_kind="llm_extract",
                threshold=threshold,
            )

    for c in clusters:
        has_legacy = "legacy_gold" in c.sources
        llm_cnt = sum(1 for s in c.sources if s != "legacy_gold")
        if has_legacy and llm_cnt >= 1:
            c.review_hint = "高置信（历史金标准 + 模型双命中）"
        elif has_legacy:
            c.review_hint = "范本继承（历史金标准命中新标书原文，防模型漏抽）"
        elif llm_cnt >= 2:
            c.review_hint = "多模型共识（本项目专属条款，建议保留）"
        else:
            c.review_hint = "单模型新抽（本项目专属/前附表参数，请重点人工核对）"

    # 排序：先按页码升序，便于对照原标书从头到尾顺读核对
    clusters.sort(key=lambda x: (x.source_page, x.category))
    width = max(2, len(str(len(clusters))))

    items_out = [
        {
            "req_id": f"R{idx:0{width}d}",
            "adopted": c.adopted,
            "category": normalize_category(c.category),
            "text": c.text,
            "is_disqualifying": c.is_disqualifying,
            "source_page": c.source_page,
            "section": c.section,
            "sources": c.sources,
            "source_count": len(c.sources),
            "review_hint": c.review_hint,
            "note": "",
        }
        for idx, c in enumerate(clusters, start=1)
    ]

    return {
        "doc_id": doc_id,
        "source_file": source_file,
        "total_pages": len(pages),
        "summary": {
            "total_candidates": len(items_out),
            "legacy_gold_loaded": legacy_total,
            "legacy_gold_matched_in_doc": legacy_hit,
            "legacy_gold_skipped_not_in_doc": legacy_unmatched,
            "both_legacy_and_llm": sum(
                1 for x in items_out if "legacy_gold" in x["sources"] and len(x["sources"]) > 1
            ),
            "legacy_only": sum(1 for x in items_out if x["sources"] == ["legacy_gold"]),
            "llm_only_new": sum(1 for x in items_out if "legacy_gold" not in x["sources"]),
        },
        "model_runs": model_stats,
        "requirements": items_out,
    }


def _merge_into_clusters(
    clusters: list[GoldCandidateCluster],
    *,
    category: str,
    text: str,
    is_dq: bool,
    page_no: int,
    section: str,
    source_tag: str,
    align_kind: str,
    threshold: float,
) -> None:
    best_idx = -1
    best_sc = 0.0
    for idx, existing in enumerate(clusters):
        sc, kind = match_clause(existing.text, text, threshold=threshold, allow_contain=True)
        if kind and sc > best_sc:
            best_sc = sc
            best_idx = idx

    if best_idx == -1:
        clusters.append(
            GoldCandidateCluster(
                category=normalize_category(category),
                text=text,
                is_disqualifying=is_dq,
                source_page=page_no,
                section=section,
                sources=[source_tag],
                align_kind=align_kind,
            )
        )
        return

    target = clusters[best_idx]
    if source_tag not in target.sources:
        target.sources.append(source_tag)
    # 保留更完整的原文表述（防止分号截断短句覆盖完整句）
    if len(text) > len(target.text):
        target.text = text
    # 若模型给出了更具体的非兜底分类，更新分类
    norm_new_cat = normalize_category(category)
    if target.category == FALLBACK_CATEGORY.name and norm_new_cat != FALLBACK_CATEGORY.name:
        target.category = norm_new_cat
    target.is_disqualifying = target.is_disqualifying or is_dq
    target.source_page = min(target.source_page, page_no)
    if not target.section and section:
        target.section = section


def load_verified_requirements(gold_path: str | Path) -> list[Requirement]:
    """从人工核对后的金标准 JSON 读取 adopted=true 的条款，返回标准 Requirement 列表。"""
    data = json.loads(Path(gold_path).read_text(encoding="utf-8"))
    raw_reqs = data.get("requirements", []) if isinstance(data, dict) else data
    kept = [r for r in raw_reqs if isinstance(r, dict) and r.get("adopted", True)]
    width = max(2, len(str(len(kept))))
    return [
        Requirement(
            req_id=f"R{idx:0{width}d}",
            category=normalize_category(str(r.get("category") or "")),
            text=str(r["text"]),
            is_disqualifying=bool(r.get("is_disqualifying", True)),
            source_page=int(r.get("source_page", 1)),
            section=str(r.get("section") or ""),
        )
        for idx, r in enumerate(kept, start=1)
    ]


def _discover_legacy_files(legacy_dir: Path) -> list[Path]:
    return sorted(
        p
        for p in legacy_dir.glob("*.json")
        if not p.name.endswith(".candidate.json") and "评分标准" not in p.name
    )


def main() -> None:
    ap = argparse.ArgumentParser(
        description="将历史人工金标准对齐迁移到公开招标文件，并可选联合大模型生成真值候选集"
    )
    ap.add_argument("tender", type=Path, help="目标公开招标文件路径 (.pdf / .docx)")
    ap.add_argument("--doc-id", default="T01", help="目标标书编号（默认 T01）")
    ap.add_argument(
        "--legacy-dir",
        type=Path,
        default=None,
        help="旧项目金标准目录（例如 ~/DEV/ai-tender-project/data/gold/12E202采购文件）",
    )
    ap.add_argument(
        "--providers",
        default="",
        help="补充抽取项目专属条款的模型后端，逗号分隔（如 deepseek 或 deepseek,zhipu；留空则纯离线秒跑）",
    )
    ap.add_argument(
        "--offline",
        action="store_true",
        help="仅做历史金标准本地离线对齐（不调用大模型 API，0 Token）",
    )
    ap.add_argument("--out", type=Path, default=None, help="输出候选金标准 JSON 路径")
    args = ap.parse_args()

    pages = parse_document(args.tender, doc_id=args.doc_id)
    legacy_paths: list[Path] = []
    if args.legacy_dir:
        expanded = args.legacy_dir.expanduser()
        legacy_paths = _discover_legacy_files(expanded)
        print(f"📚 已加载历史金标准文件 ({len(legacy_paths)} 个): {[p.name for p in legacy_paths]}")

    provs = [] if args.offline else [p.strip() for p in args.providers.split(",") if p.strip()]
    if provs:
        print(f"🤖 正在调用模型补充抽取项目专属条款: {provs} …")

    result = build_gold_candidate(
        pages,
        source_file=args.tender.name,
        legacy_paths=legacy_paths,
        providers=provs,
    )
    s = result["summary"]
    print(f"\n✅ 候选金标准构建完成 | 目标标书: {args.tender.name} ({result['total_pages']} 页)")
    if legacy_paths:
        print(
            f"   历史金标准共 {s['legacy_gold_loaded']} 条 -> "
            f"在新标书中自动命中 {s['legacy_gold_matched_in_doc']} 条 "
            f"（自动剔除不属于本标书的旧项目专属项 {s['legacy_gold_skipped_not_in_doc']} 条）"
        )
    if provs:
        print(
            f"   融合后共 {s['total_candidates']} 条候选："
            f"双命中 {s['both_legacy_and_llm']} 条 · "
            f"仅历史范本命中 {s['legacy_only']} 条 · "
            f"模型新抽项目专属 {s['llm_only_new']} 条"
        )
    else:
        print(f"   离线共对齐生成 {s['total_candidates']} 条候选条款")

    for item in result["requirements"][:10]:
        txt = item["text"] if len(item["text"]) <= 64 else item["text"][:64] + "…"
        print(
            f"   {item['req_id']} [P{item['source_page']:>2}] [{item['category']}] "
            f"({item['review_hint'][:8]}) {txt}"
        )
    if len(result["requirements"]) > 10:
        print(f"   … 其余 {len(result['requirements']) - 10} 条详见输出文件")

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n💾 已保存候选金标准至: {args.out}")


if __name__ == "__main__":
    main()
