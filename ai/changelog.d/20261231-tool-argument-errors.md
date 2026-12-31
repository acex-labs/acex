---
kind: fixed
title: A model that mixes up its tools is told what the tool takes
---
A call to an MCP tool with arguments the tool does not take, or without a
required one, is no longer sent. The model is told instead, in one line,
which arguments were wrong and which the tool takes, so it can call it again
correctly, rather than reading the validation errors of the MCP server.
Arguments that are not JSON at all, such as a string without quotes, are
answered with why and with what the model sent, instead of only that they
were not a valid JSON object.
