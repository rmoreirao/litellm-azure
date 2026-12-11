param location string
param tags object = {}
param acrName string
param keyVaultName string
param postgresServerName string
param postgresDatabaseName string = 'litellm'
param postgresLocation string = location
param postgresSkuName string = 'Standard_B1ms'
param postgresSkuTier string = 'Burstable'
param uamiPrincipalId string
param uamiName string
param uamiTenantId string
param deployerPrincipalId string = ''
@secure()
param litellmMasterKey string
@secure()
param litellmSaltKey string
@secure()
param uiPassword string
@secure()
param foundryA2aClientSecret string = ''

var acrPullRoleDefinitionId = '7f951dda-4ed3-4680-a7ca-43fe172d538d'
var keyVaultSecretsUserRoleDefinitionId = '4633458b-17de-408a-b874-0445c86b69e6'
var keyVaultSecretsOfficerRoleDefinitionId = 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: acrName
  location: location
  tags: tags
  sku: {
    name: 'Basic'
  }
  properties: {
    adminUserEnabled: false
  }
}

resource acrPullRoleAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acr.id, uamiPrincipalId, acrPullRoleDefinitionId)
  scope: acr
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleDefinitionId)
    principalId: uamiPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: keyVaultName
  location: location
  tags: tags
  properties: {
    sku: {
      family: 'A'
      name: 'standard'
    }
    tenantId: tenant().tenantId
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    publicNetworkAccess: 'Enabled'
  }
}

resource keyVaultSecretsUserRoleAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyVault.id, uamiPrincipalId, keyVaultSecretsUserRoleDefinitionId)
  scope: keyVault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', keyVaultSecretsUserRoleDefinitionId)
    principalId: uamiPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource keyVaultSecretsOfficerRoleAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(deployerPrincipalId)) {
  name: guid(keyVault.id, deployerPrincipalId, keyVaultSecretsOfficerRoleDefinitionId)
  scope: keyVault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', keyVaultSecretsOfficerRoleDefinitionId)
    principalId: deployerPrincipalId
    principalType: 'User'
  }
}

resource litellmMasterKeySecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'litellm-master-key'
  properties: {
    value: litellmMasterKey
  }
}

resource litellmSaltKeySecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'litellm-salt-key'
  properties: {
    value: litellmSaltKey
  }
}

resource uiPasswordSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'litellm-ui-password'
  properties: {
    value: uiPassword
  }
}

resource openWebUiApiKeySecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'open-webui-api-key'
  properties: {
    value: 'pending-seed'
  }
}

resource foundryA2aSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = if (!empty(foundryA2aClientSecret)) {
  parent: keyVault
  name: 'foundry-a2a-client-secret'
  properties: {
    value: foundryA2aClientSecret
  }
}

resource postgresServer 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: postgresServerName
  location: postgresLocation
  tags: tags
  sku: {
    name: postgresSkuName
    tier: postgresSkuTier
  }
  properties: {
    version: '16'
    storage: {
      storageSizeGB: 32
    }
    backup: {
      backupRetentionDays: 7
      geoRedundantBackup: 'Disabled'
    }
    highAvailability: {
      mode: 'Disabled'
    }
    authConfig: {
      activeDirectoryAuth: 'Enabled'
      passwordAuth: 'Disabled'
      tenantId: uamiTenantId
    }
    network: {
      publicNetworkAccess: 'Enabled'
    }
  }
}

resource postgresFirewallAllowAzure 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2024-08-01' = {
  parent: postgresServer
  name: 'AllowAzureServices'
  properties: {
    startIpAddress: '0.0.0.0'
    endIpAddress: '0.0.0.0'
  }
}

resource postgresDatabase 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: postgresServer
  name: postgresDatabaseName
  properties: {
    charset: 'UTF8'
    collation: 'en_US.utf8'
  }
  dependsOn: [
    postgresFirewallAllowAzure
  ]
}

resource postgresEntraAdmin 'Microsoft.DBforPostgreSQL/flexibleServers/administrators@2024-08-01' = {
  parent: postgresServer
  name: uamiPrincipalId
  properties: {
    principalName: uamiName
    principalType: 'ServicePrincipal'
    tenantId: uamiTenantId
  }
  dependsOn: [
    postgresDatabase
  ]
}

output acrId string = acr.id
output acrName string = acr.name
output acrLoginServer string = acr.properties.loginServer
output keyVaultId string = keyVault.id
output keyVaultName string = keyVault.name
output keyVaultUri string = keyVault.properties.vaultUri
output litellmMasterKeySecretUri string = litellmMasterKeySecret.properties.secretUri
output litellmSaltKeySecretUri string = litellmSaltKeySecret.properties.secretUri
#disable-next-line outputs-should-not-contain-secrets // Outputs Key Vault secret URI reference, not the secret value
output uiPasswordSecretUri string = uiPasswordSecret.properties.secretUri
output openWebUiApiKeySecretUri string = openWebUiApiKeySecret.properties.secretUri
output foundryA2aClientSecretUri string = foundryA2aSecret.?properties.secretUri ?? ''
output postgresServerName string = postgresServer.name
output postgresFqdn string = postgresServer.properties.fullyQualifiedDomainName
output postgresDatabaseName string = postgresDatabase.name
