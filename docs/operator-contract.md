# Operator contract
Status on Thu 24 Dec 2026: **not read.** Nothing below is a guess about its content.

- The Sim Hours MCP servers (`swan`, `swan-author`) did not connect in this session: "connection timed out after 30000ms". Their tools, resources and guides could not be listed.
- `https://simhours.10academy.org/` answered over HTTP at the same time, so the site itself was up.
- Unknown: the exact tool names, and whether Sim Hours calls our endpoint or our agent calls Sim Hours tools.
- Known from Week 2 only (`docs/relay_tools.json` there): that contract could be reached through a relay that needs no public URL (`endpoint_inbox_next`, `endpoint_reply`, `endpoint_inbox_ack`, `run_webhook_send`). Whether the operator contract uses the same relay is not confirmed.

Until the page is read, all service calls go through `adapters/base.py`. `adapters/simhours.py` refuses to start.
