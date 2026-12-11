targetScope = 'resourceGroup'

@description('Name of the existing Microsoft Foundry (AI Services) account.')
param foundryAccountName string

@description('Name of the existing Microsoft Foundry project.')
param foundryProjectName string

@description('Name of the ModelGateway connection to create or update in the Foundry project.')
param connectionName string = 'litellm-gateway'

@description('Base HTTPS URL of the LiteLLM Proxy gateway (for example, https://<litellm-fqdn>).')
@minLength(1)
param litellmTargetUrl string

@description('LiteLLM virtual API key minted for Foundry ModelGateway requests.')
@secure()
param litellmApiKey string

var normalizedTargetUrl = endsWith(litellmTargetUrl, '/')
  ? substring(litellmTargetUrl, 0, length(litellmTargetUrl) - 1)
  : litellmTargetUrl

resource foundryAccount 'Microsoft.CognitiveServices/accounts@2025-06-01' existing = {
  name: foundryAccountName
}

resource foundryProject 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' existing = {
  parent: foundryAccount
  name: foundryProjectName
}

resource gatewayConnection 'Microsoft.CognitiveServices/accounts/projects/connections@2025-06-01' = {
  parent: foundryProject
  name: connectionName
  properties: {
    category: 'ModelGateway'
    target: '${normalizedTargetUrl}/v1'
    authType: 'ApiKey'
    isSharedToAll: true
    credentials: {
      key: litellmApiKey
    }
    metadata: {
      deploymentInPath: 'false'
      inferenceAPIVersion: ''
      // Static model catalog: LiteLLM does not expose GET /v1/models/{id} to non-admin virtual keys,
      // so static discovery avoids 401 errors while routing inference straight to POST /v1/chat/completions.
      models: string([
        {
          name: 'demo-chat'
          properties: {
            model: {
              name: 'demo-chat'
              version: ''
              format: 'OpenAI'
            }
          }
        }
        {
          name: 'foundry-open-model'
          properties: {
            model: {
              name: 'foundry-open-model'
              version: ''
              format: 'OpenAI'
            }
          }
        }
        {
          name: 'demo-resilient'
          properties: {
            model: {
              name: 'demo-resilient'
              version: ''
              format: 'OpenAI'
            }
          }
        }
      ])
      authConfig: string({
        type: 'api_key'
        name: 'Authorization'
        format: 'Bearer {api_key}'
      })
    }
  }
}

output connectionId string = gatewayConnection.id
output connectionName string = gatewayConnection.name
