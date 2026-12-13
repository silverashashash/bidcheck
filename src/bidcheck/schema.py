"""核心数据结构（对齐 W1 定稿核验项分类体系与 web/index.html 前端协议）。"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class Verdict(str, Enum):
    PASS = "满足"
    FAIL = "不满足"
    UNKNOWN = "无法判断"


class CheckMode(str, Enum):
    """核验分工方式：纯规则 / 纯 LLM / 规则与 LLM 协同。"""

    RULE = "rule"
    LLM = "llm"
    HYBRID = "rule+llm"


class Page(BaseModel):
    doc_id: str
    page_no: int  # 从 1 开始（多分册联合核验时为全局连续页号）
    text: str
    source_file: str = Field(default="", description="所属原始文件名（多分册联合核验时标识具体分册）")
    file_page_no: int = Field(default=0, description="在该分册原件内的物理页码（从 1 开始）")
    ocr_used: bool = Field(default=False, description="该页是否触发了离线图像 OCR 补全")


class TenderMeta(BaseModel):
    """招标文件基础元信息（抽取阶段顺带提取，供全局核验上下文参考）。"""

    project_name: str = ""
    project_code: str = ""
    procurement_type: str = Field(default="", description="工程 / 货物 / 服务 / 公开招标等")
    max_price: str = Field(default="", description="最高投标限价原文表述（如有）")
    bid_bond: str = Field(default="", description="投标保证金原文表述（如有）")
    bid_validity: str = Field(default="", description="投标有效期原文表述（如有）")


class Requirement(BaseModel):
    """从招标文件中抽取的一条可核验要求。"""

    req_id: str
    category: str = Field(description="标准核验项类别（见 bidcheck.taxonomy，18 核心类 + 兜底类）")
    text: str = Field(description="条款原文（完整保留分号连接条件与数值符号）")
    is_disqualifying: bool = Field(description="不满足是否导致废标/否决投标")
    source_page: int = Field(ge=1, description="条款所在起始页码（从 1 开始）")
    section: str = Field(default="", description="原文所属章节或条款号，如 投标人须知前附表 3.4.1")


class ExtractionReport(BaseModel):
    """单份招标文件的条款抽取产物（含元信息、要求清单与调用统计）。"""

    doc_id: str
    source_file: str = ""
    total_pages: int = 0
    meta: TenderMeta = Field(default_factory=TenderMeta)
    requirements: list[Requirement] = Field(default_factory=list)
    provider: str = ""
    model: str = ""
    windows: int = 1
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_s: float = 0.0


class Evidence(BaseModel):
    doc_id: str
    page_no: int
    quote: str = Field(description="投标文件中的原文摘录")


class CheckResult(BaseModel):
    req_id: str
    verdict: Verdict
    reason: str
    evidence: list[Evidence] = Field(default_factory=list)
    method: str = Field(default="", description="rule / long-context / rag / agent")


class JudgeReport(BaseModel):
    """单对招投标文件的合规核验结果与调用统计。"""

    tender_doc_id: str = "T"
    bid_doc_id: str = "B"
    method: str = "long-context"
    provider: str = ""
    model: str = ""
    results: list[CheckResult] = Field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_s: float = 0.0
    truncated_bid: bool = False
