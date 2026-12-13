"""混合检索器（retrieve/hybrid.py）与 RAG 核验器（judge/rag.py）单元测试。"""

from __future__ import annotations

import json
from pathlib import Path

from bidcheck.gold import load_verified_requirements
from bidcheck.judge.rag import judge_rag
from bidcheck.llm import LLMResult
from bidcheck.parse import parse_document
from bidcheck.retrieve import HybridRetriever
from bidcheck.schema import Page, Verdict
from eval.inject import generate_benchmark_suite


class _MockRagLLM:
    def __init__(self) -> None:
        self.provider = "mock"
        self.model = "mock-rag"
        self.prompts: list[str] = []

    def chat(self, messages, **_kwargs) -> LLMResult:
        user_text = messages[-1]["content"]
        self.prompts.append(user_text)
        # 解析本批包含的 req_id 并按提示词中是否含有缺陷证据词返回结构化 JSON
        results = []
        for line in user_text.splitlines():
            if line.startswith("=== 待核验要求 ") and line.endswith(" ==="):
                rid = line.replace("=== 待核验要求 ", "").replace(" ===", "").strip()
                is_fail = rid == "R16" and "IP65" in user_text
                results.append(
                    {
                        "req_id": rid,
                        "verdict": "不满足" if is_fail else "满足",
                        "reason": "检测到实测 IP65 负偏离" if is_fail else "检索片段核验通过",
                        "evidence": [{"page_no": 90 if is_fail else 2, "quote": "IP65" if is_fail else "投标文件"}],
                    }
                )
        return LLMResult(
            text=json.dumps({"results": results}, ensure_ascii=False),
            model=self.model,
            prompt_tokens=800,
            completion_tokens=200,
            latency_s=0.4,
        )


def test_hybrid_retriever_recalls_target_evidence_across_80_noise_pages(tmp_path: Path) -> None:
    suite_dir = tmp_path / "sggk_v1"
    generate_benchmark_suite(suite_dir)
    reqs = load_verified_requirements(suite_dir / "T_syn_sggk_gold.json")
    req_by_id = {r.req_id: r for r in reqs}

    base_pages = parse_document(suite_dir / "B_D08_hidden_star_neg.docx", doc_id="D08_LONG")
    # 在第 9 页之后注入 80 页施工组织设计常规文本（共约 10 万字），将第 10 页设备参数表推迟到第 90 页
    noise_block = (
        "六、施工组织设计深化章节\n"
        + "\n".join(
            f"（{i}）项目部严格执行电缆沟开挖、管线排管、接地极打设、安全围栏布置、施工用电三级配电两级保护及班前交底规程。"
            for i in range(1, 14)
        )
    )
    long_pages: list[Page] = list(base_pages[:9])
    for offset in range(1, 81):
        long_pages.append(Page(doc_id="D08_LONG", page_no=9 + offset, text=noise_block))
    last_tech_page = Page(doc_id="D08_LONG", page_no=90, text=base_pages[9].text)
    long_pages.append(last_tech_page)

    retriever = HybridRetriever(long_pages)
    hits_r16 = retriever.search_for_requirement(req_by_id["R16"], top_k=4)
    hit_pages = {h.chunk.page_no for h in hits_r16}
    # 在 90 页长文档中，Top-4 必须能够跨越 80 页噪声同时捞出第 90 页真实 IP65 技术规格表！
    assert 90 in hit_pages, f"期望召回第 90 页技术规格表，实际召回页: {hit_pages}"

    # 校验 RAG 核验流程：规则前置解决 5 条 + 混合检索精准送入第 90 页 IP65 片段
    mock_llm = _MockRagLLM()
    rep = judge_rag(
        reqs,
        long_pages,
        llm=mock_llm,  # type: ignore[arg-type]
        top_k=4,
        batch_size=4,
        bid_doc_id="D08_LONG",
    )
    # 11 条非纯规则要求按 batch_size=4 仅需 3 次小上下文 LLM 调用，每次输入远小于整本 90 页全文
    assert len(mock_llm.prompts) == 3
    assert all(len(p) < 12000 for p in mock_llm.prompts)
    res_map = {r.req_id: r for r in rep.results}
    assert res_map["R16"].verdict == Verdict.FAIL
    assert res_map["R01"].method == "rule"
