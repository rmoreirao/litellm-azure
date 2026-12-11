"""Comprehensive offline unit tests for scripts/seed_demo.py.

Uses httpx.MockTransport and injected subprocess runners — zero live network or CLI calls.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

_SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import seed_demo


def _completed(
    args: list[str] | tuple[str, ...],
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=list(args),
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


# ---------------------------------------------------------------------------
# 1. Readiness polling
# ---------------------------------------------------------------------------


def test_wait_for_readiness_retries_503_and_disconnected_db_then_succeeds() -> None:
    responses = [
        httpx.Response(503, json={"status": "starting"}),
        httpx.Response(200, json={"status": "healthy", "db": "disconnected"}),
        httpx.Response(200, json={"db": "Not connected"}),
        httpx.Response(200, json={"status": "healthy", "db": "connected"}),
    ]
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        assert request.method == "GET"
        assert str(request.url) == "https://litellm.example.test/health/readiness"
        resp = responses[call_count]
        call_count += 1
        return resp

    now = [0.0]
    sleeps: list[float] = []

    def fake_monotonic() -> float:
        return now[0]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = seed_demo.wait_for_readiness(
            client,
            "https://litellm.example.test/",
            timeout_s=60,
            poll_interval_s=2.0,
            sleep_fn=fake_sleep,
            monotonic_fn=fake_monotonic,
        )

    assert call_count == 4
    assert sleeps == [2.0, 2.0, 2.0]
    assert result == {"status": "healthy", "db": "connected"}


def test_wait_for_readiness_accepts_healthy_without_db_field_and_handles_connect_error() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200, json={"status": "healthy"})

    now = [0.0]

    def fake_sleep(seconds: float) -> None:
        now[0] += seconds

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = seed_demo.wait_for_readiness(
            client,
            "https://litellm.example.test",
            timeout_s=30,
            poll_interval_s=1.0,
            sleep_fn=fake_sleep,
            monotonic_fn=lambda: now[0],
        )

    assert attempts == 2
    assert result == {"status": "healthy"}


def test_wait_for_readiness_times_out_cleanly() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "healthy", "db": "disconnected"})

    now = [0.0]

    def fake_sleep(seconds: float) -> None:
        now[0] += seconds

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(TimeoutError, match="timed out after 5s"):
            seed_demo.wait_for_readiness(
                client,
                "https://litellm.example.test",
                timeout_s=5,
                poll_interval_s=2.0,
                sleep_fn=fake_sleep,
                monotonic_fn=lambda: now[0],
            )


# ---------------------------------------------------------------------------
# 2. Idempotent team creation & update
# ---------------------------------------------------------------------------


def test_ensure_teams_creates_then_updates_idempotently_with_exact_specs() -> None:
    teams_db: dict[str, dict[str, Any]] = {}
    new_calls: list[dict[str, Any]] = []
    update_calls: list[dict[str, Any]] = []
    next_id = [1]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer sk-master-test"
        if request.method == "GET" and request.url.path == "/team/list":
            return httpx.Response(200, json=list(teams_db.values()))
        if request.method == "POST" and request.url.path == "/team/new":
            body = json.loads(request.content)
            new_calls.append(body)
            tid = f"team-{next_id[0]}"
            next_id[0] += 1
            record = {"team_id": tid, **body}
            teams_db[body["team_alias"]] = record
            return httpx.Response(200, json=record)
        if request.method == "POST" and request.url.path == "/team/update":
            body = json.loads(request.content)
            update_calls.append(body)
            teams_db[body["team_alias"]] = dict(body)
            return httpx.Response(200, json=body)
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        first_ids = seed_demo.ensure_teams(
            client, "https://litellm.example.test", "sk-master-test"
        )
        second_ids = seed_demo.ensure_teams(
            client, "https://litellm.example.test", "sk-master-test"
        )

    assert len(new_calls) == 5
    assert len(update_calls) == 5
    assert first_ids == second_ids
    assert set(first_ids.keys()) == {
        "engineering",
        "marketing",
        "sandbox",
        "foundry-agents",
        "open-webui",
    }

    by_alias = {call["team_alias"]: call for call in new_calls}
    assert by_alias["engineering"] == {
        "team_alias": "engineering",
        "models": [
            "demo-chat",
            "foundry-open-model",
            "demo-embeddings",
            "demo-resilient",
            "foundry-demo-agent",
        ],
        "max_budget": 5.0,
        "rpm_limit": 60,
    }
    assert by_alias["marketing"] == {
        "team_alias": "marketing",
        "models": ["demo-chat"],
        "max_budget": 1.0,
        "rpm_limit": 10,
    }
    assert by_alias["sandbox"] == {
        "team_alias": "sandbox",
        "models": ["demo-chat"],
        "max_budget": 0.01,
        "rpm_limit": 3,
    }
    assert by_alias["foundry-agents"] == {
        "team_alias": "foundry-agents",
        "models": [
            "demo-chat",
            "foundry-open-model",
            "demo-embeddings",
            "demo-resilient",
        ],
        "max_budget": 5.0,
        "rpm_limit": 60,
    }
    assert by_alias["open-webui"] == {
        "team_alias": "open-webui",
        "models": ["demo-chat", "foundry-open-model", "demo-resilient"],
        "max_budget": 5.0,
        "rpm_limit": 30,
    }


# ---------------------------------------------------------------------------
# 3. Scoped MCP toolsets & graceful 404/409 fallback
# ---------------------------------------------------------------------------


def test_ensure_mcp_toolsets_creates_scoped_toolsets_and_team_permissions() -> None:
    toolset_posts: list[dict[str, Any]] = []
    team_updates: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/mcp/server":
            return httpx.Response(
                200,
                json=[{"server_id": "srv-demo-1", "server_name": "demo_tools"}],
            )
        if request.method == "GET" and request.url.path == "/v1/mcp/toolset":
            return httpx.Response(200, json=[])
        if request.method == "POST" and request.url.path == "/v1/mcp/toolset":
            body = json.loads(request.content)
            toolset_posts.append(body)
            return httpx.Response(201, json={"id": f"ts-{body['toolset_name']}"})
        if request.method == "POST" and request.url.path == "/team/update":
            body = json.loads(request.content)
            team_updates.append(body)
            return httpx.Response(200, json=body)
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = seed_demo.ensure_mcp_toolsets(
            client,
            "https://litellm.example.test",
            "sk-master-test",
            team_ids={"engineering": "team-eng", "marketing": "team-mkt"},
        )

    assert result["server_id"] == "srv-demo-1"
    assert set(result["toolsets"].keys()) == {"eng-all-tools", "mkt-readonly-tools"}
    assert result["team_permissions_updated"] == ["engineering", "marketing"]

    by_name = {ts["toolset_name"]: ts for ts in toolset_posts}
    assert [t["tool_name"] for t in by_name["eng-all-tools"]["tools"]] == [
        "lookup_order",
        "get_product_catalog",
        "calculate_discount",
        "issue_refund",
    ]
    assert [t["tool_name"] for t in by_name["mkt-readonly-tools"]["tools"]] == [
        "lookup_order",
        "get_product_catalog",
        "calculate_discount",
    ]
    assert all(
        t["tool_name"] != "issue_refund"
        for t in by_name["mkt-readonly-tools"]["tools"]
    )

    mkt_update = next(u for u in team_updates if u["team_id"] == "team-mkt")
    assert mkt_update["object_permission"]["mcp_servers"] == ["srv-demo-1"]
    assert mkt_update["object_permission"]["mcp_tool_permissions"]["srv-demo-1"] == [
        "lookup_order",
        "get_product_catalog",
        "calculate_discount",
    ]


def test_ensure_mcp_toolsets_handles_404_toolset_endpoint_gracefully() -> None:
    team_updates: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/mcp/server":
            return httpx.Response(
                200,
                json={"mcp_servers": [{"server_id": "srv-1", "alias": "demo_tools"}]},
            )
        if request.method == "GET" and request.url.path == "/v1/mcp/toolset":
            return httpx.Response(404, json={"detail": "Not Found"})
        if request.method == "POST" and request.url.path == "/team/update":
            body = json.loads(request.content)
            team_updates.append(body)
            return httpx.Response(200, json=body)
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = seed_demo.ensure_mcp_toolsets(
            client,
            "https://litellm.example.test",
            "sk-master-test",
            team_ids={"engineering": "t-eng", "marketing": "t-mkt"},
        )

    assert result["server_id"] == "srv-1"
    assert result["toolsets"] == {}
    assert len(team_updates) == 2


# ---------------------------------------------------------------------------
# 4. Virtual key reuse from Key Vault vs fresh generation
# ---------------------------------------------------------------------------


def test_ensure_virtual_keys_reuses_valid_kv_keys_and_mints_missing_or_invalid() -> None:
    kv_store: dict[str, str] = {
        "demo-eng-key": "sk-existing-eng-valid",
        "demo-mkt-key": "sk-stale-mkt-invalid",
        "open-webui-api-key": "pending-seed",  # Initial placeholder from data.bicep
    }
    kv_set_calls: list[tuple[str, str]] = []
    generate_calls: list[dict[str, Any]] = []

    def fake_runner(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        args = list(cmd)
        if args[:4] == ["az", "keyvault", "secret", "show"]:
            name = args[args.index("--name") + 1]
            if name in kv_store:
                return _completed(args, 0, stdout=kv_store[name] + "\n")
            return _completed(args, 1, stderr="SecretNotFound")
        if args[:4] == ["az", "keyvault", "secret", "set"]:
            name = args[args.index("--name") + 1]
            val = args[args.index("--value") + 1]
            kv_store[name] = val
            kv_set_calls.append((name, val))
            return _completed(args, 0)
        raise AssertionError(f"Unexpected CLI command: {args}")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/key/info":
            candidate = request.url.params.get("key")
            if candidate == "sk-existing-eng-valid":
                return httpx.Response(200, json={"key": candidate, "info": {"key_alias": "demo-eng-key"}})
            return httpx.Response(404, json={"detail": "Key not found"})
        if request.method == "POST" and request.url.path == "/key/generate":
            body = json.loads(request.content)
            generate_calls.append(body)
            return httpx.Response(200, json={"key": f"sk-new-{body['key_alias']}"})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    team_ids = {
        "engineering": "t-eng",
        "marketing": "t-mkt",
        "sandbox": "t-sbx",
        "foundry-agents": "t-fnd",
        "open-webui": "t-webui",
    }

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        keys = seed_demo.ensure_virtual_keys(
            client,
            "https://litellm.example.test",
            "sk-master-test",
            team_ids,
            "kv-ltl-demo",
            runner=fake_runner,
        )

    assert keys == {
        "ENG_KEY": "sk-existing-eng-valid",
        "MKT_KEY": "sk-new-demo-mkt-key",
        "SANDBOX_KEY": "sk-new-demo-sandbox-key",
        "FOUNDRY_GW_KEY": "sk-new-demo-foundry-gw-key",
        "WEBUI_KEY": "sk-new-open-webui-api-key",
    }
    # ENG_KEY was reused, so only the other 4 were generated and written to Key Vault
    assert [c["key_alias"] for c in generate_calls] == [
        "demo-mkt-key",
        "demo-sandbox-key",
        "demo-foundry-gw-key",
        "open-webui-api-key",
    ]
    assert [name for name, _ in kv_set_calls] == [
        "demo-mkt-key",
        "demo-sandbox-key",
        "demo-foundry-gw-key",
        "open-webui-api-key",
    ]

    sbx_gen = next(c for c in generate_calls if c["key_alias"] == "demo-sandbox-key")
    assert sbx_gen["team_id"] == "t-sbx"
    assert sbx_gen["max_budget"] == 0.01
    assert sbx_gen["rpm_limit"] == 3
    assert sbx_gen["models"] == ["demo-chat"]


# ---------------------------------------------------------------------------
# 5. Open WebUI sync
# ---------------------------------------------------------------------------


def test_sync_open_webui_key_saves_kv_and_updates_aca_without_leaking_secret(
    caplog: pytest.LogCaptureFixture,
) -> None:
    commands: list[list[str]] = []
    secret_val = "sk-super-secret-webui-key-12345"

    def fake_runner(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        args = list(cmd)
        commands.append(args)
        return _completed(args, 0)

    with caplog.at_level(logging.DEBUG, logger="seed_demo"):
        seed_demo.sync_open_webui_key(
            "rg-demo",
            "open-webui",
            "kv-ltl-demo",
            secret_val,
            runner=fake_runner,
        )

    assert len(commands) == 2
    assert commands[0][:4] == ["az", "keyvault", "secret", "set"]
    assert "--name" in commands[0] and "open-webui-api-key" in commands[0]
    assert commands[1][:3] == ["az", "containerapp", "update"]
    assert "open-webui" in commands[1]
    assert "rg-demo" in commands[1]
    assert all(secret_val not in arg for arg in commands[1])
    assert secret_val not in caplog.text


# ---------------------------------------------------------------------------
# 6. Foundry ModelGateway Bicep deployment command construction & secret redaction
# ---------------------------------------------------------------------------


def test_deploy_foundry_gateway_connection_command_and_secret_hygiene(
    caplog: pytest.LogCaptureFixture,
) -> None:
    captured_cmds: list[list[str]] = []
    gw_secret = "sk-foundry-gw-top-secret-98765"

    def fake_runner(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        args = list(cmd)
        captured_cmds.append(args)
        return _completed(
            args,
            0,
            stdout=json.dumps({"properties": {"outputs": {"connectionName": {"value": "litellm-gateway"}}}}),
        )

    with caplog.at_level(logging.DEBUG, logger="seed_demo"):
        res = seed_demo.deploy_foundry_gateway_connection(
            "rg-demo",
            "aif-litellm-abc",
            "proj-litellm-abc",
            "https://litellm.example.test/",
            gw_secret,
            Path("infra/modules/foundry-gateway-connection.bicep"),
            runner=fake_runner,
        )

    assert res["connectionName"] == "litellm-gateway"
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert cmd[:4] == ["az", "deployment", "group", "create"]
    assert cmd[cmd.index("--resource-group") + 1] == "rg-demo"
    assert cmd[cmd.index("--template-file") + 1].replace("\\", "/") == "infra/modules/foundry-gateway-connection.bicep"

    params_idx = cmd.index("--parameters") + 1
    param_tokens = cmd[params_idx : params_idx + 5]
    assert param_tokens == [
        "foundryAccountName=aif-litellm-abc",
        "foundryProjectName=proj-litellm-abc",
        "connectionName=litellm-gateway",
        "litellmTargetUrl=https://litellm.example.test",
        f"litellmApiKey={gw_secret}",
    ]

    # Secret must NEVER appear in logs, even at DEBUG level
    assert gw_secret not in caplog.text
    assert "litellmApiKey=***REDACTED***" in caplog.text


def test_deploy_foundry_gateway_connection_scrubs_secret_on_error() -> None:
    gw_secret = "sk-foundry-gw-err-secret-55555"

    def failing_runner(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        return _completed(cmd, 1, stderr=f"Invalid key {gw_secret} in deployment")

    with pytest.raises(RuntimeError) as exc_info:
        seed_demo.deploy_foundry_gateway_connection(
            "rg-demo",
            "aif-acct",
            "proj-name",
            "https://litellm.example.test",
            gw_secret,
            "infra/modules/foundry-gateway-connection.bicep",
            runner=failing_runner,
        )

    assert gw_secret not in str(exc_info.value)
    assert "***REDACTED***" in str(exc_info.value)


# ---------------------------------------------------------------------------
# 7. Foundry Prompt Agent creation + incoming A2A REST PATCH schema
# ---------------------------------------------------------------------------


def test_ensure_foundry_prompt_agent_and_a2a_payloads_and_token_acquisition() -> None:
    captured_requests: list[tuple[str, str, dict[str, str], dict[str, Any]]] = []
    cli_cmds: list[list[str]] = []

    def fake_runner(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        args = list(cmd)
        cli_cmds.append(args)
        assert args == [
            "az",
            "account",
            "get-access-token",
            "--resource",
            "https://ai.azure.com",
            "--query",
            "accessToken",
            "-o",
            "tsv",
        ]
        return _completed(args, 0, stdout="entra-foundry-bearer-token\n")

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(
            (
                request.method,
                str(request.url),
                dict(request.headers),
                json.loads(request.content),
            )
        )
        return httpx.Response(200, json={"name": "foundry-demo-agent", "version": "1"})

    endpoint = "https://aif-demo.services.ai.azure.com/api/projects/proj-demo"
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = seed_demo.ensure_foundry_prompt_agent_and_a2a(
            client,
            endpoint,
            "litellm-gateway",
            agent_name="foundry-demo-agent",
            bearer_token=None,
            runner=fake_runner,
        )

    assert len(cli_cmds) == 1
    assert len(captured_requests) == 2

    # 1st call: POST /agents/foundry-demo-agent/versions?api-version=v1
    post_method, post_url, post_headers, post_body = captured_requests[0]
    assert post_method == "POST"
    assert post_url == f"{endpoint}/agents/foundry-demo-agent/versions?api-version=v1"
    assert post_headers["authorization"] == "Bearer entra-foundry-bearer-token"
    assert post_body["definition"]["kind"] == "prompt"
    assert post_body["definition"]["model"] == "litellm-gateway/demo-chat"
    assert post_body["definition"]["instructions"]

    # 2nd call: PATCH /agents/foundry-demo-agent?api-version=v1 (exact incoming A2A schema)
    patch_method, patch_url, patch_headers, patch_body = captured_requests[1]
    assert patch_method == "PATCH"
    assert patch_url == f"{endpoint}/agents/foundry-demo-agent?api-version=v1"
    assert patch_headers["authorization"] == "Bearer entra-foundry-bearer-token"
    assert patch_body["agent_endpoint"] == {"protocols": ["responses", "a2a"]}
    assert patch_body["agent_card"]["version"] == "1.0"
    assert patch_body["agent_card"]["description"]
    assert len(patch_body["agent_card"]["skills"]) == 1
    skill = patch_body["agent_card"]["skills"][0]
    assert skill["id"] == "gateway-assistant"
    assert skill["name"] == "Gateway Assistant"
    assert skill["description"]

    assert result["a2a_url"] == f"{endpoint}/agents/foundry-demo-agent/endpoint/protocols/a2a"


# ---------------------------------------------------------------------------
# 8. Hybrid A2A registration in LiteLLM (SP mode vs on-demand token fallback)
# ---------------------------------------------------------------------------


def test_register_foundry_agent_in_litellm_service_principal_path() -> None:
    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.path, body))
        if request.method == "GET" and request.url.path == "/model/info":
            return httpx.Response(200, json={"data": []})
        if request.method == "POST" and request.url.path == "/model/new":
            return httpx.Response(200, json={"model_name": body["model_name"]})
        if request.method == "GET" and request.url.path == "/v1/agents":
            return httpx.Response(200, json=[])
        if request.method == "POST" and request.url.path == "/v1/agents":
            return httpx.Response(201, json={"agent_id": "agt-1", "agent_name": body["agent_name"]})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    endpoint = "https://aif-demo.services.ai.azure.com/api/projects/proj-demo"
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = seed_demo.register_foundry_agent_in_litellm(
            client,
            "https://litellm.example.test",
            "sk-master-test",
            endpoint,
            "foundry-demo-agent",
            foundry_account_key="acct-key-unused-in-sp",
            a2a_client_id="sp-client-id",
            a2a_client_secret="sp-client-secret",
            tenant_id="sp-tenant-id",
            a2a_bearer_token="ignored-when-sp-present",
        )

    assert result["auth_mode"] == "service_principal"

    model_post = next(body for m, p, body in calls if m == "POST" and p == "/model/new")
    assert model_post == {
        "model_name": "foundry-demo-agent",
        "litellm_params": {
            "model": "azure_ai/agents/foundry-demo-agent",
            "api_base": endpoint,
            "client_id": "sp-client-id",
            "client_secret": "sp-client-secret",
            "tenant_id": "sp-tenant-id",
        },
    }

    agent_post = next(body for m, p, body in calls if m == "POST" and p == "/v1/agents")
    assert agent_post["agent_name"] == "foundry-demo-agent"
    assert agent_post["agent_card_params"]["url"] == (
        f"{endpoint}/agents/foundry-demo-agent/endpoint/protocols/a2a"
    )
    assert agent_post["agent_card_params"]["capabilities"] == {"streaming": False}
    assert agent_post["litellm_params"] == {
        "agent_card_path": "agentCard/v1.0",
        "tenant_id": "sp-tenant-id",
        "client_id": "sp-client-id",
        "client_secret": "sp-client-secret",
    }


def test_register_foundry_agent_in_litellm_on_demand_token_fallback_and_v1_agents_fallback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.path, body))
        if request.method == "GET" and request.url.path == "/model/info":
            return httpx.Response(200, json={"data": []})
        if request.method == "POST" and request.url.path == "/model/new":
            return httpx.Response(200, json={"model_name": body["model_name"]})
        if request.method == "GET" and request.url.path == "/v1/agents":
            return httpx.Response(404, json={"detail": "Not Found"})
        if request.method == "GET" and request.url.path == "/v2/agents":
            return httpx.Response(404, json={"detail": "Not Found"})
        if request.method == "GET" and request.url.path == "/agents":
            return httpx.Response(200, json=[])
        if request.method == "POST" and request.url.path == "/agents":
            return httpx.Response(201, json={"agent_id": "agt-v1", "agent_name": body["agent_name"]})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    endpoint = "https://aif-demo.services.ai.azure.com/api/projects/proj-demo"
    with caplog.at_level(logging.INFO, logger="seed_demo"):
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            result = seed_demo.register_foundry_agent_in_litellm(
                client,
                "https://litellm.example.test",
                "sk-master-test",
                endpoint,
                "foundry-demo-agent",
                foundry_account_key="foundry-acct-key-123",
                a2a_client_id=None,
                a2a_client_secret=None,
                tenant_id=None,
                a2a_bearer_token="short-lived-entra-token",
            )

    assert result["auth_mode"] == "on_demand_token"
    assert "--refresh-a2a-token" in caplog.text
    assert "short-lived-entra-token" not in caplog.text

    model_post = next(body for m, p, body in calls if m == "POST" and p == "/model/new")
    assert model_post == {
        "model_name": "foundry-demo-agent",
        "litellm_params": {
            "model": "azure_ai/agents/foundry-demo-agent",
            "api_base": endpoint,
            "api_key": "foundry-acct-key-123",
        },
    }

    agent_post = next(body for m, p, body in calls if m == "POST" and p == "/agents")
    assert agent_post["agent_name"] == "foundry-demo-agent"
    assert agent_post["agent_card_params"]["url"] == (
        f"{endpoint}/agents/foundry-demo-agent/endpoint/protocols/a2a"
    )
    assert agent_post["agent_card_params"]["capabilities"] == {"streaming": False}
    assert agent_post["litellm_params"] == {
        "agent_card_path": "agentCard/v1.0",
        "azure_ad_token": "short-lived-entra-token",
    }


def test_register_foundry_agent_in_litellm_updates_existing_model_and_agent() -> None:
    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.path, body))
        if request.method == "GET" and request.url.path == "/model/info":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "model_name": "foundry-demo-agent",
                            "model_info": {"id": "mdl-42"},
                        }
                    ]
                },
            )
        if request.method == "POST" and request.url.path == "/model/mdl-42/update":
            return httpx.Response(200, json={"id": "mdl-42"})
        if request.method == "GET" and request.url.path == "/v1/agents":
            return httpx.Response(
                200,
                json=[{"agent_id": "agt-99", "agent_name": "foundry-demo-agent"}],
            )
        if request.method == "PUT" and request.url.path == "/v1/agents/agt-99":
            return httpx.Response(200, json={"agent_id": "agt-99"})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    endpoint = "https://aif-demo.services.ai.azure.com/api/projects/proj-demo"
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        seed_demo.register_foundry_agent_in_litellm(
            client,
            "https://litellm.example.test",
            "sk-master-test",
            endpoint,
            "foundry-demo-agent",
            foundry_account_key="acct-key",
            a2a_client_id=None,
            a2a_client_secret=None,
            tenant_id=None,
            a2a_bearer_token="refreshed-token",
        )

    methods_paths = [(m, p) for m, p, _ in calls]
    assert ("POST", "/model/mdl-42/update") in methods_paths
    assert ("PUT", "/v1/agents/agt-99") in methods_paths
    assert ("POST", "/model/new") not in methods_paths
    assert ("POST", "/v1/agents") not in methods_paths


# ---------------------------------------------------------------------------
# 9. `.env.demo` output, environment loading, and CLI workflows
# ---------------------------------------------------------------------------


def test_write_demo_env_writes_all_canonical_keys_cleanly(tmp_path: Path) -> None:
    out_file = tmp_path / ".env.demo"
    env_dict = {
        "LITELLM_URL": "https://litellm.example.test",
        "OPEN_WEBUI_URL": "https://webui.example.test",
        "LITELLM_MASTER_KEY": "sk-master",
        "ENG_KEY": "sk-eng",
        "MKT_KEY": "sk-mkt",
        "SANDBOX_KEY": "sk-sbx",
        "FOUNDRY_GW_KEY": "sk-fgw",
        "WEBUI_KEY": "sk-webui",
        "FOUNDRY_PROJECT_ENDPOINT": "https://aif.services.ai.azure.com/api/projects/proj",
        "FOUNDRY_ACCOUNT_NAME": "aif-demo",
        "FOUNDRY_PROJECT_NAME": "proj-demo",
        "FOUNDRY_GATEWAY_CONNECTION_NAME": "litellm-gateway",
        "FOUNDRY_AGENT_NAME": "foundry-demo-agent",
        "APPLICATIONINSIGHTS_NAME": "appi-demo",
    }

    written_path = seed_demo.write_demo_env(out_file, env_dict)
    assert written_path == out_file
    assert out_file.is_file()

    parsed = seed_demo.parse_env_text(out_file.read_text(encoding="utf-8"))
    for key, value in env_dict.items():
        assert parsed[key] == value
    assert set(seed_demo.DEMO_ENV_KEYS).issubset(parsed.keys())


def test_load_environment_merges_azd_env_file_and_os_env_with_graceful_azd_fallback(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / "custom.env"
    env_file.write_text(
        'LITELLM_URL="https://from-file.test"\nOPEN_WEBUI_URL=https://webui-file.test\n',
        encoding="utf-8",
    )

    def azd_runner(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        return _completed(
            cmd,
            0,
            stdout='LITELLM_URL="https://from-azd.test"\nAZURE_KEY_VAULT_NAME="kv-from-azd"\n',
        )

    merged = seed_demo.load_environment(
        env_file=env_file,
        os_env={"LITELLM_URL": "https://from-os.test"},
        runner=azd_runner,
    )
    assert merged["AZURE_KEY_VAULT_NAME"] == "kv-from-azd"
    assert merged["OPEN_WEBUI_URL"] == "https://webui-file.test"
    assert merged["LITELLM_URL"] == "https://from-os.test"

    # Graceful fallback when azd binary is missing
    def missing_azd(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("azd not found")

    fallback = seed_demo.load_environment(
        env_file=env_file,
        os_env={},
        runner=missing_azd,
    )
    assert fallback["LITELLM_URL"] == "https://from-file.test"


def test_resolve_master_key_falls_back_to_key_vault() -> None:
    seen_cmd: list[str] = []

    def kv_runner(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        seen_cmd.extend(cmd)
        return _completed(cmd, 0, stdout="sk-from-kv\n")

    assert seed_demo.resolve_master_key({"LITELLM_MASTER_KEY": "sk-env"}, "kv-1", runner=kv_runner) == "sk-env"
    assert seen_cmd == []

    assert seed_demo.resolve_master_key({}, "kv-1", runner=kv_runner) == "sk-from-kv"
    assert seen_cmd == [
        "az",
        "keyvault",
        "secret",
        "show",
        "--vault-name",
        "kv-1",
        "--name",
        "litellm-master-key",
        "--query",
        "value",
        "-o",
        "tsv",
    ]


def test_run_seed_skip_foundry_and_refresh_a2a_token_cli_modes(tmp_path: Path) -> None:
    out_env = tmp_path / ".env.demo"
    cli_calls: list[list[str]] = []

    def fake_runner(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        args = list(cmd)
        cli_calls.append(args)
        if args[:3] == ["azd", "env", "get-values"]:
            return _completed(args, 1, stderr="no azd env")
        if args[:4] == ["az", "keyvault", "secret", "show"]:
            name = args[args.index("--name") + 1]
            if name == "foundry-account-key":
                return _completed(args, 0, stdout="acct-key-from-kv\n")
            return _completed(args, 1, stderr="not found")
        if args[:3] == ["az", "account", "get-access-token"]:
            return _completed(args, 0, stdout="fresh-a2a-token\n")
        return _completed(args, 0)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health/readiness":
            return httpx.Response(200, json={"status": "healthy", "db": "connected"})
        if request.url.path == "/team/list":
            return httpx.Response(200, json=[])
        if request.url.path == "/team/new":
            body = json.loads(request.content)
            return httpx.Response(200, json={"team_id": f"id-{body['team_alias']}"})
        if request.url.path == "/team/update":
            return httpx.Response(200, json={})
        if request.url.path == "/v1/mcp/server":
            return httpx.Response(200, json=[{"server_id": "srv-1", "server_name": "demo_tools"}])
        if request.url.path == "/v1/mcp/toolset":
            if request.method == "GET":
                return httpx.Response(200, json=[])
            body = json.loads(request.content)
            return httpx.Response(201, json={"id": f"ts-{body['toolset_name']}"})
        if request.url.path == "/key/generate":
            body = json.loads(request.content)
            return httpx.Response(200, json={"key": f"sk-{body['key_alias']}"})
        if request.url.path == "/model/info":
            return httpx.Response(200, json={"data": []})
        if request.url.path == "/model/new":
            return httpx.Response(200, json={"model_name": "foundry-demo-agent"})
        if request.url.path == "/v1/agents":
            if request.method == "GET":
                return httpx.Response(200, json=[])
            return httpx.Response(201, json={"agent_id": "agt-1"})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    base_os_env = {
        "LITELLM_PROXY_URL": "https://litellm.example.test",
        "OPEN_WEBUI_URL": "https://webui.example.test",
        "LITELLM_MASTER_KEY": "sk-master",
        "AZURE_RESOURCE_GROUP": "rg-demo",
        "AZURE_KEY_VAULT_NAME": "kv-demo",
        "FOUNDRY_ACCOUNT_NAME": "aif-demo",
        "FOUNDRY_PROJECT_NAME": "proj-demo",
        "APPLICATIONINSIGHTS_NAME": "appi-demo",
    }

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        # 1. --skip-foundry skips Bicep deployment and Foundry HTTP calls
        skip_args = seed_demo.parse_args(["--skip-foundry", "--output-env", str(out_env)])
        seed_result = seed_demo.run_seed(skip_args, client=client, runner=fake_runner, os_env=base_os_env)
        assert seed_result["foundry"] == {}
        assert out_env.is_file()
        assert not any(c[:4] == ["az", "deployment", "group", "create"] for c in cli_calls)

        # 2. --refresh-a2a-token refreshes A2A token registration without rerunning full seed
        refresh_args = seed_demo.parse_args(["--refresh-a2a-token"])
        refresh_result = seed_demo.run_seed(
            refresh_args, client=client, runner=fake_runner, os_env=base_os_env
        )
        assert refresh_result["refreshed_a2a"]["auth_mode"] == "on_demand_token"
        assert any(c[:3] == ["az", "account", "get-access-token"] for c in cli_calls)


def test_run_seed_dry_run_makes_no_mutations_and_does_not_write_env_file(tmp_path: Path) -> None:
    out_env = tmp_path / ".env.demo"
    mutating_http: list[tuple[str, str]] = []
    mutating_cli: list[list[str]] = []

    def fake_runner(cmd: list[str] | tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        args = list(cmd)
        if args[:3] == ["azd", "env", "get-values"]:
            return _completed(args, 1)
        if args[:4] == ["az", "keyvault", "secret", "show"]:
            return _completed(args, 1)
        mutating_cli.append(args)
        return _completed(args, 0)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            mutating_http.append((request.method, request.url.path))
        if request.url.path == "/team/list":
            return httpx.Response(200, json=[])
        if request.url.path == "/v1/mcp/server":
            return httpx.Response(200, json=[{"server_id": "srv-1", "server_name": "demo_tools"}])
        if request.url.path == "/v1/mcp/toolset":
            return httpx.Response(200, json=[])
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    os_env = {
        "LITELLM_PROXY_URL": "https://litellm.example.test",
        "AZURE_RESOURCE_GROUP": "rg-demo",
        "AZURE_KEY_VAULT_NAME": "kv-demo",
        "FOUNDRY_ACCOUNT_NAME": "aif-demo",
        "FOUNDRY_PROJECT_NAME": "proj-demo",
    }

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        args = seed_demo.parse_args(["--dry-run", "--output-env", str(out_env)])
        result = seed_demo.run_seed(args, client=client, runner=fake_runner, os_env=os_env)

    assert mutating_http == []
    assert mutating_cli == []
    assert not out_env.exists()
    assert result["foundry"]["gateway_connection"]["dry_run"] is True
    assert result["foundry"]["prompt_agent"]["dry_run"] is True
    assert result["foundry"]["litellm_registration"]["dry_run"] is True
