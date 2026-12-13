"""工具调用核验智能体（judge/agent.py）与四方案统一路由单元测试。"""

from __future__ import annotations

import json
from pathlib import Path

from openai.types.chat import ChatCompletion

from bidcheck.gold import load_verified_requirements
from bidcheck.judge import SUPPORTED_METHODS, build_bid_outline, judge_agent, run_judge_method
from bidcheck.llm import LLM, LLMResult, ToolCallItem
from bidcheck.parse import parse_document
from bidcheck.schema import Page, Requirement, Verdict
from bidcheck.server import handle_health
from eval.inject import generate_benchmark_suite


class _MockAgentLLM:
    """模拟具备二次翻页查证能力的 Tool-Calling 大模型。"""

    def __init__(self) -> None:
        self.provider = "mock"
        self.model = "mock-agent-v1"
        self.tool_trace: list[str] = []

    def chat(self, messages, *, tools=None, **_kwargs) -> LLMResult:
        # 解析当前批次的 req_ids
        init_user = next(m["content"] for m in messages if m["role"] == "user")
        rids = []
        for token in ("R04", "R07", "R08", "R09", "R10", "R11", "R12", "R13", "R14", "R15", "R16"):
            if f'"req_id": "{token}"' in init_user:
                rids.append(token)

        tool_msgs = [m for m in messages if m["role"] == "tool"]

        # 第 1 轮：尚未调过工具 -> 发起 search_bid
        if tools and len(tool_msgs) == 0:
            self.tool_trace.append("search_bid")
            return LLMResult(
                text="",
                model=self.model,
                prompt_tokens=900,
                completion_tokens=80,
                latency_s=0.3,
                tool_calls=[
                    ToolCallItem(
                        id="call_1",
                        name="search_bid",
                        arguments=json.dumps({"query": "技术条款偏离表 防护等级", "top_k": 2}, ensure_ascii=False),
                    )
                ],
            )

        # 第 2 轮：如果本批包含 R16，看到目录第 90 页有规格书，主动发起二次翻页查证 + 金额日期校验工具
        if tools and "R16" in rids and len(tool_msgs) == 1:
            self.tool_trace.append("read_bid_page:90")
            return LLMResult(
                text="",
                model=self.model,
                prompt_tokens=1100,
                completion_tokens=90,
                latency_s=0.3,
                tool_calls=[
                    ToolCallItem(
                        id="call_2",
                        name="read_bid_page",
                        arguments=json.dumps({"page_no": 90}),
                    ),
                    ToolCallItem(
                        id="call_3",
                        name="verify_amount_or_date",
                        arguments=json.dumps(
                            {
                                "cn_upper": "人民币叁佰柒拾贰万陆仟元整",
                                "lower_num": "3,626,000.00元",
                                "cert_expiry": "2026年10月15日",
                                "deadline": "2026年12月20日",
                            },
                            ensure_ascii=False,
                        ),
                    ),
                ],
            )

        # 第 3 轮：综合已收集的工具返回证据输出 JSON
        all_tool_obs = "\n".join(m["content"] for m in tool_msgs)
        out_items = []
        for rid in rids:
            if rid == "R16" and "IP65" in all_tool_obs:
                out_items.append(
                    {
                        "req_id": rid,
                        "verdict": "不满足",
                        "reason": "首轮见第4页偏离表写无偏离，经翻阅第90页规格书查实防护等级为 IP65 < ★IP66",
                        "evidence": [{"page_no": 90, "quote": "灯具与终端外壳防护等级：IP65"}],
                    }
                )
            else:
                out_items.append(
                    {
                        "req_id": rid,
                        "verdict": "满足",
                        "reason": "经工具查证符合要求",
                        "evidence": [{"page_no": 3, "quote": "企业法人营业执照"}],
                    }
                )
        return LLMResult(
            text=json.dumps({"results": out_items}, ensure_ascii=False),
            model=self.model,
            prompt_tokens=1300,
            completion_tokens=220,
            latency_s=0.4,
        )


def test_outline_folding_and_multi_turn_agent_verification(tmp_path: Path) -> None:
    suite_dir = tmp_path / "sggk_v1"
    generate_benchmark_suite(suite_dir)
    reqs = load_verified_requirements(suite_dir / "T_syn_sggk_gold.json")
    base_pages = parse_document(suite_dir / "B_D08_hidden_star_neg.docx", doc_id="D08_90P")

    # 构造 90 页长投标书：P6~P89 共 84 页均为施工组织设计冗余文本，P90 为真实设备参数表
    long_pages: list[Page] = list(base_pages[:5])
    for idx in range(84):
        pno = 6 + idx
        long_pages.append(
            Page(
                doc_id="D08_90P",
                page_no=pno,
                text=f"六、施工组织设计与工程概况（{idx + 1}）\n施工安全文明措施与电缆敷设标准。",
            )
        )
    long_pages.append(Page(doc_id="D08_90P", page_no=90, text=base_pages[9].text))

    outline = build_bid_outline(long_pages)
    # 84 页重复施工组织设计必须被折叠为一行区间，且第 90 页规格书清晰可见
    assert "第 6~89 页（共 84 页）" in outline
    assert "第 90 页：七、拟投入核心设备技术参数详细规格书" in outline
    assert len(outline.splitlines()) <= 10

    mock_llm = _MockAgentLLM()
    rep = judge_agent(
        reqs,
        long_pages,
        llm=mock_llm,  # type: ignore[arg-type]
        bid_doc_id="D08_90P",
    )
    assert "read_bid_page:90" in mock_llm.tool_trace
    res_map = {r.req_id: r for r in rep.results}
    assert res_map["R16"].verdict == Verdict.FAIL
    assert res_map["R16"].evidence[0].page_no == 90
    assert res_map["R02"].method == "rule"

    # 验证统一路由与服务端健康检查已解锁全部 4 种核验方案
    health = handle_health()
    ready_ids = {m["id"] for m in health["methods"] if m["ready"]}
    assert ready_ids == set(SUPPORTED_METHODS)

    routed_rep = run_judge_method(
        "agent",
        reqs,
        long_pages,
        llm=_MockAgentLLM(),  # type: ignore[arg-type]
        bid_doc_id="D08_90P",
    )
    assert routed_rep.method == "agent"


def test_gemini_agent_preserves_tool_signature(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-google")
    llm = LLM("gemini")
    signature = {"google": {"thought_signature": "test-signature"}}

    def respond(*, model, messages, **kwargs):
        if messages[-1]["role"] == "tool":
            tool_call = messages[-2]["tool_calls"][0]
            assert tool_call["extra_content"] == signature
            assert messages[-1]["tool_call_id"] == tool_call["id"]
            finish = "stop"
            message = {
                "role": "assistant",
                "content": json.dumps({"results": [{
                    "req_id": "R01", "verdict": "不满足", "reason": "IP65 低于 IP66",
                    "evidence": [{"page_no": 1, "quote": "外壳防护等级：IP65"}],
                }]}, ensure_ascii=False),
            }
        else:
            finish = "tool_calls"
            message = {
                "role": "assistant",
                "tool_calls": [{
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": "read_bid_page", "arguments": '{"page_no":1}'},
                    "extra_content": signature,
                }],
            }
        return ChatCompletion.model_validate({
            "id": "chatcmpl-test", "object": "chat.completion", "created": 0, "model": model,
            "choices": [{"index": 0, "finish_reason": finish, "message": message}],
        })

    monkeypatch.setattr(llm.client.chat.completions, "create", respond)
    report = judge_agent(
        [Requirement(
            req_id="R01", category="★号实质性技术条款", text="★ 外壳防护等级须为 IP66",
            is_disqualifying=True, source_page=1,
        )],
        [Page(doc_id="B", page_no=1, text="外壳防护等级：IP65")],
        llm=llm, max_turns=2,
    )
    assert report.results[0].verdict == Verdict.FAIL
