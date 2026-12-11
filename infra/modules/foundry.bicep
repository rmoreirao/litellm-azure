@description('Azure region for Microsoft Foundry and Content Safety resources.')
param location string

@description('Resource tags applied to deployed resources.')
param tags object = {}

@description('Name of the Microsoft Foundry (AI Services) account.')
param foundryAccountName string

@description('Name of the Microsoft Foundry project.')
param foundryProjectName string

@description('Name of the Azure AI Content Safety resource.')
param contentSafetyName string

@description('Principal ID of the user-assigned managed identity granted Foundry data-plane access.')
param uamiPrincipalId string

@description('Optional principal ID of the deployer user granted Foundry data-plane access.')
param deployerPrincipalId string = ''

@description('Resource ID of the Application Insights instance linked to the Foundry project.')
param appInsightsId string

@description('Connection string of the Application Insights instance linked to the Foundry project.')
@secure()
param appInsightsConnectionString string

@description('SKU for the Azure AI Content Safety resource (F0 free tier or S0 pay-as-you-go).')
@allowed([
  'F0'
  'S0'
])
param contentSafetySku string = 'F0'

@description('Primary OpenAI chat model deployment name and model name.')
param primaryChatModelName string = 'gpt-5.4-mini'

@description('Primary OpenAI chat model version.')
param primaryChatModelVersion string = '2026-03-17'

@description('Primary OpenAI chat model deployment capacity (TPM in thousands).')
param primaryChatModelCapacity int = 30

@description('Secondary model deployment name and model name.')
param secondaryModelName string = 'DeepSeek-V3.2'

@description('Secondary model provider format.')
param secondaryModelFormat string = 'DeepSeek'

@description('Secondary model version.')
param secondaryModelVersion string = '1'

@description('Secondary model deployment capacity (TPM in thousands).')
param secondaryModelCapacity int = 10

@description('Embedding model deployment name and model name.')
param embeddingModelName string = 'text-embedding-3-small'

@description('Embedding model version.')
param embeddingModelVersion string = '1'

@description('Embedding model deployment capacity (TPM in thousands).')
param embeddingModelCapacity int = 30

var cognitiveServicesOpenAiUserRoleId = subscriptionResourceId(
  'Microsoft.Authorization/roleDefinitions',
  '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
)
var azureAiUserRoleId = subscriptionResourceId(
  'Microsoft.Authorization/roleDefinitions',
  '53ca6127-db72-4b80-b1b0-d745d6d5456d'
)
var cognitiveServicesUserRoleId = subscriptionResourceId(
  'Microsoft.Authorization/roleDefinitions',
  'a97b65f3-24c7-4388-baec-2e87135dc908'
)

resource foundryAccount 'Microsoft.CognitiveServices/accounts@2025-06-01' = {
  name: foundryAccountName
  location: location
  tags: tags
  kind: 'AIServices'
  sku: {
    name: 'S0'
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    allowProjectManagement: true
    customSubDomainName: foundryAccountName
    publicNetworkAccess: 'Enabled'
    disableLocalAuth: true
  }
}

resource foundryProject 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' = {
  parent: foundryAccount
  name: foundryProjectName
  location: location
  tags: tags
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    displayName: foundryProjectName
    description: 'Self-sufficient LiteLLM OSS + Microsoft Foundry demo project'
  }
}

// Cognitive Services rejects parallel child mutations on the same account; chain sequentially after project creation.
resource primaryChatDeployment 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: foundryAccount
  name: primaryChatModelName
  dependsOn: [
    foundryProject
  ]
  sku: {
    name: 'GlobalStandard'
    capacity: primaryChatModelCapacity
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: primaryChatModelName
      version: primaryChatModelVersion
    }
  }
}

resource secondaryDeployment 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: foundryAccount
  name: secondaryModelName
  dependsOn: [
    primaryChatDeployment
  ]
  sku: {
    name: 'GlobalStandard'
    capacity: secondaryModelCapacity
  }
  properties: {
    model: {
      format: secondaryModelFormat
      name: secondaryModelName
      version: secondaryModelVersion
    }
  }
}

resource embeddingDeployment 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: foundryAccount
  name: embeddingModelName
  dependsOn: [
    secondaryDeployment
  ]
  sku: {
    name: 'GlobalStandard'
    capacity: embeddingModelCapacity
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: embeddingModelName
      version: embeddingModelVersion
    }
  }
}

resource appInsightsConnection 'Microsoft.CognitiveServices/accounts/projects/connections@2025-06-01' = {
  parent: foundryProject
  name: 'appinsights-connection'
  properties: {
    category: 'AppInsights'
    target: appInsightsId
    authType: 'ApiKey'
    isSharedToAll: true
    credentials: {
      key: appInsightsConnectionString
    }
    metadata: {
      ApiType: 'Azure'
      ResourceId: appInsightsId
    }
  }
}

resource contentSafety 'Microsoft.CognitiveServices/accounts@2025-06-01' = {
  name: contentSafetyName
  location: location
  tags: tags
  kind: 'ContentSafety'
  sku: {
    name: contentSafetySku
  }
  properties: {
    customSubDomainName: contentSafetyName
    publicNetworkAccess: 'Enabled'
    disableLocalAuth: true
  }
}

resource uamiContentSafetyUserRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(contentSafety.id, uamiPrincipalId, cognitiveServicesUserRoleId)
  scope: contentSafety
  properties: {
    roleDefinitionId: cognitiveServicesUserRoleId
    principalId: uamiPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource deployerContentSafetyUserRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(deployerPrincipalId)) {
  name: guid(contentSafety.id, deployerPrincipalId, cognitiveServicesUserRoleId)
  scope: contentSafety
  properties: {
    roleDefinitionId: cognitiveServicesUserRoleId
    principalId: deployerPrincipalId
    principalType: 'User'
  }
}

resource uamiOpenAiUserRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(foundryAccount.id, uamiPrincipalId, cognitiveServicesOpenAiUserRoleId)
  scope: foundryAccount
  properties: {
    roleDefinitionId: cognitiveServicesOpenAiUserRoleId
    principalId: uamiPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource uamiAzureAiUserRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(foundryAccount.id, uamiPrincipalId, azureAiUserRoleId)
  scope: foundryAccount
  properties: {
    roleDefinitionId: azureAiUserRoleId
    principalId: uamiPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource deployerAzureAiUserRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(deployerPrincipalId)) {
  name: guid(foundryAccount.id, deployerPrincipalId, azureAiUserRoleId)
  scope: foundryAccount
  properties: {
    roleDefinitionId: azureAiUserRoleId
    principalId: deployerPrincipalId
    principalType: 'User'
  }
}

resource deployerOpenAiUserRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(deployerPrincipalId)) {
  name: guid(foundryAccount.id, deployerPrincipalId, cognitiveServicesOpenAiUserRoleId)
  scope: foundryAccount
  properties: {
    roleDefinitionId: cognitiveServicesOpenAiUserRoleId
    principalId: deployerPrincipalId
    principalType: 'User'
  }
}

output foundryAccountId string = foundryAccount.id
output foundryAccountName string = foundryAccount.name
output foundryProjectName string = foundryProject.name
output foundryOpenAiEndpoint string = 'https://${foundryAccountName}.openai.azure.com/'
output foundryServicesEndpoint string = 'https://${foundryAccountName}.services.ai.azure.com'
output foundryInferenceEndpoint string = 'https://${foundryAccountName}.services.ai.azure.com/models'
output foundryProjectEndpoint string = 'https://${foundryAccountName}.services.ai.azure.com/api/projects/${foundryProjectName}'
output primaryChatDeploymentName string = primaryChatDeployment.name
output secondaryDeploymentName string = secondaryDeployment.name
output embeddingDeploymentName string = embeddingDeployment.name
output contentSafetyEndpoint string = contentSafety.properties.endpoint
