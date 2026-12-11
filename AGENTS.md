# AGENTS.md — Repository Guide for Coding Agents

This file gives coding agents the architecture context, verified commands, and hard-won Azure/LiteLLM/Foundry invariants needed to work safely and effectively in `rmoreirao/litellm-azure`.

---

## 1. Repository Overview

Self-sufficient, single-Resource-Group Azure POC and 12-scenario demo deploying **LiteLLM Proxy (Open-Source only)** on **Azure Container Apps (ACA)** paired with **Microsoft Foundry**—with **no WAF, no Azure Front Door, no VNet, no Redis, no LiteLLM Enterprise license, and no local Docker required**.

### Directory Map
- `azure.yaml` — `azd` project definition (`litellm-proxy` and `sample-mcp` built remotely in ACR via `docker.remoteBuild: true`; `postdeploy` hook runs `scripts/seed_demo.py`).
- `infra/main.bicep` & `infra/main.parameters.json` — Subscription-scoped Bicep entry point provisioning `rg-<env>` and all modules.
- `infra/modules/`:
  - `identity.bicep` — Single User-Assigned Managed Identity (`uami-litellm`).
  - `observability.bicep` — Log Analytics Workspace + workspace-based Application Insights.
  - `data.bicep` — Basic ACR (`AcrPull`), RBAC Key Vault, and PostgreSQL Flexible Server (`Burstable`, Entra ID only).
  - `foundry.bicep` — Microsoft Foundry Account (`AIServices`, `disableLocalAuth: true`), Project, 3 sequentially chained model deployments, App Insights connection, Azure AI Content Safety (`F0`/`S0`, `disableLocalAuth: true`), and RBAC.
  - `aca.bicep` — ACA Environment (Managed OTel Agent -> App Insights), external `litellm-proxy` and `open-webui` (optional `allowedIpRanges`), and internal-only `sample-mcp`, `presidio-analyzer`, and `presidio-anonymizer`.
  - `foundry-gateway-connection.bicep` — Post-seed Foundry `ModelGateway` connection (`category: 'ModelGateway'`) pointing Foundry back to LiteLLM `/v1`.
- `litellm/` — `config.yaml`, thin non-root `Dockerfile`, and `azure_entra_content_safety.py` (Entra ID subclasses of LiteLLM's Prompt Shield & Text Moderation guardrails).
- `sample-mcp/` — Internal Python FastMCP HTTP demo server (`:8000`, `/mcp` + `/health`) exposing 3 read-only tools (`lookup_order`, `get_product_catalog`, `calculate_discount`) and 1 restricted write tool (`issue_refund`) + unit tests.
- `scripts/` — Idempotent post-deploy bootstrap `seed_demo.py` (Teams, Virtual Keys, Budgets, MCP Toolsets, Open WebUI key sync, Foundry ModelGateway connection, Foundry Prompt Agent + incoming A2A PATCH, LiteLLM agent registration, `.env.demo` generation) + unit tests.
- `demo/` — `demo-guide.md` (12-scenario presenter runbook), `scenarios.http` (REST Client file), `run_demo.py` (automated CLI runner), and unit tests.
- `PROPOSAL.md` & `README.md` — Architecture proposal, OSS vs. Enterprise matrix, quickstart, and POC-to-Production checklist.

---

## 2. Verified Build, Lint & Test Commands

### Bicep Validation
Always use **`az bicep`** (Bicep CLI `0.46+`) rather than any older standalone `bicep` binary on PATH:
```powershell
az bicep build --file infra\main.bicep --stdout | Out-Null
az bicep lint --file infra\main.bicep
Get-ChildItem infra\modules\*.bicep | ForEach-Object {
    az bicep build --file $_.FullName --stdout | Out-Null
    az bicep lint --file $_.FullName
}
```
Every template must build and lint with **0 errors and 0 warnings**. Never commit compiled ARM `.json` outputs (only `infra/main.parameters.json` is tracked).

### Python Unit Tests
Run all 3 suites together (all unit tests use `httpx.MockTransport` and injected command runners—zero live Azure calls):
```powershell
uv run --offline --with mcp --with starlette --with uvicorn --with httpx --with pytest pytest sample-mcp\tests scripts\tests demo\tests -v
```
*(Omit `--offline` if `uv` cache is cold and PyPI is reachable.)*

### Cross-File Parity Invariants
Whenever editing config, Bicep, MCP tools, or seed/demo scripts, verify:
1. Every `os.environ/<VAR>` in `litellm/config.yaml` is declared in `infra/modules/aca.bicep` (`litellmProxy` container env).
2. Every service in `azure.yaml` (`litellm-proxy`, `sample-mcp`) matches an `'azd-service-name'` tag in `infra/modules/aca.bicep`.
3. Every key in `infra/main.parameters.json` exists as a `param` in `infra/main.bicep`.
4. Parameter names passed by `scripts/seed_demo.py` (`deploy_foundry_gateway_connection`) match `infra/modules/foundry-gateway-connection.bicep`.
5. Tool names in `sample-mcp/server.py` match `MCP_TOOLSETS` in `scripts/seed_demo.py` and Scenario 9 in `demo/run_demo.py`.

---

## 3. Critical Architectural Invariants & Known Gotchas

Do **not** regress these verified behaviors:

1. **LiteLLM OSS-Only Boundary**
   - Do not enable LiteLLM Enterprise-only features (`key_management_system: azure_key_vault`, per-team/key guardrail policy attachments, Organizations hierarchy, >5-user SSO/SCIM, built-in Audit Logs).
   - Use ACA native Key Vault secret refs (or ACA encrypted secrets when `useKeyVaultSecrets=false`), global/per-request guardrails, and Teams as the top-level tenant boundary.

2. **LiteLLM Image & ACR Remote Builds (No BuildKit)**
   - Pin `ghcr.io/berriai/litellm:v1.112.1` in `litellm/Dockerfile`. Starting in `v1.111+`, `ghcr.io/berriai/litellm` is the unified non-root Wolfi image (`USER 65532`); `ghcr.io/berriai/litellm-non_root` stopped at `v1.110.4`.
   - Never use BuildKit-only Dockerfile flags (`COPY --chmod=...`)—ACR Tasks (`docker.remoteBuild: true`) runs the classic Docker builder and rejects `--chmod`.

3. **100% Passwordless Entra ID & `disableLocalAuth: true` Policy**
   - Enterprise/MCAP Azure subscriptions enforce `disableLocalAuth: true` on Cognitive Services (`AIServices` and `ContentSafety`). Never add `listKeys()` calls in `infra/modules/foundry.bicep`.
   - Keep `enable_azure_ad_token_refresh: true` in `litellm/config.yaml` so keyless `azure/*` and `azure_ai/*` calls authenticate via `DefaultAzureCredential` (`AZURE_CLIENT_ID` -> `uami-litellm`).
   - LiteLLM's built-in `azure/prompt_shield` and `azure/text_moderations` send `Ocp-Apim-Subscription-Key`; keep `litellm/azure_entra_content_safety.py` (which subclasses LiteLLM's built-in hooks and overrides only `_post_to_content_safety` to use `DefaultAzureCredential` with `Cognitive Services User` RBAC).

4. **Key Vault `publicNetworkAccess: Disabled` Policy Fallback**
   - Some subscriptions force `publicNetworkAccess: Disabled` on Key Vault via Azure Policy, blocking Key Vault data-plane access when no VNet/Private Link exists.
   - Preserve `useKeyVaultSecrets` (`USE_KEY_VAULT_SECRETS`, default `true`) in `main.bicep`, `aca.bicep`, and `scripts/seed_demo.py` so setting `USE_KEY_VAULT_SECRETS=false` cleanly uses ACA encrypted secrets instead of failing revision provisioning.

5. **Foundry Deployment Serialization & Regional Quota Flexibility**
   - Cognitive Services rejects concurrent child mutations. Keep `foundryAccount` -> `foundryProject` -> `primaryChatDeployment` -> `secondaryDeployment` -> `embeddingDeployment` strictly chained with `dependsOn` in `infra/modules/foundry.bicep`.
   - Before deploying to a region, check live non-deprecating `AIServices` `GlobalStandard` models & quotas (`az cognitiveservices model list` / `usage list`), existing Content Safety `F0` usage (1 per subscription), and PostgreSQL SKU capacity.
   - Keep `postgresLocation` (e.g., `northeurope` when `swedencentral` lacks Burstable capacity), `postgresSkuName`, `postgresSkuTier`, `contentSafetySku`, and model names/versions parameterized. Note that changing `postgresLocation` uses a location-salted server name to avoid global DNS collision with failed stubs.

6. **PostgreSQL Entra-Only Auth & MCAP Overnight Auto-Stop**
   - PostgreSQL Flexible Server has `activeDirectoryAuth: Enabled`, `passwordAuth: Disabled`, and declares `uami-litellm` as Entra admin so `AZURE_POSTGRESQL_AUTH=True` runs Prisma migrations on first boot with zero manual SQL.
   - Keep `timeoutSeconds: 5` on ACA `Readiness`/`Liveness` probes (default `1s` causes false failures on cross-region Postgres calls).
   - On MCAP subscriptions, PostgreSQL may auto-stop overnight. If `/health/readiness` times out, check `az postgres flexible-server show`, start the server, and restart the active `litellm-proxy` revision.

7. **ACA Managed OpenTelemetry Agent**
   - Do **not** hardcode `OTEL_ENDPOINT=http://otel.service.k8se-apps:43178/...` in `infra/modules/aca.bicep`. Workload-profile ACA environments automatically inject `OTEL_EXPORTER_OTLP_ENDPOINT` (`http://k8se-otel.k8se-apps.svc.cluster.local:4317`), which LiteLLM OTel v2 (`LITELLM_OTEL_V2=true`) uses natively.
   - Workspace-based App Insights stores traces in `AppRequests` and `AppDependencies` (metadata-only by default—never enable prompt-content capture in demos).

8. **Sample MCP Server (`sample-mcp/`)**
   - Keep `"mcp>=1.9.0,<2"` pinned in `sample-mcp/pyproject.toml` (`mcp 2.x` removed `mcp.server.fastmcp`).
   - Keep `sample-mcp` internal-only (`external: false`) and `minReplicas: 0` in `aca.bicep` so pre-deploy `azd provision` never stalls probing the placeholder image; after `azd deploy`, scale `sample-mcp` to `min-replicas 1` if needed for warm demo latency.

9. **Foundry `ModelGateway` Connection & A2A Registration**
   - Keep **Static Model Catalog (`models: [...]`)** in `infra/modules/foundry-gateway-connection.bicep` with `target: '${normalizedTargetUrl}/v1'` and `deploymentInPath: 'false'`. Do **not** switch back to `modelDiscovery` (`GET /v1/models/{deploymentName}`)—LiteLLM rejects `GET /v1/models/{id}` with `401 Unauthorized` for non-admin virtual keys.
   - Never hardcode `agents:` in `litellm/config.yaml`. `scripts/seed_demo.py` creates the Foundry Prompt Agent (`POST .../agents/{name}/versions?api-version=v1`), enables incoming A2A (`PATCH .../agents/{name}?api-version=v1`), and registers both the DB model (`azure_ai/agents/{name}`) and the A2A agent via **`/v1/agents`** using the full `AgentConfig` / `AgentCard` schema (`agent_card_params`, `capabilities.streaming: false`, `agent_card_path: agentCard/v1.0`).
   - In LiteLLM `v1.112.1`, local cache hits emit `x-litellm-cache-key` + `x-litellm-response-cost: 0.0` (rather than only `x-litellm-cache-hit`).

10. **Windows Azure CLI Polling Resilience & `azd` Auth Alignment**
    - Always align `azd` to `az` CLI before provisioning (`azd config set auth.useAzCliAuth true`) so `azd` and `az` never split across two tenants/subscriptions.
    - Keep `--no-wait` on `az containerapp update` and transient socket-drop (`WinError 10053`/`10054`) handling in `scripts/seed_demo.py`.

---

## 4. Live Deployment & Demo Workflow

```powershell
# 1. Align azd to active az CLI login & create/select env
azd config set auth.useAzCliAuth true
azd env new <env-name> --no-prompt
azd env set AZURE_LOCATION swedencentral
azd env set AZURE_PRINCIPAL_ID (az ad signed-in-user show --query id -o tsv)
# Set strong random secrets: LITELLM_MASTER_KEY, LITELLM_SALT_KEY, LITELLM_UI_PASSWORD
# Optional overrides for policy/capacity-constrained subscriptions:
#   azd env set USE_KEY_VAULT_SECRETS false
#   azd env set POSTGRES_LOCATION northeurope

# 2. Provision infra, remote-build containers, deploy ACA apps, and run seed_demo.py
azd up --no-prompt

# 3. Before a live A2A demo (when running without an Entra Service Principal)
python scripts/seed_demo.py --refresh-a2a-token

# 4. Validate all 12 demo scenarios end-to-end
python demo/run_demo.py --env-file .env.demo --scenario all

# 5. Clean teardown when finished
azd down --purge
```

---

## 5. Security & Git Hygiene
- **Never commit** `.env.demo`, `.azure/`, API keys, passwords, or tenant-specific secrets (already excluded in `.gitignore`).
- **Never print** raw secrets (`LITELLM_MASTER_KEY`, `LITELLM_SALT_KEY`, virtual keys, bearer tokens, or UI passwords) in logs, tests, or CLI output; preserve `_scrub_secrets` / `_redact_command` in `scripts/seed_demo.py`.
