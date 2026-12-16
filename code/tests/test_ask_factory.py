"""Tests for build_ask_dependencies, using test settings and fake session factories.

No boto3 session or Claude API client is created, so no AWS or LLM service is called.
"""
from types import SimpleNamespace  # a plain object whose attributes are set by keyword

import pytest

from adapters import AnthropicLlmClient, AthenaQueryRunner, BedrockLlmClient, S3QueryHistoryStore
from ask_factory import build_ask_dependencies


class FakeSessions:
    """Stands in for boto3.Session and records each session and client it hands out."""

    def __init__(self):
        self.created = []  # one (profile_name, service_name, region_name) tuple per client
        self.list_calls = []  # kwargs of each S3 list_objects_v2 call

    def list_objects_v2(self, **kwargs):
        """One done-marker, so the lake holds 2025Q1."""
        self.list_calls.append(kwargs)
        return {"Contents": [{"Key": "_manifests/drivestats/2025Q1.json"}]}

    def __call__(self, profile_name=None):
        sessions = self

        class FakeSession:
            def client(self, service_name, region_name=None):
                sessions.created.append((profile_name, service_name, region_name))
                return SimpleNamespace(profile_name=profile_name, service_name=service_name,
                                       list_objects_v2=sessions.list_objects_v2)

        return FakeSession()


def make_settings(sql_dir, smart_csv, **changes):
    """Settings as read_ask_settings() returns them, with test values."""
    settings = {
        "ask_aws_profile": "test-profile",
        "ask_workgroup": "test_workgroup",
        "athena_price_per_tb": 5.0,
        "ask_max_rows": 50,
        "ask_prefix": "asks/drivestats/",
        "bucket": "test-bucket",
        "llm_provider": "anthropic",
        "model_id": "test-model",
        "model_id_setting": "ANTHROPIC_MODEL_ID",
        "bedrock_region": None,
        "sql_dir": sql_dir,
        "smart_csv": smart_csv,
        "manifest_prefix": "_manifests/drivestats/",
        "llm_input_price_per_mtok": 0.10,
        "llm_output_price_per_mtok": 0.50,
    }
    settings.update(changes)
    return settings


def build(settings, sessions=None):
    return build_ask_dependencies(settings, make_session=sessions or FakeSessions(),
                                  make_anthropic=lambda: SimpleNamespace(service_name="anthropic"))


def test_returns_an_anthropic_client_for_anthropic(sql_dir, smart_csv):
    query_runner, llm_client, history_store, schema_context, max_result_rows = build(
        make_settings(sql_dir, smart_csv))

    assert isinstance(llm_client, AnthropicLlmClient)
    assert llm_client.model_id == "test-model"


def test_returns_a_bedrock_client_for_bedrock(sql_dir, smart_csv):
    settings = make_settings(sql_dir, smart_csv, llm_provider="bedrock", model_id_setting="BEDROCK_MODEL_ID")

    llm_client = build(settings)[1]

    assert isinstance(llm_client, BedrockLlmClient)


def test_athena_and_s3_run_as_the_app_role(sql_dir, smart_csv):
    sessions = FakeSessions()
    query_runner, llm_client, history_store, schema_context, max_result_rows = build(
        make_settings(sql_dir, smart_csv), sessions)

    assert ("test-profile", "athena", None) in sessions.created
    assert ("test-profile", "s3", None) in sessions.created
    assert query_runner.athena_client.profile_name == "test-profile"
    assert history_store.s3_client.profile_name == "test-profile"


def test_bedrock_uses_the_default_credentials(sql_dir, smart_csv):
    # The role may only use Athena, Glue and S3, so Bedrock is called with your own credentials.
    sessions = FakeSessions()
    settings = make_settings(sql_dir, smart_csv, llm_provider="bedrock", model_id_setting="BEDROCK_MODEL_ID",
                             bedrock_region="test-region")

    build(settings, sessions)

    assert (None, "bedrock-runtime", "test-region") in sessions.created


def test_passes_the_settings_to_the_adapters(sql_dir, smart_csv):
    query_runner, llm_client, history_store, schema_context, max_result_rows = build(
        make_settings(sql_dir, smart_csv, ask_max_rows=20))

    assert isinstance(query_runner, AthenaQueryRunner)
    assert query_runner.workgroup_name == "test_workgroup"
    assert query_runner.price_usd_per_tb == 5.0
    assert isinstance(history_store, S3QueryHistoryStore)
    assert history_store.bucket_name == "test-bucket"
    assert history_store.history_prefix == "asks/drivestats/"
    assert max_result_rows == 20


@pytest.mark.parametrize("provider", ["anthropic", "bedrock"])
def test_llm_client_gets_the_llm_prices(sql_dir, smart_csv, provider):
    llm_client = build(make_settings(sql_dir, smart_csv, llm_provider=provider))[1]

    assert llm_client.input_price_per_mtok == 0.10
    assert llm_client.output_price_per_mtok == 0.50


def test_builds_the_schema_context(sql_dir, smart_csv):
    schema_context = build(make_settings(sql_dir, smart_csv))[3]

    assert "db_smart_logs.drivestats" in schema_context
    assert "test-bucket" not in schema_context


def test_schema_context_lists_the_quarters_with_a_done_marker(sql_dir, smart_csv):
    sessions = FakeSessions()

    schema_context = build(make_settings(sql_dir, smart_csv), sessions)[3]

    assert "2025Q1: year 2025, months 1 to 3" in schema_context
    assert sessions.list_calls == [{"Bucket": "test-bucket", "Prefix": "_manifests/drivestats/"}]


def test_done_markers_are_listed_with_the_default_credentials(sql_dir, smart_csv):
    # The role may only list curated/ and athena_results/, so the done-markers are listed
    # with your own credentials, as the report page does.
    sessions = FakeSessions()

    build(make_settings(sql_dir, smart_csv), sessions)

    assert (None, "s3", None) in sessions.created


def test_refuses_to_start_without_the_app_role_profile(sql_dir, smart_csv):
    sessions = FakeSessions()

    with pytest.raises(ValueError, match="ASK_AWS_PROFILE"):
        build(make_settings(sql_dir, smart_csv, ask_aws_profile=""), sessions)

    assert sessions.created == []  # no client was made, so no query can run as your own IAM user


@pytest.mark.parametrize("key, setting_name", [
    ("ask_workgroup", "ASK_WORKGROUP"),
    ("athena_price_per_tb", "ATHENA_PRICE_PER_TB"),
    ("model_id", "ANTHROPIC_MODEL_ID"),
    ("bucket", "DRIVE_BUCKET"),
])
def test_refuses_to_start_without_a_required_setting(sql_dir, smart_csv, key, setting_name):
    sessions = FakeSessions()

    with pytest.raises(ValueError, match=setting_name):
        build(make_settings(sql_dir, smart_csv, **{key: None}), sessions)

    assert sessions.created == []
