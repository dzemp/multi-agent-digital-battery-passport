// The throwaway evaluation app for the hosted agents (python -m dbp_mvp scenario evaluation --apply --hosted).
// Built from the checkout's app/ into its own registry repository, but it keeps everything in memory: no SQL,
// Blob storage, ledger digests, workflow scheduler or monitoring, so evaluation cases never reach the passport
// app's data or dashboards.
// It accepts bearer tokens only (no browser sign-in secret) and admits only the evaluation copies of the
// hosted agents. The command deletes it after the run.
targetScope = 'resourceGroup'

param prefix string
param location string = resourceGroup().location
param tags object = {
  project: 'battery-passport'
  environment: 'synthetic-mvp'
  purpose: 'agent-evaluation'
}

@description('Existing resources created by main.bicep.')
param environmentName string
param appIdentityName string
param registryName string

@description('This checkout\'s app image, in its own evaluation repository.')
param image string

@description('Application (client) ID of the passport app\'s Entra registration; the evaluation app shares it.')
param appClientId string

@description('Client IDs of the hosted agents\' evaluation copies.')
param extraAllowedClientIds array = []

var appName = '${prefix}-passport-eval'
var azureCliAppId = '04b07795-8ddb-461a-bbee-02f9e1bf7b46' // Microsoft's public client ID for the Azure CLI

resource appEnvironment 'Microsoft.App/managedEnvironments@2026-07-01' existing = {
  name: environmentName
}

resource appIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' existing = {
  name: appIdentityName
}

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' existing = {
  name: registryName
}

resource app 'Microsoft.App/containerApps@2026-07-01' = {
  name: appName
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${appIdentity.id}': {} } // pulls the image only
  }
  properties: {
    managedEnvironmentId: appEnvironment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false
      }
      registries: [ { server: registry.properties.loginServer, identity: appIdentity.id } ]
    }
    template: {
      containers: [
        {
          name: 'passport'
          image: image
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'DBP_AUTH_MODE', value: 'easyauth' }
            { name: 'DBP_STORE', value: 'memory' }
            { name: 'DBP_BLOBS', value: 'local' }
            { name: 'DBP_WORKER', value: 'off' }
            { name: 'DBP_EVALUATION', value: 'on' }
          ]
          probes: [
            { type: 'Liveness', httpGet: { path: '/health/live', port: 8000 }, periodSeconds: 30 }
            { type: 'Readiness', httpGet: { path: '/health/ready', port: 8000 }, periodSeconds: 30, timeoutSeconds: 10 }
          ]
        }
      ]
      // One replica: the cases live in that process's memory.
      scale: {
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
}

resource signIn 'Microsoft.App/containerApps/authConfigs@2026-07-01' = {
  parent: app
  name: 'current'
  properties: {
    platform: { enabled: true }
    globalValidation: {
      unauthenticatedClientAction: 'Return401'
      excludedPaths: [ '/health/live', '/health/ready' ]
    }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          clientId: appClientId
          openIdIssuer: '${environment().authentication.loginEndpoint}${tenant().tenantId}/v2.0'
        }
        validation: {
          allowedAudiences: [ 'api://${appClientId}', appClientId ]
          defaultAuthorizationPolicy: {
            allowedApplications: concat([ azureCliAppId ], extraAllowedClientIds)
          }
        }
      }
    }
  }
}

output appName string = app.name
output appFqdn string = app.properties.configuration.ingress.fqdn
