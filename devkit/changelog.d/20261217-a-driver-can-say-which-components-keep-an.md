---
kind: added
title: A driver can say which components keep an omitted secret
---
`NetworkElementDriver.keeps_omitted_secret` names the components whose line the device amends when a secret is left out of it, keeping the one it has. A rollback writes the other attributes of such a component without the secret, which it can never write itself. Empty by default, so no driver changes until it says so.
