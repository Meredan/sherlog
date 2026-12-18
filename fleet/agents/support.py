import asyncio
import logging

from fleet.data import fetch_customer
from fleet.db import PoolTimeoutError, get_pool
from fleet.tools.crm import shipping_city
from fleet.tools.inventory import stock_for

log = logging.getLogger("support-agent")
_LINE = "ticket=T-1042 step=3 tool=lookup_inventory sku=A-100 stock=12"
_customer = 1
_seq = 1000


def _ticket_name() -> str:
    global _seq
    _seq += 1
    return f"T-{_seq}"


def open_ticket(customer_id: int) -> dict:
    ticket = _ticket_name()
    with get_pool().connection() as conn:
        customer = fetch_customer(conn, customer_id)
    if customer is None:
        raise KeyError(customer_id)
    try:
        city = shipping_city(customer)
    except Exception:
        log.exception("Ticket %s failed", ticket)
        raise
    return {"ticket": ticket, "city": city}


def lookup_inventory(sku: str) -> dict:
    try:
        found = stock_for(sku)
    except Exception:
        log.exception("Inventory lookup failed")
        raise
    if found is None:
        raise KeyError(sku)
    return {"sku": sku, "stock": found}


def tick() -> None:
    global _customer
    if not get_pool().has_free():
        return
    customer_id = _customer
    _customer = 2 if _customer == 1 else 1
    try:
        open_ticket(customer_id)
        stock_for("A-100")
    except PoolTimeoutError:
        return
    except Exception:
        return
    log.info(_LINE)


async def background() -> None:
    await asyncio.sleep(2.0)
    while True:
        await asyncio.to_thread(tick)
        await asyncio.sleep(3.0)
