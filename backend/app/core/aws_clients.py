from functools import lru_cache

import boto3
import botocore.session
from botocore.config import Config
from opensearchpy import AWSV4SignerAuth, OpenSearch, RequestsHttpConnection

from app.core.config import settings

# boto3 keeps 10 connections by default; the ACL recheck reads one object per document in parallel.
S3_MAX_CONNECTIONS = 32


@lru_cache
def get_boto3_session() -> boto3.Session:
    session = botocore.session.get_session()
    # A kept-open connection for every thread that can call AWS. The default is 10;
    # calls beyond it would each open, and then throw away, a new TLS connection.
    session.set_default_client_config(Config(max_pool_connections=settings.worker_threads))
    return boto3.Session(
        region_name=settings.aws_region,
        aws_access_key_id=settings.aws_access_key_id or None,
        aws_secret_access_key=settings.aws_secret_access_key or None,
        botocore_session=session,
    )


@lru_cache
def get_s3_client():
    return get_boto3_session().client("s3", config=Config(max_pool_connections=S3_MAX_CONNECTIONS))


@lru_cache
def get_s3_link_client():
    # For links a browser opens. They must name the bucket's own region: S3 can
    # answer the global address with a redirect, which breaks the signature.
    return get_boto3_session().client(
        "s3",
        endpoint_url=f"https://s3.{settings.aws_region}.amazonaws.com",
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )


@lru_cache
def get_bedrock_agent_client():
    return get_boto3_session().client("bedrock-agent")


@lru_cache
def get_bedrock_agent_runtime_client():
    return get_boto3_session().client("bedrock-agent-runtime")


@lru_cache
def get_bedrock_runtime_client():
    return get_boto3_session().client("bedrock-runtime")


@lru_cache
def get_bedrock_failover_client():
    # For chat when another LLM provider takes over on failure (see core/llm.py).
    return get_boto3_session().client(
        "bedrock-runtime",
        config=Config(connect_timeout=5, read_timeout=20, retries={"total_max_attempts": 1}),
    )


@lru_cache
def get_bedrock_rerank_client():
    # Separate from get_bedrock_agent_runtime_client: the Rerank API is only
    # available in some regions, which may not be the app's AWS_REGION.
    return get_boto3_session().client(
        "bedrock-agent-runtime",
        region_name=settings.bedrock_rerank_region or settings.aws_region,
        # Rerank has a fallback, so give up quickly rather than keep the user waiting.
        config=Config(connect_timeout=3, read_timeout=3, retries={"total_max_attempts": 1}),
    )


@lru_cache
def get_cognito_client():
    return get_boto3_session().client("cognito-idp")


@lru_cache
def get_dynamodb_resource():
    return get_boto3_session().resource("dynamodb")


@lru_cache
def get_ses_client():
    return get_boto3_session().client("sesv2")


@lru_cache
def get_opensearch_client() -> OpenSearch:
    credentials = get_boto3_session().get_credentials()
    # "aoss" signs requests for OpenSearch Serverless; use "es" instead if
    # OPENSEARCH_ENDPOINT points at a traditional managed OpenSearch domain.
    auth = AWSV4SignerAuth(credentials, settings.aws_region, "aoss")
    host = settings.opensearch_endpoint.replace("https://", "").replace("http://", "").rstrip("/")
    return OpenSearch(
        hosts=[{"host": host, "port": 443}],
        http_auth=auth,
        use_ssl=True,
        verify_certs=True,
        connection_class=RequestsHttpConnection,
    )
