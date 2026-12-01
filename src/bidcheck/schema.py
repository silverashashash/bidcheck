"""核心数据结构（第一版草稿，第 1 周定稿核验项分类后再调整）。"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class Verdict(str, Enum):
    PASS = "满足"
    FAIL = "不满足"
    UNKNOWN = "无法判断"


class Page(BaseModel):
    doc_id: str
    page_no: int  # 从 1 开始
    text: str


class Requirement(BaseModel):
    """从招标文件中抽取的一条核验要求。"""

    req_id: str
    category: str = Field(description="核验项类别，如 投标有效期 / 资格条件 / 星号条款 / 报价限价")
    text: str = Field(description="条款原文")
    is_disqualifying: bool = Field(description="不满足是否导致废标")
    source_page: int


class Evidence(BaseModel):
    doc_id: str
    page_no: int
    quote: str = Field(description="投标文件中的原文摘录")


class CheckResult(BaseModel):
    req_id: str
    verdict: Verdict
    reason: str
    evidence: list[Evidence] = []
    method: str = Field(default="", description="rule / long-context / rag / agent")
