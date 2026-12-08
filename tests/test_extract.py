"""核验项分类体系与条款抽取模块单元测试（纯合成数据 + 桩模型，零外部依赖）。"""

from __future__ import annotations

import json
from pathlib import Path

from docx import Document

from bidcheck.extract import (
    build_extract_system_prompt,
    build_page_windows,
    deduplicate_requirements,
    extract_from_file,
    extract_from_pages,
)
from bidcheck.llm import LLMResult
from bidcheck.schema import CheckMode, Page, Requirement
from bidcheck.taxonomy import (
    ALL_CATEGORIES,
    CATEGORIES,
    FALLBACK_CATEGORY,
    get_category_spec,
    normalize_category,
)


class _StubLLM:
    """按窗口顺序返回预设 JSON 响应的测试替身。"""

    provider = "deepseek"
    model = "stub-chat"

    def __init__(self, payloads: list[dict]) -> None:
        self._payloads = list(payloads)
        self.calls: list[list[dict]] = []

    def chat(self, messages: list[dict], **kwargs) -> LLMResult:
        self.calls.append(messages)
        idx = min(len(self.calls) - 1, len(self._payloads) - 1)
        return LLMResult(
            text=json.dumps(self._payloads[idx], ensure_ascii=False),
            model=self.model,
            prompt_tokens=500,
            completion_tokens=180,
            latency_s=0.25,
            finish_reason="stop",
        )


def test_taxonomy_completeness_and_web_aliases() -> None:
    assert len(CATEGORIES) == 18
    assert len(ALL_CATEGORIES) == 19
    codes = [c.code for c in ALL_CATEGORIES]
    names = [c.name for c in ALL_CATEGORIES]
    assert len(set(codes)) == 19
    assert len(set(names)) == 19

    # 验证 web/index.html 演示数据中用过的简短类别名全部能无损映射到标准类
    web_categories = {
        "投标有效期": "投标有效期",
        "报价限价": "报价限价",
        "★号条款": "★号实质性技术条款",
        "资格条件": "资质与许可证书",
        "项目经理": "项目经理与关键人员",
        "签章": "签章与授权委托",
        "投标保证金": "投标保证金",
        "工期": "工期与交货期",
        "缺陷责任期": "质保与缺陷责任期",
        "财务要求": "财务要求",
        "类似业绩": "类似业绩",
    }
    for raw, expected in web_categories.items():
        assert normalize_category(raw) == expected

    assert get_category_spec("报价限价").check_mode == CheckMode.RULE
    assert get_category_spec("未知冷门类别") == FALLBACK_CATEGORY

    prompt = build_extract_system_prompt()
    for c in ALL_CATEGORIES:
        assert c.name in prompt


def test_build_page_windows_overlap_and_oversize_safety() -> None:
    pages = [
        Page(doc_id="T01", page_no=1, text="A" * 100),
        Page(doc_id="T01", page_no=2, text=""),  # 空白页跳过但保持真实页码
        Page(doc_id="T01", page_no=3, text="B" * 100),
        Page(doc_id="T01", page_no=4, text="C" * 300),  # 单页超预算也不死循环
        Page(doc_id="T01", page_no=5, text="D" * 100),
    ]
    windows = build_page_windows(pages, max_window_chars=240, overlap_pages=1)
    win_page_nos = [[pg.page_no for pg in w] for w in windows]
    # 窗口1: [1, 3] -> 回退1页重叠3 -> 窗口2: [3] (因4超长) -> 窗口3: [4] -> 窗口4: [5]
    assert win_page_nos[0] == [1, 3]
    assert any(4 in w for w in win_page_nos)
    assert win_page_nos[-1][-1] == 5


def test_deduplicate_requirements_merges_and_sorts() -> None:
    raw = [
        Requirement(
            req_id="R00",
            category="★号实质性技术条款",
            text="★ (1) 灯具防护等级不低于 IP66。",
            is_disqualifying=True,
            source_page=8,
            section="第五章 2.1",
        ),
        # 滑窗重叠页重复抽出的同文条款（标点与前缀微差，且废标标记漏判为 False）
        Requirement(
            req_id="R00",
            category="★号实质性技术条款",
            text="灯具防护等级不低于IP66",
            is_disqualifying=False,
            source_page=9,
        ),
        Requirement(
            req_id="R00",
            category="投标有效期",
            text="投标有效期自投标截止之日起不少于 90 日历天；不足的其投标将被否决。",
            is_disqualifying=True,
            source_page=3,
            section="前附表 3.3.1",
        ),
    ]
    deduped = deduplicate_requirements(raw)
    assert len(deduped) == 2
    assert [r.req_id for r in deduped] == ["R01", "R02"]
    assert deduped[0].source_page == 3
    assert "；不足的其投标将被否决" in deduped[0].text
    assert deduped[1].source_page == 8
    assert deduped[1].is_disqualifying is True
    assert deduped[1].section == "第五章 2.1"


def test_extract_from_file_multi_window_end_to_end(tmp_path: Path) -> None:
    doc = Document()
    doc.add_paragraph("第一章 招标公告：合成智慧园区改造项目公开招标，最高投标限价 500 万元。")
    doc.add_page_break()
    doc.add_paragraph("第二章 投标人须知前附表：投标有效期 90 日历天；工期不得超过 120 日历天。")
    doc.add_page_break()
    doc.add_paragraph("第五章 技术要求：★ 核心交换机背板带宽 ≥ 2.56Tbps。")

    docx_path = tmp_path / "synthetic_tender.docx"
    doc.save(str(docx_path))

    stub = _StubLLM(
        [
            {
                "meta": {
                    "project_name": "合成智慧园区改造项目",
                    "procurement_type": "货物 / 公开招标",
                    "max_price": "500 万元",
                },
                "requirements": [
                    {
                        "category": "最高限价",  # 测试别名归一化 -> 报价限价
                        "text": "最高投标限价 500 万元，超过最高投标限价的投标将被否决。",
                        "is_disqualifying": "是",
                        "source_page": 1,
                        "section": "第一章",
                    },
                    {
                        "category": "投标有效期",
                        "text": "投标有效期自投标截止之日起 90 日历天。",
                        "is_disqualifying": True,
                        "source_page": "第2页",  # 测试字符串页码容错
                        "section": "前附表 3.3.1",
                    },
                ],
            },
            {
                "meta": {"bid_validity": "90 日历天"},
                "requirements": [
                    # 与上一窗口第 2 页重叠的重复项，应被自动去重合并
                    {
                        "category": "投标有效期",
                        "text": "投标有效期自投标截止之日起 90 日历天",
                        "is_disqualifying": True,
                        "source_page": 2,
                    },
                    {
                        "category": "★号条款",  # 测试别名 -> ★号实质性技术条款
                        "text": "★ 核心交换机背板带宽 ≥ 2.56Tbps",
                        "is_disqualifying": True,
                        "source_page": 3,
                        "section": "第五章",
                    },
                ],
            },
        ]
    )

    # 设小窗口强制触发分页滑窗与跨窗口合并
    report = extract_from_file(
        docx_path, doc_id="T_SYN_01", llm=stub, max_window_chars=120, overlap_pages=1
    )

    assert report.doc_id == "T_SYN_01"
    assert report.total_pages == 3
    assert report.windows >= 2
    assert report.meta.project_name == "合成智慧园区改造项目"
    assert report.meta.max_price == "500 万元"
    assert report.meta.bid_validity == "90 日历天"
    assert len(report.requirements) == 3
    assert [r.req_id for r in report.requirements] == ["R01", "R02", "R03"]
    assert [r.category for r in report.requirements] == [
        "报价限价",
        "投标有效期",
        "★号实质性技术条款",
    ]
    assert [r.source_page for r in report.requirements] == [1, 2, 3]
    assert report.prompt_tokens == 500 * report.windows


def test_extract_from_empty_pages_skips_llm() -> None:
    empty = [Page(doc_id="EMPTY", page_no=1, text="   ")]
    report = extract_from_pages(empty)
    assert report.windows == 0
    assert report.requirements == []
