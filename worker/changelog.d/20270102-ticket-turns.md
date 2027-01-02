---
kind: added
title: AI agents end a turn on a ticket with finish_ticket
audience: admin
---
A run that is an AI agent's turn on a ticket ends with `finish_ticket` instead
of `report`: the agent's one comment on the ticket, and the ticket waiting for
an answer, resolved or handed over. The worker calls it with the agent's own
token, so the agent's identity needs `tickets.write`.
