---
kind: fixed
title: Errors no longer quote what the FortiGate printed
audience: admin
---
When a read or a change of a FortiGate failed, the error held a piece of the device's output, which could be lines of its configuration. The collection agent writes the error to its log and stores it with the node. The errors now give the size of what was received and the kind of its first and last lines, and a rejected change names the kind of rejection only. Text already in a log or a log store stays there; the stored message of a node is replaced at its next collection.
