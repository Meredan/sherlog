import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from fleet.admin import health, reset_fleet
from fleet.agents.research import answer as research_answer
from fleet.agents.research import background as research_background
from fleet.agents.scraper import background as scraper_background
from fleet.agents.scraper import save_results
from fleet.agents.support import background as support_background
from fleet.agents.support import lookup_inventory, open_ticket
from fleet.db import close_pool, init_pool
from fleet.logging_setup import setup_logging


class TicketIn(BaseModel):
    customer_id: int


class ResearchIn(BaseModel):
    topic: str
    mode: str


class ScrapeIn(BaseModel):
    pages: int


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    init_pool()
    tasks: list[asyncio.Task[None]] = []
    if os.environ.get("FLEET_BACKGROUND", "1") != "0":
        tasks = [
            asyncio.create_task(research_background()),
            asyncio.create_task(scraper_background()),
            asyncio.create_task(support_background()),
        ]
    app.state.tasks = tasks
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        close_pool()


app = FastAPI(lifespan=lifespan)


@app.get("/health")
def get_health() -> dict[str, str]:
    return health()


@app.post("/admin/reset")
def post_reset() -> dict[str, int]:
    return reset_fleet()


@app.post("/tickets", status_code=201)
def post_ticket(body: TicketIn):
    try:
        return open_ticket(body.customer_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="customer not found") from None
    except Exception as exc:
        return JSONResponse(status_code=500, content={"detail": str(exc)})


@app.post("/research")
def post_research(body: ResearchIn):
    try:
        return research_answer(body.topic, body.mode)
    except Exception as exc:
        return JSONResponse(status_code=500, content={"detail": str(exc)})


@app.post("/scrape")
def post_scrape(body: ScrapeIn):
    try:
        return {"saved": save_results(body.pages)}
    except Exception as exc:
        logging.getLogger("scraper-agent").exception("Scrape failed")
        return JSONResponse(status_code=500, content={"detail": str(exc)})


@app.get("/inventory/{sku}")
def get_inventory(sku: str):
    try:
        return lookup_inventory(sku)
    except KeyError:
        raise HTTPException(status_code=404, detail="not found") from None
    except Exception as exc:
        return JSONResponse(status_code=500, content={"detail": str(exc)})
