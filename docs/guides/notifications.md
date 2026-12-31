# Notifications

ACE-X posts messages to **notification destinations**: a Teams channel, a Slack channel, or any HTTP endpoint. The
destinations belong to the whole installation and are kept under **Settings › Notifications**. The first messages
sent to them are the reports of AI agents; other parts of ACE-X can use the same destinations later.

## What it takes

- A worker that takes the queue `acex.notifications.webhooks` and can reach the destinations. Its service account
  needs `notifications.report`, which `*.report` covers. The worker only posts what the backend wrote.
- `ACEX_NOTIFICATIONS_WEB_URL`, the web interface's address as people reach it, e.g. `https://acex.example.net`, so
  that messages link back to ACE-X. Without it, messages have no links.
- `notifications.read` to see the destinations and what was sent to them, `notifications.write` to add, change, test
  and delete them.

## The kinds of destination

| Kind | What to give | What is posted |
|---|---|---|
| `teams` | The URL of a Teams Workflows webhook: in the channel, **Workflows** › *Post to a channel when a webhook request is received* | An Adaptive Card |
| `slack` | The URL of an incoming webhook of a Slack app (*Incoming Webhooks*, one per channel) | Block Kit |
| `webhook` | Any HTTP(S) URL, and a secret to sign with if you want | The message as JSON |

A destination's URL carries the right to post, so it is kept in the credential store, as a `webhook` credential the
destination owns, and is never shown again. Replace it by sending a new one. **Send test** posts a test message, even
to a disabled destination.

## A webhook's message

```json
{
  "source": {"kind": "ai_run", "id": 12},
  "notification": {
    "title": "noc: Warning · 1 finding",
    "severity": "warning",
    "summary": "Markdown",
    "facts": [{"label": "Task", "value": "…"}],
    "items": [{"title": "…", "severity": "critical", "detail": "…", "nodes": ["core-sto-1"], "action": "…"}],
    "link": "https://acex.example.net/autopilot/tasks/12",
    "link_text": "Open the task in ACE-X"
  }
}
```

With a secret, the header `X-ACEX-Signature` is `sha256=` and the hex HMAC-SHA256 of the body with the secret.
Compute it over the raw body and compare in constant time. `X-ACEX-Delivery` is the delivery's id, the same on every
try of it.

## Tries

A message the destination takes (2xx) is sent. One it refuses (another 4xx) is failed at once, with the start of the
answer as its error. One that may go through later (408, 425, 429, 5xx, or no answer at all) is tried again after a
minute and then after five, three tries in all. Each try is a job, shown under **Activity › Jobs**.

## AI agents' reports

An agent names the destinations its reports go to, each with the least severity a report needs: `warning` sends
reports with a warning or a critical finding, `ok` sends every report, including "nothing to report". A person who
assigns a task can choose other destinations for it; those get its report whatever its severity. The task shows where
its report went.
