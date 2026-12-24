"""Single place that decides which chat model backs every LLM call.

Callers ask for a model by *role* (rewrite, answer, copilot, ...) instead of a
vendor model ID, so switching OpenAI <-> Bedrock is one env var
(LLM_PROVIDER) and the two can be A/B compared with the same eval set.
"""

from __future__ import annotations

from typing import Literal, Optional

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage

from app.core.config import settings

# "judge" is used only by the offline evaluation.
LLMRole = Literal["fast", "answer", "judge"]

OPENAI_MODEL_IDS: dict[LLMRole, str] = {
    "fast": "gpt-5.4-mini",
    "answer": "gpt-5.4-mini",
    "judge": "gpt-5.4-mini",
}
# Current Claude models always think, and thinking counts against max_tokens.
# Without this room a short cap can be used up before any answer is written.
ANTHROPIC_THINKING_TOKENS = 8000


def _model_id(role: LLMRole, provider: str) -> str:
    if provider == "bedrock":
        return settings.bedrock_answer_model_id if role == "answer" else settings.bedrock_fast_model_id
    if provider == "anthropic":
        return {
            "fast": settings.anthropic_fast_model_id,
            "answer": settings.anthropic_answer_model_id,
            "judge": settings.anthropic_judge_model_id,
        }[role]
    return OPENAI_MODEL_IDS[role]


def get_chat_llm(
    role: LLMRole,
    *,
    temperature: float,
    max_tokens: Optional[int] = None,
    provider: Optional[str] = None,
) -> BaseChatModel:
    """Build a chat model for `role`. Callers are expected to cache the result.

    `provider` overrides LLM_PROVIDER — used by the eval script to keep its
    judge model fixed while the app under test switches providers.

    `temperature` is ignored for "anthropic": current Claude models reject
    sampling parameters.
    """
    provider = provider or settings.llm_provider
    if provider == "bedrock":
        from langchain_aws import ChatBedrockConverse

        from app.core.aws_clients import get_bedrock_runtime_client

        # Reuses the shared bedrock-runtime client so credentials, region and
        # connection pooling match the guardrail calls.
        return ChatBedrockConverse(
            client=get_bedrock_runtime_client(),
            model_id=_model_id(role, provider),
            region_name=settings.aws_region or None,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        workspace_id = settings.anthropic_workspace_id
        return ChatAnthropic(
            api_key=settings.anthropic_api_key,
            model=_model_id(role, provider),
            max_tokens=(max_tokens or 4096) + ANTHROPIC_THINKING_TOKENS,
            # Short rewrites, grounded Q&A and yes/no grading; higher effort
            # mostly adds latency and cost here. Sent as the raw API field because
            # the reasoning_effort argument needs a newer langchain-anthropic than
            # pyproject.toml resolves to.
            model_kwargs={"output_config": {"effort": "low"}},
            default_headers={"anthropic-workspace-id": workspace_id} if workspace_id else None,
        )

    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        api_key=settings.openai_api_key,
        model=_model_id(role, provider),
        temperature=temperature,
        max_tokens=max_tokens,
    )


def message_text(message: BaseMessage) -> str:
    """Plain text of a model response, whatever the provider's content shape.

    OpenAI returns a str; Bedrock Converse returns a list of content blocks
    ({"type": "text", "text": ...}, plus non-text blocks such as tool_use) that
    must not be str()-ified into the answer.
    """
    content = message.content
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
    return "".join(parts)
