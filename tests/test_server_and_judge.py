"""长上下文基线核验器与本地 Web 上传服务单元测试（纯合成数据 + 桩模型）。"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from docx import Document

from bidcheck.judge import judge_long_context
from bidcheck.llm import LLMResult
from bidcheck.schema import Page, Requirement, Verdict
from bidcheck.server import (
    UploadedFile,
    handle_check_request,
    handle_compare_request,
    handle_extract_request,
    handle_get_progress,
    handle_gold_detail,
    handle_save_gold_request,
    handle_save_progress,
    parse_multipart_form,
)


class _SequenceLLM:
    provider = "deepseek"
    model = "stub-v3"

    def __init__(self, payloads: list[dict]) -> None:
        self._payloads = list(payloads)
        self._idx = 0

    def chat(self, messages: list[dict], **kwargs) -> LLMResult:
        payload = self._payloads[min(self._idx, len(self._payloads) - 1)]
        self._idx += 1
        return LLMResult(
            text=json.dumps(payload, ensure_ascii=False),
            model=self.model,
            prompt_tokens=600,
            completion_tokens=200,
            latency_s=0.3,
            finish_reason="stop",
        )


def _make_docx_bytes(lines: list[str]) -> bytes:
    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_judge_long_context_alignment_and_truncation_flag() -> None:
    reqs = [
        Requirement(
            req_id="R01",
            category="投标有效期",
            text="投标有效期不少于 90 日历天",
            is_disqualifying=True,
            source_page=2,
        ),
        Requirement(
            req_id="R02",
            category="报价限价",
            text="最高投标限价 100 万元",
            is_disqualifying=True,
            source_page=3,
        ),
    ]
    bid_pages = [
        Page(doc_id="B", page_no=1, text="投标函：我方承诺投标有效期为 60 日历天。投标总价 95 万元。" + "补" * 200)
    ]
    # 故意只返回 R01，验证 R02 会自动兜底为「无法判断」而不会丢项
    stub = _SequenceLLM(
        [
            {
                "results": [
                    {
                        "req_id": "R01",
                        "verdict": "不满足",
                        "reason": "承诺 60 天小于要求 90 天",
                        "evidence": [{"page_no": "第1页", "quote": "我方承诺投标有效期为 60 日历天"}],
                    }
                ]
            }
        ]
    )

    rep = judge_long_context(reqs, bid_pages, llm=stub, max_bid_chars=120)
    assert rep.truncated_bid is True
    assert len(rep.results) == 2
    assert rep.results[0].verdict == Verdict.FAIL
    assert rep.results[0].evidence[0].page_no == 1
    assert rep.results[1].req_id == "R02"
    assert rep.results[1].verdict == Verdict.UNKNOWN


def test_parse_multipart_form_utf8_filename() -> None:
    boundary = "----BidCheckTestBoundary99"
    file_bytes = b"PDF-FAKE-BYTES"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="provider"\r\n\r\n'
        "deepseek\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="tender"; filename="公开招标文件_合成.docx"\r\n'
        "Content-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document\r\n\r\n"
    ).encode() + file_bytes + f"\r\n--{boundary}--\r\n".encode()

    fields, files = parse_multipart_form(f"multipart/form-data; boundary={boundary}", body)
    assert fields["provider"] == "deepseek"
    assert files["tender"].filename == "公开招标文件_合成.docx"
    assert files["tender"].content == file_bytes


def test_server_extract_and_check_handlers_end_to_end() -> None:
    tender_bytes = _make_docx_bytes(["投标人须知：投标有效期自投标截止之日起 90 日历天。"])
    bid_bytes = _make_docx_bytes(["投标函：我方承诺投标有效期为 60 日历天。"])

    ext_stub = _SequenceLLM(
        [
            {
                "meta": {"project_name": "合成测试工程"},
                "requirements": [
                    {
                        "category": "投标有效期",
                        "text": "投标有效期自投标截止之日起 90 日历天。",
                        "is_disqualifying": True,
                        "source_page": 1,
                    }
                ],
            }
        ]
    )
    ext_resp = handle_extract_request(
        {"provider": "deepseek"},
        {"tender": UploadedFile("tender.docx", tender_bytes)},
        llm=ext_stub,
    )
    assert ext_resp["meta"]["mode"] == "extract_only"
    assert len(ext_resp["requirements"]) == 1
    assert "T-1" in ext_resp["pages"]
    chk_stub = _SequenceLLM(
        [
            {
                "meta": {"project_name": "合成测试工程"},
                "requirements": [
                    {
                        "category": "投标有效期",
                        "text": "投标有效期自投标截止之日起 90 日历天。",
                        "is_disqualifying": True,
                        "source_page": 1,
                    }
                ],
            },
            {
                "results": [
                    {
                        "req_id": "R01",
                        "verdict": "不满足",
                        "reason": "60 日历天不足 90 日历天",
                        "evidence": [{"page_no": 1, "quote": "投标有效期为 60 日历天"}],
                    }
                ]
            },
        ]
    )
    chk_resp = handle_check_request(
        {"provider": "deepseek", "method": "rag"},
        {
            "tender": UploadedFile("tender.docx", tender_bytes),
            "bid": UploadedFile("bid.docx", bid_bytes),
        },
        llm=chk_stub,
    )
    assert chk_resp["meta"]["mode"] == "check"
    assert chk_resp["meta"]["effective_method"] == "rag"
    assert chk_resp["meta"]["notice"] == ""
    assert chk_resp["results"][0]["verdict"] == "不满足"
    assert "B-1" in chk_resp["pages"]

    with pytest.raises(ValueError, match="暂不支持旧版二进制 .doc"):
        handle_extract_request({}, {"tender": UploadedFile("old.doc", b"123")}, llm=ext_stub)


@pytest.mark.parametrize(
    ("provider", "model", "expected_cost"),
    [("openai", "gpt-6-luna", 0.00016), ("gemini", "gemini-3.1-flash-lite", 0.00045)],
)
def test_server_provider_cost_is_usd(provider, model, expected_cost) -> None:
    stub = _SequenceLLM([{"requirements": []}])
    stub.provider = provider
    stub.model = model
    response = handle_extract_request(
        {"provider": provider},
        {"tender": UploadedFile("tender.docx", _make_docx_bytes(["合成招标文件"]))},
        llm=stub,
    )
    assert response["meta"]["cost_usd"] == pytest.approx(expected_cost)
    assert response["meta"].get("cost_cny") is None


def test_handle_save_gold_request(tmp_path: Path) -> None:
    res = handle_save_gold_request(
        {
            "doc_id": "T02_施工测试",
            "source_file": "sample_sggk.docx",
            "requirements": [
                {
                    "adopted": True,
                    "category": "最高限价",
                    "text": "投标报价超过最高投标限价的否决其投标。",
                    "is_disqualifying": True,
                    "source_page": 2,
                },
                {
                    "adopted": False,
                    "category": "其他",
                    "text": "误抽的一条说明文字",
                    "is_disqualifying": False,
                    "source_page": 5,
                    "note": "非核验要求",
                },
            ],
        },
        labels_dir=tmp_path,
    )
    assert res["ok"] is True
    assert res["adopted_count"] == 1
    assert res["rejected_count"] == 1
    saved = json.loads((tmp_path / "T02_施工测试_gold.json").read_text(encoding="utf-8"))
    assert saved["requirements"][0]["category"] == "报价限价"
    assert saved["requirements"][1]["adopted"] is False

    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "sample_sggk.docx").write_bytes(
        _make_docx_bytes(["第一页：投标报价超过最高投标限价的否决其投标。"])
    )
    detail = handle_gold_detail(
        "../T02_施工测试_gold.json", labels_dir=tmp_path, raw_dir=raw_dir
    )
    assert detail["file_name"] == "T02_施工测试_gold.json"
    assert "最高投标限价" in detail["pages"]["1"]


def test_handle_compare_extract_and_check_disagreement(tmp_path: Path) -> None:
    tender_bytes = _make_docx_bytes(["投标有效期不少于 90 日历天。★ 防护等级不低于 IP66。"])
    bid_bytes = _make_docx_bytes(["投标函：投标有效期 60 日历天。偏离表：IP65，无偏离。"])

    gold_path = tmp_path / "T_gold.json"
    gold_path.write_text(
        json.dumps(
            {
                "doc_id": "T_gold",
                "requirements": [
                    {
                        "adopted": True,
                        "category": "投标有效期",
                        "text": "投标有效期不少于 90 日历天。",
                        "is_disqualifying": True,
                        "source_page": 1,
                    },
                    {
                        "adopted": True,
                        "category": "★号实质性技术条款",
                        "text": "★ 防护等级不低于 IP66。",
                        "is_disqualifying": True,
                        "source_page": 1,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    ds_ext = _SequenceLLM(
        [
            {
                "meta": {},
                "requirements": [
                    {"category": "投标有效期", "text": "投标有效期不少于 90 日历天", "is_disqualifying": True, "source_page": 1},
                    {"category": "★号条款", "text": "★ 防护等级不低于 IP66", "is_disqualifying": True, "source_page": 1},
                ],
            }
        ]
    )
    zp_ext = _SequenceLLM(
        [
            {
                "meta": {},
                "requirements": [
                    {"category": "投标有效期", "text": "投标有效期不少于 90 日历天", "is_disqualifying": True, "source_page": 1},
                ],
            }
        ]
    )

    ext_cmp = handle_compare_request(
        {"providers": "deepseek,zhipu", "gold_file": "T_gold.json"},
        {"tender": UploadedFile("tender.docx", tender_bytes)},
        llms={"deepseek": ds_ext, "zhipu": zp_ext},
        labels_dir=tmp_path,
    )
    assert ext_cmp["mode"] == "extract_compare"
    assert ext_cmp["runs"][0]["score"]["f1"] == 1.0
    assert ext_cmp["runs"][1]["score"]["recall"] == 0.5
    assert len(ext_cmp["clusters"]) == 2

    ds_jdg = _SequenceLLM(
        [
            {
                "results": [
                    {"req_id": "R01", "verdict": "不满足", "reason": "60<90", "evidence": [{"page_no": 1, "quote": "60 日历天"}]},
                    {"req_id": "R02", "verdict": "不满足", "reason": "IP65<IP66", "evidence": [{"page_no": 1, "quote": "IP65"}]},
                ]
            }
        ]
    )
    zp_jdg = _SequenceLLM(
        [
            {
                "results": [
                    {"req_id": "R01", "verdict": "不满足", "reason": "60<90", "evidence": [{"page_no": 1, "quote": "60 日历天"}]},
                    {"req_id": "R02", "verdict": "满足", "reason": "写了无偏离", "evidence": [{"page_no": 1, "quote": "无偏离"}]},
                ]
            }
        ]
    )
    chk_cmp = handle_compare_request(
        {"providers": "deepseek,zhipu", "methods": "long-context", "gold_file": "T_gold.json"},
        {
            "tender": UploadedFile("tender.docx", tender_bytes),
            "bid": UploadedFile("bid.docx", bid_bytes),
        },
        llms={"deepseek": ds_jdg, "zhipu": zp_jdg},
        labels_dir=tmp_path,
    )
    assert chk_cmp["mode"] == "check_compare"
    assert chk_cmp["disagree_count"] == 1
    assert chk_cmp["items"][0]["disagree"] is False
    assert chk_cmp["items"][1]["disagree"] is True


def test_progress_persistence_roundtrip(tmp_path: Path) -> None:
    pf = tmp_path / "progress.json"
    assert handle_get_progress(progress_file=pf) == {"exists": False, "state": None}
    saved = handle_save_progress(
        {"done": {"W1-0": True}, "hours": {"W1": 6}, "notes": {"W1": "ok"}, "logs": [], "zoom": "all"},
        progress_file=pf,
    )
    assert saved["ok"] is True
    loaded = handle_get_progress(progress_file=pf)
    assert loaded["exists"] is True
    assert loaded["state"]["done"]["W1-0"] is True
    assert loaded["state"]["zoom"] == "all"
