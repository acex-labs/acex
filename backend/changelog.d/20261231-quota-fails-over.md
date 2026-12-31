---
kind: fixed
title: A provider whose token quota is used up hands over to the next model
---
A provider that answers 402 or 403 with a used-up quota is now treated as rate
limited, so the chain goes on to its next level instead of failing the request
as if the key were wrong.
