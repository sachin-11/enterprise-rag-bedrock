"""Set before any test imports the app: settings are read once, at import."""

import os

# Not setdefault: a developer's .env must not send test runs to LangSmith.
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["LANGSMITH_TRACING"] = "false"
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("S3_BUCKET_NAME", "test-bucket")
os.environ.setdefault("BEDROCK_KB_ID", "test-kb")
os.environ.setdefault("OPENSEARCH_ENDPOINT", "https://example.us-east-1.aoss.amazonaws.com")
os.environ.setdefault("COHERE_API_KEY", "test-cohere-key")
