"""A support bot that answers tickets. It does not learn from anything yet."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass


@dataclass(frozen=True)
class Ticket:
    id: str
    customer: str
    channel: str
    question: str


@dataclass(frozen=True)
class Reply:
    ticket_id: str
    text: str
    resolved: bool


async def draft_reply(ticket: Ticket, hints: list[str]) -> str:
    """Stand-in for the model call that writes the answer."""
    advice = " ".join(hints)
    return f"Thanks for contacting us about '{ticket.question}'. {advice}".strip()


async def handle(ticket: Ticket) -> Reply:
    text = await draft_reply(ticket, hints=[])
    # The ticketing system tells us later whether the customer reopened it.
    return Reply(ticket_id=ticket.id, text=text, resolved=True)


async def on_customer_feedback(ticket: Ticket, rating: int, comment: str) -> None:
    """Called by the ticketing system when the customer rates a reply."""
    print(f"{ticket.id}: {rating}/5 {comment}")


async def main() -> None:
    ticket = Ticket(id="T-1001", customer="cust-42", channel="email", question="refund status")
    reply = await handle(ticket)
    print(reply.text)
    await on_customer_feedback(ticket, 5, "short answers please")


if __name__ == "__main__":
    asyncio.run(main())
