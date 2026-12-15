---
kind: fixed
title: A FortiGate administrator with a restricted profile can be read
---

An administrator whose profile is not the super administrator's gets a prompt
that ends in `$` instead of `#`. ACEX waited for a `#` that never came, so a
node whose credential was such an account timed out and
could not be read or have commands run on it. ACEX now takes both. On a
FortiGate with a read-only profile the whole configuration is read and
commands run; the account sees only its own entry under the administrators,
so that part of the stored configuration differs from what a super
administrator gives.
