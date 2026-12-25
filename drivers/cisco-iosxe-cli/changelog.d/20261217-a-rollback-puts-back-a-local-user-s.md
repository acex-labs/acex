---
kind: added
title: A rollback puts back a local user's privilege
---
The driver declares that a local user keeps its password when a `username` line leaves it out. A rollback of a run that changed a user's privilege and password now puts the privilege back, without writing the password, which a rollback can't restore and lists as left out.
