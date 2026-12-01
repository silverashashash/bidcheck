"""模型调用抽象层。

DeepSeek、智谱、Ollama 都提供 OpenAI 兼容接口，因此统一用 openai SDK，
换模型只需改 .env 或传入 provider 参数。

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


@dataclass
class LLMResult:
    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_s: float


class LLM:
    def __init__(self, provider: str | None = None):
        self.provider = provider or os.getenv("BIDCHECK_PROVIDER", "deepseek")
        if self.provider not in PROVIDERS:
            raise ValueError(f"未知 provider: {self.provider}，可选 {PROVIDERS}")
        p = self.provider.upper()
        api_key = os.getenv(f"{p}_API_KEY") or ("ollama" if self.provider == "ollama" else None)
        if not api_key:
            raise RuntimeError(f"缺少 {p}_API_KEY，请在 .env 中填写")
        self.model = os.environ[f"{p}_MODEL"]
        self.client = OpenAI(api_key=api_key, base_url=os.environ[f"{p}_BASE_URL"])

    def chat(
        self,
        messages: list[dict],
        *,
        json_mode: bool = False,
        temperature: float = 0.0,
        **kwargs,
    ) -> LLMResult:
        """单次对话。json_mode=True 时要求模型输出 JSON 对象（提示词里也需写明 JSON 格式）。"""
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        t0 = time.perf_counter()
        resp = self.client.chat.completions.create(
            model=self.model, messages=messages, temperature=temperature, **kwargs
        )
        usage = resp.usage
        return LLMResult(
            text=resp.choices[0].message.content or "",
            model=resp.model,
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
            latency_s=time.perf_counter() - t0,
        )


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
    print(json.dumps(json.loads(r.text), ensure_ascii=False, indent=2))
    print(f"tokens: {r.prompt_tokens}+{r.completion_tokens}  latency: {r.latency_s:.2f}s")


if __name__ == "__main__":
    _smoke_test(sys.argv[1] if len(sys.argv) > 1 else None)
