@description('Azure region for Azure Container Apps resources.')
param location string

@description('Resource tags applied to deployed resources.')
param tags object = {}

@description('Azure Developer CLI environment name.')
param environmentName string

@description('Deterministic short token used for unique resource naming.')
param resourceToken string

@description('Name of the existing Log Analytics workspace for ACA logs.')
param logAnalyticsName string

@description('Application Insights connection string for the ACA Managed OpenTelemetry Agent.')
@secure()
param appInsightsConnectionString string

@description('Login server hostname of the Azure Container Registry.')
param acrLoginServer string

@description('Resource ID of the user-assigned managed identity.')
param uamiId string

@description('Client ID of the user-assigned managed identity.')
param uamiClientId string

@description('Name of the user-assigned managed identity (also registered as PostgreSQL Entra admin).')
param uamiName string

@description('Fully qualified domain name of the PostgreSQL Flexible Server.')
param postgresFqdn string

@description('Database name on the PostgreSQL Flexible Server.')
param postgresDatabaseName string

@description('Microsoft Foundry Azure OpenAI endpoint URL.')
param foundryOpenAiEndpoint string

@description('Microsoft Foundry Model Inference endpoint URL.')
param foundryInferenceEndpoint string

@description('Microsoft Foundry Project endpoint URL.')
param foundryProjectEndpoint string

@description('Deployment name of the primary chat model in Microsoft Foundry.')
param primaryChatDeploymentName string

@description('Deployment name of the secondary model in Microsoft Foundry.')
param secondaryDeploymentName string

@description('Deployment name of the embeddings model in Microsoft Foundry.')
param embeddingDeploymentName string

@description('Azure AI Content Safety endpoint URL.')
param contentSafetyEndpoint string

@description('Key Vault secret URI for LITELLM_MASTER_KEY.')
param litellmMasterKeySecretUri string

@description('Key Vault secret URI for LITELLM_SALT_KEY.')
param litellmSaltKeySecretUri string

@description('Key Vault secret URI for UI_PASSWORD.')
param uiPasswordSecretUri string

@description('Key Vault secret URI for Open WebUI LiteLLM virtual API key.')
param openWebUiApiKeySecretUri string

@description('When true, ACA pulls secrets from Key Vault via UAMI. Set false on subscriptions where Azure Policy disables Key Vault public network access without a VNet.')
param useKeyVaultSecrets bool = true

@description('Fallback encrypted ACA secret for LITELLM_MASTER_KEY when useKeyVaultSecrets is false.')
@secure()
param litellmMasterKey string = ''

@description('Fallback encrypted ACA secret for LITELLM_SALT_KEY when useKeyVaultSecrets is false.')
@secure()
param litellmSaltKey string = ''

@description('Fallback encrypted ACA secret for UI_PASSWORD when useKeyVaultSecrets is false.')
@secure()
param uiPassword string = ''

@description('Optional array of client CIDR ranges allowed to access external ingress apps (litellm-proxy and open-webui). Empty allows all traffic.')
param allowedIpRanges array = []

@description('Container image for litellm-proxy (placeholder prior to azd deploy pushing the custom ACR image).')
param litellmImage string = 'ghcr.io/berriai/litellm:v1.112.1'

@description('Container image for sample-mcp (placeholder prior to azd deploy pushing the custom ACR image).')
param sampleMcpImage string = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'

@description('Container image for open-webui.')
param openWebUiImage string = 'ghcr.io/open-webui/open-webui:v0.6.5'

@description('Container image for Microsoft Presidio Analyzer.')
param presidioAnalyzerImage string = 'mcr.microsoft.com/presidio-analyzer:latest'

@description('Container image for Microsoft Presidio Anonymizer.')
param presidioAnonymizerImage string = 'mcr.microsoft.com/presidio-anonymizer:latest'

var baseTags = union(tags, {
  'azd-env-name': environmentName
})

var acaEnvironmentName = 'cae-${resourceToken}'

var ipSecurityRestrictions = [
  for (cidr, idx) in allowedIpRanges: {
    name: 'allow-cidr-${idx}'
    description: 'Allowed CIDR range from allowedIpRanges parameter'
    ipAddressRange: cidr
    action: 'Allow'
  }
]

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: logAnalyticsName
}

resource acaEnvironment 'Microsoft.App/managedEnvironments@2025-02-02-preview' = {
  name: acaEnvironmentName
  location: location
  tags: baseTags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logAnalytics.properties.customerId
        sharedKey: logAnalytics.listKeys().primarySharedKey
      }
    }
    appInsightsConfiguration: {
      connectionString: appInsightsConnectionString
    }
    openTelemetryConfiguration: {
      tracesConfiguration: {
        destinations: [
          'appInsights'
        ]
      }
      logsConfiguration: {
        destinations: [
          'appInsights'
        ]
      }
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
  }
}

resource sampleMcp 'Microsoft.App/containerApps@2025-01-01' = {
  name: 'sample-mcp'
  location: location
  tags: union(baseTags, {
    'azd-service-name': 'sample-mcp'
  })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${uamiId}': {}
    }
  }
  properties: {
    managedEnvironmentId: acaEnvironment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: false
        targetPort: 8000
        transport: 'auto'
        allowInsecure: true
      }
      registries: [
        {
          server: acrLoginServer
          identity: uamiId
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'sample-mcp'
          image: sampleMcpImage
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
          probes: [
            {
              type: 'Liveness'
              httpGet: {
                path: '/health'
                port: 8000
                scheme: 'HTTP'
              }
              initialDelaySeconds: 10
              periodSeconds: 30
              failureThreshold: 3
            }
            {
              type: 'Readiness'
              httpGet: {
                path: '/health'
                port: 8000
                scheme: 'HTTP'
              }
              initialDelaySeconds: 5
              periodSeconds: 10
              failureThreshold: 3
            }
          ]
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 1
      }
    }
  }
}

resource presidioAnalyzer 'Microsoft.App/containerApps@2025-01-01' = {
  name: 'presidio-analyzer'
  location: location
  tags: baseTags
  properties: {
    managedEnvironmentId: acaEnvironment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: false
        targetPort: 3000
        transport: 'auto'
        allowInsecure: true
      }
    }
    template: {
      containers: [
        {
          name: 'presidio-analyzer'
          image: presidioAnalyzerImage
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          probes: [
            {
              type: 'Readiness'
              httpGet: {
                path: '/health'
                port: 3000
                scheme: 'HTTP'
              }
              initialDelaySeconds: 15
              periodSeconds: 10
              failureThreshold: 6
            }
          ]
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
}

resource presidioAnonymizer 'Microsoft.App/containerApps@2025-01-01' = {
  name: 'presidio-anonymizer'
  location: location
  tags: baseTags
  properties: {
    managedEnvironmentId: acaEnvironment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: false
        targetPort: 3000
        transport: 'auto'
        allowInsecure: true
      }
    }
    template: {
      containers: [
        {
          name: 'presidio-anonymizer'
          image: presidioAnonymizerImage
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          probes: [
            {
              type: 'Readiness'
              httpGet: {
                path: '/health'
                port: 3000
                scheme: 'HTTP'
              }
              initialDelaySeconds: 10
              periodSeconds: 10
              failureThreshold: 6
            }
          ]
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
}

resource litellmProxy 'Microsoft.App/containerApps@2025-01-01' = {
  name: 'litellm-proxy'
  location: location
  tags: union(baseTags, {
    'azd-service-name': 'litellm-proxy'
  })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${uamiId}': {}
    }
  }
  properties: {
    managedEnvironmentId: acaEnvironment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 4000
        transport: 'auto'
        allowInsecure: false
        ipSecurityRestrictions: ipSecurityRestrictions
      }
      registries: [
        {
          server: acrLoginServer
          identity: uamiId
        }
      ]
      secrets: useKeyVaultSecrets
        ? [
            {
              name: 'litellm-master-key'
              keyVaultUrl: litellmMasterKeySecretUri
              identity: uamiId
            }
            {
              name: 'litellm-salt-key'
              keyVaultUrl: litellmSaltKeySecretUri
              identity: uamiId
            }
            {
              name: 'ui-password'
              keyVaultUrl: uiPasswordSecretUri
              identity: uamiId
            }
          ]
        : [
            {
              name: 'litellm-master-key'
              value: litellmMasterKey
            }
            {
              name: 'litellm-salt-key'
              value: litellmSaltKey
            }
            {
              name: 'ui-password'
              value: uiPassword
            }
          ]
    }
    template: {
      containers: [
        {
          name: 'litellm-proxy'
          image: litellmImage
          resources: {
            cpu: json('1.0')
            memory: '2Gi'
          }
          env: [
            {
              name: 'LITELLM_PRIMARY_MODEL'
              value: 'azure/${primaryChatDeploymentName}'
            }
            {
              name: 'LITELLM_SECONDARY_MODEL'
              value: 'azure_ai/${secondaryDeploymentName}'
            }
            {
              name: 'LITELLM_EMBEDDING_MODEL'
              value: 'azure/${embeddingDeploymentName}'
            }
            {
              name: 'FOUNDRY_OPENAI_ENDPOINT'
              value: foundryOpenAiEndpoint
            }
            {
              name: 'FOUNDRY_INFERENCE_ENDPOINT'
              value: foundryInferenceEndpoint
            }
            {
              name: 'FOUNDRY_PROJECT_ENDPOINT'
              value: foundryProjectEndpoint
            }
            {
              name: 'LITELLM_MASTER_KEY'
              secretRef: 'litellm-master-key'
            }
            {
              name: 'LITELLM_SALT_KEY'
              secretRef: 'litellm-salt-key'
            }
            {
              name: 'UI_USERNAME'
              value: 'admin'
            }
            {
              name: 'UI_PASSWORD'
              secretRef: 'ui-password'
            }
            {
              name: 'AZURE_CONTENT_SAFETY_BASE'
              value: contentSafetyEndpoint
            }
            {
              name: 'PRESIDIO_ANALYZER_API_BASE'
              value: 'http://${presidioAnalyzer.properties.configuration.ingress.fqdn}'
            }
            {
              name: 'PRESIDIO_ANONYMIZER_API_BASE'
              value: 'http://${presidioAnonymizer.properties.configuration.ingress.fqdn}'
            }
            {
              name: 'SAMPLE_MCP_URL'
              value: 'http://${sampleMcp.properties.configuration.ingress.fqdn}/mcp'
            }
            {
              name: 'AZURE_CLIENT_ID'
              value: uamiClientId
            }
            {
              name: 'AZURE_POSTGRESQL_AUTH'
              value: 'True'
            }
            {
              name: 'DATABASE_HOST'
              value: postgresFqdn
            }
            {
              name: 'DATABASE_PORT'
              value: '5432'
            }
            {
              name: 'DATABASE_NAME'
              value: postgresDatabaseName
            }
            {
              name: 'DATABASE_USER'
              value: uamiName
            }
            {
              name: 'DATABASE_URL'
              value: 'postgresql://${uamiName}@${postgresFqdn}:5432/${postgresDatabaseName}?sslmode=require'
            }
            {
              name: 'STORE_MODEL_IN_DB'
              value: 'True'
            }
            {
              name: 'LITELLM_OTEL_V2'
              value: 'true'
            }
            {
              name: 'OTEL_EXPORTER'
              value: 'otlp_grpc'
            }
            {
              name: 'OTEL_SERVICE_NAME'
              value: 'litellm-proxy'
            }
          ]
          probes: [
            {
              type: 'Startup'
              httpGet: {
                path: '/health/liveliness'
                port: 4000
                scheme: 'HTTP'
              }
              initialDelaySeconds: 15
              periodSeconds: 10
              failureThreshold: 18
            }
            {
              type: 'Liveness'
              httpGet: {
                path: '/health/liveliness'
                port: 4000
                scheme: 'HTTP'
              }
              periodSeconds: 30
              timeoutSeconds: 5
              failureThreshold: 3
            }
            {
              type: 'Readiness'
              httpGet: {
                path: '/health/readiness'
                port: 4000
                scheme: 'HTTP'
              }
              periodSeconds: 10
              timeoutSeconds: 5
              failureThreshold: 3
            }
          ]
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
}

resource openWebUi 'Microsoft.App/containerApps@2025-01-01' = {
  name: 'open-webui'
  location: location
  tags: baseTags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${uamiId}': {}
    }
  }
  properties: {
    managedEnvironmentId: acaEnvironment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8080
        transport: 'auto'
        allowInsecure: false
        ipSecurityRestrictions: ipSecurityRestrictions
      }
      secrets: useKeyVaultSecrets
        ? [
            {
              name: 'open-webui-api-key'
              keyVaultUrl: openWebUiApiKeySecretUri
              identity: uamiId
            }
          ]
        : [
            {
              name: 'open-webui-api-key'
              #disable-next-line use-secure-value-for-secure-inputs // Initial placeholder overwritten by postdeploy seed_demo.py via `az containerapp secret set`
              value: 'pending-seed'
            }
          ]
    }
    template: {
      containers: [
        {
          name: 'open-webui'
          image: openWebUiImage
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          env: [
            {
              name: 'OPENAI_API_BASE_URL'
              value: 'https://${litellmProxy.properties.configuration.ingress.fqdn}/v1'
            }
            {
              name: 'OPENAI_API_KEY'
              secretRef: 'open-webui-api-key'
            }
            {
              name: 'WEBUI_AUTH'
              value: 'False'
            }
            {
              name: 'ENABLE_SIGNUP'
              value: 'True'
            }
          ]
          probes: [
            {
              type: 'Readiness'
              httpGet: {
                path: '/health'
                port: 8080
                scheme: 'HTTP'
              }
              initialDelaySeconds: 15
              periodSeconds: 15
              failureThreshold: 6
            }
          ]
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
}

output acaEnvironmentId string = acaEnvironment.id
output acaEnvironmentName string = acaEnvironment.name
output litellmProxyAppName string = litellmProxy.name
output litellmProxyUrl string = 'https://${litellmProxy.properties.configuration.ingress.fqdn}'
output openWebUiAppName string = openWebUi.name
output openWebUiUrl string = 'https://${openWebUi.properties.configuration.ingress.fqdn}'
output sampleMcpAppName string = sampleMcp.name
output sampleMcpInternalUrl string = 'http://${sampleMcp.properties.configuration.ingress.fqdn}/mcp'
