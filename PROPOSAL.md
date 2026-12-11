# Architecture & Demo Proposal: LiteLLM OSS + Microsoft Foundry on Azure Container Apps

## 1. Executive Summary

This proposal defines a **self-sufficient, single-Resource-Group Proof of Concept (POC) and live demonstration platform** pairing **LiteLLM Proxy (Open-Source)** on **Azure Container Apps (ACA)** with **Microsoft Foundry** in `swedencentral` (parameterized).

The architecture showcases end-to-end enterprise AI gateway patterns—unified multi-model routing, virtual keys, hard team budgets, fallback resilience, local response caching, Azure Content Safety guardrails, Microsoft Presidio PII masking, MCP Gateway toolset isolation, bidirectional Microsoft Foundry Model Gateway + A2A Agent integration, Open WebUI, and OpenTelemetry v2 observability—while intentionally keeping the POC footprint fast to deploy, inexpensive to run, and simple to tear down:

- **Default Region:** `swedencentral` (broad Microsoft Foundry model catalog; region and model deployments are parameterized in `infra/main.parameters.json`).
- **Explicit POC Scope Boundaries:** **No Azure Front Door, no WAF, no VNet / Private Endpoints, no Azure Managed Redis, and no LiteLLM Enterprise license.** (A concrete [POC-to-Production Graduation Checklist](#7-poc-to-production-graduation-checklist) documents every hardening step required before production promotion.)
- **One-Command Lifecycle:** Provision, remotely build containers, and seed all 12 demo scenarios via `azd up`; remove everything cleanly via `azd down --purge`.

### Core Design Principles

1. **100% LiteLLM Open-Source (Zero Enterprise License Required):** Built on pinned `ghcr.io/berriai/litellm:v1.112.1` (which became the unified non-root Wolfi image starting in `v1.111+`). Every capability in this POC works with OSS LiteLLM; where LiteLLM gates a feature behind Enterprise (for example, native Azure Key Vault secret management), Azure-native platform primitives (ACA native Key Vault secret references) fill the gap cleanly.
2. **Passwordless by Default (UAMI + Microsoft Entra ID):** A single User-Assigned Managed Identity (`uami-litellm`) authenticates to:
   - **Azure Container Registry (ACR)** via `AcrPull` (no admin keys),
   - **Azure Key Vault** via RBAC (`Key Vault Secrets User`) for ACA native secret references,
   - **Microsoft Foundry & Azure Content Safety** via `Cognitive Services OpenAI User` / `Cognitive Services User` (`DefaultAzureCredential`), and
   - **PostgreSQL Flexible Server (`B1ms`)** via Microsoft Entra ID (`AZURE_POSTGRESQL_AUTH=True`), declaratively registered as the PostgreSQL Microsoft Entra admin in Bicep so LiteLLM's Prisma migrations run automatically on first boot with zero manual SQL or database passwords.
3. **Zero Local Docker Requirement:** `azure.yaml` enables `docker.remoteBuild: true` backed by a Basic ACR so `litellm-proxy` (baking `litellm/config.yaml` onto `ghcr.io/berriai/litellm:v1.112.1`) and `sample-mcp` build remotely in Azure. Public third-party containers (`open-webui`, `presidio-analyzer`, `presidio-anonymizer`) pull directly from their upstream registries.
4. **Decoupled, Idempotent Runtime Bootstrap:** Bicep provisions infrastructure and Foundry models; the `postdeploy` hook (`scripts/seed_demo.py`) waits for LiteLLM readiness, creates teams, virtual keys, hard budgets, and MCP toolsets, stores runtime keys in Key Vault, updates Open WebUI, deploys the post-seed Foundry `ModelGateway` connection (`infra/modules/foundry-gateway-connection.bicep`), and configures the Foundry Prompt Agent + incoming A2A registration—eliminating circular Bicep/runtime dependencies.
5. **Defense-in-Depth for a Public POC:** Non-root proxy image, ACA native Key Vault secret injection, optional ACA ingress IP allowlisting (`allowedIpRanges`), pre-call Azure Content Safety + Presidio PII guardrails, and zero committed secrets.

---

## 2. Target Architecture

```mermaid
flowchart TB
    User["Developer / Presenter / Browser"]

    subgraph ACA["Azure Container Apps Environment (Consumption + Managed OTel Agent)"]
        direction TB
        subgraph External["External Ingress (Optional IP Allowlist)"]
            WebUI["open-webui<br/>Chat UI (Virtual Key)"]
            LiteLLM["litellm-proxy<br/>OSS Proxy + Admin UI /ui<br/>MCP & A2A Gateways + Local Cache"]
        end

        subgraph Internal["Internal-Only Ingress"]
            MCP["sample-mcp<br/>FastMCP HTTP Server<br/>(Read + Privileged Write Tools)"]
            PresidioA["presidio-analyzer<br/>PII Detection"]
            PresidioB["presidio-anonymizer<br/>PII Masking"]
        end

        OTel["ACA Managed OTel Agent<br/>(OTLP -> Azure Monitor)"]
    end

    subgraph Identity["Identity & Supply Chain"]
        UAMI["uami-litellm<br/>User-Assigned Managed Identity"]
        ACR["Azure Container Registry<br/>(Basic — ACR Remote Build)"]
        KV["Azure Key Vault (RBAC)<br/>ACA Native Secret Refs"]
    end

    subgraph Data["State & Persistence"]
        PG["PostgreSQL Flexible Server (B1ms)<br/>Microsoft Entra ID Auth (No Password)<br/>Teams, Keys, Spend, Store Models"]
    end

    subgraph AI["AI & Safety Services (swedencentral)"]
        subgraph Foundry["Microsoft Foundry Account & Project"]
            Models["3 Deployed Models<br/>(Primary Chat, Mini/Fallback, Embeddings)"]
            Agent["Foundry Prompt Agent<br/>Incoming A2A (agentCard/v1.0)"]
            GWConn["ModelGateway Connection<br/>Dynamic /v1/models Discovery"]
        end
        ContentSafety["Azure AI Content Safety (F0)<br/>Prompt Shields + Text Moderation"]
    end

    subgraph Obs["Observability"]
        AppIns["Application Insights"]
        LAW["Log Analytics Workspace"]
    end

    User -->|"HTTPS (Chat UI)"| WebUI
    User -->|"HTTPS /v1/* & /ui"| LiteLLM
    WebUI -->|"OpenAI API + Virtual Key"| LiteLLM

    LiteLLM -->|"Internal HTTP (MCP)"| MCP
    LiteLLM -->|"Internal HTTP (PII Detect)"| PresidioA
    LiteLLM -->|"Internal HTTP (PII Mask)"| PresidioB
    LiteLLM -->|"OTLP Traces & Metrics"| OTel

    UAMI -.->|"AcrPull"| ACR
    UAMI -.->|"Key Vault Secrets User"| KV
    UAMI -.->|"Entra Admin (AZURE_POSTGRESQL_AUTH)"| PG
    UAMI -.->|"RBAC Inference"| Foundry
    UAMI -.->|"RBAC Guardrails"| ContentSafety

    KV -.->|"ACA Native Secret Refs"| LiteLLM
    KV -.->|"ACA Native Secret Refs"| WebUI
    LiteLLM -->|"TLS + Entra Token"| PG
    LiteLLM -->|"Inference + Embeddings"| Models
    LiteLLM -->|"Model Route & A2A Gateway"| Agent
    LiteLLM -->|"Pre-Call Guardrails"| ContentSafety
    GWConn -->|"HTTPS /v1 + FOUNDRY_GW_KEY"| LiteLLM

    OTel -->|"Traces & Spans"| AppIns
    Foundry -->|"Agent & Model Telemetry"| AppIns
    AppIns --> LAW
    ACA -.->|"Container Console Logs"| LAW
```

### Decoupled Post-Seed Foundry Wiring & Hybrid A2A Auth

- **Post-Seed `ModelGateway` Connection:** Deploying a Microsoft Foundry `ModelGateway` connection requires both a reachable LiteLLM `/v1` endpoint and an active Virtual Key (`FOUNDRY_GW_KEY`). Instead of creating a circular dependency inside `infra/main.bicep`, `scripts/seed_demo.py` mints `FOUNDRY_GW_KEY` against the running proxy and then deploys `infra/modules/foundry-gateway-connection.bicep` (`category: 'ModelGateway'`, dynamic model discovery via `/v1/models`).
- **Hybrid Foundry A2A Authentication:** Registering a Foundry Prompt Agent on LiteLLM's A2A Gateway (`agentCard/v1.0`, non-streaming `capabilities.streaming: false`) requires an Entra token scoped to `https://ai.azure.com`. To prevent Entra App Registration permissions from blocking POC evaluators, `scripts/seed_demo.py` supports two modes automatically:
  1. **Service Principal mode (optional):** When `FOUNDRY_A2A_CLIENT_ID` and `FOUNDRY_A2A_CLIENT_SECRET` are provided (and stored in Key Vault), LiteLLM uses the SP credentials directly.
  2. **On-Demand Entra Token mode (default):** When SP credentials are omitted, the seed and demo scripts mint short-lived tokens on demand via `az account get-access-token --resource https://ai.azure.com`, requiring zero Entra App Registration privileges.

---

## 3. Complete Azure Resource Inventory

All resources are deployed into a single Resource Group (`rg-<env>`) by `infra/main.bicep`, enabling single-command teardown (`azd down --purge`).

| Resource / Component | Azure Resource Type | SKU / Tier | Auth / Identity Model | Role in POC | POC Cost Profile |
| --- | --- | --- | --- | --- | --- |
| **Resource Group** | `Microsoft.Resources/resourceGroups` | N/A | Subscription RBAC | Isolation boundary for the entire POC | Free |
| **User-Assigned Managed Identity** (`uami-litellm`) | `Microsoft.ManagedIdentity/userAssignedIdentities` | Standard | Microsoft Entra ID | Single passwordless identity for ACR, Key Vault, PostgreSQL, Foundry, and Content Safety | Free |
| **Log Analytics Workspace** | `Microsoft.OperationalInsights/workspaces` | `PerGB2018` (30-day retention) | RBAC | Central sink for ACA container logs and Application Insights telemetry | Pay-as-you-go (pennies/day at POC volume) |
| **Application Insights** | `Microsoft.Insights/components` | Workspace-based | RBAC / Connection String | OTel v2 trace, span, latency, and dependency correlation for LiteLLM & Foundry | Included in LAW ingestion |
| **Azure Container Registry** | `Microsoft.ContainerRegistry/registries` | `Basic` | UAMI (`AcrPull`); `adminUserEnabled: false` | Hosts remotely built `litellm-proxy` and `sample-mcp` images (`remoteBuild: true`) | ~$5/month (~$0.17/day) |
| **Azure Key Vault** | `Microsoft.KeyVault/vaults` | `Standard` (RBAC authorization) | UAMI (`Key Vault Secrets User`) | Stores `LITELLM_MASTER_KEY`, `LITELLM_SALT_KEY`, `UI_PASSWORD`, seeded Virtual Keys, and optional A2A SP secret for ACA native secret refs | Pennies/month |
| **PostgreSQL Flexible Server** | `Microsoft.DBforPostgreSQL/flexibleServers` | `Standard_B1ms` (1 vCore, 2 GiB, 32 GiB storage) | Microsoft Entra ID Admin (`uami-litellm`); TLS `require` | LiteLLM state store (teams, virtual keys, budgets, spend logs, `store_model_in_db`) | ~$15–$20/month (~$0.60/day) |
| **Microsoft Foundry Account** | `Microsoft.CognitiveServices/accounts` (`kind: AIServices`) | `S0` | UAMI (`Cognitive Services OpenAI User` / `Cognitive Services User`) | Hosts Foundry Project, model deployments, and Prompt Agent runtime | Pay-per-token |
| **Microsoft Foundry Project** | `Microsoft.CognitiveServices/accounts/projects` | Standard | RBAC + App Insights connection | Scopes Prompt Agent, incoming A2A endpoint, and `ModelGateway` connection | Free |
| **Foundry Model Deployments (×3)** | `Microsoft.CognitiveServices/accounts/deployments` | `GlobalStandard` (parameterized names & capacities) | UAMI (`DefaultAzureCredential`) | Primary chat model, secondary/fallback mini model, and text embedding model (serialized via `dependsOn`) | Pay-per-token |
| **Foundry ModelGateway Connection** | `Microsoft.CognitiveServices/accounts/projects/connections` | `category: ModelGateway` | API Key (`FOUNDRY_GW_KEY` Virtual Key) | Post-seed connection pointing Foundry back to LiteLLM `/v1` with dynamic `/v1/models` discovery | Free |
| **Azure AI Content Safety** | `Microsoft.CognitiveServices/accounts` (`kind: ContentSafety`) | `F0` (Free tier) | UAMI (`Cognitive Services User`) | Backs LiteLLM's `azure/prompt_shield` and `azure/text_moderations` guardrails | Free (`F0` quota) |
| **ACA Managed Environment** | `Microsoft.App/managedEnvironments` | Consumption (Workload Profiles) | Managed OTel Agent -> App Insights | Hosts all 5 container apps with built-in OTLP trace collection and internal DNS | Free base; pay-per-vCPU/sec active |
| **`litellm-proxy`** | `Microsoft.App/containerApps` | Consumption (External HTTPS, optional IP allowlist) | UAMI + ACA Key Vault secret refs | LiteLLM OSS proxy, Admin UI (`/ui`), MCP Gateway, A2A Gateway, local cache | Scale-to-min (1 replica for cache/demo readiness) |
| **`open-webui`** | `Microsoft.App/containerApps` | Consumption (External HTTPS, optional IP allowlist) | Key Vault Virtual Key secret ref | End-user chat interface pre-configured against `litellm-proxy` | Consumption pay-per-use |
| **`sample-mcp`** | `Microsoft.App/containerApps` | Consumption (Internal HTTP only) | Internal ACA ingress | FastMCP HTTP demo server exposing read-only and privileged write tools for team toolset isolation | Consumption pay-per-use |
| **`presidio-analyzer`** | `Microsoft.App/containerApps` | Consumption (Internal HTTP only) | Internal ACA ingress (`mcr.microsoft.com/presidio-analyzer`) | Detects PII entities (emails, phone numbers, SSNs, credit cards) for LiteLLM guardrails | Consumption pay-per-use |
| **`presidio-anonymizer`** | `Microsoft.App/containerApps` | Consumption (Internal HTTP only) | Internal ACA ingress (`mcr.microsoft.com/presidio-anonymizer`) | Redacts/masks detected PII before prompts reach upstream LLMs | Consumption pay-per-use |

---

## 4. Out-of-the-Box LiteLLM OSS vs. Azure-Native Features Matrix

This POC strictly respects the **LiteLLM OSS vs. Enterprise licensing boundary**, pairing OSS capabilities with Azure-native services wherever Enterprise-gated features would otherwise be required.

| Capability | LiteLLM OSS (Used in POC) | LiteLLM Enterprise Boundary (Not Used) | Azure-Native Complement in This POC |
| --- | --- | --- | --- |
| **Secret Management** | Reads secrets from environment variables (`os.environ/<VAR>`) | Built-in Azure Key Vault secret manager (`key_management_system: azure_key_vault`) is **Enterprise-only** | **ACA Native Key Vault Secret References** bound via `uami-litellm` inject Key Vault secrets directly as container env vars—zero Enterprise license needed |
| **Admin UI & SSO Authentication** | Master key + `UI_USERNAME`/`UI_PASSWORD` login; OSS SSO is capped at **5 users** | Unlimited SSO users, Entra ID group-to-team SCIM sync, custom RBAC roles | Key Vault-backed admin credentials for POC; production can layer **ACA Easy Auth (Microsoft Entra ID)** at ingress |
| **Guardrails Enforcement** | **Global (`default_on: true`) or per-request (`guardrails: [...]`)** invocation of Azure Content Safety (`azure/prompt_shield`, `azure/text_moderations`) and Presidio (`presidio-pii`) | Per-team, per-key, and per-organization guardrail policy attachments and UI policy workflows | **Azure AI Content Safety (`F0`)** via UAMI + internal **Microsoft Presidio** containers on ACA |
| **Model Routing, Fallbacks & Embeddings** | Full OpenAI-compatible router, retries, cooldowns, fallback aliases, `store_model_in_db` | N/A (core OSS) | **Microsoft Foundry** multi-model deployments authenticated via `DefaultAzureCredential` (UAMI) |
| **Virtual Keys, Teams & Hard Budgets** | Full team hierarchy, Virtual Keys, model allowlists, RPM/TPM rate limits, hard `max_budget` caps | Custom audit log retention/export policies and branded developer portal | **PostgreSQL Flexible Server (`B1ms`)** with **Microsoft Entra ID** passwordless auth (`AZURE_POSTGRESQL_AUTH=True`) |
| **Response Caching** | Local in-memory cache (`type: local`) for single-replica POC; Redis cache supported in OSS for multi-replica | Enterprise semantic cache governance extensions | Single-replica ACA in POC; graduate to **Azure Managed Redis with Entra ID** in production |
| **MCP Gateway & Toolset Scoping** | Native MCP Gateway proxying HTTP MCP servers with team/key toolset allowlists | Enterprise org-wide MCP governance catalogs | Internal-only **`sample-mcp`** FastMCP container app unreachable from the public internet |
| **Agent-to-Agent (A2A) & Foundry Agents** | Native `azure_ai/agents/*` route + A2A Gateway (`agentCard/v1.0`) | Enterprise agent registry governance | **Microsoft Foundry Prompt Agent** with incoming A2A + post-seed **`ModelGateway`** connection back to LiteLLM |
| **Observability & Tracing** | OpenTelemetry (`otel`) callback exporting OTLP traces/spans (token counts, latency, guardrails, spend) | Built-in Enterprise custom BI dashboards / Prometheus SLA alerts | **ACA Managed OTel Agent** forwards OTLP directly to **Application Insights + Log Analytics** (no collector sidecar) |
| **Network Access Control** | Application-level bearer key validation | IP-based key restrictions in Enterprise UI | **ACA Native Ingress IP Allowlisting** (`allowedIpRanges`) in POC; **Front Door + WAF + VNet** in production |

---

## 5. Summary of the 12 Demo Scenarios

Full presenter scripts, curl/REST requests, and automated execution are located in [`demo/demo-guide.md`](demo/demo-guide.md), [`demo/scenarios.http`](demo/scenarios.http), and [`demo/run_demo.py`](demo/run_demo.py).

| # | Scenario | What It Demonstrates | Key Components Involved |
| --- | --- | --- | --- |
| **1** | **Unified Multi-Model API & Passwordless Foundry Backend** | Single OpenAI-compatible API (`/v1/chat/completions`, `/v1/embeddings`) routing across Azure OpenAI and non-OpenAI Microsoft Foundry models via UAMI (`DefaultAzureCredential`) | `litellm-proxy`, `uami-litellm`, Foundry Models |
| **2** | **Automatic Fallbacks, Retries & Cooldowns** | Automatic failover from `demo-resilient` to `demo-chat` when a primary deployment fails or throttles | `litellm-proxy` router, Foundry primary + fallback models |
| **3** | **Zero-Redis In-Memory Response Caching** | Near-zero latency `x-litellm-cache-hit` on repeated prompts without needing Redis in a single-replica POC | `litellm-proxy` (`type: local` cache) |
| **4** | **Multi-Tenant Governance: Teams, Keys, Model ACLs, RPM & Budgets** | Team-scoped Virtual Keys enforcing model allowlists (`MKT_KEY` blocked on `foundry-open-model`), RPM caps (`429`), and hard spend caps (`SANDBOX_KEY` `$0.01`) persisted in PostgreSQL | `litellm-proxy`, PostgreSQL `B1ms` (Entra ID) |
| **5** | **Built-In Admin UI, Playground & Dynamic Model Management** | Inspecting live spend logs, teams, virtual keys, interactive Playground, and DB-backed model management (`store_model_in_db`) in `/ui` | `litellm-proxy` `/ui`, Key Vault (`UI_PASSWORD`), PostgreSQL |
| **6** | **Guardrail #1 — Azure Content Safety** | Pre-call prompt-injection blocking (`azure/prompt_shield`) and pre/post-call harmful text filtering (`azure/text_moderations`) using Azure Content Safety `F0` | `litellm-proxy`, Azure AI Content Safety `F0` |
| **7** | **Guardrail #2 — Microsoft Presidio PII Masking** | Automatic detection and anonymization of names, emails, phones, and credit cards before prompts reach upstream LLMs | `litellm-proxy`, internal `presidio-analyzer` & `presidio-anonymizer` |
| **8** | **Microsoft Foundry Model Gateway Connection** | Calling LiteLLM-governed models directly from Microsoft Foundry via the post-seed `ModelGateway` connection (`litellm-gateway/demo-chat`) and dynamic `/v1/models` discovery | Foundry Project, `foundry-gateway-connection.bicep`, `litellm-proxy` |
| **9** | **MCP Gateway & Scoped MCP Toolsets** | Proxying internal `sample-mcp` tools through LiteLLM while isolating privileged write tools (`issue_refund`) to `engineering` (`ENG_KEY`) vs read-only tools for `marketing` (`MKT_KEY`) | `litellm-proxy` MCP Gateway, internal `sample-mcp` |
| **10** | **Agent Gateway — Foundry Agent via Responses API & A2A Protocol** | Invoking `foundry-demo-agent` both as `azure_ai/agents/foundry-demo-agent` and via LiteLLM's A2A Gateway (`agentCard/v1.0`, hybrid SP or on-demand token auth) | `litellm-proxy` A2A Gateway, Foundry Prompt Agent |
| **11** | **End-User Chat Experience — Open WebUI** | Polished ChatGPT-style frontend powered by a dedicated `open-webui` Virtual Key with live spend attributed in LiteLLM `/ui` | `open-webui`, `litellm-proxy`, Key Vault |
| **12** | **End-to-End OTel v2 Tracing & ACA IP Allowlist** | Metadata-only OpenTelemetry v2 spans in Application Insights (no prompt leakage) plus optional ACA ingress IP restriction (`allowedIpRanges`) without WAF/Front Door | ACA Managed OTel Agent, Application Insights, Log Analytics |

---

## 6. Operational Readiness Highlights (POC)

- **Zero-Loop First Boot on PostgreSQL `B1ms`:** `litellm-proxy` configures a generous ACA `startupProbe` on `/health/liveliness` alongside `livenessProbe` (`/health/liveliness`) and `readinessProbe` (`/health/readiness`), preventing container restart loops while Prisma applies initial schema migrations on `B1ms`.
- **Serialized Foundry Model Provisioning:** `Microsoft.CognitiveServices/accounts/deployments` rejects concurrent mutations; `infra/modules/foundry.bicep` chains all 3 model deployments sequentially via `dependsOn`.
- **Config / Infrastructure Parity:** Automated tests validate that every `os.environ/<VAR>` referenced in `litellm/config.yaml` is declared in `infra/modules/aca.bicep`, catching missing wiring before deployment.

---

## 7. POC-to-Production Graduation Checklist

Before promoting this architecture from POC to a production environment, apply the following hardening steps:

- [ ] **Perimeter Protection & Private Networking (Front Door / WAF + VNet / Private Link):**
  - Place **Azure Front Door + Web Application Firewall (WAF)** (OWASP managed rules + edge rate limiting) in front of external endpoints.
  - Deploy the ACA Environment into a dedicated **VNet** with `internal: true` ingress for `litellm-proxy`.
  - Enable **Private Endpoints (Private Link)** and disable public network access on PostgreSQL Flexible Server, Azure Key Vault, ACR, Microsoft Foundry, and Azure AI Content Safety.
- [ ] **Distributed Cache & Rate-Limit State (Azure Managed Redis with Entra ID):**
  - Provision **Azure Managed Redis** with **Microsoft Entra ID authentication** (no access keys) and switch `litellm_settings.cache_params.type` from `local` to `redis` so RPM/TPM counters, router cooldowns, and cached responses are synchronized across replicas.
- [ ] **High Availability & Horizontal Scaling (`minReplicas >= 2`):**
  - Set `minReplicas >= 2` on `litellm-proxy` (and `presidio-analyzer` / `presidio-anonymizer` if PII guardrails are mandatory) with HTTP concurrency / CPU autoscale rules and ACA **zone redundancy** enabled.
- [ ] **Database High Availability (PostgreSQL Zone-Redundant HA):**
  - Upgrade PostgreSQL Flexible Server from Burstable `Standard_B1ms` to **General Purpose** (e.g., `Standard_D2ds_v5+`) with **Zone-Redundant High Availability**, geo-redundant automated backups, and built-in **PgBouncer** connection pooling.
- [ ] **Supply-Chain Security & Cosign Verification Gate:**
  - Pin all container images by immutable SHA-256 digest (`@sha256:...`), import third-party images (`open-webui`, `presidio-*`, `ghcr.io/berriai/litellm`) into private ACR, enable Microsoft Defender for Containers / Trivy scanning, and enforce a **cosign signature verification gate** in CI/CD before deployment.
- [ ] **Least-Privilege Identity & Secret Lifecycle:**
  - Split `uami-litellm` into per-workload Managed Identities (separate identities for proxy, WebUI, and CI/CD seed jobs).
  - Enable Key Vault **purge protection**, soft-delete retention, and automated rotation for `LITELLM_MASTER_KEY`, `LITELLM_SALT_KEY`, and long-lived Virtual Keys.
- [ ] **SSO, Governance & Licensing Review:**
  - If >5 admins/developers require Entra ID SSO, SCIM group sync, or per-team/per-key guardrail policies inside LiteLLM, either license **LiteLLM Enterprise** or enforce coarse-grained Entra ID authentication via **ACA Easy Auth** + API Management / Front Door.
- [ ] **Observability SLOs & Cost Alerts:**
  - Configure Application Insights adaptive sampling, Azure Monitor alerts on `5xx` rate, P95 latency, PostgreSQL CPU/connections, and Foundry TPM throttling, plus Azure Cost Management budget alerts.
