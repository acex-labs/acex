---
kind: fixed
title: A credential kept in Vault can be created without values
---
Creating a credential with the source Vault failed with an error that `fields`
was missing, because the API asked for the values that Vault holds. Now only the
path in Vault is needed, and creating one without it is refused with a message
that says so. Credentials of the other sources still need their values.
