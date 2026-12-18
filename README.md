# Sherlog

Sherlog is the on-call engineer for your AI agents. When one breaks, it investigates and calls you.

<!-- TODO: add docs/screenshot.png from an end-to-end run. -->

## Run the demo in 5 steps

Sherlog and the agent fleet run on the server. The page is not public: you open it on your laptop through an SSH tunnel at `localhost`.

**1. Open the tunnel.** On your laptop:

```bash
ssh -i ~/.ssh/sherlog-agent-fleet-teammate -L 8000:localhost:8000 ec2-user@13.60.174.201
```

Keep this terminal open. It is the tunnel and your shell on the server.

**2. Go to the project.** In that SSH session:

```bash
cd ~/sherlog/repo
```

The first time only, install it and connect an LLM in `.env` (see [First-time setup](#first-time-setup)).

**3. Start the fleet and Sherlog.** Inside tmux, so they keep running when SSH drops:

```bash
tmux new -s demo
./scripts/dev.sh
```

The fleet listens on `127.0.0.1:8081`, Sherlog on `127.0.0.1:8000`. Ctrl+C stops both. Leave tmux with Ctrl+B then D, come back with `tmux attach -t demo`.

**4. Open the page on your laptop.** Go to <http://localhost:8000>. The pills in the header should show the LLM, the watch, and the fleet as ready.

**5. Break something.** Press one of the three Break it buttons (see [Demo](#demo)). Sherlog opens an incident, streams the investigation, and shows the cause with a proposed diff. Then the "Incoming call from Sherlog" banner appears. Press Accept to talk to Sherlog.

The voice call needs the voice agent in a second tmux window (Ctrl+B then C):

```bash
uv run python -m sherlog.voice_agent dev
```

It reads `MAZED_ENABLED=true`, `VOICE_TOKEN`, the LiveKit keys and the Mazed key from `.env`. Without it, the demo still runs up to the report.

### First-time setup

You need Python 3.12 and [uv](https://docs.astral.sh/uv/). In `~/sherlog/repo`:

```bash
cp .env.example .env
uv sync
```

Then pick an LLM backend in `.env`. A Grok subscription:

```bash
LLM_BACKEND=grok_cli
GROK_HOME=/home/you/grok-b
```

Or any OpenAI-compatible API, for example xAI:

```bash
LLM_BACKEND=openai
LLM_BASE_URL=https://api.x.ai/v1
LLM_API_KEY=your-key
LLM_MODEL=your-model
```

More options are in [Swap the LLM](#swap-the-llm). To run everything on your own machine instead, skip the tunnel in step 1 and use the same address.

To investigate one log without the page:

```bash
uv run python -m sherlog analyze samples/logs/missing-address.log
```

## Demo

The page has three Break it buttons. Each one is a different failure in the fleet.

### Missing address

A code bug in `tools/crm.py`. Customer 3 has no address. `shipping_city` reads `customer["address"]["city"]`, the support agent raises `TypeError: 'NoneType' object is not subscriptable`, and the log says the ticket failed. Sherlog names `tools/crm.py` and proposes a guard for the missing address.

### Bad config

Config, not code, in `config/agents.toml`. Deep research reads `temperature = "0,7"` and `float()` raises `ValueError`. Sherlog names `config/agents.toml`, classifies the cause as config, and proposes `0.7`.

### Pool exhaustion

The scraper leaks DB connections. `save_results` in `agents/scraper.py` takes a connection with `pool.acquire()` and never returns it. After three scrapes the pool is empty. The innocent support agent then fails an inventory lookup. Sherlog blames `agents/scraper.py`.

## Architecture

Everything runs on one EC2 server. The engineer opens the page through an SSH tunnel on `localhost`, and the voice call runs in a LiveKit room.

```mermaid
flowchart LR
    subgraph EC2["EC2 server"]
        subgraph FLEET["Agent fleet (python -m fleet, :8081)"]
            R[research-agent]
            S[scraper-agent]
            U[support-agent]
            DB[(shared DB pool)]
            R --- DB
            S --- DB
            U --- DB
        end
        LOG[["logs/fleet.log"]]
        subgraph SH["Sherlog (FastAPI, :8000)"]
            W[Watcher] --> Q[Queue, one run at a time]
            Q --> INV[Investigator<br/>Grok CLI, read-only sandbox]
            INV --> REP[Report + diff<br/>never applied]
            REP --> SSE[SSE stream]
            REP --> VAPI["/api/voice/*"]
        end
        VA[Voice agent<br/>LiveKit Agents + Mazed Percept-1]
        FLEET --> LOG --> W
        VA -- tools --> VAPI
    end
    UI[Web UI<br/>Break it, incidents, call banner]
    LK[(LiveKit Cloud room)]
    ENG((On-call engineer))
    SSE --> UI
    UI -- Break it --> FLEET
    ENG -- SSH tunnel, localhost --> UI
    UI -- Accept call --> LK
    VA <--> LK
    ENG <-- voice and screen share --> LK
```

1. A Break it button, or a real failure, writes an error into `fleet.log`.
2. The watcher opens an incident, and the investigator reads the redacted log and the fleet source with read-only tools.
3. The report with the cause and a proposed diff streams into the page.
4. The page shows "Incoming call from Sherlog". On Accept, the engineer joins a LiveKit room where the Percept-1 voice agent briefs them, answers questions, and can reset the fleet, re-run the analysis, or send the patch.

## How it works

Sherlog is one FastAPI process. It watches one log, opens an incident when a new error arrives, and asks an investigator to read the log and the fleet source. Each step is streamed to a three-column page. The report includes a diff. Sherlog never applies that diff.

The loop is five steps:

1. A watcher, a pasted log, or a Break it button opens an incident.
2. Sherlog prepares a workspace for that run: a redacted copy of the log, and a filtered copy of the fleet source.
3. The investigator reads those files with read-only tools, at most `MAX_STEPS` calls, and stops within `RUN_TIMEOUT_S`.
4. Sherlog re-reads every cited line from the real files, checks the proposed edits, and builds the diff on the server.
5. The report appears in the third column. Sherlog can then call the on-call engineer.

The read-only safety model:

- Logs in the workspace are redacted before the model sees them.
- The fleet source copy omits excluded directories (`tests/`, caches, `.git`) and every Markdown file, including the fleet README that describes the bugs.
- The Grok CLI runs with `--sandbox strict`. That is the sandbox profile that blocks reads outside `--cwd`.
- The child environment is a whitelist: `PATH`, `LANG`, `LC_ALL`, `TERM`, `TZ`, and `HOME` set to `GROK_HOME`. Keys that sit in Sherlog's own environment stay there.
- Sherlog never applies code changes. The diff is only a proposal.

```text
fleet log --> watcher --> incident --> investigator (read-only)
                                              |
                                              v
                         page (live steps) <-- report + diff (not applied)
```

## How we built it with Grok Build

Every line of product code was written by Grok Build (grok 1.0.112, model grok-4.7) running headless (`grok -p ... --always-approve`) on the EC2 server. We only planned the phases, wrote the prompts, ran the gates, and reviewed failures. No product code was written by hand.

Three Grok subscriptions split the work. Account A was coder 1. Account C was coder 2 for the parallel phases (the fleet, test authoring, and the UI). Account B is Sherlog's own investigator at runtime.

The build was phases P1–P8. Each phase had a spec (`spec.md`, `tasks.md`, and the contracts) and a gate script (ruff, pytest, and Playwright Firefox end-to-end tests). The next phase started only after a green gate. Parallel Grok sessions owned disjoint files.

The sandbox check was verified before the backend was coded. Only `--sandbox strict` blocked reading outside `--cwd`.

## Limits

Redaction is best effort. It covers common passwords, tokens, bearer headers, `user:pass` URLs, AWS access-key ids, JWT-shaped strings, and keys shaped like `xai-` or `sk-`. A secret in an unusual spelling can still get through.

Sherlog only reads. It does not write the fleet, execute the fleet, or apply a patch.

One service: one watched log file, one source directory, and one analysis at a time.

A log line starts a new event when it begins with a date and a time (`YYYY-MM-DD` followed by a clock time). Python logging lines (`ERROR [logger] message`) and Spring Boot lines (`pid --- [app] logger : message`) both match. A traceback stays attached to the event above it.

## Swap the LLM

Sherlog has two backends.

`openai` is the OpenAI-compatible chat API. Tests use this backend with the fake LLM in `tests/fake_llm/`. Gates stay on that fake and do not need a real key.

`grok_cli` is for live use. Sherlog runs the Grok CLI under a Grok subscription. `GROK_HOME` is that account's home directory. The call does not use `LLM_API_KEY`.

xAI, through the compatible API:

```bash
LLM_BACKEND=openai
LLM_BASE_URL=https://api.x.ai/v1
LLM_API_KEY=
LLM_MODEL=
```

Another compatible provider:

```bash
LLM_BACKEND=openai
LLM_BASE_URL=https://api.example.com/v1
LLM_API_KEY=
LLM_MODEL=
```

Ollama on this machine:

```bash
LLM_BACKEND=openai
LLM_BASE_URL=http://127.0.0.1:11434/v1
LLM_API_KEY=ollama
LLM_MODEL=llama3.1
```

A Grok subscription:

```bash
LLM_BACKEND=grok_cli
GROK_BIN=grok
GROK_HOME=/home/you/grok-b
GROK_MODEL=
GROK_EXTRA_ARGS=--sandbox strict
```

An empty `GROK_MODEL` keeps the CLI's default model. Restart Sherlog after editing `.env`.

## Tests

From this directory:

```bash
uv run pytest
uv run python scripts/eval.py
```

`uv run pytest` runs the automatic suite. End-to-end tests need Firefox:

```bash
uv run pytest --browser firefox tests/e2e
```

`scripts/eval.py` runs the three demo scenarios against the configured live backend. `uv run python scripts/eval.py --runs 5` repeats them and prints how many runs got all three right.
