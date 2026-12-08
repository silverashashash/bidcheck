"""模型调用抽象层（整合旧工程 bidding_common.py 的容错经验）。

DeepSeek、智谱、Ollama 都提供 OpenAI 兼容接口，因此统一用 openai SDK，
换模型只需改 .env 或传入 provider 参数。

包含：
- 默认关闭思考模式（忠实提取不臆造、避免占满 max_tokens）
- 限流 429 / 网关 5xx 指数退避重试
- 输出截断（finish_reason == "length"）显式告警
- parse_json_object：剥离 ```json 代码块与前后多余文字的防御性解析

用法:
    uv run python -m bidcheck.llm            # 测试默认 provider
    uv run python -m bidcheck.llm zhipu      # 测试指定 provider
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

PROVIDERS = ("deepseek", "zhipu", "ollama")
_RETRIABLE_STATUS = {429, 500, 502, 503, 504}
_RETRIABLE_NAMES = {"RateLimitError", "APIConnectionError", "InternalServerError"}


@dataclass
class LLMResult:
    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_s: float
    finish_reason: str | None = None

    @property
    def truncated(self) -> bool:
        return self.finish_reason == "length"


def parse_json_object(raw_text: str) -> dict:
    """稳健解析模型返回的 JSON 对象（兼容 ```json 代码块、前后说明文字及末尾截断抢救）。"""
    text = raw_text.strip()
    if text.startswith("```"):
        parts = text.split("```", 2)
        if len(parts) >= 2:
            text = parts[1].removeprefix("json").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            candidate = text[start : end + 1]
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                salvaged = _salvage_truncated_array_json(text[start:])
                if salvaged is not None:
                    return salvaged
        raise ValueError("模型返回内容无法解析为 JSON:\n" + raw_text[:500]) from None


def _salvage_truncated_array_json(fragment: str) -> dict | None:
    """当 JSON 因 max_tokens 在数组元素中途截断时，回退到最后一个完整对象 `}` 并闭合 `]}`。"""
    pos = len(fragment)
    while True:
        brace = fragment.rfind("}", 0, pos)
        if brace == -1:
            return None
        for suffix in ("]}", "}]}", "}"):
            try:
                obj = json.loads(fragment[: brace + 1] + suffix)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                continue
        pos = brace


def _is_retriable(exc: Exception) -> bool:
    return (
        getattr(exc, "status_code", None) in _RETRIABLE_STATUS
        or type(exc).__name__ in _RETRIABLE_NAMES
    )


class LLM:
    def __init__(self, provider: str | None = None, *, timeout: float = 180.0):
        self.provider = provider or os.getenv("BIDCHECK_PROVIDER", "deepseek")
        if self.provider not in PROVIDERS:
            raise ValueError(f"未知 provider: {self.provider}，可选 {PROVIDERS}")
        p = self.provider.upper()
        api_key = os.getenv(f"{p}_API_KEY") or ("ollama" if self.provider == "ollama" else None)
        if not api_key:
            raise RuntimeError(f"缺少 {p}_API_KEY，请在 .env 中填写")
        self.model = os.environ[f"{p}_MODEL"]
        self.client = OpenAI(
            api_key=api_key,
            base_url=os.environ[f"{p}_BASE_URL"],
            timeout=timeout,
        )

    def chat(
        self,
        messages: list[dict],
        *,
        json_mode: bool = False,
        temperature: float = 0.0,
        thinking: bool = False,
        max_tokens: int = 8192,
        max_retries: int = 3,
        **kwargs,
    ) -> LLMResult:
        """单次对话。默认关闭思考模式以保证提取忠实度与速度。"""
        req = dict(kwargs)
        req.setdefault("max_tokens", max_tokens)
        if json_mode and self.provider != "ollama":
            req["response_format"] = {"type": "json_object"}
        if self.provider in ("deepseek", "zhipu"):
            extra = dict(req.get("extra_body") or {})
            extra.setdefault("thinking", {"type": "enabled" if thinking else "disabled"})
            req["extra_body"] = extra

        t0 = time.perf_counter()
        resp = None
        for attempt in range(max_retries):
            try:
                resp = self.client.chat.completions.create(
                    model=self.model, messages=messages, temperature=temperature, **req
                )
                break
            except Exception as exc:
                if not _is_retriable(exc) or attempt == max_retries - 1:
                    raise
                time.sleep(2 ** (attempt + 1))

        assert resp is not None
        choice = resp.choices[0]
        usage = resp.usage
        res = LLMResult(
            text=choice.message.content or "",
            model=resp.model,
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
            latency_s=time.perf_counter() - t0,
            finish_reason=choice.finish_reason,
        )
        if res.truncated:
            print("⚠️ 模型输出因达到 max_tokens 上限被截断，JSON 可能不完整。", file=sys.stderr)
        return res


def _smoke_test(provider: str | None) -> None:
    llm = LLM(provider)
    print(f"provider={llm.provider} model={llm.model}")
    r = llm.chat(
        [
            {"role": "system", "content": "你是招投标合规助手。只输出 JSON。"},
            {
                "role": "user",
                "content": '条款："投标有效期不少于90日历天"。投标文件写"投标有效期60天"。'
                '输出 JSON：{"verdict": "满足|不满足|无法判断", "reason": "..."}',
            },
        ],
        json_mode=True,
    )
    print(json.dumps(parse_json_object(r.text), ensure_ascii=False, indent=2))
    print(f"tokens: {r.prompt_tokens}+{r.completion_tokens}  latency: {r.latency_s:.2f}s")


if __name__ == "__main__":
    _smoke_test(sys.argv[1] if len(sys.argv) > 1 else None)
