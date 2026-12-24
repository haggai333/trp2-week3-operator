"""The one interface between the agent and the outside: mail, pipeline record, calendar, owner approvals, delivery.

ServiceDown    = the call certainly did nothing; it may be tried again.
ServiceTimeout = the result is UNKNOWN; look the key up before trying again.
Every write carries a stable key, so a service that sees the same key twice can answer with the first result.
"""
from __future__ import annotations

from typing import Protocol


class ServiceDown(Exception):
    pass


class ServiceTimeout(Exception):
    pass


class Services(Protocol):
    def events(self) -> list[dict]: ...            # not yet acked: {id, kind: reply|approval_decided, ...}; may repeat an event
    def ack(self, event_id: str) -> None: ...      # we have stored it; an event without an ack comes again
    def mail_send(self, key: str, to: str, body: str) -> str: ...            # -> message id
    def mail_lookup(self, key: str) -> str | None: ...
    def pipeline_update(self, key: str, prospect: str, state: str, note: str) -> None: ...
    def slots(self) -> list[dict]: ...             # {id, text}
    def book(self, key: str, slot: str, prospect: str) -> bool: ...
    def approval_request(self, key: str, kind: str, prospect: str, payload: dict) -> str: ...   # -> approval id
    def approval(self, approval_id: str) -> dict | None: ...     # {id, kind, prospect, payload, status, why}: live read
    def submit_order(self, order: dict) -> dict: ...             # Factory contract v1 -> {accepted, product_id}
    def order_status(self, order_id: str) -> dict: ...           # Factory contract v1 -> {state, stage, note, release}
    def owner_task(self, key: str, payload: dict) -> str: ...    # products delivered through the owner's queue
