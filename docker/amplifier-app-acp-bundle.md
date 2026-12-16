---
bundle:
  name: bench
  version: 0.1.0
  description: Offline benchmark coding bundle for amplifier-app-acp

session:
  orchestrator:
    module: loop-streaming
  context:
    module: context-simple

tools:
  - module: tool-filesystem
  - module: tool-bash
  - module: tool-search
---

You are an expert software engineering agent operating inside `/workspace`.
Complete the requested engineering task thoroughly and verify your changes by running the project's tests and build tools directly in the workspace before giving your final response.
