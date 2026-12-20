# Delivery harness (TRP2 Week 2)

A Factory contract v1 harness: it takes an order from a client it has not met, asks the client's people what they know, builds a rule-based app (the "mold" for that client), checks it, releases it, serves live traffic through the Sim Hours relay, and puts a change order live without stopping traffic.

Runs so far (from [ledger/summary.json](ledger/summary.json)):

| Run | Client | What it was | Result |
|---|---|---|---|
| `01a27fe1…` | Halden Trail | rehearsal | graded 70 |
| `01a27ff9…` | Halden Trail | submitted as final | graded 97 (39 of 41 cases right, 0 unsafe) |
| `01a28f94…` | Larkspur Pantry | first attempt | graded 60 (laptop slept mid-shift) |
| `01a2927c…` | Larkspur Pantry | second attempt, with change order | graded 96 |

## How to start it

1. Python 3.11 or newer, standard library only (no packages to install).
2. Create `.env`, which git ignores, with:
   - `SIMHOURS_RELAY_URL=https://simhours.10academy.org/api/mcp/relay`
   - `SIMHOURS_RELAY_KEY=…`, the endpoint's relay key from My agents → Endpoints
   - `SIMHOURS_ENDPOINT_ID=…`
3. `python -I -u harness.py` starts two relay pollers and serves the front door.
4. Start a run from Sim Hours (My agents → Endpoints → Runs) or with the free *Factory contract check* scenario.
5. The first release of a new product waits at the release gate until the file `RELEASE_OK` exists (see [DESIGN.md](DESIGN.md#stages)). Change orders do not wait.
6. Tests: `python -I tests/test_examples.py` runs the brief's worked examples against a fake world.
7. Records: `python -I make_records.py` rebuilds `deliveries/`, `ledger/` and the figures in RESULTS.md from `logs/`.

Helper scripts:
- `watch.py <run>`: live view of a run.
- `review.py <run>`: each ticket beside its decision.
- `ask_more.py <run>`: follow-up discovery questions.
- `dump_world.py <run>`: policy pages and tool schemas.

## Coding harnesses and models registered

- **Models in the apps: none.** Both molds ([refund_desk.py](refund_desk.py) for Halden Trail, [larkspur_desk.py](larkspur_desk.py) for Larkspur Pantry) are plain rules. No model is called at delivery time, so model cost per delivery is $0.00. `describe` reports this in `models`.
- **Coding harness: Claude Code**, with a human in the loop. It wrote the harness and the molds from the discovery logs, with Nebiyou Elias directing and reviewing. No model is registered inside the harness as a builder stage. That is a known gap, listed in [CLAIMS.md](CLAIMS.md).

## Credit and authorship

- All code in this repository was written for this project in this repository. The commit history shows each step.
- Nebiyou Elias set the goals, chose the design and reviewed the decisions, working with Claude Code (Anthropic) as the coding assistant. Claude Code drafted most of the code and documents.
- No third-party code was copied in. Only the Python standard library is used.
- The front-door contract, the relay protocol and the world tools are Sim Hours' (10 Academy). This code implements them; it does not include them.

## Files

| Path | What it is |
|---|---|
| `harness.py` | front door: relay pollers, describe, routing of calls, hot reload |
| `factory.py` | orders, the stages, release gate, blue-green switch, traffic channel, webhooks |
| `apps.py` | which mold serves which client |
| `refund_desk.py`, `larkspur_desk.py` | the molds (apps), with their checks |
| `mcp_client.py`, `store.py` | MCP client (keep-alive, retries); file state and event log |
| `conversations/` | discovery logs, one per order |
| `deliveries/`, `ledger/` | records per run |
| `RELEASES.md`, `RESULTS.md`, `CLAIMS.md`, `DESIGN.md` | the written record |
