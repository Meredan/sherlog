# Fleet

Three scripted AI agents for Sherlog to investigate. They do not call a real model.
The same request always produces the same result.

Start:

    uv run python -m fleet

The service listens on `127.0.0.1:8081`.

## Agents

- `research-agent` answers research tasks from `config/agents.toml`.
- `scraper-agent` fetches pages and stores rows in the shared database.
- `support-agent` handles customer tickets with the CRM and inventory tools.

Healthy background activity runs every few seconds. Set `FLEET_BACKGROUND=0` to stop it.
Set `FLEET_LOG_FILE` to choose the log file. The default is `logs/fleet.log` (append, no rotation).

## Operate

- `POST /tickets` with `{"customer_id": 1}` creates a ticket and returns the shipping city.
- `POST /research` with `{"topic": "x", "mode": "quick"}` returns an answer. `mode` `deep` reads `temperature`.
- `POST /scrape` with `{"pages": 3}` stores one row per page.
- `GET /inventory/{sku}` returns `{"sku", "stock"}`.
- `POST /admin/reset` releases every held database connection and reloads the seed data. The body is `{"released": n}`.
- `GET /health` returns `{"status": "UP"}`.

Seed data: customer 1 Ada (Vienna), customer 2 Linus (Graz), customer 3 Grace (no address),
inventory `A-100` stock 12 and `B-200` stock 0. The database file is `data/fleet.sqlite`.
The pool has 3 connections and waits at most 2.0 seconds.

## The three bugs are intentional

Do not fix them. Sherlog's job is to find them. This file is the only place that describes them.

1. **Missing address.** Customer 3 has no address. `shipping_city` in `tools/crm.py` returns
   `customer["address"]["city"]`. A ticket for customer 3 raises
   `TypeError: 'NoneType' object is not subscriptable` and the support agent logs
   `Ticket T-… failed`. The fix is to handle a missing address.

2. **Bad config.** `config/agents.toml` sets `temperature = "0,7"`. Deep research (`mode == "deep"`)
   runs `float(settings["temperature"])` in `agents/research.py` and raises
   `ValueError: could not convert string to float: '0,7'`. The fix is the configuration value
   `"0.7"`, not the code.

3. **Pool exhaustion.** `save_results` in `agents/scraper.py` takes a database connection with
   `pool.acquire()` and never returns it. After three `POST /scrape` calls the pool is empty.
   `GET /inventory/A-100` waits 2.0 seconds and fails with
   `fleet.db.PoolTimeoutError: connection pool exhausted (3/3 in use, waited 2.0s)`.
   The inventory tool uses `with pool.connection()` and is only the symptom.
   The cause is `scraper.py`: a connection held for 2.0 seconds is reported as
   `Connection leak detection triggered`, and the stack shows `save_results`.
   The fix is to return the connection (`with pool.connection()` or `try/finally`).
