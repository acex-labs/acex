---
kind: fixed
title: CredentialCreate takes no fields for a credential kept in Vault
---
`CredentialCreate.fields` has an empty default. For the source `vault` it is not
needed and `vault_path` must be set; for every other source `fields` is still
required.
