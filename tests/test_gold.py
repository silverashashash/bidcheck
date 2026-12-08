"""金标准跨标书迁移、术语等价对齐与抽取 F1 打分单元测试（纯合成数据）。"""

from __future__ import annotations

import json
from pathlib import Path

from bidcheck.gold import (
    build_gold_candidate,
    infer_category,
    load_verified_requirements,
    match_clause,
    score_extraction_lists,
)
from bidcheck.llm import LLMResult
from bidcheck.schema import Page


class _StubLLM:
    provider = "deepseek"
    model = "stub-chat"

    def chat(self, messages: list[dict], **kwargs) -> LLMResult:
        payload = {
            "meta": {"project_name": "合成公开招标工程"},
            "requirements": [
                # 与历史金标准第 1 条重合（但模型在分号处截断了后半句）
                {
                    "category": "投标保证金",
                    "text": "未按招标文件要求提交投标保证金的",
                    "is_disqualifying": True,
                    "source_page": 2,
                },
                # 本项目前附表专属要求（历史范本里没有）
                {
                    "category": "报价限价",
                    "text": "本项目最高投标限价为人民币 380 万元，超过最高投标限价的否决其投标。",
                    "is_disqualifying": True,
                    "source_page": 1,
                    "section": "前附表 3.2",
                },
            ],
        }
        return LLMResult(
            text=json.dumps(payload, ensure_ascii=False),
            model=self.model,
            prompt_tokens=400,
            completion_tokens=150,
            latency_s=0.2,
            finish_reason="stop",
        )


def test_match_clause_and_score_extraction_v2() -> None:
    gold = [
        "1. 投标人未按招标文件要求提交投标保证金的；以电汇形式提交但未从基本账户转出的。",
        "2. 投标有效期不足 90 日历天的。",
    ]
    pred = [
        # 分号截断：应按 contain 命中但单独记录在 truncated
        "投标人未按招标文件要求提交投标保证金的",
        # 轻微标点序号差异：exact/fuzzy 命中
        "（2）投标有效期不足90日历天的",
        # 多抽的一条误报
        "评标委员会由5人以上单数组成",
    ]
    sc = score_extraction_lists(gold, pred)
    assert sc["hit"] == 2
    assert sc["truncated"] == 1
    assert sc["miss"] == 0
    assert sc["extra"] == 1
    assert sc["recall"] == 1.0
    assert sc["precision"] == round(2 / 3, 4)

    # 关闭 allow_contain 时，截断句不再算命中
    strict = score_extraction_lists(gold, pred, allow_contain=False)
    assert strict["hit"] == 1
    assert strict["miss"] == 1

    # 验证跨采购方式术语等价（应答人 <-> 投标人）
    _, kind = match_clause(
        "与采购人存在利害关系且可能影响采购公正性的。",
        "与招标人存在利害关系且可能影响招标公正性的",
        threshold=0.80,
        term_equiv=True,
    )
    assert kind in ("exact", "fuzzy")


def test_legacy_gold_migration_and_llm_union(tmp_path: Path) -> None:
    legacy_file = tmp_path / "废标条款.json"
    legacy_file.write_text(
        json.dumps(
            {
                "类别": "废标条款",
                "条款": [
                    {
                        "id": 1,
                        "条款内容": "未按采购文件要求提交应答保证金的；未从应答人基本账户转出的。",
                        "采纳": True,
                    },
                    {
                        "id": 2,
                        "条款内容": "被最高人民法院在“信用中国”网站中列入失信被执行人的。",
                        "采纳": True,
                    },
                    {
                        "id": 3,
                        "条款内容": "旧项目专属：须具备民航机场目视助航工程专业承包一级资质。",
                        "采纳": True,
                    },
                    {
                        "id": 4,
                        "条款内容": "被人工否掉的重复废话条款",
                        "采纳": False,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 新公开招标文件（使用「投标人/招标文件」术语，且不含旧项目的民航专属资质）
    target_pages = [
        Page(
            doc_id="T01",
            page_no=1,
            text="投标人须知前附表：本项目最高投标限价为人民币 380 万元，超过最高投标限价的否决其投标。",
        ),
        Page(
            doc_id="T01",
            page_no=2,
            text=(
                "[表格]\n"
                "序号 | 否决投标情形\n"
                "1 | 未按招标文件要求提交投标保证金的；未从投标人基本账户转出的。\n"
                "2 | 被最高人民法院在“信用中国”网站中列入失信被执行人的。"
            ),
        ),
    ]

    cand = build_gold_candidate(
        target_pages,
        source_file="synthetic_public_tender.docx",
        legacy_paths=[legacy_file],
        providers=["deepseek"],
        llms={"deepseek": _StubLLM()},
    )

    s = cand["summary"]
    assert s["legacy_gold_loaded"] == 3  # 采纳=False 的自动过滤
    assert s["legacy_gold_matched_in_doc"] == 2  # 通用 2 条命中，民航专属 1 条未命中被自动跳过
    assert s["legacy_gold_skipped_not_in_doc"] == 1
    assert s["total_candidates"] == 3
    assert s["both_legacy_and_llm"] == 1
    assert s["legacy_only"] == 1
    assert s["llm_only_new"] == 1

    # 验证命中文本已替换为新公开标书中的「投标人/招标文件」原文，且保留了分号后的完整长句
    bond_item = next(x for x in cand["requirements"] if x["category"] == "投标保证金")
    assert "投标保证金" in bond_item["text"]
    assert "未从投标人基本账户转出的" in bond_item["text"]

    # 验证保存后用 load_verified_requirements 读取
    out_json = tmp_path / "T01_gold.json"
    out_json.write_text(json.dumps(cand, ensure_ascii=False, indent=2), encoding="utf-8")
    verified = load_verified_requirements(out_json)
    assert len(verified) == 3
    assert infer_category("被列入失信被执行人的") == "信誉与无重大违法"
