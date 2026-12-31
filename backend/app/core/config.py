import os

from dotenv import load_dotenv
from pydantic import BaseModel

load_dotenv()


class Settings(BaseModel):
    aws_region: str = os.getenv("AWS_REGION", "")
    aws_access_key_id: str = os.getenv("AWS_ACCESS_KEY_ID", "")
    aws_secret_access_key: str = os.getenv("AWS_SECRET_ACCESS_KEY", "")
    bedrock_kb_id: str = os.getenv("BEDROCK_KB_ID", "")
    s3_bucket_name: str = os.getenv("S3_BUCKET_NAME", "")
    # Earlier versions of replaced documents. Empty turns replacing off. Must not be a
    # bucket the Knowledge Base reads, or outdated text would be indexed.
    s3_versions_bucket_name: str = os.getenv("S3_VERSIONS_BUCKET_NAME", "")
    opensearch_endpoint: str = os.getenv("OPENSEARCH_ENDPOINT", "")
    cohere_api_key: str = os.getenv("COHERE_API_KEY", "")
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    # "openai" (default, existing behavior), "bedrock" (Converse API) or
    # "anthropic" (Claude API directly).
    llm_provider: str = os.getenv("LLM_PROVIDER", "openai").lower()
    # A second provider that takes over when a call to the first one fails.
    # Blank: no fallback. It also receives the question and document text.
    llm_fallback_provider: str = os.getenv("LLM_FALLBACK_PROVIDER", "").lower()
    # LLM tokens (input + output) each organization may use per calendar month,
    # counted in Redis. 0: no limit.
    tenant_monthly_token_budget: int = int(os.getenv("TENANT_MONTHLY_TOKEN_BUDGET", "0"))
    # Inference profile IDs (e.g. "us.anthropic.claude-sonnet-...") or model
    # IDs enabled in the account's Bedrock model access.
    bedrock_fast_model_id: str = os.getenv("BEDROCK_FAST_MODEL_ID", "")
    bedrock_answer_model_id: str = os.getenv("BEDROCK_ANSWER_MODEL_ID", "")
    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    # Required when the key isn't scoped to one workspace; the API rejects the
    # request without it.
    anthropic_workspace_id: str = os.getenv("ANTHROPIC_WORKSPACE_ID", "")
    anthropic_fast_model_id: str = os.getenv("ANTHROPIC_FAST_MODEL_ID", "claude-haiku-5-5")
    anthropic_answer_model_id: str = os.getenv("ANTHROPIC_ANSWER_MODEL_ID", "claude-opus-5-6")
    # Differs from the answer model on purpose: a model grading its own answers
    # tends to favor them.
    anthropic_judge_model_id: str = os.getenv("ANTHROPIC_JUDGE_MODEL_ID", "claude-sonnet-5-6")
    # "openai" (default, existing behavior) or "bedrock" (Titan Text Embeddings
    # v2). Switching changes the vector dimension, so it also switches to a
    # different OpenSearch index — documents must be re-ingested into it.
    embedding_provider: str = os.getenv("EMBEDDING_PROVIDER", "openai").lower()
    bedrock_embedding_model_id: str = os.getenv("BEDROCK_EMBEDDING_MODEL_ID", "amazon.titan-embed-text-v2:0")
    # Titan v2 supports 256, 512 or 1024.
    bedrock_embedding_dimension: int = int(os.getenv("BEDROCK_EMBEDDING_DIMENSION", "1024"))
    # "cohere" (default, existing behavior) or "bedrock" (Bedrock Rerank API).
    rerank_provider: str = os.getenv("RERANK_PROVIDER", "cohere").lower()
    # Bedrock Rerank is only offered in some regions, which may differ from
    # AWS_REGION — so it gets its own region and model.
    bedrock_rerank_region: str = os.getenv("BEDROCK_RERANK_REGION", "us-west-2")
    bedrock_rerank_model_id: str = os.getenv("BEDROCK_RERANK_MODEL_ID", "amazon.rerank-v1:0")
    # HyDE searches with an LLM-written guess at the answer instead of the
    # question. Off by default: on the eval set it lowered recall (0.96 vs 1.00)
    # and costs an extra LLM call per question.
    hyde_enabled: bool = os.getenv("HYDE_ENABLED", "false").lower() == "true"
    # Lets a small model ask for more searches when the first one didn't find
    # everything (app/services/agentic_search_service.py). Costs one extra LLM
    # call per question, and more calls and searches for the hard ones.
    agentic_search_enabled: bool = os.getenv("AGENTIC_SEARCH_ENABLED", "false").lower() == "true"
    bedrock_guardrail_id: str = os.getenv("BEDROCK_GUARDRAIL_ID", "")
    bedrock_guardrail_version: str = os.getenv("BEDROCK_GUARDRAIL_VERSION", "DRAFT")
    # "open" (default): an AWS error while screening lets the text through.
    # "closed": an AWS error blocks it — safer for regulated deployments, at
    # the cost of chat going down when Bedrock Guardrails is unreachable.
    guardrail_fail_mode: str = os.getenv("GUARDRAIL_FAIL_MODE", "open").lower()
    # When true the app refuses to start without BEDROCK_GUARDRAIL_ID.
    guardrail_required: bool = os.getenv("GUARDRAIL_REQUIRED", "false").lower() == "true"
    cognito_user_pool_id: str = os.getenv("COGNITO_USER_POOL_ID", "")
    cognito_app_client_id: str = os.getenv("COGNITO_APP_CLIENT_ID", "")
    cognito_app_client_secret: str = os.getenv("COGNITO_APP_CLIENT_SECRET", "")
    cognito_region: str = os.getenv("COGNITO_REGION", "") or os.getenv("AWS_REGION", "")
    cookie_secure: bool = os.getenv("COOKIE_SECURE", "true").lower() == "true"
    dynamodb_conversations_table: str = os.getenv("DYNAMODB_CONVERSATIONS_TABLE", "")
    dynamodb_messages_table: str = os.getenv("DYNAMODB_MESSAGES_TABLE", "")
    audit_log_table: str = os.getenv("DYNAMODB_AUDIT_LOG_TABLE", "")
    invites_table: str = os.getenv("DYNAMODB_INVITES_TABLE", "")
    # Reuses the same env vars LangChain's own tracing machinery already
    # reads directly from os.environ — the admin dashboard needs its own
    # read access to the same key to call the LangSmith API directly.
    langsmith_api_key: str = os.getenv("LANGCHAIN_API_KEY", "")
    langsmith_project: str = os.getenv("LANGCHAIN_PROJECT", "enterprise-rag-bedrock")
    # Logs the duration of each LangSmith request and database query (app/core/timing.py).
    log_timings: bool = os.getenv("LOG_TIMINGS", "false").lower() == "true"
    invite_signing_key: str = os.getenv("INVITE_SIGNING_KEY", "")
    ses_sender_email: str = os.getenv("SES_SENDER_EMAIL", "")
    frontend_base_url: str = os.getenv("FRONTEND_BASE_URL", "http://localhost:3000")
    # CORS allow-list for app/main.py — comma-separated so a deployed
    # frontend's real origin can be added via env var alone, no redeploy of
    # this service needed. frontend_base_url is folded in automatically so
    # it never has to be set twice.
    cors_allowed_origins: list[str] = list(
        {
            *[o.strip() for o in os.getenv("CORS_ALLOWED_ORIGINS", "").split(",") if o.strip()],
            "http://localhost:3000",
            "http://localhost:3001",
            os.getenv("FRONTEND_BASE_URL", "http://localhost:3000"),
        }
    )
    # Kill switch for app/services/error_watchdog_service.py — lets the
    # automatic retry-or-notify behavior be turned off via .env alone (e.g.
    # if it proves too costly/noisy in practice) without touching the
    # on-demand admin co-pilot, which is a separate code path.
    error_watchdog_enabled: bool = os.getenv("ERROR_WATCHDOG_ENABLED", "true").lower() == "true"
    # Share of live answers scored by an LLM judge (app/services/online_eval_service.py).
    # 0 turns it off; each scored answer costs one extra model call.
    online_eval_sample_rate: float = float(os.getenv("ONLINE_EVAL_SAMPLE_RATE", "0"))
    online_eval_max_per_day: int = int(os.getenv("ONLINE_EVAL_MAX_PER_DAY", "200"))
    # Blank uses LLM_PROVIDER. Another provider also receives the retrieved document text.
    online_eval_judge_provider: str = os.getenv("ONLINE_EVAL_JUDGE_PROVIDER", "").lower()
    # Blocking calls (AWS, rerank, query rewriting, database) this process can wait on
    # at once; more wait in line. scripts/load_test.py shows the effect.
    worker_threads: int = int(os.getenv("WORKER_THREADS", "120"))
    redis_url: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    redis_connect_timeout_seconds: float = float(os.getenv("REDIS_CONNECT_TIMEOUT_SECONDS", "1"))
    redis_socket_timeout_seconds: float = float(os.getenv("REDIS_SOCKET_TIMEOUT_SECONDS", "1"))
    rate_limit_enabled: bool = os.getenv("RATE_LIMIT_ENABLED", "false").lower() == "true"
    rate_limit_window_seconds: int = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60"))
    tenant_requests_per_window: int = int(os.getenv("TENANT_REQUESTS_PER_WINDOW", "300"))
    user_requests_per_window: int = int(os.getenv("USER_REQUESTS_PER_WINDOW", "60"))
    auth_ip_requests_per_window: int = int(os.getenv("AUTH_IP_REQUESTS_PER_WINDOW", "10"))
    trusted_proxy_cidrs: list[str] = [
        cidr.strip() for cidr in os.getenv("TRUSTED_PROXY_CIDRS", "").split(",") if cidr.strip()
    ]
    slack_signing_secret: str = os.getenv("SLACK_SIGNING_SECRET", "")
    teams_app_id: str = os.getenv("TEAMS_APP_ID", "")
    channel_identity_mappings_json: str = os.getenv("CHANNEL_IDENTITY_MAPPINGS_JSON", "{}")
    database_url: str = os.getenv(
        "DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/enterprise_rag"
    )
    conversation_store_backend: str = os.getenv("CONVERSATION_STORE_BACKEND", "dynamodb").lower()
    # Lets the chat draft support tickets that the user confirms. Needs DATABASE_URL
    # with the migrations applied (alembic upgrade head).
    tickets_enabled: bool = os.getenv("TICKETS_ENABLED", "false").lower() == "true"
    # Lets users connect AI tools to the documents they may read, with a personal token
    # (app/api/mcp.py). Those tools receive document text. Needs DATABASE_URL like tickets.
    mcp_enabled: bool = os.getenv("MCP_ENABLED", "false").lower() == "true"
    # Lets admins turn downvoted answers into test cases for scripts/run_eval.py.
    # Needs DATABASE_URL like tickets.
    feedback_cases_enabled: bool = os.getenv("FEEDBACK_CASES_ENABLED", "false").lower() == "true"
    # Copies run data from LangSmith to Postgres every few minutes, so the admin page opens fast.
    # Stores questions the documents had no answer to. Needs DATABASE_URL like tickets.
    run_history_enabled: bool = os.getenv("RUN_HISTORY_ENABLED", "false").lower() == "true"
    # Lets admins share documents with groups of members. Needs DATABASE_URL like tickets.
    # Turning it off again hides documents shared only with a group.
    groups_enabled: bool = os.getenv("GROUPS_ENABLED", "false").lower() == "true"
    # The JSON key of a Google service account. Lets admins keep a Drive folder's files as
    # documents. Needs DATABASE_URL and S3_VERSIONS_BUCKET_NAME; empty turns it off.
    google_service_account_json: str = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    drive_sync_interval_minutes: int = int(os.getenv("DRIVE_SYNC_INTERVAL_MINUTES", "15"))
    # Lets anyone try the app on sample documents without an account (app/services/demo_service.py).
    # Needs REDIS_URL, and the documents from scripts/seed_demo.py. Question limits are per 24 hours;
    # 0 turns a limit off.
    demo_enabled: bool = os.getenv("DEMO_ENABLED", "false").lower() == "true"
    demo_questions_per_visitor: int = int(os.getenv("DEMO_QUESTIONS_PER_VISITOR", "10"))
    demo_questions_per_ip: int = int(os.getenv("DEMO_QUESTIONS_PER_IP", "20"))
    demo_questions_per_day: int = int(os.getenv("DEMO_QUESTIONS_PER_DAY", "100"))
    demo_monthly_token_budget: int = int(os.getenv("DEMO_MONTHLY_TOKEN_BUDGET", "1000000"))
    semantic_cache_backend: str = os.getenv("SEMANTIC_CACHE_BACKEND", "memory").lower()


settings = Settings()
