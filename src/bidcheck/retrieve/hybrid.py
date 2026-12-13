"""轻量离线混合检索器（W4-1）：Okapi BM25 关键词检索 + 字符/词元 N-gram TF-IDF 向量余弦检索 + RRF 融合。

设计考量：
1. 零重型外部依赖（不依赖数 GB 本地向量模型下载，内网/沙盒/CPU 毫秒级建索引）。
2. 双路互补：
   - BM25 路：精确提取字母数字专有符号（如 `ip66`、`ip65`、`3%`、`b证`、`2025`、信用代码）与中文双字词，解决招投标硬指标关键词匹配；
   - 向量余弦路：基于字符 2/3-gram L2 归一化 TF-IDF 稠密内积，捕捉同义词形变（如「质量保证期」↔「质保期」、「审计报告」↔「财务会计报表」）；
   - RRF（Reciprocal Rank Fusion）倒数秩融合：稳健合并两路排序，避免单路分值量纲失衡。
3. 页码溯源无损：所有切块严格在单页内按段落/表格边界切分，100% 保留原始 `page_no` 供证据引用校验。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from bidcheck.schema import Page, Requirement
from bidcheck.taxonomy import get_category_spec

_ALNUM_TOKEN_RE = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?%?", re.IGNORECASE)
_CJK_SPAN_RE = re.compile(r"[\u4e00-\u9fff]+")
_CLEAN_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class DocChunk:
    chunk_id: str
    doc_id: str
    page_no: int
    text: str
    heading: str = ""


@dataclass(frozen=True)
class ScoredChunk:
    chunk: DocChunk
    score: float
    bm25_rank: int | None = None
    vec_rank: int | None = None


def build_chunks(
    pages: list[Page],
    *,
    max_chunk_chars: int = 650,
    overlap_lines: int = 1,
) -> list[DocChunk]:
    """将带页码的 Page 列表切分为保留页码与章节标题上下文的检索块。"""
    chunks: list[DocChunk] = []
    seq = 0

    for pg in pages:
        raw = pg.text.strip()
        if not raw:
            continue
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        if not lines:
            continue

        heading = lines[0][:60] if len(lines[0]) <= 60 else ""
        buf: list[str] = []
        buf_len = 0

        for ln in lines:
            # 识别章节小标题，便于后续检索块携带语义锚点
            if len(ln) <= 45 and re.match(r"^([一二三四五六七八九十]+、|第[一二三四五六七八九十\d]+[章节]|\d+\.\s)", ln):
                heading = ln

            if buf and buf_len + len(ln) + 1 > max_chunk_chars:
                seq += 1
                chunks.append(
                    DocChunk(
                        chunk_id=f"C{seq:04d}",
                        doc_id=pg.doc_id,
                        page_no=pg.page_no,
                        text="\n".join(buf),
                        heading=heading,
                    )
                )
                buf = buf[-overlap_lines:] if overlap_lines > 0 else []
                buf_len = sum(len(x) + 1 for x in buf)

            buf.append(ln)
            buf_len += len(ln) + 1

        if buf:
            seq += 1
            chunks.append(
                DocChunk(
                    chunk_id=f"C{seq:04d}",
                    doc_id=pg.doc_id,
                    page_no=pg.page_no,
                    text="\n".join(buf),
                    heading=heading,
                )
            )

    return chunks


def _tokenize_bm25(text: str) -> list[str]:
    """BM25 分词：保留英文/数字/百分比型号词元（如 ip66, 3%, 2025）+ 中文 2-gram 与单字保底。"""
    low = text.lower()
    tokens: list[str] = []
    for m in _ALNUM_TOKEN_RE.finditer(low):
        tok = m.group(0)
        tokens.append(tok)
        # 对类似 ip66 / ip65 额外补充字母前缀词根（ip），使要求中的 ip66 能同时召回正文中的 ip65 实测值！
        alpha_prefix = re.match(r"^[a-z]{2,}", tok)
        if alpha_prefix and alpha_prefix.group(0) != tok:
            tokens.append(alpha_prefix.group(0))

    # 识别「B 证」「C 证」等带空格的单字母证书简称
    for cert_m in re.finditer(r"([abc])\s*证", low):
        tokens.append(f"{cert_m.group(1)}证")

    for m in _CJK_SPAN_RE.finditer(low):
        span = m.group(0)
        if len(span) == 1:
            tokens.append(span)
        else:
            for i in range(len(span) - 1):
                tokens.append(span[i : i + 2])
    return tokens


def _char_ngrams(text: str) -> Counter[str]:
    """构建用于稠密语义近似的字符 2-gram + 3-gram 词袋计数。"""
    compact = _CLEAN_WS_RE.sub("", text.lower())
    counts: Counter[str] = Counter()
    if len(compact) < 2:
        if compact:
            counts[compact] = 1
        return counts
    for n in (2, 3):
        for i in range(len(compact) - n + 1):
            counts[compact[i : i + n]] += 1
    return counts


def expand_query_for_requirement(req: Requirement) -> str:
    """结合核验项分类的典型线索词扩展查询串，缓解招标抽象表述与投标具体表单的词汇鸿沟。"""
    spec = get_category_spec(req.category)
    cues = spec.typical_cues.replace("、", " ")
    return f"{req.category} {req.text} {cues}"


class HybridRetriever:
    """BM25 + N-gram TF-IDF 余弦相似度双路混合检索器（RRF 融合）。"""

    def __init__(
        self,
        pages: list[Page],
        *,
        max_chunk_chars: int = 650,
        k1: float = 1.5,
        b: float = 0.75,
        rrf_k: int = 60,
    ) -> None:
        self.chunks: list[DocChunk] = build_chunks(pages, max_chunk_chars=max_chunk_chars)
        self.k1 = k1
        self.b = b
        self.rrf_k = rrf_k

        self._n = len(self.chunks)
        self._bm25_tf: list[Counter[str]] = []
        self._doc_lens: list[int] = []
        self._bm25_df: Counter[str] = Counter()

        raw_ngram_tfs: list[Counter[str]] = []
        ngram_df: Counter[str] = Counter()

        for ch in self.chunks:
            full_text = f"{ch.heading}\n{ch.text}" if ch.heading else ch.text
            toks = _tokenize_bm25(full_text)
            tf = Counter(toks)
            self._bm25_tf.append(tf)
            self._doc_lens.append(len(toks))
            for term in tf:
                self._bm25_df[term] += 1

            ng = _char_ngrams(full_text)
            raw_ngram_tfs.append(ng)
            for g in ng:
                ngram_df[g] += 1

        self._avgdl = (sum(self._doc_lens) / self._n) if self._n else 1.0
        self._ngram_idf: dict[str, float] = {
            g: math.log((self._n + 1.0) / (df + 0.5)) + 1.0 for g, df in ngram_df.items()
        }

        # 预计算每个检索块的 L2 归一化 TF-IDF 稀疏向量
        self._vec_weights: list[dict[str, float]] = []
        for ng in raw_ngram_tfs:
            vec: dict[str, float] = {}
            norm_sq = 0.0
            for g, cnt in ng.items():
                w = (1.0 + math.log(cnt)) * self._ngram_idf.get(g, 1.0)
                vec[g] = w
                norm_sq += w * w
            norm = math.sqrt(norm_sq) or 1.0
            self._vec_weights.append({g: w / norm for g, w in vec.items()})

    def _bm25_scores(self, query: str) -> list[float]:
        q_toks = _tokenize_bm25(query)
        if not q_toks or not self._n:
            return [0.0] * self._n
        q_counts = Counter(q_toks)
        scores = [0.0] * self._n

        for term, qf in q_counts.items():
            df = self._bm25_df.get(term, 0)
            if df == 0:
                continue
            idf = math.log(1.0 + (self._n - df + 0.5) / (df + 0.5))
            for idx in range(self._n):
                tf = self._bm25_tf[idx].get(term, 0)
                if tf == 0:
                    continue
                dl = self._doc_lens[idx]
                denom = tf + self.k1 * (1.0 - self.b + self.b * dl / self._avgdl)
                scores[idx] += idf * (tf * (self.k1 + 1.0) / denom) * (1.0 + 0.1 * (qf - 1))
        return scores

    def _vector_scores(self, query: str) -> list[float]:
        q_ng = _char_ngrams(query)
        if not q_ng or not self._n:
            return [0.0] * self._n
        q_vec: dict[str, float] = {}
        norm_sq = 0.0
        for g, cnt in q_ng.items():
            idf = self._ngram_idf.get(g)
            if idf is None:
                continue
            w = (1.0 + math.log(cnt)) * idf
            q_vec[g] = w
            norm_sq += w * w
        if not q_vec:
            return [0.0] * self._n
        q_norm = math.sqrt(norm_sq) or 1.0
        q_vec = {g: w / q_norm for g, w in q_vec.items()}

        scores = [0.0] * self._n
        for idx, d_vec in enumerate(self._vec_weights):
            dot = 0.0
            # 遍历较短字典以加速稀疏点积
            if len(q_vec) <= len(d_vec):
                for g, qw in q_vec.items():
                    dw = d_vec.get(g)
                    if dw is not None:
                        dot += qw * dw
            else:
                for g, dw in d_vec.items():
                    qw = q_vec.get(g)
                    if qw is not None:
                        dot += qw * dw
            scores[idx] = dot
        return scores

    def search(self, query: str, *, top_k: int = 5) -> list[ScoredChunk]:
        """执行 BM25 + 向量余弦双路检索并通过 RRF 融合返回 Top-K 块。"""
        if not self.chunks or top_k <= 0:
            return []

        bm25 = self._bm25_scores(query)
        vec = self._vector_scores(query)

        bm25_order = sorted(range(self._n), key=lambda i: bm25[i], reverse=True)
        vec_order = sorted(range(self._n), key=lambda i: vec[i], reverse=True)

        bm25_rank_map = {idx: r for r, idx in enumerate(bm25_order, start=1) if bm25[idx] > 0}
        vec_rank_map = {idx: r for r, idx in enumerate(vec_order, start=1) if vec[idx] > 0}

        fused: list[tuple[float, int]] = []
        for idx in range(self._n):
            br = bm25_rank_map.get(idx)
            vr = vec_rank_map.get(idx)
            if br is None and vr is None:
                continue
            score = 0.0
            if br is not None:
                score += 1.0 / (self.rrf_k + br)
            if vr is not None:
                score += 1.0 / (self.rrf_k + vr)
            fused.append((score, idx))

        fused.sort(key=lambda x: (-x[0], self.chunks[x[1]].page_no, x[1]))
        out: list[ScoredChunk] = []
        for sc, idx in fused[:top_k]:
            out.append(
                ScoredChunk(
                    chunk=self.chunks[idx],
                    score=round(sc, 6),
                    bm25_rank=bm25_rank_map.get(idx),
                    vec_rank=vec_rank_map.get(idx),
                )
            )
        return out

    def search_for_requirement(self, req: Requirement, *, top_k: int = 5) -> list[ScoredChunk]:
        """针对单条招标要求做线索词扩展并检索 Top-K 证据片段。"""
        return self.search(expand_query_for_requirement(req), top_k=top_k)
