# Tickets

Tickets are made and acted on through ACE-X: by people under **Operations › Tickets**, by machines that report what
they saw (an alert source, a routine), and later by AI agents. Where the tickets are kept is up to the installation:
in ACE-X itself, or in another system behind an adapter. ACE-X shows them in a light way, as lists and a timeline to
comment on. For anything more, open the ticket in the system that keeps it.

## One ticket provider

An installation has one ticket provider at a time, chosen by a setting:

| `ACEX_TICKETS_PROVIDER` | Where the tickets are kept |
|---|---|
| `local` (default) | In ACE-X's own database |
| `fuji` | In Acebit's Fuji, through its REST interface (the adapter is a stub for now) |
| *a package's* | A provider a package registers under the entry point group `acex.ticket_providers` |

ACE-X keeps no copy of another provider's tickets: each list and each ticket is asked of the provider when it is
shown. Beside them ACE-X keeps only its own: the nodes and sites a ticket concerns, and the fingerprint of what made
it.

A provider's settings are environment variables of its own, `ACEX_TICKETS_<PROVIDER>_<FIELD>`. One that logs in as a
system account keeps that account's token there, not in ACE-X's database:

```bash
ACEX_TICKETS_PROVIDER=fuji
ACEX_TICKETS_FUJI_BASE_URL=https://fuji.example.net/api
ACEX_TICKETS_FUJI_TOKEN=...
ACEX_TICKETS_FUJI_CUSTOMER=acme     # when the token is not scoped to one customer
```

## Who does what

Every call carries who makes it, taken from the caller's verified token, never from what the caller sends:

- a **person**, with their name, their e-mail when the identity provider has verified it, and their groups;
- an **AI agent**, known by its client;
- another **machine**, such as an alert source, by its client.

A provider that logs in as a system account writes them as the requester or the author of what they do. ACE-X trusts
the e-mail as far as it trusts the identity provider: let people not edit their own e-mail there, or take it from the
identity provider upstream.

## The lists

| View | |
|---|---|
| `assigned` | Open, and assigned to me or to one of my groups |
| `requested` | Open, and asked for by me |
| `open` | Open |
| `all` | Every ticket the provider shows, the latest changed first |

A ticket is assigned to a person (by e-mail), a group (by name; for `local`, a group of the caller's token) or an AI
agent.

## Reports from machines

A machine reports with `tickets.report` on `POST /api/v1/tickets/reports`, saying what made the ticket (`source`)
and, to keep one ticket per problem, a `fingerprint`:

```json
{"title": "BGP down on r1", "priority": "high", "source": "alertmanager", "fingerprint": "a1b2c3",
 "entities": [{"kind": "node", "ref": "12"}]}
```

While the ticket made for a fingerprint is open, the same fingerprint adds a comment to it ("Reported again") and
answers 200 instead of 201. Once it is resolved or closed, the next report makes a new ticket. People can give a
fingerprint too.

## Notifications

Under **Settings › Notifications**, each notification destination can hear of what happens to tickets: a ticket
made, a comment, a change of status, an assignment, and a report that came again. A rule also says from which
priority up, and whether the destination hears internal comments: only give that to destinations of those who work
the tickets. The message links to the ticket in ACE-X (`ACEX_NOTIFICATIONS_WEB_URL`).

## What it takes

| Permission | |
|---|---|
| `tickets.read` | The lists, a ticket and its timeline |
| `tickets.write` | Make tickets, comment, and change status, priority and assignee |
| `tickets.report` | Report a ticket as a machine |
| `notifications.read`, `notifications.write` | Read and set what the destinations hear of tickets |

## The API

| | |
|---|---|
| `GET /api/v1/tickets/provider` | The provider and what it can do from ACE-X |
| `GET /api/v1/tickets?view=&limit=&cursor=` | A list; give `next_cursor` back for the next page |
| `POST /api/v1/tickets` | Make a ticket (201), or add to the open ticket of its fingerprint (200) |
| `POST /api/v1/tickets/reports` | The same, for a machine |
| `GET`, `PATCH /api/v1/tickets/{id}` | A ticket; change the fields sent (`assignee: null` unassigns) |
| `GET /api/v1/tickets/{id}/events`, `POST .../comments` | The timeline; comment (`visibility: internal` where the provider has it) |
| `GET /api/v1/tickets/concerning?kind=node&ref=12` | The tickets ACE-X knows to concern a node or site |
| `GET /api/v1/tickets/assignees?q=` | Whom a ticket can be assigned to |
| `GET`, `PUT /api/v1/tickets/notification_rules` | What the destinations hear of tickets |

A provider that cannot be reached answers 502; one that does not do something yet, 501. The client has the same as
`client.tickets`.

## Writing a provider

A provider implements `acex_devkit.tickets.TicketProvider` (`get`, `list_view`, `create`, `update`, `comment`,
`events`; `get_many`, `assignees` and `changes` when the system can), says what it can do in `capabilities`, and
declares its settings as `settings_model`. It depends only on `acex-devkit`, so it can live in a package of its own.
`acex.tickets.fuji` is the shape to start from.

## Not yet

- AI agents making tickets and acting on those assigned to them.
- Learning of changes made in the system behind (`changes`), and notifying of them.
- A receiver for Alertmanager's webhook, mapping its alerts onto reports.
