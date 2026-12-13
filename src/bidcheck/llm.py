"""模型调用抽象层（整合旧工程 bidding_common.py 的容错经验）。

OpenAI、Gemini、DeepSeek、智谱、Ollama 统一使用 openai SDK，
换模型只需改 .env 或传入 provider 参数。

包含：
- 默认关闭思考模式（忠实提取不臆造、避免占满 max_tokens）
- 限流 429 / 网关 5xx 指数退避重试
- 输出截断（finish_reason == "length"）显式告警
- parse_json_object：剥离 ```json 代码块与前后多余文字的防御性解析

用法:
    uv run python -m bidcheck.llm            # 测试默认 provider
    uv run python -m bidcheck.llm zhipu      # 测试指定 provider
    uv run python -m bidcheck.llm openai --list-models
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass

from dotenv import load_dotenv
from openai import APIError, OpenAI

load_dotenv()

PROVIDERS = ("deepseek", "zhipu", "ollama", "openai", "gemini")
USD_PRICED_PROVIDERS = ("openai", "gemini")
_PROVIDER_DEFAULTS = {
    "openai": ("gpt-6-luna", "https://api.openai.com/v1"),
    "gemini": ("gemini-3.1-flash-lite", "https://generativelanguage.googleapis.com/v1beta/openai/"),
}
_OPENAI_STANDARD_USD_PER_MILLION = {
    "gpt-6-luna": (0.10, 0.50),
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.4-mini-2026-03-17": (0.75, 4.50),
    "gpt-6.2-sol": (2.00, 10.00),
}
_GEMINI_STANDARD_USD_PER_MILLION = {
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
}
_RETRIABLE_STATUS = {429, 500, 502, 503, 504}
_RETRIABLE_NAMES = {"RateLimitError", "APIConnectionError", "InternalServerError"}


@dataclass
class ToolCallItem:
    id: str
    name: str
    arguments: str
    extra_content: dict | None = None


@dataclass
class LLMResult:
    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_s: float
    finish_reason: str | None = None
    tool_calls: list[ToolCallItem] | None = None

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


def estimate_openai_cost_usd(
    model: str, prompt_tokens: int, completion_tokens: int
) -> float | None:
    """按短上下文 Standard 未缓存价估算，未知型号无估算。"""
    rates = _OPENAI_STANDARD_USD_PER_MILLION.get(model)
    if rates is None:
        return None
    input_rate, output_rate = rates
    return (prompt_tokens * input_rate + completion_tokens * output_rate) / 1_000_000


def estimate_cost_usd(
    provider: str, model: str, prompt_tokens: int, completion_tokens: int
) -> float | None:
    """按纯文本 Standard 未缓存价估算。"""
    if provider == "openai":
        return estimate_openai_cost_usd(model, prompt_tokens, completion_tokens)
    if provider == "gemini":
        rates = _GEMINI_STANDARD_USD_PER_MILLION.get(model.removeprefix("models/"))
        if rates is not None:
            input_rate, output_rate = rates
            return (prompt_tokens * input_rate + completion_tokens * output_rate) / 1_000_000
    return None


def _safe_api_error(provider: str, exc: APIError) -> RuntimeError:
    status = getattr(exc, "status_code", None)
    detail = f"HTTP {status}, " if status is not None else ""
    label = {"openai": "OpenAI", "gemini": "Gemini"}.get(provider, provider)
    return RuntimeError(f"{label} API 调用失败（{detail}{type(exc).__name__}）")


class LLM:
    def __init__(self, provider: str | None = None, *, timeout: float = 180.0):
        self.provider = provider or os.getenv("BIDCHECK_PROVIDER", "deepseek")
        if self.provider not in PROVIDERS:
            raise ValueError(f"未知 provider: {self.provider}，可选 {PROVIDERS}")
        p = self.provider.upper()
        api_key = os.getenv(f"{p}_API_KEY") or ("ollama" if self.provider == "ollama" else None)
        if not api_key:
            raise RuntimeError(f"缺少 {p}_API_KEY，请在 .env 中填写")
        if self.provider in _PROVIDER_DEFAULTS:
            default_model, default_url = _PROVIDER_DEFAULTS[self.provider]
            self.model = os.getenv(f"{p}_MODEL") or default_model
            if self.provider == "gemini":
                self.model = self.model.removeprefix("models/")
            self.client = OpenAI(
                api_key=api_key,
                base_url=os.getenv(f"{p}_BASE_URL") or default_url,
                timeout=timeout,
                max_retries=0,  # 由 chat 的外层策略统一重试
            )
        else:
            self.model = os.environ[f"{p}_MODEL"]
            self.client = OpenAI(
                api_key=api_key,
                base_url=os.environ[f"{p}_BASE_URL"],
                timeout=timeout,
            )

    def list_models(self) -> list[str]:
        """查询当前凭据的模型目录，不发起推理请求。"""
        try:
            ids = (item.id for item in self.client.models.list())
            if self.provider == "gemini":
                return sorted({model_id.removeprefix("models/") for model_id in ids})
            return sorted(set(ids))
        except APIError as exc:
            raise _safe_api_error(self.provider, exc) from None

    def _openai_chat_options(self, req: dict, *, max_tokens: int, thinking: bool) -> None:
        req.setdefault("max_completion_tokens", max_tokens)
        req.setdefault("store", False)
        if self.model.startswith(("gpt-6.2-sol", "gpt-6.2-astra")):
            if req.get("tools"):
                raise ValueError("该 OpenAI 模型的 Agent 工具调用需要 Responses API，请选用 gpt-6-luna")
            req.setdefault("reasoning_effort", "low")
        elif self.model.startswith(("gpt-6-luna", "gpt-5.4-mini")):
            req.setdefault("reasoning_effort", "low" if thinking else "none")
        if (
            self.model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))
            and req.get("reasoning_effort") != "none"
        ):
            req.pop("temperature", None)
            req.pop("top_p", None)
            req.pop("logprobs", None)
            req.pop("top_logprobs", None)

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
        req = dict(kwargs, temperature=temperature)
        if self.provider == "openai":
            self._openai_chat_options(req, max_tokens=max_tokens, thinking=thinking)
        else:
            req.setdefault("max_tokens", max_tokens)
        if self.provider == "gemini" and self.model in (
            "gemini-3.1-flash-lite", "gemini-3.5-flash-lite"
        ):
            req.setdefault("reasoning_effort", "medium" if thinking else "minimal")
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
                    model=self.model, messages=messages, **req
                )
                break
            except Exception as exc:
                quota_exhausted = getattr(exc, "code", None) == "insufficient_quota"
                if not _is_retriable(exc) or attempt == max_retries - 1 or (
                    self.provider == "openai" and quota_exhausted
                ):
                    if self.provider in ("openai", "gemini") and isinstance(exc, APIError):
                        raise _safe_api_error(self.provider, exc) from None
                    raise
                time.sleep(2 ** (attempt + 1))

        assert resp is not None
        choice = resp.choices[0]
        usage = resp.usage
        raw_tcs = getattr(choice.message, "tool_calls", None) or []
        parsed_tcs = [
            ToolCallItem(
                id=tc.id,
                name=tc.function.name,
                arguments=tc.function.arguments or "{}",
                extra_content=getattr(tc, "extra_content", None),
            )
            for tc in raw_tcs
            if getattr(tc, "function", None) is not None
        ]
        res = LLMResult(
            text=choice.message.content or "",
            model=resp.model,
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
            latency_s=time.perf_counter() - t0,
            finish_reason=choice.finish_reason,
            tool_calls=parsed_tcs or None,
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
    parser = argparse.ArgumentParser(description="检查模型连通性")
    parser.add_argument("provider", nargs="?", choices=PROVIDERS)
    parser.add_argument("--list-models", action="store_true", help="只查询模型列表")
    args = parser.parse_args()
    if args.list_models:
        print("\n".join(LLM(args.provider).list_models()))
    else:
        _smoke_test(args.provider)
