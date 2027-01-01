---
kind: added
title: Choose the models of the assistant and the analysis in ACE-X
---
The models the assistant and the analysis of a configuration use, in failover
order, can now be chosen under Settings › AI › Models, in place of the chain
the environment gives them. The environment's chain stays the default, and
Reset to default goes back to it. A change is used from the next question on,
without a restart, and is in the audit log. It takes `ai.settings.write`.
