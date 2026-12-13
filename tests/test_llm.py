"""模型供应商配置与请求协议回归测试。"""

import json
from types import SimpleNamespace

import pytest
from openai import AuthenticationError
from openai.types.chat import ChatCompletion

from bidcheck.llm import LLM

_MESSAGES = [{"role": "user", "content": "输出 JSON 对象"}]


@pytest.mark.parametrize(
    ("selected_model", "expected_model", "effort", "sends_temperature"),
    [
        (None, "gpt-6-luna", "none", True),
        ("gpt-6.2-sol", "gpt-6.2-sol", "low", False),
    ],
)
def test_openai_chat_uses_model_compatible_request(
    monkeypatch, selected_model, expected_model, effort, sends_temperature
):
    monkeypatch.setenv("BIDCHECK_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "test-credential")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    if selected_model:
        monkeypatch.setenv("OPENAI_MODEL", selected_model)
    llm = LLM()
    request = {}

    def respond(**kwargs):
        request.update(kwargs)
        return ChatCompletion.model_validate(
            {
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": expected_model,
                "choices": [{
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": '{"requirements":[]}'},
                }],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }
        )

    monkeypatch.setattr(llm.client.chat.completions, "create", respond)
    result = llm.chat(_MESSAGES, json_mode=True, max_tokens=123)

    assert str(llm.client.base_url) == "https://api.openai.com/v1/"
    assert request["model"] == expected_model
    assert request["max_completion_tokens"] == 123
    assert request["response_format"] == {"type": "json_object"}
    assert request["reasoning_effort"] == effort
    assert request["store"] is False
    assert ("temperature" in request) is sends_temperature
    assert "max_tokens" not in request and "extra_body" not in request
    assert json.loads(result.text) == {"requirements": []}
    assert (result.prompt_tokens, result.completion_tokens) == (10, 5)


def test_explicit_zhipu_preserves_existing_request(monkeypatch):
    monkeypatch.setenv("BIDCHECK_PROVIDER", "openai")
    monkeypatch.setenv("ZHIPU_API_KEY", "test-zhipu")
    monkeypatch.setenv("ZHIPU_BASE_URL", "https://open.bigmodel.cn/api/paas/v4/")
    monkeypatch.setenv("ZHIPU_MODEL", "glm-4-flash")
    llm = LLM("zhipu")
    request = {}

    def respond(**kwargs):
        request.update(kwargs)
        return ChatCompletion.model_validate(
            {
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": "glm-4-flash",
                "choices": [{
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "{}"},
                }],
            }
        )

    monkeypatch.setattr(llm.client.chat.completions, "create", respond)
    llm.chat(_MESSAGES, json_mode=True, max_tokens=123)
    assert request["model"] == "glm-4-flash"
    assert request["max_tokens"] == 123
    assert request["temperature"] == 0
    assert request["response_format"] == {"type": "json_object"}
    assert request["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "max_completion_tokens" not in request


def test_openai_agent_requires_tool_compatible_model(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-credential")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-6.2-sol")

    with pytest.raises(ValueError, match="gpt-6-luna"):
        LLM("openai").chat(_MESSAGES, tools=[{"type": "function"}])


def test_openai_auth_failure_omits_api_response_body(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-credential")
    llm = LLM("openai")

    def reject(**kwargs):
        response = SimpleNamespace(
            request=SimpleNamespace(headers={}),
            history=[],
            next_request=None,
            status_code=401,
            headers={},
        )
        raise AuthenticationError(
            "upstream echoed test-credential", response=response, body=None
        )

    monkeypatch.setattr(llm.client.chat.completions, "create", reject)
    with pytest.raises(RuntimeError, match="AuthenticationError") as error:
        llm.chat(_MESSAGES)
    assert "test-credential" not in str(error.value)


def test_openai_model_listing_returns_only_sorted_ids(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-credential")
    llm = LLM("openai")
    models = [SimpleNamespace(id=x) for x in ["gpt-6.2-sol", "gpt-6-luna", "gpt-6-luna"]]
    monkeypatch.setattr(llm.client.models, "list", lambda: iter(models))
    assert llm.list_models() == ["gpt-6-luna", "gpt-6.2-sol"]


def test_openai_price_uses_model_and_returns_no_estimate_for_unknown_model():
    from bidcheck.llm import estimate_openai_cost_usd

    assert estimate_openai_cost_usd("gpt-6-luna", 1000, 2000) == pytest.approx(0.0011)
    assert estimate_openai_cost_usd("gpt-6.2-sol", 1000, 2000) == pytest.approx(0.022)
    assert estimate_openai_cost_usd("other-model", 1000, 2000) is None


@pytest.mark.parametrize("selected_model", [None, "gemini-3.5-flash-lite"])
def test_gemini_uses_compatible_json_request(monkeypatch, selected_model):
    monkeypatch.setenv("BIDCHECK_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-google")
    monkeypatch.delenv("GEMINI_BASE_URL", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    if selected_model:
        monkeypatch.setenv("GEMINI_MODEL", selected_model)
    model = selected_model or "gemini-3.1-flash-lite"
    llm = LLM()
    params = {}

    def respond(**kwargs):
        params.update(kwargs)
        return ChatCompletion.model_validate(
            {
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": model,
                "choices": [{
                    "index": 0,
                    "finish_reason": "length",
                    "message": {"role": "assistant", "content": '{"requirements":[]}'},
                }],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }
        )

    monkeypatch.setattr(llm.client.chat.completions, "create", respond)
    result = llm.chat(_MESSAGES, json_mode=True, max_tokens=123)

    assert str(llm.client.base_url) == "https://generativelanguage.googleapis.com/v1beta/openai/"
    assert params["model"] == model
    assert params["response_format"] == {"type": "json_object"}
    assert params["reasoning_effort"] == "minimal"
    assert params["max_tokens"] == 123
    assert "store" not in params and "extra_body" not in params
    assert (result.prompt_tokens, result.completion_tokens) == (10, 5)
    assert result.truncated


def test_gemini_model_directory_returns_usable_model_ids(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-google")
    llm = LLM("gemini")
    models = [SimpleNamespace(id=x) for x in (
        "models/gemini-3.5-flash-lite", "models/gemini-3.1-flash-lite", "gemini-3.5-flash-lite"
    )]
    monkeypatch.setattr(llm.client.models, "list", lambda: iter(models))
    assert llm.list_models() == ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]


def test_gemini_price_uses_its_own_text_rates():
    from bidcheck.llm import estimate_cost_usd

    assert estimate_cost_usd("gemini", "gemini-3.1-flash-lite", 1000, 2000) == pytest.approx(
        0.00325
    )
    assert estimate_cost_usd("gemini", "gemini-3.5-flash-lite", 1000, 2000) == pytest.approx(
        0.0053
    )
    assert estimate_cost_usd("gemini", "future-model", 1000, 2000) is None


def test_gemini_auth_failure_omits_api_response_body(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-google")
    llm = LLM("gemini")

    def reject(**kwargs):
        response = SimpleNamespace(
            request=SimpleNamespace(headers={}),
            history=[],
            next_request=None,
            status_code=401,
            headers={},
        )
        raise AuthenticationError("upstream echoed test-google", response=response, body=None)

    monkeypatch.setattr(llm.client.chat.completions, "create", reject)
    with pytest.raises(RuntimeError, match="Gemini.*401") as error:
        llm.chat(_MESSAGES)
    assert "test-google" not in str(error.value)
