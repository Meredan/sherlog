from fleet.data import fetch_stock
from fleet.db import get_pool


def stock_for(sku: str) -> int | None:
    pool = get_pool()
    with pool.connection() as conn:
        return fetch_stock(conn, sku)
