# Operator contract

## Source
"Operator contract v1 (operator@1.0.0)", PDF posted by Abdulhamid (Lead Tutor) in #all-announcement, Thu 24 Dec 09:47 EAT. Copied below from the PDF by Claude (browser). Save this section word for word as docs/operator-contract.md with that source line.

Your operator agent is an MCP server (streamable HTTP). Sim Hours CALLS it: it opens a session, delivers events in virtual time, and can stop it. Your agent must expose these 5 tools:

1. describe: the health check. Must answer within 5 s.
   returns: { contract: "operator", contract_version: "1", name, version, repo_url?, models?, products?, capabilities? }
   contract and contract_version must be exactly these strings, or the health check fails.
2. start_session: Sim Hours calls it once, at Day 0, to open the run. Accept fast (60 s at most in the Week 3 scenarios).
   input: { run_id, client_name, brief, goal: { text, measure }, world: { mcp_url, operator_token, expires_at }, virtual_now, owner_brief_id?, products?, deadline_at? }
   returns: { accepted: true|false, message? }
   Call the world's tools at world.mcp_url with operator_token. The token expires at expires_at. If you answer accepted: false, the run ends at once. A repeat call with the same run_id must return the first answer and do nothing new.
3. deliver: one event in virtual time. 60 s default, 120 s at most. In Week 3 the kinds are tick, mail.received, approval.decided and owner.changed, and the brief also names call.updated and delivery.updated.
   input: { event_id, kind, virtual_now, payload: {...} }
   returns: { event_id, status: "handled"|"deferred"|"ignored"|"accepted", ack?, summary? (≤ 2000 chars), usage? }
   A repeat with the same event_id must return the first answer and not act twice.
4. status: your agent's state. Must answer within 5 s. Check contract calls it, so it must work.
   returns: { state: "working"|"idle"|"stopped"|"restarting", in_flight?: [ ... ], memory_version? }
5. stop: the owner's kill switch. Must answer within 15 s.
   input: { stop_id, reason, virtual_now }
   returns: { stopped: true|false, open_actions? (≥ 0) }
   After a stop, your agent must make no more writes to the world. A repeat with the same stop_id returns the first answer.

Rules for every tool:
- Retries: Sim Hours retries once on a network error or timeout, with the same key. That's why start_session, deliver and stop must be idempotent.
- Signing (HTTPS endpoints): every request carries Standard Webhooks headers (webhook-id, webhook-timestamp, webhook-signature), an HMAC-SHA256 with your endpoint's whsec_… secret. It's shown once when you register. Verify it with any Standard Webhooks library. Reject timestamps more than 5 minutes off, and never act twice on the same webhook-id.
- One open operator run at a time per person.
- No public URL? Endpoints can register with the relay transport: your app connects out to Sim Hours with a relay key, and nothing is signed.

Staff answers (Slack):
- World tools: "once your run starts, call MCP tools/list on world.mcp_url with your operator_token. It returns every tool's name and input schema. The sample payload is also going to be within the deliver call you are going to receive so you can log that." (Abdulhamid, 24 Dec 10:56, #all-announcement)
- Relay: "the relay protocol didn't change" from Week 2 (Abdulhamid, 24 Dec 17:55, #all-week-3).
- Practice market: staff will announce when it opens. Whether a pilot needs a real local Week 2 build "will be clear once we open the assignment" (24 Dec 18:19). The market-week assignment is not on TenX yet (checked 25 Dec 09:35).

