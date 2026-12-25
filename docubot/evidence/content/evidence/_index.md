---
title: "Microsoft Graph (Generic) v2: evidence"
weight: 1
---

The Graph Generic connector makes directory lookups. The user enrichment
playbook runs them as a batch. The playbook run on this page used a mock
Microsoft service, not a real tenant.

The connector's Configurations tab with the M365 Lab client secret configuration
selected.

<!-- step: ev01-01-configuration -->
![graph-generic-01-configuration](graph-generic-01-configuration.png?height=600px)

The Graph User Enrichment run, FINISHED, against a mock Microsoft service.

<!-- step: ev01-04-usecase-run -->
![graph-generic-04-usecase-run](graph-generic-04-usecase-run.png?height=600px)

The OUTPUT pane of the Enrichment Batch step, the batch response from the mock
service.

<!-- step: ev01-05-step-output -->
![graph-generic-05-step-output](graph-generic-05-step-output.png?height=600px)
