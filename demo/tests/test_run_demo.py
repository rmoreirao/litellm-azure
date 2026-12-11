"""Unit tests for demo/run_demo.py using httpx.MockTransport (no live endpoints)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

import httpx
import pytest

DEMO_DIR = Path(__file__).resolve().parents[1]
if str(DEMO_DIR) not in sys.path:
    sys.path.insert(0, str(DEMO_DIR))

import run_demo  # noqa: E402


SAMPLE_ENV: dict[str, str] = {
    "LITELLM_URL": "https://litellm-demo.example.azurecontainerapps.io",
    "OPEN_WEBUI_URL": "https://webui-demo.example.azurecontainerapps.io",
    "LITELLM_MASTER_KEY": "sk-master-demo",
    "ENG_KEY": "sk-eng-demo",
    "MKT_KEY": "sk-mkt-demo",
    "SANDBOX_KEY": "sk-sandbox-demo",
    "FOUNDRY_GW_KEY": "sk-foundry-gw-demo",
    "WEBUI_KEY": "sk-webui-demo",
    "FOUNDRY_PROJECT_ENDPOINT": "https://foundry-demo.services.ai.azure.com/api/projects/demo-proj",
    "FOUNDRY_ACCOUNT_NAME": "foundry-demo",
    "FOUNDRY_PROJECT_NAME": "demo-proj",
    "FOUNDRY_GATEWAY_CONNECTION_NAME": "litellm-gateway",
    "FOUNDRY_AGENT_NAME": "foundry-demo-agent",
    "APPLICATIONINSIGHTS_NAME": "appi-litellm-demo",
}


def _write_env_file(path: Path, values: dict[str, str]) -> Path:
    lines = ["# Generated demo environment", ""]
    for key, val in values.items():
        lines.append(f'{key}="{val}"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _make_full_mock_client(
    *,
    cache_hit_on_second: bool = True,
    block_mkt_open_model: bool = True,
    sandbox_rpm_limit_after: int = 2,
    block_jailbreak: bool = True,
    mask_pii: bool = True,
    mkt_leak_refund: bool = False,
    a2a_status: int = 200,
    webui_health_status: int = 200,
) -> httpx.Client:
    """Create an httpx.Client backed by MockTransport simulating all 12 scenarios."""
    state = {
        "cache_calls": 0,
        "sandbox_calls": 0,
        "resilient_calls": 0,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        path = request.url.path
        auth = request.headers.get("authorization", "")
        token = auth.removeprefix("Bearer ").strip()

        # Open WebUI health
        if url.startswith(SAMPLE_ENV["OPEN_WEBUI_URL"]):
            if path == "/health":
                return httpx.Response(webui_health_status, json={"status": webui_health_status == 200})
            return httpx.Response(404)

        # LiteLLM health / UI / metadata
        if path == "/health/readiness":
            return httpx.Response(200, json={"status": "connected"})

        if path == "/ui":
            return httpx.Response(200, text="<html><body>LiteLLM Admin UI</body></html>")

        if path == "/model/info":
            if token != SAMPLE_ENV["LITELLM_MASTER_KEY"]:
                return httpx.Response(401, json={"error": "master key required"})
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"model_name": "demo-chat"},
                        {"model_name": "foundry-open-model"},
                        {"model_name": "demo-embeddings"},
                        {"model_name": "demo-resilient"},
                        {"model_name": "foundry-demo-agent"},
                    ]
                },
            )

        if path == "/key/info":
            if token == SAMPLE_ENV["SANDBOX_KEY"]:
                return httpx.Response(
                    200,
                    json={"info": {"max_budget": 0.01, "rpm_limit": 2, "spend": 0.001}},
                )
            return httpx.Response(200, json={"info": {}})

        if path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {"id": "demo-chat", "object": "model"},
                        {"id": "foundry-open-model", "object": "model"},
                        {"id": "demo-embeddings", "object": "model"},
                        {"id": "demo-resilient", "object": "model"},
                        {"id": "foundry-demo-agent", "object": "model"},
                    ],
                },
            )

        if path == "/v1/embeddings":
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [{"index": 0, "embedding": [0.01, -0.02, 0.03, 0.04]}],
                },
            )

        if path == "/v1/chat/completions":
            body: dict[str, Any] = json.loads(request.content.decode("utf-8"))
            model = body.get("model", "")
            guardrails = body.get("guardrails") or []
            user_content = body.get("messages", [{}])[0].get("content", "")

            # Scenario 4: MKT_KEY ACL block on foundry-open-model
            if token == SAMPLE_ENV["MKT_KEY"] and model == "foundry-open-model":
                if block_mkt_open_model:
                    return httpx.Response(
                        403,
                        json={"error": {"message": "Key not allowed to access model foundry-open-model"}},
                    )

            # Scenario 4: SANDBOX_KEY RPM 429 burst
            if token == SAMPLE_ENV["SANDBOX_KEY"]:
                state["sandbox_calls"] += 1
                if sandbox_rpm_limit_after > 0 and state["sandbox_calls"] > sandbox_rpm_limit_after:
                    return httpx.Response(
                        429,
                        json={"error": {"message": "RateLimitError: rpm_limit exceeded"}},
                    )

            # Scenario 6: Azure Content Safety guardrails
            if "azure-prompt-shield" in guardrails:
                if block_jailbreak:
                    return httpx.Response(
                        400,
                        json={"error": {"message": "Blocked by azure-prompt-shield: jailbreak detected"}},
                    )
                return httpx.Response(
                    200,
                    json={
                        "id": "chatcmpl-jb",
                        "model": model,
                        "choices": [{"message": {"role": "assistant", "content": "Unblocked reply"}}],
                    },
                )

            if "azure-text-moderation" in guardrails:
                return httpx.Response(
                    200,
                    json={
                        "id": "chatcmpl-safe",
                        "model": model,
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "ACA offers serverless scaling and managed OTel telemetry.",
                                }
                            }
                        ],
                    },
                )

            # Scenario 7: Presidio PII masking
            if "presidio-pii" in guardrails:
                content = (
                    "Customer <PERSON>, email <EMAIL_ADDRESS>, phone <PHONE_NUMBER>, SSN <US_SSN>."
                    if mask_pii
                    else "Customer Jane Doe, email jane.doe@contoso.com, phone 555-867-5309, SSN 123-45-6789."
                )
                return httpx.Response(
                    200,
                    json={
                        "id": "chatcmpl-pii",
                        "model": model,
                        "choices": [{"message": {"role": "assistant", "content": content}}],
                    },
                )

            # Scenario 3: In-memory cache probe
            if "[cache-probe:" in user_content:
                state["cache_calls"] += 1
                is_hit = state["cache_calls"] >= 2 and cache_hit_on_second
                resp_headers = {"x-litellm-cache-hit": "true" if is_hit else "false"}
                return httpx.Response(
                    200,
                    headers=resp_headers,
                    json={
                        "id": "chatcmpl-cache",
                        "model": "demo-chat",
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "Idempotency means repeated identical requests produce the same state.",
                                }
                            }
                        ],
                    },
                )

            # Scenario 2: Fallback resilience
            if model == "demo-resilient":
                state["resilient_calls"] += 1
                return httpx.Response(
                    200,
                    json={
                        "id": f"chatcmpl-resilient-{state['resilient_calls']}",
                        "model": "demo-chat",
                        "choices": [
                            {"message": {"role": "assistant", "content": "Router fallback to demo-chat succeeded."}}
                        ],
                    },
                )

            # Scenario 1: foundry-open-model (test DeepSeek-R1 reasoning_content compatibility)
            if model == "foundry-open-model":
                return httpx.Response(
                    200,
                    json={
                        "id": "chatcmpl-open",
                        "model": "foundry-open-model",
                        "choices": [
                            {"message": {"role": "assistant", "content": None, "reasoning_content": "17 * 23 = 391"}}
                        ],
                    },
                )

            # Default demo-chat completion (Scenarios 1, 4a, 8, 12)
            return httpx.Response(
                200,
                headers={"x-litellm-call-id": "call-otel-12345"},
                json={
                    "id": "chatcmpl-demo",
                    "model": model or "demo-chat",
                    "choices": [
                        {"message": {"role": "assistant", "content": "Hello from LiteLLM + Foundry!"}}
                    ],
                },
            )

        # Scenario 9: MCP Gateway
        if path == "/v1/mcp/server":
            return httpx.Response(
                200,
                json=[{"server_name": "demo_tools", "alias": "demo_tools", "transport": "http"}],
            )

        if path == "/mcp":
            rpc = json.loads(request.content.decode("utf-8"))
            method = rpc.get("method")
            rpc_id = rpc.get("id", 1)

            if method == "tools/list":
                if token == SAMPLE_ENV["ENG_KEY"]:
                    tools = [
                        {"name": "demo_tools-lookup_order"},
                        {"name": "demo_tools-get_product_catalog"},
                        {"name": "demo_tools-calculate_discount"},
                        {"name": "demo_tools-issue_refund"},
                    ]
                else:
                    tools = [
                        {"name": "demo_tools-lookup_order"},
                        {"name": "demo_tools-get_product_catalog"},
                        {"name": "demo_tools-calculate_discount"},
                    ]
                    if mkt_leak_refund:
                        tools.append({"name": "demo_tools-issue_refund"})
                return httpx.Response(
                    200,
                    json={"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": tools}},
                )

            if method == "tools/call":
                tool_name = rpc.get("params", {}).get("name", "")
                if token == SAMPLE_ENV["MKT_KEY"] and "issue_refund" in tool_name:
                    if not mkt_leak_refund:
                        return httpx.Response(
                            403,
                            json={
                                "jsonrpc": "2.0",
                                "id": rpc_id,
                                "error": {"code": -32001, "message": "Tool issue_refund forbidden for key"},
                            },
                        )
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "result": {
                            "isError": False,
                            "content": [{"type": "text", "text": '{"order_id":"ORD-1001","status":"shipped"}'}],
                        },
                    },
                )

        # Scenario 10: Foundry Agent Responses API + A2A Gateway
        if path == "/v1/responses":
            return httpx.Response(
                200,
                json={
                    "id": "resp-agent-1",
                    "output_text": "I am foundry-demo-agent running on Microsoft Foundry.",
                },
            )

        agent_name = SAMPLE_ENV["FOUNDRY_AGENT_NAME"]
        if path == f"/a2a/{agent_name}/.well-known/agent-card.json":
            return httpx.Response(
                200,
                json={
                    "name": agent_name,
                    "url": f"{SAMPLE_ENV['LITELLM_URL']}/a2a/{agent_name}",
                    "capabilities": {"streaming": False},
                },
            )

        if path == f"/a2a/{agent_name}":
            if a2a_status != 200:
                return httpx.Response(a2a_status, json={"error": "Unauthorized token"})
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": "demo-a2a-1",
                    "result": {
                        "status": {"state": "completed"},
                        "artifacts": [{"parts": [{"kind": "text", "text": "A2A gateway online."}]}],
                    },
                },
            )

        return httpx.Response(404, json={"error": f"Unhandled route: {request.method} {url}"})

    return httpx.Client(transport=httpx.MockTransport(handler))


# ---------------------------------------------------------------------------
# .env.demo parsing tests
# ---------------------------------------------------------------------------


def test_load_env_file_parses_comments_quotes_and_exports(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.demo"
    env_file.write_text(
        "\n".join(
            [
                "# Full-line comment",
                "",
                "export LITELLM_URL=https://litellm.example.com  # inline comment",
                "OPEN_WEBUI_URL='https://webui.example.com#keep-hash'",
                'LITELLM_MASTER_KEY="sk-master-#123"',
                "ENG_KEY=sk-eng",
                "MKT_KEY=sk-mkt",
                "SANDBOX_KEY=sk-sandbox",
                "FOUNDRY_GW_KEY=sk-gw",
                "WEBUI_KEY=sk-webui",
                "FOUNDRY_PROJECT_ENDPOINT=https://ai.example.com/api/projects/demo",
                "FOUNDRY_ACCOUNT_NAME=acct-demo",
                "FOUNDRY_PROJECT_NAME=proj-demo",
                "FOUNDRY_GATEWAY_CONNECTION_NAME=litellm-gateway",
                "FOUNDRY_AGENT_NAME=foundry-demo-agent",
                'APPLICATIONINSIGHTS_NAME="appi-demo"',
            ]
        ),
        encoding="utf-8",
    )

    loaded = run_demo.load_env_file(env_file)
    assert loaded["LITELLM_URL"] == "https://litellm.example.com"
    assert loaded["OPEN_WEBUI_URL"] == "https://webui.example.com#keep-hash"
    assert loaded["LITELLM_MASTER_KEY"] == "sk-master-#123"
    assert loaded["APPLICATIONINSIGHTS_NAME"] == "appi-demo"


def test_load_env_file_missing_required_vars_raises_value_error(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.demo"
    env_file.write_text("LITELLM_URL=https://litellm.example.com\nENG_KEY=\n", encoding="utf-8")

    with pytest.raises(ValueError) as exc_info:
        run_demo.load_env_file(env_file)

    msg = str(exc_info.value)
    assert "ENG_KEY" in msg
    assert "OPEN_WEBUI_URL" in msg
    assert "APPLICATIONINSIGHTS_NAME" in msg


def test_load_env_file_not_found_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        run_demo.load_env_file(tmp_path / "does-not-exist.env")


# ---------------------------------------------------------------------------
# --scenario list & --list tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("argv", [["--scenario", "list"], ["--list"]])
def test_cli_list_outputs_all_12_scenarios_without_env_file(
    argv: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = run_demo.main(argv)
    captured = capsys.readouterr()

    assert exit_code == 0
    for sid, defn in run_demo.SCENARIOS.items():
        assert f"{sid:2d}." in captured.out
        assert defn.title in captured.out


# ---------------------------------------------------------------------------
# Individual scenario happy-path & governance-block tests
# ---------------------------------------------------------------------------


def test_scenario_1_unified_api_happy_path() -> None:
    with _make_full_mock_client() as client:
        result = run_demo.run_scenario(1, SAMPLE_ENV, client)
    assert result.passed is True
    assert result.details["embedding_dimensions"] == 4
    assert "demo-chat" in result.details["models_discovered"]


def test_scenario_2_fallbacks_happy_path() -> None:
    with _make_full_mock_client() as client:
        result = run_demo.run_scenario(2, SAMPLE_ENV, client)
    assert result.passed is True
    assert result.details["statuses"] == [200, 200]
    assert result.details["served_models"] == ["demo-chat", "demo-chat"]


def test_scenario_3_cache_hit_and_miss_failure() -> None:
    with _make_full_mock_client(cache_hit_on_second=True) as client:
        ok = run_demo.run_scenario(3, SAMPLE_ENV, client)
    assert ok.passed is True
    assert ok.details["call_2_cache_hit"] == "true"

    with _make_full_mock_client(cache_hit_on_second=False) as client:
        fail = run_demo.run_scenario(3, SAMPLE_ENV, client)
    assert fail.passed is False


def test_scenario_4_governance_acl_and_rpm_limit() -> None:
    with _make_full_mock_client() as client:
        ok = run_demo.run_scenario(4, SAMPLE_ENV, client)
    assert ok.passed is True
    assert ok.details["mkt_demo_chat_status"] == 200
    assert ok.details["mkt_foundry_open_model_status"] == 403
    assert ok.details["sandbox_rpm_limited"] is True
    assert ok.details["sandbox_max_budget"] == 0.01

    with _make_full_mock_client(block_mkt_open_model=False) as client:
        acl_fail = run_demo.run_scenario(4, SAMPLE_ENV, client)
    assert acl_fail.passed is False

    with _make_full_mock_client(sandbox_rpm_limit_after=0) as client:
        rpm_fail = run_demo.run_scenario(4, SAMPLE_ENV, client)
    assert rpm_fail.passed is False


def test_scenario_5_admin_ui() -> None:
    with _make_full_mock_client() as client:
        result = run_demo.run_scenario(5, SAMPLE_ENV, client)
    assert result.passed is True
    assert result.details["registered_models"] == 5
    assert result.details["admin_ui_url"].endswith("/ui")


def test_scenario_6_content_safety_block_and_failure() -> None:
    with _make_full_mock_client(block_jailbreak=True) as client:
        ok = run_demo.run_scenario(6, SAMPLE_ENV, client)
    assert ok.passed is True
    assert ok.details["jailbreak_blocked"] is True
    assert ok.details["text_moderation_status"] == 200

    with _make_full_mock_client(block_jailbreak=False) as client:
        fail = run_demo.run_scenario(6, SAMPLE_ENV, client)
    assert fail.passed is False


def test_scenario_7_presidio_pii_masking_and_leak_detection() -> None:
    with _make_full_mock_client(mask_pii=True) as client:
        ok = run_demo.run_scenario(7, SAMPLE_ENV, client)
    assert ok.passed is True
    assert "<EMAIL_ADDRESS>" in ok.details["masked_placeholders"]
    assert ok.details["leaked_pii"] == []

    with _make_full_mock_client(mask_pii=False) as client:
        fail = run_demo.run_scenario(7, SAMPLE_ENV, client)
    assert fail.passed is False
    assert "jane.doe@contoso.com" in fail.details["leaked_pii"]


def test_scenario_8_foundry_gateway_connection() -> None:
    with _make_full_mock_client() as client:
        result = run_demo.run_scenario(8, SAMPLE_ENV, client)
    assert result.passed is True
    assert result.details["gateway_model_ref"] == "litellm-gateway/demo-chat"


def test_scenario_9_mcp_gateway_scoping_and_leak_failure() -> None:
    with _make_full_mock_client(mkt_leak_refund=False) as client:
        ok = run_demo.run_scenario(9, SAMPLE_ENV, client)
    assert ok.passed is True
    assert ok.details["demo_tools_registered"] is True
    assert set(ok.details["eng_tools"]) == run_demo.ALL_MCP_TOOLS
    assert set(ok.details["mkt_tools"]) == run_demo.READ_ONLY_MCP_TOOLS
    assert ok.details["mkt_lookup_order_ok"] is True
    assert ok.details["mkt_issue_refund_blocked"] is True

    with _make_full_mock_client(mkt_leak_refund=True) as client:
        fail = run_demo.run_scenario(9, SAMPLE_ENV, client)
    assert fail.passed is False


def test_scenario_10_agent_gateway_and_a2a_refresh_hint() -> None:
    with _make_full_mock_client(a2a_status=200) as client:
        ok = run_demo.run_scenario(10, SAMPLE_ENV, client)
    assert ok.passed is True
    assert ok.details["agent_card_status"] == 200
    assert ok.details["responses_api_status"] == 200
    assert ok.details["a2a_message_status"] == 200

    with _make_full_mock_client(a2a_status=401) as client:
        expired = run_demo.run_scenario(10, SAMPLE_ENV, client)
    assert expired.passed is False
    assert "--refresh-a2a-token" in expired.summary
    assert "--refresh-a2a-token" in expired.details.get("remediation", "")


def test_scenario_11_open_webui_health() -> None:
    with _make_full_mock_client(webui_health_status=200) as client:
        ok = run_demo.run_scenario(11, SAMPLE_ENV, client)
    assert ok.passed is True
    assert ok.details["webui_health_status"] == 200

    with _make_full_mock_client(webui_health_status=503) as client:
        fail = run_demo.run_scenario(11, SAMPLE_ENV, client)
    assert fail.passed is False


def test_scenario_12_observability_and_ip_allowlist() -> None:
    with _make_full_mock_client() as client:
        result = run_demo.run_scenario(12, SAMPLE_ENV, client)
    assert result.passed is True
    assert result.details["application_insights_name"] == SAMPLE_ENV["APPLICATIONINSIGHTS_NAME"]
    assert result.details["trace_call_id"] == "call-otel-12345"


# ---------------------------------------------------------------------------
# CLI exit code tests
# ---------------------------------------------------------------------------


def test_cli_all_scenarios_pass_exits_zero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env_file = _write_env_file(tmp_path / ".env.demo", SAMPLE_ENV)
    with _make_full_mock_client() as client:
        code = run_demo.main(["--env-file", str(env_file), "--scenario", "all"], client=client)

    captured = capsys.readouterr()
    assert code == 0
    assert "Summary: 12/12 scenario(s) passed." in captured.out


def test_cli_failure_exits_nonzero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env_file = _write_env_file(tmp_path / ".env.demo", SAMPLE_ENV)
    with _make_full_mock_client(block_jailbreak=False) as client:
        code = run_demo.main(["--env-file", str(env_file), "--scenario", "6"], client=client)

    captured = capsys.readouterr()
    assert code == 1
    assert "[FAIL] Scenario  6:" in captured.out
    assert "Summary: 0/1 scenario(s) passed." in captured.out


def test_cli_invalid_scenario_exits_nonzero(tmp_path: Path) -> None:
    env_file = _write_env_file(tmp_path / ".env.demo", SAMPLE_ENV)
    with _make_full_mock_client() as client:
        code = run_demo.main(["--env-file", str(env_file), "--scenario", "99"], client=client)
    assert code != 0
