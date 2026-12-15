---
kind: fixed
title: Commands run together on a FortiGate share one session
---

Each command of a run was typed into a session of its own, so what one command
set for the session was gone before the next one ran. Setting
`execute ping-options df-bit yes` and `execute ping-options data-size 5000` and
then running `execute ping` sent an ordinary ping. The commands of a run are
now typed one after the other into one session, in the order given, as they
are at the prompt. A command that changes where the session is, such as
`config system interface`, stays in force for the commands after it until its
`end`.
