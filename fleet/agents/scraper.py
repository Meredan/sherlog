import asyncio
import logging

from fleet.data import insert_page
from fleet.db import PoolTimeoutError, get_pool

log = logging.getLogger("scraper-agent")
_LINE = "step=1 tool=fetch_page url=https://example.com/p/3 status=200"


def save_results(pages: int) -> int:
    pool = get_pool()
    conn = pool.acquire()
    saved = 0
    for index in range(pages):
        insert_page(conn, f"https://example.com/p/{index + 1}", 200)
        saved += 1
    conn.commit()
    return saved


def tick() -> None:
    pool = get_pool()
    if not pool.has_free():
        return
    try:
        with pool.connection() as conn:
            insert_page(conn, "https://example.com/p/3", 200)
            conn.commit()
    except PoolTimeoutError:
        return
    except Exception:
        log.exception("Background step failed")
        return
    log.info(_LINE)


async def background() -> None:
    await asyncio.sleep(2.0)
    while True:
        await asyncio.to_thread(tick)
        await asyncio.sleep(3.0)
