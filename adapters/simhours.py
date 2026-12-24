"""Sim Hours adapter. NOT CONNECTED: the operator contract page has not been read yet, so the tool names and who calls
whom are unknown (docs/operator-contract.md). Nothing here is guessed: until TOOLS is filled in from the contract page,
building this adapter fails.

What is ready on our side for either direction:
- Sim Hours calls us: hand each incoming item to Runtime.ingest(event), then Runtime.tick().
- We call Sim Hours: implement the methods of adapters.base.Services with the real tool names.
"""
REQUIRED = ("events", "ack", "mail_send", "mail_lookup", "pipeline_update", "slots", "book", "approval_request", "approval",
            "submit_order", "order_status", "owner_task")
TOOLS: dict[str, str] = {}          # our method -> the exact tool name on the contract page


class ContractNotRead(RuntimeError):
    pass


class SimHoursServices:
    def __init__(self, call=None):
        missing = [m for m in REQUIRED if m not in TOOLS]
        if missing:
            raise ContractNotRead("operator contract not mapped yet: " + ", ".join(missing))
        self.call = call
