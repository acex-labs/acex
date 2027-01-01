---
kind: fixed
title: A credential name that is already taken says so
---
Creating a credential with the name of an existing one, or renaming one to such a
name, failed with a general server error. Now it is refused with a 409 that
names the credential in the way, the same way a duplicate site or asset is.
