# ACEX AI

The tool loop that every AI in ACEX runs: the model calls tools, reads their results and calls more before it
answers. It runs a step at a time (one model round and the tool calls it made), and its state between steps is plain
data, so another process can take the next step.

- The backend's assistant and configuration analysis run every step of a request at once, with the backend's model
  router as the model.
- The worker runs one step of an AI agent's run per job, with the backend's model gateway as the model.

It holds the conversation types, the loop, the toolbox (local tools and the MCP server's) and the events the UI
shows. It knows nothing about providers or their keys, which stay in the backend, and imports neither the backend nor
the client.
