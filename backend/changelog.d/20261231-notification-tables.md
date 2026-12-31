---
kind: fixed
title: Tables in a report read well in Teams and Slack
---
A Markdown table in a report, such as one a skill asks for, came out as rows
of `|` in Slack and Teams, whose Markdown has no tables. Teams now shows it as
a table of the Adaptive Card (version 1.5), and Slack as a line per row: the
first cell in bold, then each other cell named by its column. A long summary
is spread over several Slack sections, split between paragraphs, instead of
being cut at 3000 characters.
