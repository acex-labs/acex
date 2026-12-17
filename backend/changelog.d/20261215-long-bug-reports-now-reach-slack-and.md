---
kind: fixed
title: Long bug reports now reach Slack, and lost screenshots are reported
---
Slack refused a bug report with a long title, description or page address, so it reached nobody when Slack was the
only target. Slack now gets it in pieces it accepts: a long title is cut in the header and given in full below, a
long description is carried over several sections.

Slack cannot show screenshots. Its message now says so, instead of pointing to a file report that may not exist, and
the answer to the form carries `screenshots_kept`, which tells whether a target that keeps screenshots took the
report.

When Slack refuses a report, the log now says what Slack answered. It no longer prints the webhook address, which is
the credential.
