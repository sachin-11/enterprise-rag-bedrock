"""Single place that decides which chat model backs every LLM call.

Callers ask for a model by *role* (rewrite, answer, copilot, ...) instead of a
vendor model ID, so switching OpenAI <-> Bedrock is one env var
(LLM_PROVIDER) and the two can be A/B compared with the same eval set.
"""

from __future__ import annotations

import logging
from typing import Literal, Optional

import anthropic
import openai
from botocore.exceptions import BotoCoreError, ClientError
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import LLMResult
from langchain_core.runnables import Runnable

from app.core.config import settings
from app.services.budget_service import record_tokens

logger = logging.getLogger(__name__)

PROVIDERS = ("openai", "bedrock", "anthropic")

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


# With a fallback configured, the main provider gets one try of this many seconds
# (while streaming: this long without new text). The fallback is the retry. The
# SDK defaults are 10 minutes and two retries, all while the user waits.
FAILOVER_TIMEOUT_SECONDS = 20

# Not here: a request the provider rejects as invalid (400, 422). The other
# provider gets the same input, so the bug should surface instead. Bedrock
# reports every error as ClientError, so for it the two can't be told apart.
_FAILOVER_ERRORS = (
    openai.APIConnectionError,  # includes timeouts
    openai.RateLimitError,  # includes "out of credit"
    openai.InternalServerError,
    openai.AuthenticationError,
    openai.PermissionDeniedError,
    openai.NotFoundError,  # a retired model
    anthropic.APIConnectionError,
    anthropic.RateLimitError,
    anthropic.InternalServerError,
    anthropic.AuthenticationError,
    anthropic.PermissionDeniedError,
    anthropic.NotFoundError,
    ClientError,
    BotoCoreError,
)


class _UsageHandler(BaseCallbackHandler):
    """Counts each call's tokens for the budget, and logs failures a fallback would hide."""

    def __init__(self, provider: str) -> None:
        self._provider = provider

    def on_llm_end(self, response: LLMResult, **kwargs) -> None:
        for generations in response.generations:
            for generation in generations:
                usage = getattr(getattr(generation, "message", None), "usage_metadata", None)
                if usage:
                    record_tokens(usage["total_tokens"])

    def on_llm_error(self, error: BaseException, **kwargs) -> None:
        if isinstance(error, _FAILOVER_ERRORS):
            logger.warning("LLM call to %s failed: %s", self._provider, error)


def get_chat_llm(
    role: LLMRole,
    *,
    temperature: float,
    max_tokens: Optional[int] = None,
    provider: Optional[str] = None,
) -> Runnable:
    """Build a chat model for `role`. Callers are expected to cache the result.

    With LLM_FALLBACK_PROVIDER set, a call that fails on the main provider is
    repeated on that one. A streamed answer switches only before its first
    chunk: after that, a failure ends the answer rather than mixing two.

    `provider` overrides LLM_PROVIDER, without a fallback — used by the eval
    script to keep its judge model fixed while the app under test switches
    providers. The judge role never falls back either, because scores from two
    judges can't be compared.

    `temperature` is ignored for "anthropic": current Claude models reject
    sampling parameters.
    """
    fallback = settings.llm_fallback_provider if provider is None and role != "judge" else ""
    provider = provider or settings.llm_provider
    model = _build_model(role, provider, temperature, max_tokens, fail_fast=bool(fallback))
    if not fallback:
        return model
    return model.with_fallbacks(
        [_build_model(role, fallback, temperature, max_tokens, fail_fast=False)],
        exceptions_to_handle=_FAILOVER_ERRORS,
    )


def check_fallback_settings() -> None:
    """Called at startup: a typo should not wait for an outage to be noticed."""
    fallback = settings.llm_fallback_provider
    if not fallback:
        return
    if fallback not in PROVIDERS or fallback == settings.llm_provider:
        raise RuntimeError(f"LLM_FALLBACK_PROVIDER must be another one of {', '.join(PROVIDERS)}.")
    is_configured = {
        "openai": settings.openai_api_key,
        "anthropic": settings.anthropic_api_key,
        "bedrock": settings.bedrock_fast_model_id and settings.bedrock_answer_model_id,
    }[fallback]
    if not is_configured:
        raise RuntimeError(f"LLM_FALLBACK_PROVIDER is {fallback}, but its API key or model IDs are not set.")


def _build_model(
    role: LLMRole, provider: str, temperature: float, max_tokens: Optional[int], *, fail_fast: bool
) -> BaseChatModel:
    callbacks = [_UsageHandler(provider)]
    limits = {"timeout": FAILOVER_TIMEOUT_SECONDS, "max_retries": 0} if fail_fast else {}
    if provider == "bedrock":
        from langchain_aws import ChatBedrockConverse

        from app.core.aws_clients import get_bedrock_failover_client, get_bedrock_runtime_client

        # Reuses the shared bedrock-runtime client so credentials, region and
        # connection pooling match the guardrail calls.
        return ChatBedrockConverse(
            client=get_bedrock_failover_client() if fail_fast else get_bedrock_runtime_client(),
            model_id=_model_id(role, provider),
            region_name=settings.aws_region or None,
            temperature=temperature,
            max_tokens=max_tokens,
            callbacks=callbacks,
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
            callbacks=callbacks,
            **limits,
        )

    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        api_key=settings.openai_api_key,
        model=_model_id(role, provider),
        temperature=temperature,
        max_tokens=max_tokens,
        stream_usage=True,  # without it a streamed answer reports no tokens
        callbacks=callbacks,
        **limits,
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
