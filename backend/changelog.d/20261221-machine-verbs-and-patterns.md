---
kind: changed
title: Machine permissions end in .report or .connect, and four are renamed
breaking: true
audience: admin
---
What only machines do has verbs of its own, so that `*.read` and `*.write` in
a person's role never cover it: `.report` to send in what a machine observed
or the state of its work, and `.connect` to get a login to the
infrastructure. `GET /auth/permissions` marks them `machine`.

Renamed: `oper.write` is `oper.report`, `configurations.observed.write` is
`configurations.report`, `sites.edit` is `sites.write` and `workflows.edit` is
`workflows.write`. Import the client roles again and give your roles the new
names; a role that lists an old name holds nothing by it.

The client roles to import now include the patterns `*`, `*.read`, `*.write`
and `*.report`, each one role in a token however many permissions it covers.
