---
kind: added
audience: developer
title: An unmatched line says why a token could not read it
---
`UnmatchedLine` has a new `reason`. When a line has the shape of a known one but a token raises `ValueError` for its text, the reason names the pattern, the field, the text and the error. It is `None` for a line no pattern fits. The `acex_devkit.drivers.mapper.syntax` logger notes the pattern and field at debug level, never the text.
