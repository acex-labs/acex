---
kind: added
title: Logging to FortiAnalyzer Cloud on a FortiGate
---

ACEX now reads whether a FortiGate logs to FortiAnalyzer Cloud and how often it
uploads, compares it and writes it with a patch: the status, and the upload
option `realtime`, `1-minute` or `5-minute`.

Saved enabled, FortiOS asks whether to connect at once, and a question takes
away what is typed after it, so this setting is always the last of a patch. The
question stays unanswered and the setting is saved. A setting that is not
declared is left as it is, also with prune: declare it disabled to turn it off.
An on-premises FortiAnalyzer, with a server and a serial number, is not handled.
