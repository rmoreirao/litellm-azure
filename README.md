# LiteLLM OSS + Microsoft Foundry on Azure Container Apps

Self-sufficient, single-Resource-Group POC and demo repository (`rmoreirao/litellm-azure`) deploying **LiteLLM Proxy (Open-Source)** on **Azure Container Apps (ACA)** with **Microsoft Foundry**, **PostgreSQL Flexible Server (Entra ID)**, **Azure AI Content Safety (`F0`)**, **Microsoft Presidio**, an internal **FastMCP** server, **Open WebUI**, and **OpenTelemetry v2 -> Application Insights**—covering **12 end-to-end demo scenarios** with zero LiteLLM Enterprise license, no VNet/Front Door/WAF/Redis overhead, and **no local Docker required**.

> See [`PROPOSAL.md`](PROPOSAL.md) for the full architecture diagram, Azure resource inventory, LiteLLM OSS vs. Azure-native feature matrix, and the POC-to-Production graduation checklist.

---

## What This Repo Deploys

| Layer | Components |
| --- | --- |
| **External ACA Apps** | `litellm-proxy` (OSS proxy, `/ui` Admin Dashboard, MCP & A2A Gateways, local cache), `open-webui` (pre-wired chat UI) — optional ingress IP allowlist |
| **Internal ACA Apps** | `sample-mcp` (FastMCP HTTP demo server with read/write tools), `presidio-analyzer`, `presidio-anonymizer` |
| **AI & Safety** | Microsoft Foundry Account & Project, 3 parameterized model deployments (`gpt-4.1-mini`, `DeepSeek-R1`, `text-embedding-3-small`), post-seed `ModelGateway` connection, Foundry Prompt Agent + A2A, Azure AI Content Safety (`F0`) |
| **Data, Identity & Supply Chain** | Single User-Assigned Managed Identity (`uami-litellm`), PostgreSQL Flexible Server `B1ms` (passwordless Entra ID auth), Key Vault (RBAC + ACA native secret refs), Basic ACR (remote builds) |
| **Observability** | ACA Managed OpenTelemetry Agent -> Application Insights + Log Analytics Workspace |

---

## Prerequisites

- **Azure CLI** (`az` >= 2.65) with Bicep CLI (`az bicep install` / `az bicep upgrade`)
- **Azure Developer CLI** (`azd` >= 1.11)
- **Python 3.12+** (and optionally [`uv`](https://docs.astral.sh/uv/) for fast local test environments)
- An **Azure subscription** with Microsoft Foundry model quota in `swedencentral` (or another Foundry-supported region)
- **No local Docker required:** `azure.yaml` sets `docker.remoteBuild: true` so `litellm-proxy` and `sample-mcp` build remotely in Azure Container Registry.

---

## Quickstart: One-Command Deploy & Teardown

### 1. Authenticate and Select Region

```bash
az login
azd auth login
azd env new litellm-demo
azd env set AZURE_LOCATION swedencentral
```

### 2. Deploy Everything (Infra + Remote Builds + Demo Seed)

```bash
azd up
```

`azd up` provisions the single Resource Group (`infra/main.bicep`), remotely builds `litellm-proxy` and `sample-mcp` in ACR, deploys all 5 Container Apps, and automatically runs the `postdeploy` hook (`scripts/seed_demo.py`) to create demo teams, virtual keys, hard budgets, MCP toolsets, the Foundry `ModelGateway` connection, and the Foundry Prompt Agent + A2A registration.

### 3. Run the 12 Demo Scenarios

```bash
python demo/run_demo.py
```

Or walk through the live presenter runbook in [`demo/demo-guide.md`](demo/demo-guide.md) and interactive requests in [`demo/scenarios.http`](demo/scenarios.http).

### 4. Tear Down Everything

```bash
azd down --purge
```

---

## Optional Configuration Parameters

Configure these via `azd env set <KEY> <VALUE>` (or in `infra/main.parameters.json`) before running `azd up`:

| Parameter / Env Var | Default | Purpose |
| --- | --- | --- |
| `AZURE_LOCATION` | `swedencentral` | Target Azure region for Foundry and all POC resources |
| `allowedIpRanges` (`infra/main.parameters.json`) | `[]` (open for POC) | Optional CIDR list applied to `litellm-proxy` and `open-webui` ACA ingress IP allowlists |
| Model names, versions & capacities (`infra/main.parameters.json`) | Parameterized 3-model Foundry set | Override primary chat, fallback/mini, and embedding deployment names, versions, or TPM capacities |
| `FOUNDRY_A2A_CLIENT_ID` & `FOUNDRY_A2A_CLIENT_SECRET` | *(unset — hybrid on-demand mode)* | Optional Microsoft Entra Service Principal credentials stored in Key Vault for unattended Foundry A2A Gateway auth. When omitted, `scripts/seed_demo.py` and `demo/run_demo.py` automatically use **on-demand Entra tokens** (`az account get-access-token --resource https://ai.azure.com`), requiring no Entra App Registration permissions |

---

## Local Validation (Without Deploying to Azure)

Run Bicep compilation/linting and the Python unit test suites locally:

```bash
# Validate Bicep templates
az bicep build --file infra/main.bicep --stdout > /dev/null
az bicep build --file infra/modules/foundry-gateway-connection.bicep --stdout > /dev/null

# Run unit tests across sample-mcp, scripts, and demo
pytest sample-mcp/tests scripts/tests demo/tests
```

On Windows PowerShell:

```powershell
az bicep build --file infra\main.bicep --stdout | Out-Null
az bicep build --file infra\modules\foundry-gateway-connection.bicep --stdout | Out-Null
pytest sample-mcp\tests scripts\tests demo\tests
```

---

## Documentation & Demo Assets

- **[`PROPOSAL.md`](PROPOSAL.md)** — Architecture diagram, Azure resource inventory, LiteLLM OSS vs. Azure-native features matrix, 12-scenario overview, and POC-to-Production graduation checklist
- **[`demo/demo-guide.md`](demo/demo-guide.md)** — Step-by-step presenter runbook for all 12 demo scenarios
- **[`demo/scenarios.http`](demo/scenarios.http)** — Executable REST Client requests for VS Code / JetBrains
- **[`demo/run_demo.py`](demo/run_demo.py)** — Automated Python CLI demo runner covering scenarios 1–12
