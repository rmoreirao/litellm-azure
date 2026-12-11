targetScope = 'subscription'

@minLength(1)
@maxLength(64)
@description('Name of the azd environment used to generate deterministic resource names.')
param environmentName string

@minLength(1)
@description('Primary Azure region for all deployed resources.')
param location string = 'swedencentral'

@description('Optional Entra ID object/principal ID of the deployer user granted Key Vault Secrets Officer and Foundry data-plane access.')
param deployerPrincipalId string = ''

@description('Master API key for LiteLLM Proxy (stored in Azure Key Vault).')
@secure()
param litellmMasterKey string

@description('Encryption salt key for LiteLLM Proxy database secrets (stored in Azure Key Vault).')
@secure()
param litellmSaltKey string

@description('Admin UI password for LiteLLM Proxy /ui (stored in Azure Key Vault).')
@secure()
param uiPassword string

@description('Optional Entra service principal client secret for Foundry A2A integration.')
@secure()
param foundryA2aClientSecret string = ''

@description('When true, ACA pulls secrets from Key Vault via UAMI. Set false when Azure Policy disables Key Vault public network access.')
param useKeyVaultSecrets bool = true

@description('Optional array of client CIDR ranges allowed to access external ingress apps (litellm-proxy and open-webui). Empty allows all traffic.')
param allowedIpRanges array = []

@description('Optional Azure region override for PostgreSQL Flexible Server (defaults to primary location).')
param postgresLocation string = ''

@description('PostgreSQL Flexible Server compute SKU name.')
param postgresSkuName string = 'Standard_B1ms'

@description('PostgreSQL Flexible Server compute tier.')
@allowed([
  'Burstable'
  'GeneralPurpose'
  'MemoryOptimized'
])
param postgresSkuTier string = 'Burstable'

@description('SKU for the Azure AI Content Safety resource (F0 free tier or S0 pay-as-you-go).')
@allowed([
  'F0'
  'S0'
])
param contentSafetySku string = 'F0'

@description('Primary OpenAI chat model deployment name and model name in Microsoft Foundry.')
param primaryChatModelName string = 'gpt-5.4-mini'

@description('Primary OpenAI chat model version.')
param primaryChatModelVersion string = '2026-03-17'

@description('Primary OpenAI chat model deployment capacity (TPM in thousands).')
param primaryChatModelCapacity int = 30

@description('Secondary model deployment name and model name in Microsoft Foundry.')
param secondaryModelName string = 'DeepSeek-V3.2'

@description('Secondary model provider format.')
param secondaryModelFormat string = 'DeepSeek'

@description('Secondary model version.')
param secondaryModelVersion string = '1'

@description('Secondary model deployment capacity (TPM in thousands).')
param secondaryModelCapacity int = 10

@description('Embedding model deployment name and model name in Microsoft Foundry.')
param embeddingModelName string = 'text-embedding-3-small'

@description('Embedding model version.')
param embeddingModelVersion string = '1'

@description('Embedding model deployment capacity (TPM in thousands).')
param embeddingModelCapacity int = 30

var tags = {
  'azd-env-name': environmentName
}

var resourceToken = toLower(uniqueString(subscription().id, environmentName, location))

var uamiName = 'uami-litellm-${resourceToken}'
var logAnalyticsName = 'log-${resourceToken}'
var appInsightsName = 'appi-${resourceToken}'
var acrName = 'acrlitellm${resourceToken}'
var keyVaultName = 'kv-ltl-${resourceToken}'
var effectivePostgresLocation = empty(postgresLocation) ? location : postgresLocation
var postgresServerName = empty(postgresLocation)
  ? 'psql-litellm-${resourceToken}'
  : 'psql-litellm-${toLower(uniqueString(resourceToken, effectivePostgresLocation))}'
var postgresDatabaseName = 'litellm'
var foundryAccountName = 'aif-litellm-${resourceToken}'
var foundryProjectName = 'proj-litellm-${resourceToken}'
var contentSafetyName = 'cs-litellm-${resourceToken}'

resource rg 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: 'rg-${environmentName}'
  location: location
  tags: tags
}

module identity './modules/identity.bicep' = {
  name: 'identity-${resourceToken}'
  scope: rg
  params: {
    location: location
    name: uamiName
    tags: tags
  }
}

module observability './modules/observability.bicep' = {
  name: 'observability-${resourceToken}'
  scope: rg
  params: {
    location: location
    logAnalyticsName: logAnalyticsName
    appInsightsName: appInsightsName
    tags: tags
  }
}

module data './modules/data.bicep' = {
  name: 'data-${resourceToken}'
  scope: rg
  params: {
    location: location
    tags: tags
    acrName: acrName
    keyVaultName: keyVaultName
    postgresServerName: postgresServerName
    postgresDatabaseName: postgresDatabaseName
    postgresLocation: effectivePostgresLocation
    postgresSkuName: postgresSkuName
    postgresSkuTier: postgresSkuTier
    uamiPrincipalId: identity.outputs.principalId
    uamiName: identity.outputs.name
    uamiTenantId: identity.outputs.tenantId
    deployerPrincipalId: deployerPrincipalId
    litellmMasterKey: litellmMasterKey
    litellmSaltKey: litellmSaltKey
    uiPassword: uiPassword
    foundryA2aClientSecret: foundryA2aClientSecret
  }
}

module foundry './modules/foundry.bicep' = {
  name: 'foundry-${resourceToken}'
  scope: rg
  params: {
    location: location
    tags: tags
    foundryAccountName: foundryAccountName
    foundryProjectName: foundryProjectName
    contentSafetyName: contentSafetyName
    contentSafetySku: contentSafetySku
    uamiPrincipalId: identity.outputs.principalId
    deployerPrincipalId: deployerPrincipalId
    appInsightsId: observability.outputs.appInsightsId
    appInsightsConnectionString: observability.outputs.appInsightsConnectionString
    primaryChatModelName: primaryChatModelName
    primaryChatModelVersion: primaryChatModelVersion
    primaryChatModelCapacity: primaryChatModelCapacity
    secondaryModelName: secondaryModelName
    secondaryModelFormat: secondaryModelFormat
    secondaryModelVersion: secondaryModelVersion
    secondaryModelCapacity: secondaryModelCapacity
    embeddingModelName: embeddingModelName
    embeddingModelVersion: embeddingModelVersion
    embeddingModelCapacity: embeddingModelCapacity
  }
}

module aca './modules/aca.bicep' = {
  name: 'aca-${resourceToken}'
  scope: rg
  params: {
    location: location
    tags: tags
    environmentName: environmentName
    resourceToken: resourceToken
    logAnalyticsName: observability.outputs.logAnalyticsName
    appInsightsConnectionString: observability.outputs.appInsightsConnectionString
    acrLoginServer: data.outputs.acrLoginServer
    uamiId: identity.outputs.id
    uamiClientId: identity.outputs.clientId
    uamiName: identity.outputs.name
    postgresFqdn: data.outputs.postgresFqdn
    postgresDatabaseName: data.outputs.postgresDatabaseName
    foundryOpenAiEndpoint: foundry.outputs.foundryOpenAiEndpoint
    foundryInferenceEndpoint: foundry.outputs.foundryInferenceEndpoint
    foundryProjectEndpoint: foundry.outputs.foundryProjectEndpoint
    primaryChatDeploymentName: foundry.outputs.primaryChatDeploymentName
    secondaryDeploymentName: foundry.outputs.secondaryDeploymentName
    embeddingDeploymentName: foundry.outputs.embeddingDeploymentName
    contentSafetyEndpoint: foundry.outputs.contentSafetyEndpoint
    litellmMasterKeySecretUri: data.outputs.litellmMasterKeySecretUri
    litellmSaltKeySecretUri: data.outputs.litellmSaltKeySecretUri
    uiPasswordSecretUri: data.outputs.uiPasswordSecretUri
    openWebUiApiKeySecretUri: data.outputs.openWebUiApiKeySecretUri
    useKeyVaultSecrets: useKeyVaultSecrets
    litellmMasterKey: useKeyVaultSecrets ? '' : litellmMasterKey
    litellmSaltKey: useKeyVaultSecrets ? '' : litellmSaltKey
    uiPassword: useKeyVaultSecrets ? '' : uiPassword
    allowedIpRanges: allowedIpRanges
  }
}

output AZURE_RESOURCE_GROUP string = rg.name
output AZURE_LOCATION string = location
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = data.outputs.acrLoginServer
output AZURE_CONTAINER_REGISTRY_NAME string = data.outputs.acrName
output AZURE_KEY_VAULT_NAME string = data.outputs.keyVaultName
output AZURE_KEY_VAULT_URI string = data.outputs.keyVaultUri
output AZURE_MANAGED_IDENTITY_CLIENT_ID string = identity.outputs.clientId
output AZURE_MANAGED_IDENTITY_PRINCIPAL_ID string = identity.outputs.principalId
output AZURE_TENANT_ID string = identity.outputs.tenantId
output LITELLM_PROXY_URL string = aca.outputs.litellmProxyUrl
output LITELLM_PROXY_APP_NAME string = aca.outputs.litellmProxyAppName
output OPEN_WEBUI_URL string = aca.outputs.openWebUiUrl
output OPEN_WEBUI_APP_NAME string = aca.outputs.openWebUiAppName
output SAMPLE_MCP_APP_NAME string = aca.outputs.sampleMcpAppName
output SAMPLE_MCP_INTERNAL_URL string = aca.outputs.sampleMcpInternalUrl
output FOUNDRY_ACCOUNT_NAME string = foundry.outputs.foundryAccountName
output FOUNDRY_PROJECT_NAME string = foundry.outputs.foundryProjectName
output FOUNDRY_PROJECT_ENDPOINT string = foundry.outputs.foundryProjectEndpoint
output FOUNDRY_OPENAI_ENDPOINT string = foundry.outputs.foundryOpenAiEndpoint
output FOUNDRY_INFERENCE_ENDPOINT string = foundry.outputs.foundryInferenceEndpoint
output PRIMARY_CHAT_DEPLOYMENT_NAME string = foundry.outputs.primaryChatDeploymentName
output SECONDARY_DEPLOYMENT_NAME string = foundry.outputs.secondaryDeploymentName
output EMBEDDING_DEPLOYMENT_NAME string = foundry.outputs.embeddingDeploymentName
output CONTENT_SAFETY_ENDPOINT string = foundry.outputs.contentSafetyEndpoint
output POSTGRES_FQDN string = data.outputs.postgresFqdn
output APPLICATIONINSIGHTS_NAME string = observability.outputs.appInsightsName
