"""Idempotent post-deploy bootstrap script for LiteLLM OSS + Microsoft Foundry on ACA.

Wires up the complete live demo environment after `azd up` / `azd deploy`:
  1. Polls LiteLLM `/health/readiness` until healthy & database-connected.
  2. Creates/updates the 5 demo teams with budgets, RPM limits, and model allowlists.
  3. Discovers `demo_tools` MCP server and configures scoped MCP toolsets & team permissions.
  4. Reuses valid Key Vault Virtual Keys or mints fresh keys via `/key/generate` + saves to KV.
  5. Syncs `open-webui-api-key` to Key Vault and triggers an ACA revision update on Open WebUI.
  6. Deploys the Microsoft Foundry `ModelGateway` connection Bicep module back to LiteLLM.
  7. Creates/updates the Microsoft Foundry Prompt Agent and enables incoming A2A via PATCH.
  8. Registers the Foundry Agent in LiteLLM (DB model route + A2A agent with hybrid SP/token auth).
  9. Writes `.env.demo` with all endpoints, keys, and resource identifiers for the demo runner.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger("seed_demo")

CommandRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]

FOUNDRY_TOKEN_RESOURCE = "https://ai.azure.com"
DEFAULT_GATEWAY_CONNECTION_NAME = "litellm-gateway"
DEFAULT_AGENT_NAME = "foundry-demo-agent"
DEFAULT_OPEN_WEBUI_APP_NAME = "open-webui"
DEFAULT_GATEWAY_TEMPLATE_PATH = (
    Path(__file__).resolve().parent.parent
    / "infra"
    / "modules"
    / "foundry-gateway-connection.bicep"
)

PLACEHOLDER_SECRET_VALUES: frozenset[str] = frozenset({"pending-seed", "changeme", ""})

DEMO_TEAMS: tuple[dict[str, Any], ...] = (
    {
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
    },
    {
        "team_alias": "marketing",
        "models": ["demo-chat"],
        "max_budget": 1.0,
        "rpm_limit": 10,
    },
    {
        "team_alias": "sandbox",
        "models": ["demo-chat"],
        "max_budget": 0.01,
        "rpm_limit": 3,
    },
    {
        "team_alias": "foundry-agents",
        "models": [
            "demo-chat",
            "foundry-open-model",
            "demo-embeddings",
            "demo-resilient",
        ],
        "max_budget": 5.0,
        "rpm_limit": 60,
    },
    {
        "team_alias": "open-webui",
        "models": [
            "demo-chat",
            "foundry-open-model",
            "demo-resilient",
        ],
        "max_budget": 5.0,
        "rpm_limit": 30,
    },
)

MCP_SERVER_NAME = "demo_tools"

MCP_TOOLSETS: tuple[dict[str, Any], ...] = (
    {
        "toolset_name": "eng-all-tools",
        "team_alias": "engineering",
        "description": "Engineering full retail MCP toolset (read + privileged write)",
        "tools": [
            "lookup_order",
            "get_product_catalog",
            "calculate_discount",
            "issue_refund",
        ],
    },
    {
        "toolset_name": "mkt-readonly-tools",
        "team_alias": "marketing",
        "description": "Marketing read-only retail MCP toolset (no issue_refund)",
        "tools": [
            "lookup_order",
            "get_product_catalog",
            "calculate_discount",
        ],
    },
)

VIRTUAL_KEY_SPECS: tuple[dict[str, Any], ...] = (
    {
        "env_var": "ENG_KEY",
        "secret_name": "demo-eng-key",
        "team_alias": "engineering",
        "key_alias": "demo-eng-key",
        "models": [
            "demo-chat",
            "foundry-open-model",
            "demo-embeddings",
            "demo-resilient",
            "foundry-demo-agent",
        ],
        "max_budget": 5.0,
        "rpm_limit": 60,
    },
    {
        "env_var": "MKT_KEY",
        "secret_name": "demo-mkt-key",
        "team_alias": "marketing",
        "key_alias": "demo-mkt-key",
        "models": ["demo-chat"],
        "max_budget": 1.0,
        "rpm_limit": 10,
    },
    {
        "env_var": "SANDBOX_KEY",
        "secret_name": "demo-sandbox-key",
        "team_alias": "sandbox",
        "key_alias": "demo-sandbox-key",
        "models": ["demo-chat"],
        "max_budget": 0.01,
        "rpm_limit": 3,
    },
    {
        "env_var": "FOUNDRY_GW_KEY",
        "secret_name": "demo-foundry-gw-key",
        "team_alias": "foundry-agents",
        "key_alias": "demo-foundry-gw-key",
        "models": [
            "demo-chat",
            "foundry-open-model",
            "demo-embeddings",
            "demo-resilient",
        ],
        "max_budget": 5.0,
        "rpm_limit": 60,
    },
    {
        "env_var": "WEBUI_KEY",
        "secret_name": "open-webui-api-key",
        "team_alias": "open-webui",
        "key_alias": "open-webui-api-key",
        "models": [
            "demo-chat",
            "foundry-open-model",
            "demo-resilient",
        ],
        "max_budget": 5.0,
        "rpm_limit": 30,
    },
)

DEMO_ENV_KEYS: tuple[str, ...] = (
    "LITELLM_URL",
    "OPEN_WEBUI_URL",
    "LITELLM_MASTER_KEY",
    "ENG_KEY",
    "MKT_KEY",
    "SANDBOX_KEY",
    "FOUNDRY_GW_KEY",
    "WEBUI_KEY",
    "FOUNDRY_PROJECT_ENDPOINT",
    "FOUNDRY_ACCOUNT_NAME",
    "FOUNDRY_PROJECT_NAME",
    "FOUNDRY_GATEWAY_CONNECTION_NAME",
    "FOUNDRY_AGENT_NAME",
    "APPLICATIONINSIGHTS_NAME",
)

_SENSITIVE_PARAM_PATTERN = re.compile(
    r"^(litellmApiKey|apiKey|api_key|client_secret|clientSecret|password|token)=(.*)$",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Subprocess & secret-hygiene helpers
# ---------------------------------------------------------------------------


def default_runner(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run an external CLI command without a shell, resolving Windows .cmd/.exe shims."""
    if not args:
        raise ValueError("Command arguments must not be empty.")
    executable = shutil.which(args[0]) or args[0]
    return subprocess.run(
        [executable, *args[1:]],
        capture_output=True,
        text=True,
        check=False,
    )


def _scrub_secrets(text: str, secrets: Sequence[str] = ()) -> str:
    """Replace any known secret values in text with a redacted placeholder."""
    cleaned = text
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "***REDACTED***")
    return cleaned


def _redact_command(args: Sequence[str], secrets: Sequence[str] = ()) -> str:
    """Render a command list for safe logging with secrets masked."""
    masked: list[str] = []
    redact_next = False
    for token in args:
        if redact_next:
            masked.append("***REDACTED***")
            redact_next = False
            continue
        if token in {"--value", "--secret", "--password"}:
            masked.append(token)
            redact_next = True
            continue
        match = _SENSITIVE_PARAM_PATTERN.match(token)
        if match:
            masked.append(f"{match.group(1)}=***REDACTED***")
            continue
        masked.append(_scrub_secrets(token, secrets))
    return " ".join(masked)


def _auth_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }


def _extract_list(payload: Any, *candidate_keys: str) -> list[dict[str, Any]]:
    """Normalize LiteLLM list responses that may be a bare list or wrapped in a dict."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in (*candidate_keys, "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


# ---------------------------------------------------------------------------
# Environment & Azure CLI helpers
# ---------------------------------------------------------------------------


def parse_env_text(text: str) -> dict[str, str]:
    """Parse KEY=VALUE lines (from `.env` files or `azd env get-values`)."""
    parsed: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            quote = value[0]
            value = value[1:-1]
            if quote == '"':
                value = value.replace('\\"', '"').replace("\\\\", "\\")
        parsed[key] = value
    return parsed


def load_environment(
    env_file: Path | str | None = None,
    *,
    os_env: Mapping[str, str] | None = None,
    runner: CommandRunner = default_runner,
) -> dict[str, str]:
    """Load merged environment values from `azd env get-values`, `--env-file`, and OS env.

    Precedence (lowest -> highest): `azd env get-values` < `--env-file` < `os.environ`.
    """
    merged: dict[str, str] = {}

    try:
        azd_proc = runner(["azd", "env", "get-values"])
        if azd_proc.returncode == 0 and azd_proc.stdout:
            merged.update(parse_env_text(azd_proc.stdout))
        else:
            logger.debug(
                "Skipping `azd env get-values` (rc=%s).", azd_proc.returncode
            )
    except FileNotFoundError:
        logger.debug("`azd` CLI not found on PATH; continuing with env file and OS env.")
    except OSError as exc:
        logger.debug("Unable to invoke `azd env get-values`: %s", exc)

    if env_file is not None:
        env_path = Path(env_file)
        if env_path.is_file():
            merged.update(parse_env_text(env_path.read_text(encoding="utf-8")))
        else:
            logger.warning("Specified env file does not exist: %s", env_path)

    source_env = os.environ if os_env is None else os_env
    for key, value in source_env.items():
        if value != "":
            merged[key] = value

    return merged


def _first_non_empty(env: Mapping[str, str], *keys: str, default: str = "") -> str:
    for key in keys:
        value = env.get(key, "").strip()
        if value:
            return value
    return default


def get_keyvault_secret(
    kv_name: str,
    secret_name: str,
    *,
    runner: CommandRunner = default_runner,
) -> str | None:
    """Fetch a secret value from Azure Key Vault, returning None if missing or inaccessible."""
    if not kv_name:
        return None
    cmd = [
        "az",
        "keyvault",
        "secret",
        "show",
        "--vault-name",
        kv_name,
        "--name",
        secret_name,
        "--query",
        "value",
        "-o",
        "tsv",
    ]
    proc = runner(cmd)
    if proc.returncode != 0:
        logger.debug(
            "Key Vault secret '%s' not found in '%s' (rc=%s).",
            secret_name,
            kv_name,
            proc.returncode,
        )
        return None
    value = proc.stdout.strip()
    return value or None


def set_keyvault_secret(
    kv_name: str,
    secret_name: str,
    value: str,
    *,
    runner: CommandRunner = default_runner,
) -> None:
    """Persist a secret value in Azure Key Vault without leaking the value to logs."""
    cmd = [
        "az",
        "keyvault",
        "secret",
        "set",
        "--vault-name",
        kv_name,
        "--name",
        secret_name,
        "--value",
        value,
        "-o",
        "none",
    ]
    logger.info("Storing secret '%s' in Key Vault '%s'.", secret_name, kv_name)
    logger.debug("Running: %s", _redact_command(cmd, secrets=[value]))
    proc = runner(cmd)
    if proc.returncode != 0:
        stderr = _scrub_secrets(proc.stderr or proc.stdout, secrets=[value]).strip()
        raise RuntimeError(
            f"Failed to set Key Vault secret '{secret_name}' in '{kv_name}' "
            f"(rc={proc.returncode}): {stderr}"
        )


def resolve_master_key(
    env: Mapping[str, str],
    kv_name: str | None,
    *,
    runner: CommandRunner = default_runner,
) -> str:
    """Read `LITELLM_MASTER_KEY` from env or Azure Key Vault (`litellm-master-key`)."""
    master_key = env.get("LITELLM_MASTER_KEY", "").strip()
    if master_key:
        return master_key
    if kv_name:
        secret = get_keyvault_secret(kv_name, "litellm-master-key", runner=runner)
        if secret:
            return secret
    raise RuntimeError(
        "LITELLM_MASTER_KEY is not set in environment and could not be read from Key Vault "
        "secret 'litellm-master-key'."
    )


def get_foundry_bearer_token(
    *,
    runner: CommandRunner = default_runner,
) -> str:
    """Acquire an Entra ID bearer token scoped to Microsoft Foundry (`https://ai.azure.com`)."""
    cmd = [
        "az",
        "account",
        "get-access-token",
        "--resource",
        FOUNDRY_TOKEN_RESOURCE,
        "--query",
        "accessToken",
        "-o",
        "tsv",
    ]
    proc = runner(cmd)
    token = (proc.stdout or "").strip()
    if proc.returncode != 0 or not token:
        stderr = _scrub_secrets(proc.stderr or "", secrets=[token]).strip()
        raise RuntimeError(
            f"Failed to acquire Entra token for {FOUNDRY_TOKEN_RESOURCE} "
            f"(rc={proc.returncode}): {stderr}"
        )
    return token


def get_azure_tenant_id(
    env: Mapping[str, str],
    *,
    runner: CommandRunner = default_runner,
) -> str:
    """Resolve Azure Tenant ID from env or `az account show`."""
    tenant_id = _first_non_empty(env, "AZURE_TENANT_ID", "FOUNDRY_A2A_TENANT_ID")
    if tenant_id:
        return tenant_id
    try:
        proc = runner(["az", "account", "show", "--query", "tenantId", "-o", "tsv"])
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except OSError:
        pass
    return ""


# ---------------------------------------------------------------------------
# Step 1: Wait for LiteLLM readiness
# ---------------------------------------------------------------------------


def _is_readiness_healthy(payload: Any) -> bool:
    """Return True when `/health/readiness` indicates DB connected (or healthy without db field)."""
    if not isinstance(payload, dict):
        return False
    if "db" in payload and payload["db"] is not None:
        db_val = payload["db"]
        if isinstance(db_val, bool):
            return db_val
        db_text = str(db_val).strip().lower()
        return db_text in {"connected", "healthy", "ok", "true"}
    status = str(payload.get("status", "")).strip().lower()
    return status in {"healthy", "ok", "connected"}


def wait_for_readiness(
    client: httpx.Client,
    base_url: str,
    timeout_s: int = 180,
    *,
    poll_interval_s: float = 3.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Poll `GET {base_url}/health/readiness` until 200 and DB is connected (or healthy)."""
    url = f"{base_url.rstrip('/')}/health/readiness"
    start = monotonic_fn()
    deadline = start + timeout_s
    last_status: int | None = None
    last_detail = ""

    while True:
        try:
            resp = client.get(url)
            last_status = resp.status_code
            if resp.status_code == 200:
                try:
                    body = resp.json()
                except ValueError:
                    body = {}
                if _is_readiness_healthy(body):
                    logger.info("LiteLLM proxy is ready at %s.", url)
                    return body if isinstance(body, dict) else {"status": "healthy"}
                last_detail = f"unhealthy payload: {body}"
            else:
                last_detail = f"HTTP {resp.status_code}"
        except httpx.RequestError as exc:
            last_status = None
            last_detail = str(exc)

        now = monotonic_fn()
        if now >= deadline:
            raise TimeoutError(
                f"LiteLLM readiness check at {url} timed out after {timeout_s}s "
                f"(last_status={last_status}, detail={last_detail})."
            )

        remaining = deadline - now
        sleep_time = min(poll_interval_s, remaining)
        logger.debug("Waiting for LiteLLM readiness (%s); retrying in %.1fs.", last_detail, sleep_time)
        sleep_fn(sleep_time)


# ---------------------------------------------------------------------------
# Step 2: Idempotent Demo Teams
# ---------------------------------------------------------------------------


def ensure_teams(
    client: httpx.Client,
    base_url: str,
    master_key: str,
    *,
    dry_run: bool = False,
) -> dict[str, str]:
    """Idempotently list existing teams and create/update the 5 demo teams."""
    base = base_url.rstrip("/")
    headers = _auth_headers(master_key)

    existing_by_alias: dict[str, dict[str, Any]] = {}
    list_resp = client.get(f"{base}/team/list", headers=headers)
    if list_resp.status_code == 200:
        for team in _extract_list(list_resp.json(), "teams"):
            alias = team.get("team_alias")
            if isinstance(alias, str) and alias:
                existing_by_alias[alias] = team
    else:
        list_resp.raise_for_status()

    team_ids: dict[str, str] = {}
    for spec in DEMO_TEAMS:
        alias = spec["team_alias"]
        existing = existing_by_alias.get(alias)

        if existing and existing.get("team_id"):
            team_id = str(existing["team_id"])
            update_payload = {
                "team_id": team_id,
                "team_alias": alias,
                "models": list(spec["models"]),
                "max_budget": spec["max_budget"],
                "rpm_limit": spec["rpm_limit"],
            }
            if dry_run:
                logger.info("[DRY RUN] Would update team '%s' (team_id=%s).", alias, team_id)
                team_ids[alias] = team_id
                continue
            resp = client.post(f"{base}/team/update", headers=headers, json=update_payload)
            resp.raise_for_status()
            logger.info("Updated team '%s' (team_id=%s).", alias, team_id)
            team_ids[alias] = team_id
        else:
            create_payload = {
                "team_alias": alias,
                "models": list(spec["models"]),
                "max_budget": spec["max_budget"],
                "rpm_limit": spec["rpm_limit"],
            }
            if dry_run:
                logger.info("[DRY RUN] Would create team '%s'.", alias)
                team_ids[alias] = f"dry-run-{alias}"
                continue
            resp = client.post(f"{base}/team/new", headers=headers, json=create_payload)
            resp.raise_for_status()
            body = resp.json()
            team_id = str(body["team_id"])
            logger.info("Created team '%s' (team_id=%s).", alias, team_id)
            team_ids[alias] = team_id

    return team_ids


# ---------------------------------------------------------------------------
# Step 3: Scoped MCP Toolsets & Team Permissions
# ---------------------------------------------------------------------------


def ensure_mcp_toolsets(
    client: httpx.Client,
    base_url: str,
    master_key: str,
    team_ids: Mapping[str, str] | None = None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Discover `demo_tools` MCP server and configure scoped toolsets & team permissions.

    Resilient against 404/405/409 responses on optional MCP toolset endpoints across
    LiteLLM OSS minor versions.
    """
    base = base_url.rstrip("/")
    headers = _auth_headers(master_key)
    summary: dict[str, Any] = {
        "server_id": None,
        "toolsets": {},
        "team_permissions_updated": [],
    }

    servers_resp = client.get(f"{base}/v1/mcp/server", headers=headers)
    if servers_resp.status_code in {404, 405}:
        logger.warning(
            "MCP server listing endpoint `/v1/mcp/server` returned %s; skipping MCP toolset wiring.",
            servers_resp.status_code,
        )
        return summary
    servers_resp.raise_for_status()

    servers = _extract_list(servers_resp.json(), "mcp_servers", "servers")
    server_id: str | None = None
    for server in servers:
        candidate_names = {
            str(server.get("server_name") or "").strip(),
            str(server.get("alias") or "").strip(),
            str(server.get("name") or "").strip(),
        }
        if MCP_SERVER_NAME in candidate_names:
            server_id = str(server.get("server_id") or server.get("id") or MCP_SERVER_NAME)
            break

    if not server_id:
        logger.warning("MCP server '%s' was not found in `/v1/mcp/server`.", MCP_SERVER_NAME)
        return summary

    summary["server_id"] = server_id
    logger.info("Found MCP server '%s' (server_id=%s).", MCP_SERVER_NAME, server_id)

    # Attempt LiteLLM MCP toolset creation/update (graceful on 404/405/409).
    existing_toolsets: dict[str, dict[str, Any]] = {}
    toolset_api_available = True
    list_ts_resp = client.get(f"{base}/v1/mcp/toolset", headers=headers)
    if list_ts_resp.status_code == 200:
        for ts in _extract_list(list_ts_resp.json(), "toolsets", "mcp_toolsets"):
            name = ts.get("toolset_name") or ts.get("name")
            if isinstance(name, str) and name:
                existing_toolsets[name] = ts
    elif list_ts_resp.status_code in {404, 405}:
        toolset_api_available = False
        logger.info(
            "MCP toolset endpoint `/v1/mcp/toolset` returned %s; relying on team object_permission.",
            list_ts_resp.status_code,
        )
    else:
        logger.warning(
            "Unexpected status %s listing `/v1/mcp/toolset`; continuing gracefully.",
            list_ts_resp.status_code,
        )
        toolset_api_available = False

    for spec in MCP_TOOLSETS:
        ts_name = spec["toolset_name"]
        tools = list(spec["tools"])
        ts_payload = {
            "toolset_name": ts_name,
            "description": spec["description"],
            "tools": [
                {"server_id": server_id, "tool_name": tool_name} for tool_name in tools
            ],
        }

        if toolset_api_available:
            existing_ts = existing_toolsets.get(ts_name)
            existing_ts_id = (
                existing_ts.get("id") or existing_ts.get("toolset_id")
                if existing_ts
                else None
            )
            if dry_run:
                logger.info(
                    "[DRY RUN] Would ensure MCP toolset '%s' with tools %s.", ts_name, tools
                )
                summary["toolsets"][ts_name] = existing_ts_id or f"dry-run-{ts_name}"
            else:
                if existing_ts_id:
                    ts_resp = client.put(
                        f"{base}/v1/mcp/toolset/{existing_ts_id}",
                        headers=headers,
                        json=ts_payload,
                    )
                else:
                    ts_resp = client.post(
                        f"{base}/v1/mcp/toolset",
                        headers=headers,
                        json=ts_payload,
                    )

                if ts_resp.status_code in {200, 201}:
                    ts_body = ts_resp.json() if ts_resp.content else {}
                    ts_id = (
                        (ts_body.get("id") or ts_body.get("toolset_id"))
                        if isinstance(ts_body, dict)
                        else None
                    ) or existing_ts_id or ts_name
                    summary["toolsets"][ts_name] = str(ts_id)
                    logger.info("Configured MCP toolset '%s' (id=%s).", ts_name, ts_id)
                elif ts_resp.status_code in {404, 405, 409, 422}:
                    logger.warning(
                        "MCP toolset '%s' endpoint returned %s; continuing gracefully.",
                        ts_name,
                        ts_resp.status_code,
                    )
                else:
                    ts_resp.raise_for_status()

        # Also apply scoped MCP tool permissions on the target team when team_ids are supplied.
        team_alias = spec["team_alias"]
        if team_ids and team_alias in team_ids:
            team_id = team_ids[team_alias]
            object_permission: dict[str, Any] = {
                "mcp_servers": [server_id],
                "mcp_tool_permissions": {
                    server_id: tools,
                },
            }
            if ts_name in summary["toolsets"]:
                object_permission["mcp_toolsets"] = [summary["toolsets"][ts_name]]

            if dry_run:
                logger.info(
                    "[DRY RUN] Would bind MCP tools %s to team '%s'.", tools, team_alias
                )
                summary["team_permissions_updated"].append(team_alias)
                continue

            team_resp = client.post(
                f"{base}/team/update",
                headers=headers,
                json={
                    "team_id": team_id,
                    "object_permission": object_permission,
                },
            )
            if team_resp.status_code in {400, 422} and "mcp_toolsets" in object_permission:
                object_permission.pop("mcp_toolsets", None)
                team_resp = client.post(
                    f"{base}/team/update",
                    headers=headers,
                    json={
                        "team_id": team_id,
                        "object_permission": object_permission,
                    },
                )
            if team_resp.status_code in {200, 201}:
                summary["team_permissions_updated"].append(team_alias)
                logger.info(
                    "Bound MCP tool permissions for team '%s': %s.", team_alias, tools
                )
            elif team_resp.status_code in {404, 409}:
                logger.warning(
                    "Updating MCP permissions on team '%s' returned %s; continuing.",
                    team_alias,
                    team_resp.status_code,
                )
            else:
                team_resp.raise_for_status()

    return summary


# ---------------------------------------------------------------------------
# Step 4: Idempotent Virtual Keys (Key Vault reuse vs /key/generate)
# ---------------------------------------------------------------------------


def _is_virtual_key_valid(
    client: httpx.Client,
    base_url: str,
    master_key: str,
    candidate_key: str,
) -> bool:
    """Validate an existing virtual key against LiteLLM `GET /key/info`."""
    if not candidate_key or candidate_key.strip().lower() in PLACEHOLDER_SECRET_VALUES:
        return False
    resp = client.get(
        f"{base_url.rstrip('/')}/key/info",
        headers=_auth_headers(master_key),
        params={"key": candidate_key},
    )
    return resp.status_code == 200


def ensure_virtual_keys(
    client: httpx.Client,
    base_url: str,
    master_key: str,
    team_ids: Mapping[str, str],
    kv_name: str | None,
    *,
    runner: CommandRunner = default_runner,
    dry_run: bool = False,
) -> dict[str, str]:
    """Ensure all 5 demo virtual keys exist, reusing valid Key Vault keys when present."""
    base = base_url.rstrip("/")
    headers = _auth_headers(master_key)
    resolved_keys: dict[str, str] = {}

    for spec in VIRTUAL_KEY_SPECS:
        env_var = spec["env_var"]
        secret_name = spec["secret_name"]
        team_alias = spec["team_alias"]
        key_alias = spec["key_alias"]

        existing_key = (
            get_keyvault_secret(kv_name, secret_name, runner=runner) if kv_name else None
        )
        if existing_key and _is_virtual_key_valid(client, base, master_key, existing_key):
            logger.info(
                "Reusing valid virtual key '%s' from Key Vault secret '%s'.",
                env_var,
                secret_name,
            )
            resolved_keys[env_var] = existing_key
            continue

        if dry_run:
            logger.info(
                "[DRY RUN] Would generate virtual key '%s' (alias='%s', team='%s') and store in KV '%s'.",
                env_var,
                key_alias,
                team_alias,
                secret_name,
            )
            resolved_keys[env_var] = f"<dry-run-{secret_name}>"
            continue

        if team_alias not in team_ids:
            raise KeyError(f"Missing team_id for team alias '{team_alias}'.")

        gen_payload = {
            "team_id": team_ids[team_alias],
            "key_alias": key_alias,
            "models": list(spec["models"]),
            "max_budget": spec["max_budget"],
            "rpm_limit": spec["rpm_limit"],
        }

        gen_resp = client.post(f"{base}/key/generate", headers=headers, json=gen_payload)
        if gen_resp.status_code in {400, 409} and (
            "already exists" in gen_resp.text.lower() or "alias" in gen_resp.text.lower()
        ):
            logger.warning(
                "Stale orphaned key alias '%s' found in LiteLLM; deleting and regenerating.",
                key_alias,
            )
            client.post(
                f"{base}/key/delete",
                headers=headers,
                json={"key_aliases": [key_alias]},
            )
            gen_resp = client.post(f"{base}/key/generate", headers=headers, json=gen_payload)

        gen_resp.raise_for_status()
        new_key = str(gen_resp.json()["key"])
        logger.info("Minted new virtual key '%s' (alias='%s').", env_var, key_alias)

        if kv_name:
            set_keyvault_secret(kv_name, secret_name, new_key, runner=runner)

        resolved_keys[env_var] = new_key

    return resolved_keys


# ---------------------------------------------------------------------------
# Step 5: Sync Open WebUI Key & Trigger ACA Revision Refresh
# ---------------------------------------------------------------------------


def sync_open_webui_key(
    rg: str,
    open_webui_app_name: str,
    kv_name: str | None,
    webui_key: str,
    *,
    runner: CommandRunner = default_runner,
    dry_run: bool = False,
) -> None:
    """Save `WEBUI_KEY` to Key Vault (`open-webui-api-key`) and refresh Open WebUI ACA revision."""
    if dry_run:
        logger.info(
            "[DRY RUN] Would sync 'open-webui-api-key' to Key Vault '%s' and update Container App '%s' in '%s'.",
            kv_name,
            open_webui_app_name,
            rg,
        )
        return

    if kv_name:
        set_keyvault_secret(kv_name, "open-webui-api-key", webui_key, runner=runner)
    else:
        secret_cmd = [
            "az",
            "containerapp",
            "secret",
            "set",
            "--name",
            open_webui_app_name,
            "--resource-group",
            rg,
            "--secrets",
            f"open-webui-api-key={webui_key}",
            "-o",
            "none",
        ]
        logger.info(
            "Updating ACA encrypted secret 'open-webui-api-key' on '%s' (Key Vault disabled).",
            open_webui_app_name,
        )
        secret_proc = runner(secret_cmd)
        if secret_proc.returncode != 0:
            stderr = _scrub_secrets(
                secret_proc.stderr or secret_proc.stdout, secrets=[webui_key]
            ).strip()
            # Azure CLI containerapp poll_status can drop idle sockets on Windows after ARM accepts the secret.
            if "10053" in stderr or "10054" in stderr or "Connection aborted" in stderr:
                logger.warning(
                    "Transient socket drop while polling `az containerapp secret set` on '%s'; continuing to revision update.",
                    open_webui_app_name,
                )
            else:
                raise RuntimeError(
                    f"Failed to set ACA secret on '{open_webui_app_name}' "
                    f"(rc={secret_proc.returncode}): {stderr}"
                )

    sync_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    cmd = [
        "az",
        "containerapp",
        "update",
        "--name",
        open_webui_app_name,
        "--resource-group",
        rg,
        "--set-env-vars",
        f"LITELLM_SEED_SYNC={sync_stamp}",
        "--no-wait",
        "-o",
        "none",
    ]
    logger.info(
        "Triggering ACA revision update for Open WebUI '%s' in resource group '%s'.",
        open_webui_app_name,
        rg,
    )
    logger.debug("Running: %s", _redact_command(cmd, secrets=[webui_key]))
    proc = runner(cmd)
    if proc.returncode != 0:
        stderr = _scrub_secrets(proc.stderr or proc.stdout, secrets=[webui_key]).strip()
        raise RuntimeError(
            f"Failed to update Open WebUI Container App '{open_webui_app_name}' "
            f"(rc={proc.returncode}): {stderr}"
        )


# ---------------------------------------------------------------------------
# Step 6: Deploy Microsoft Foundry ModelGateway Connection Bicep
# ---------------------------------------------------------------------------


def deploy_foundry_gateway_connection(
    rg: str,
    foundry_account: str,
    foundry_project: str,
    litellm_url: str,
    foundry_gw_key: str,
    template_path: Path | str = DEFAULT_GATEWAY_TEMPLATE_PATH,
    *,
    connection_name: str = DEFAULT_GATEWAY_CONNECTION_NAME,
    runner: CommandRunner = default_runner,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Deploy `infra/modules/foundry-gateway-connection.bicep` via `az deployment group create`."""
    normalized_url = litellm_url.rstrip("/")
    cmd = [
        "az",
        "deployment",
        "group",
        "create",
        "--resource-group",
        rg,
        "--name",
        f"foundry-gw-{connection_name}",
        "--template-file",
        str(template_path),
        "--parameters",
        f"foundryAccountName={foundry_account}",
        f"foundryProjectName={foundry_project}",
        f"connectionName={connection_name}",
        f"litellmTargetUrl={normalized_url}",
        f"litellmApiKey={foundry_gw_key}",
        "-o",
        "json",
    ]

    redacted = _redact_command(cmd, secrets=[foundry_gw_key])
    if dry_run:
        logger.info("[DRY RUN] Would run: %s", redacted)
        return {"connectionName": connection_name, "dry_run": True}

    logger.info(
        "Deploying Foundry ModelGateway connection '%s' to '%s/%s'.",
        connection_name,
        foundry_account,
        foundry_project,
    )
    logger.debug("Running: %s", redacted)

    proc = runner(cmd)
    if proc.returncode != 0:
        stderr = _scrub_secrets(proc.stderr or proc.stdout, secrets=[foundry_gw_key]).strip()
        raise RuntimeError(
            f"Failed to deploy Foundry ModelGateway connection '{connection_name}' "
            f"(rc={proc.returncode}): {stderr}"
        )

    output: dict[str, Any] = {}
    if proc.stdout and proc.stdout.strip():
        try:
            output = json.loads(proc.stdout)
        except json.JSONDecodeError:
            output = {}
    return {
        "connectionName": connection_name,
        "deployment": output,
    }


# ---------------------------------------------------------------------------
# Step 7: Microsoft Foundry Prompt Agent + Incoming A2A PATCH
# ---------------------------------------------------------------------------


def ensure_foundry_prompt_agent_and_a2a(
    client: httpx.Client,
    foundry_project_endpoint: str,
    gateway_connection_name: str,
    agent_name: str = DEFAULT_AGENT_NAME,
    bearer_token: str | None = None,
    *,
    runner: CommandRunner = default_runner,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create/update the Foundry Prompt Agent backed by ModelGateway and enable incoming A2A."""
    endpoint = foundry_project_endpoint.rstrip("/")
    model_ref = f"{gateway_connection_name}/demo-chat"
    versions_url = f"{endpoint}/agents/{agent_name}/versions?api-version=v1"
    patch_url = f"{endpoint}/agents/{agent_name}?api-version=v1"
    a2a_url = f"{endpoint}/agents/{agent_name}/endpoint/protocols/a2a"

    version_payload: dict[str, Any] = {
        "definition": {
            "kind": "prompt",
            "model": model_ref,
            "instructions": (
                "You are the Contoso Gateway Assistant running inside Microsoft Foundry "
                "and backed by LiteLLM ModelGateway. Provide concise, accurate answers."
            ),
        }
    }

    a2a_patch_payload: dict[str, Any] = {
        "agent_card": {
            "description": (
                "Microsoft Foundry Prompt Agent routed through LiteLLM ModelGateway "
                "and exposed over incoming A2A."
            ),
            "version": "1.0",
            "skills": [
                {
                    "id": "gateway-assistant",
                    "name": "Gateway Assistant",
                    "description": (
                        "Answers questions via Microsoft Foundry Prompt Agent backed by "
                        "the LiteLLM ModelGateway connection."
                    ),
                }
            ],
        },
        "agent_endpoint": {
            "protocols": ["responses", "a2a"],
        },
    }

    if dry_run:
        logger.info(
            "[DRY RUN] Would POST prompt agent '%s' (model='%s') to %s and PATCH incoming A2A at %s.",
            agent_name,
            model_ref,
            versions_url,
            patch_url,
        )
        return {
            "agent_name": agent_name,
            "model": model_ref,
            "a2a_url": a2a_url,
            "dry_run": True,
        }

    token = bearer_token or get_foundry_bearer_token(runner=runner)
    headers = _auth_headers(token)

    logger.info(
        "Creating/updating Foundry Prompt Agent '%s' backed by model '%s'.",
        agent_name,
        model_ref,
    )
    version_resp = client.post(versions_url, headers=headers, json=version_payload)
    version_resp.raise_for_status()
    version_body = version_resp.json() if version_resp.content else {}

    logger.info("Enabling incoming A2A protocol on Foundry agent '%s'.", agent_name)
    patch_resp = client.patch(patch_url, headers=headers, json=a2a_patch_payload)
    patch_resp.raise_for_status()
    patch_body = patch_resp.json() if patch_resp.content else {}

    return {
        "agent_name": agent_name,
        "model": model_ref,
        "a2a_url": a2a_url,
        "version_response": version_body,
        "a2a_response": patch_body,
    }


# ---------------------------------------------------------------------------
# Step 8: Register Foundry Agent in LiteLLM (DB Model + Hybrid A2A Auth)
# ---------------------------------------------------------------------------


def _upsert_litellm_foundry_model(
    client: httpx.Client,
    base: str,
    headers: Mapping[str, str],
    agent_name: str,
    model_payload: dict[str, Any],
) -> dict[str, Any]:
    """Idempotently register or update `foundry-demo-agent` as a LiteLLM DB model."""
    existing_model_id: str | None = None
    info_resp = client.get(f"{base}/model/info", headers=headers)
    if info_resp.status_code == 200:
        for item in _extract_list(info_resp.json(), "models"):
            if item.get("model_name") == agent_name:
                model_info = item.get("model_info")
                if isinstance(model_info, dict) and model_info.get("id"):
                    existing_model_id = str(model_info["id"])
                    break

    if existing_model_id:
        update_resp = client.post(
            f"{base}/model/{existing_model_id}/update",
            headers=headers,
            json=model_payload,
        )
        if update_resp.status_code in {200, 201}:
            logger.info(
                "Updated LiteLLM DB model '%s' (id=%s).", agent_name, existing_model_id
            )
            return update_resp.json() if update_resp.content else {"id": existing_model_id}
        if update_resp.status_code in {404, 405}:
            client.post(
                f"{base}/model/delete",
                headers=headers,
                json={"id": existing_model_id},
            )
        else:
            update_resp.raise_for_status()

    create_resp = client.post(f"{base}/model/new", headers=headers, json=model_payload)
    create_resp.raise_for_status()
    logger.info("Registered LiteLLM DB model '%s'.", agent_name)
    return create_resp.json() if create_resp.content else {"model_name": agent_name}


def _upsert_litellm_a2a_agent(
    client: httpx.Client,
    base: str,
    headers: Mapping[str, str],
    agent_name: str,
    agent_payload: dict[str, Any],
) -> dict[str, Any]:
    """Idempotently create/update an A2A agent in LiteLLM (`/v1/agents` with fallbacks)."""
    endpoint_prefix = "/v1/agents"
    existing_agent_id: str | None = None

    list_resp = client.get(f"{base}{endpoint_prefix}", headers=headers)
    if list_resp.status_code in {404, 405}:
        for fallback_prefix in ("/v2/agents", "/agents"):
            list_resp = client.get(f"{base}{fallback_prefix}", headers=headers)
            if list_resp.status_code not in {404, 405}:
                endpoint_prefix = fallback_prefix
                break

    if list_resp.status_code == 200:
        for item in _extract_list(list_resp.json(), "agents"):
            if item.get("agent_name") == agent_name:
                existing_id = item.get("agent_id") or item.get("id")
                if existing_id:
                    existing_agent_id = str(existing_id)
                break

    if existing_agent_id:
        upd_resp = client.put(
            f"{base}{endpoint_prefix}/{existing_agent_id}",
            headers=headers,
            json=agent_payload,
        )
        if upd_resp.status_code in {200, 201}:
            logger.info(
                "Updated LiteLLM A2A agent '%s' via %s/%s.",
                agent_name,
                endpoint_prefix,
                existing_agent_id,
            )
            return upd_resp.json() if upd_resp.content else {"agent_id": existing_agent_id}
        if upd_resp.status_code in {404, 405}:
            client.delete(
                f"{base}{endpoint_prefix}/{existing_agent_id}",
                headers=headers,
            )
        else:
            upd_resp.raise_for_status()

    post_resp = client.post(f"{base}{endpoint_prefix}", headers=headers, json=agent_payload)
    if post_resp.status_code in {404, 405}:
        for fallback_prefix in ("/v2/agents", "/agents"):
            if fallback_prefix == endpoint_prefix:
                continue
            post_resp = client.post(
                f"{base}{fallback_prefix}", headers=headers, json=agent_payload
            )
            if post_resp.status_code not in {404, 405}:
                endpoint_prefix = fallback_prefix
                break

    post_resp.raise_for_status()
    logger.info("Registered LiteLLM A2A agent '%s' via %s.", agent_name, endpoint_prefix)
    return post_resp.json() if post_resp.content else {"agent_name": agent_name}


def register_foundry_agent_in_litellm(
    client: httpx.Client,
    base_url: str,
    master_key: str,
    foundry_project_endpoint: str,
    agent_name: str,
    foundry_account_key: str | None,
    a2a_client_id: str | None,
    a2a_client_secret: str | None,
    tenant_id: str | None,
    a2a_bearer_token: str | None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Register the Foundry Prompt Agent in LiteLLM as both a DB model and an A2A agent.

    Implements `hybrid_optional_sp` auth:
      - Service Principal mode when `a2a_client_id` & `a2a_client_secret` are provided.
      - On-demand Entra token fallback (`azure_ad_token`) otherwise, with clear guidance
        to run `--refresh-a2a-token` before a live A2A demo.
    """
    base = base_url.rstrip("/")
    endpoint = foundry_project_endpoint.rstrip("/")
    headers = _auth_headers(master_key)
    use_sp = bool(a2a_client_id and a2a_client_secret)

    # 1. LiteLLM DB model route (`azure_ai/agents/<agent_name>`)
    model_litellm_params: dict[str, Any] = {
        "model": f"azure_ai/agents/{agent_name}",
        "api_base": endpoint,
    }
    if use_sp:
        model_litellm_params["client_id"] = a2a_client_id
        model_litellm_params["client_secret"] = a2a_client_secret
        if tenant_id:
            model_litellm_params["tenant_id"] = tenant_id
    elif foundry_account_key:
        model_litellm_params["api_key"] = foundry_account_key
    elif a2a_bearer_token:
        model_litellm_params["azure_ad_token"] = a2a_bearer_token

    model_payload: dict[str, Any] = {
        "model_name": agent_name,
        "litellm_params": model_litellm_params,
    }

    # 2. LiteLLM A2A agent registration (`agentCard/v1.0`, non-streaming)
    a2a_url = f"{endpoint}/agents/{agent_name}/endpoint/protocols/a2a"
    a2a_litellm_params: dict[str, Any] = {
        "agent_card_path": "agentCard/v1.0",
    }

    if use_sp:
        auth_mode = "service_principal"
        if tenant_id:
            a2a_litellm_params["tenant_id"] = tenant_id
        a2a_litellm_params["client_id"] = a2a_client_id
        a2a_litellm_params["client_secret"] = a2a_client_secret
        logger.info(
            "Using Service Principal auth (client_id=%s) for Foundry A2A agent '%s'.",
            a2a_client_id,
            agent_name,
        )
    elif a2a_bearer_token:
        auth_mode = "on_demand_token"
        a2a_litellm_params["azure_ad_token"] = a2a_bearer_token
        logger.info(
            "Using on-demand Entra token fallback for Foundry A2A agent '%s' "
            "(FOUNDRY_A2A_CLIENT_ID / FOUNDRY_A2A_CLIENT_SECRET not configured). "
            "Run `python scripts/seed_demo.py --refresh-a2a-token` right before a live A2A demo "
            "to refresh the short-lived bearer token.",
            agent_name,
        )
    else:
        raise ValueError(
            "Foundry A2A registration requires either Service Principal credentials "
            "(a2a_client_id + a2a_client_secret) or an on-demand a2a_bearer_token."
        )

    agent_payload: dict[str, Any] = {
        "agent_name": agent_name,
        "agent_card_params": {
            "protocolVersion": "1.0",
            "name": "Foundry Demo Agent",
            "description": (
                "Microsoft Foundry Prompt Agent routed through LiteLLM ModelGateway "
                "and exposed over incoming A2A."
            ),
            "url": a2a_url,
            "version": "1.0",
            "capabilities": {"streaming": False},
            "defaultInputModes": ["text"],
            "defaultOutputModes": ["text"],
            "skills": [
                {
                    "id": "gateway-assistant",
                    "name": "Gateway Assistant",
                    "description": (
                        "Answers questions via Microsoft Foundry Prompt Agent backed by "
                        "the LiteLLM ModelGateway connection."
                    ),
                    "tags": ["foundry", "gateway"],
                }
            ],
        },
        "litellm_params": a2a_litellm_params,
    }

    if dry_run:
        logger.info(
            "[DRY RUN] Would register LiteLLM model '%s' and A2A agent '%s' (auth_mode=%s, url=%s).",
            agent_name,
            agent_name,
            auth_mode,
            a2a_url,
        )
        return {
            "auth_mode": auth_mode,
            "model_name": agent_name,
            "agent_name": agent_name,
            "a2a_url": a2a_url,
            "dry_run": True,
        }

    model_result = _upsert_litellm_foundry_model(client, base, headers, agent_name, model_payload)
    agent_result = _upsert_litellm_a2a_agent(client, base, headers, agent_name, agent_payload)

    return {
        "auth_mode": auth_mode,
        "model_name": agent_name,
        "agent_name": agent_name,
        "a2a_url": a2a_url,
        "model_response": model_result,
        "agent_response": agent_result,
    }


# ---------------------------------------------------------------------------
# Step 9: Write `.env.demo`
# ---------------------------------------------------------------------------


def _format_env_value(value: Any) -> str:
    text = "" if value is None else str(value)
    if any(ch in text for ch in (" ", "\t", "#", '"', "'", "\n", "\r")):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'
    return text


def write_demo_env(output_path: Path | str, env_dict: Mapping[str, Any]) -> Path:
    """Write `.env.demo` containing all canonical demo endpoints, keys, and resource names."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    lines: list[str] = [
        "# Auto-generated by scripts/seed_demo.py — DO NOT COMMIT (gitignored via .env.*)",
    ]
    written: set[str] = set()
    for key in DEMO_ENV_KEYS:
        lines.append(f"{key}={_format_env_value(env_dict.get(key, ''))}")
        written.add(key)

    for key in sorted(env_dict.keys()):
        if key not in written:
            lines.append(f"{key}={_format_env_value(env_dict[key])}")

    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass

    logger.info("Wrote demo environment file to %s.", target)
    return target


# ---------------------------------------------------------------------------
# CLI orchestration
# ---------------------------------------------------------------------------


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Idempotent post-deploy bootstrap for LiteLLM OSS + Microsoft Foundry demo."
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Optional .env file to load in addition to `azd env get-values` and OS env.",
    )
    parser.add_argument(
        "--refresh-a2a-token",
        action="store_true",
        help="Refresh only the short-lived Entra bearer token for the Foundry A2A agent in LiteLLM.",
    )
    parser.add_argument(
        "--skip-foundry",
        action="store_true",
        help="Skip Foundry ModelGateway deployment, Prompt Agent setup, and A2A registration.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log planned actions without mutating LiteLLM, Key Vault, ACA, Foundry, or .env.demo.",
    )
    parser.add_argument(
        "--output-env",
        type=Path,
        default=Path(".env.demo"),
        help="Output path for the generated demo environment file (default: .env.demo).",
    )
    parser.add_argument(
        "--readiness-timeout",
        type=int,
        default=180,
        help="Maximum seconds to wait for LiteLLM /health/readiness (default: 180).",
    )
    parser.add_argument(
        "--template-path",
        type=Path,
        default=DEFAULT_GATEWAY_TEMPLATE_PATH,
        help="Path to infra/modules/foundry-gateway-connection.bicep.",
    )
    return parser.parse_args(argv)


def run_seed(
    args: argparse.Namespace,
    *,
    client: httpx.Client | None = None,
    runner: CommandRunner = default_runner,
    os_env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Execute the full idempotent seed workflow (or `--refresh-a2a-token` fast path)."""
    env = load_environment(env_file=args.env_file, os_env=os_env, runner=runner)

    litellm_url = _first_non_empty(
        env,
        "LITELLM_URL",
        "SERVICE_LITELLM_PROXY_URI",
        "LITELLM_PROXY_URL",
        "LITELLM_BASE_URL",
    ).rstrip("/")
    if not litellm_url:
        raise ValueError(
            "Missing LITELLM_URL (or SERVICE_LITELLM_PROXY_URI) in environment / azd values."
        )

    rg = _first_non_empty(
        env,
        "AZURE_RESOURCE_GROUP",
        "RESOURCE_GROUP_NAME",
        "AZURE_RESOURCE_GROUP_NAME",
    )
    use_kv_secrets = env.get("USE_KEY_VAULT_SECRETS", "true").strip().lower() not in {
        "false",
        "0",
        "no",
    }
    kv_name = (
        _first_non_empty(
            env,
            "AZURE_KEY_VAULT_NAME",
            "KEY_VAULT_NAME",
            "KEYVAULT_NAME",
        )
        if use_kv_secrets
        else ""
    )
    if not use_kv_secrets:
        logger.info("USE_KEY_VAULT_SECRETS=false: skipping Key Vault data-plane reads/writes.")
    open_webui_url = _first_non_empty(
        env,
        "OPEN_WEBUI_URL",
        "SERVICE_OPEN_WEBUI_URI",
        "OPEN_WEBUI_URI",
    ).rstrip("/")
    open_webui_app_name = _first_non_empty(
        env,
        "OPEN_WEBUI_APP_NAME",
        "OPEN_WEBUI_CONTAINER_APP_NAME",
        default=DEFAULT_OPEN_WEBUI_APP_NAME,
    )
    foundry_account = _first_non_empty(
        env, "FOUNDRY_ACCOUNT_NAME", "AZURE_FOUNDRY_ACCOUNT_NAME"
    )
    foundry_project = _first_non_empty(
        env, "FOUNDRY_PROJECT_NAME", "AZURE_FOUNDRY_PROJECT_NAME"
    )
    foundry_project_endpoint = _first_non_empty(
        env, "FOUNDRY_PROJECT_ENDPOINT", "AZURE_FOUNDRY_PROJECT_ENDPOINT"
    ).rstrip("/")
    if not foundry_project_endpoint and foundry_account and foundry_project:
        foundry_project_endpoint = (
            f"https://{foundry_account}.services.ai.azure.com/api/projects/{foundry_project}"
        )

    gateway_connection_name = _first_non_empty(
        env,
        "FOUNDRY_GATEWAY_CONNECTION_NAME",
        default=DEFAULT_GATEWAY_CONNECTION_NAME,
    )
    agent_name = _first_non_empty(
        env, "FOUNDRY_AGENT_NAME", default=DEFAULT_AGENT_NAME
    )
    app_insights_name = _first_non_empty(
        env,
        "APPLICATIONINSIGHTS_NAME",
        "APP_INSIGHTS_NAME",
        "AZURE_APPLICATION_INSIGHTS_NAME",
    )

    a2a_client_id = _first_non_empty(env, "FOUNDRY_A2A_CLIENT_ID")
    a2a_client_secret = _first_non_empty(env, "FOUNDRY_A2A_CLIENT_SECRET")
    if a2a_client_id and not a2a_client_secret and kv_name:
        a2a_client_secret = (
            get_keyvault_secret(kv_name, "foundry-a2a-client-secret", runner=runner) or ""
        )
    tenant_id = (
        get_azure_tenant_id(env, runner=runner)
        if (a2a_client_id and a2a_client_secret)
        else _first_non_empty(env, "AZURE_TENANT_ID", "FOUNDRY_A2A_TENANT_ID")
    )

    master_key = (
        env.get("LITELLM_MASTER_KEY", "").strip() or "<dry-run-master-key>"
        if args.dry_run
        else resolve_master_key(env, kv_name or None, runner=runner)
    )

    owns_client = client is None
    http_client = client or httpx.Client(timeout=30.0)
    try:
        if args.refresh_a2a_token:
            if not foundry_project_endpoint:
                raise ValueError(
                    "FOUNDRY_PROJECT_ENDPOINT (or FOUNDRY_ACCOUNT_NAME + FOUNDRY_PROJECT_NAME) "
                    "is required for --refresh-a2a-token."
                )
            if not args.dry_run:
                wait_for_readiness(http_client, litellm_url, timeout_s=args.readiness_timeout)
            bearer_token = (
                "<dry-run-foundry-token>"
                if args.dry_run
                else get_foundry_bearer_token(runner=runner)
            )
            foundry_account_key = _first_non_empty(env, "FOUNDRY_ACCOUNT_KEY")
            if not foundry_account_key and kv_name and not args.dry_run:
                foundry_account_key = (
                    get_keyvault_secret(kv_name, "foundry-account-key", runner=runner) or ""
                )
            a2a_result = register_foundry_agent_in_litellm(
                http_client,
                litellm_url,
                master_key,
                foundry_project_endpoint,
                agent_name,
                foundry_account_key or None,
                a2a_client_id or None,
                a2a_client_secret or None,
                tenant_id or None,
                bearer_token,
                dry_run=args.dry_run,
            )
            logger.info("Refreshed Foundry A2A registration for '%s'.", agent_name)
            return {"refreshed_a2a": a2a_result}

        # Step 1: Readiness check
        if args.dry_run:
            logger.info("[DRY RUN] Would poll readiness at %s/health/readiness.", litellm_url)
        else:
            wait_for_readiness(http_client, litellm_url, timeout_s=args.readiness_timeout)

        # Step 2: Teams
        team_ids = ensure_teams(http_client, litellm_url, master_key, dry_run=args.dry_run)

        # Step 3: Scoped MCP toolsets
        mcp_result = ensure_mcp_toolsets(
            http_client,
            litellm_url,
            master_key,
            team_ids=team_ids,
            dry_run=args.dry_run,
        )

        # Step 4: Virtual keys (Key Vault reuse or mint)
        virtual_keys = ensure_virtual_keys(
            http_client,
            litellm_url,
            master_key,
            team_ids,
            kv_name or None,
            runner=runner,
            dry_run=args.dry_run,
        )

        # Step 5: Sync Open WebUI key + refresh ACA revision
        if rg and open_webui_app_name and virtual_keys.get("WEBUI_KEY"):
            sync_open_webui_key(
                rg,
                open_webui_app_name,
                kv_name or None,
                virtual_keys["WEBUI_KEY"],
                runner=runner,
                dry_run=args.dry_run,
            )
        else:
            logger.info("Skipping Open WebUI ACA sync (missing resource group or app name).")

        # Steps 6-8: Microsoft Foundry wiring (ModelGateway + Prompt Agent + LiteLLM A2A)
        foundry_result: dict[str, Any] = {}
        if args.skip_foundry:
            logger.info("Skipping Foundry ModelGateway and Prompt Agent/A2A setup (--skip-foundry).")
        else:
            if rg and foundry_account and foundry_project:
                foundry_result["gateway_connection"] = deploy_foundry_gateway_connection(
                    rg,
                    foundry_account,
                    foundry_project,
                    litellm_url,
                    virtual_keys["FOUNDRY_GW_KEY"],
                    args.template_path,
                    connection_name=gateway_connection_name,
                    runner=runner,
                    dry_run=args.dry_run,
                )
            else:
                logger.warning(
                    "Skipping Foundry ModelGateway Bicep deployment (missing RG/account/project)."
                )

            if foundry_project_endpoint:
                bearer_token = (
                    "<dry-run-foundry-token>"
                    if args.dry_run
                    else get_foundry_bearer_token(runner=runner)
                )
                foundry_result["prompt_agent"] = ensure_foundry_prompt_agent_and_a2a(
                    http_client,
                    foundry_project_endpoint,
                    gateway_connection_name,
                    agent_name=agent_name,
                    bearer_token=bearer_token,
                    runner=runner,
                    dry_run=args.dry_run,
                )
                foundry_account_key = _first_non_empty(env, "FOUNDRY_ACCOUNT_KEY")
                if not foundry_account_key and kv_name and not args.dry_run:
                    foundry_account_key = (
                        get_keyvault_secret(kv_name, "foundry-account-key", runner=runner) or ""
                    )
                foundry_result["litellm_registration"] = register_foundry_agent_in_litellm(
                    http_client,
                    litellm_url,
                    master_key,
                    foundry_project_endpoint,
                    agent_name,
                    foundry_account_key or None,
                    a2a_client_id or None,
                    a2a_client_secret or None,
                    tenant_id or None,
                    bearer_token,
                    dry_run=args.dry_run,
                )
            else:
                logger.warning(
                    "Skipping Foundry Prompt Agent and A2A registration (missing FOUNDRY_PROJECT_ENDPOINT)."
                )

        # Step 9: Write `.env.demo`
        demo_env: dict[str, str] = {
            "LITELLM_URL": litellm_url,
            "OPEN_WEBUI_URL": open_webui_url,
            "LITELLM_MASTER_KEY": master_key,
            "ENG_KEY": virtual_keys.get("ENG_KEY", ""),
            "MKT_KEY": virtual_keys.get("MKT_KEY", ""),
            "SANDBOX_KEY": virtual_keys.get("SANDBOX_KEY", ""),
            "FOUNDRY_GW_KEY": virtual_keys.get("FOUNDRY_GW_KEY", ""),
            "WEBUI_KEY": virtual_keys.get("WEBUI_KEY", ""),
            "FOUNDRY_PROJECT_ENDPOINT": foundry_project_endpoint,
            "FOUNDRY_ACCOUNT_NAME": foundry_account,
            "FOUNDRY_PROJECT_NAME": foundry_project,
            "FOUNDRY_GATEWAY_CONNECTION_NAME": gateway_connection_name,
            "FOUNDRY_AGENT_NAME": agent_name,
            "APPLICATIONINSIGHTS_NAME": app_insights_name,
        }

        if args.dry_run:
            logger.info("[DRY RUN] Would write demo env file to %s.", args.output_env)
        else:
            write_demo_env(args.output_env, demo_env)

        return {
            "team_ids": team_ids,
            "mcp": mcp_result,
            "virtual_keys": virtual_keys,
            "foundry": foundry_result,
            "demo_env": demo_env,
        }
    finally:
        if owns_client:
            http_client.close()


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = parse_args(argv)
    try:
        run_seed(args)
    except Exception as exc:
        logger.error("Demo bootstrap failed: %s", exc)
        return 1
    logger.info("Demo bootstrap completed successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
