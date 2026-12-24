import inspect

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.core import llm
from app.core.config import settings


def test_message_text_handles_plain_string():
    assert llm.message_text(AIMessage(content="hello")) == "hello"


def test_message_text_keeps_only_text_blocks_from_bedrock_converse():
    message = AIMessage(
        content=[
            {"type": "text", "text": "Answer "},
            {"type": "tool_use", "id": "t1", "name": "x", "input": {}},
            {"type": "text", "text": "[1]"},
        ]
    )
    assert llm.message_text(message) == "Answer [1]"


def test_get_chat_llm_builds_bedrock_converse(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "bedrock")
    monkeypatch.setattr(settings, "bedrock_answer_model_id", "test.answer-model")
    monkeypatch.setattr(settings, "aws_region", "us-east-1")
    monkeypatch.setattr(
        "app.core.aws_clients.get_bedrock_runtime_client", lambda: _FakeClient()
    )

    model = llm.get_chat_llm("answer", temperature=0.2, max_tokens=100)

    assert type(model).__name__ == "ChatBedrockConverse"
    assert model.model_id == "test.answer-model"
    assert model.max_tokens == 100


class _FakeClient:
    meta = type("Meta", (), {"region_name": "us-east-1"})()


def test_get_chat_llm_provider_override_beats_setting(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "bedrock")
    monkeypatch.setattr(settings, "openai_api_key", "test-key")

    model = llm.get_chat_llm("fast", temperature=0.0, provider="openai")

    assert type(model).__name__ == "ChatOpenAI"


def test_get_chat_llm_builds_anthropic_without_sampling_parameters(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(settings, "anthropic_workspace_id", "wrkspc_test")

    model = llm.get_chat_llm("answer", temperature=0.2, max_tokens=1024, provider="anthropic")
    judge = llm.get_chat_llm("judge", temperature=0.0, provider="anthropic")

    assert type(model).__name__ == "ChatAnthropic"
    assert model.temperature is None
    assert model.max_tokens > 1024 + 4000  # room for thinking
    assert model.default_headers == {"anthropic-workspace-id": "wrkspc_test"}
    assert model.model != judge.model


@pytest.mark.parametrize("stream", [False, True])
def test_anthropic_request_uses_only_arguments_the_sdk_accepts(monkeypatch, stream):
    from anthropic.resources.messages import Messages

    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    model = llm.get_chat_llm("answer", temperature=0.2, max_tokens=1024, provider="anthropic")

    payload = model._get_request_payload([HumanMessage("hi")], **({"stream": True} if stream else {}))

    assert payload["output_config"] == {"effort": "low"}
    assert not payload.keys() & {"temperature", "top_p", "top_k"}
    # The SDK raises TypeError on an unknown argument, before sending anything.
    assert payload.keys() <= inspect.signature(Messages.create).parameters.keys()
