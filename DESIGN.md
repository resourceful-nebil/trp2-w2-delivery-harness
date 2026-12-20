# Design

## Front door
[harness.py](harness.py) implements Factory contract v1 (`describe`, `submit_order`, `order_status`, `deliver`) over the **Sim Hours relay**. Nothing listens on a public port.

**Pollers.** Two poller threads long-poll `endpoint_inbox_next` (`wait_s` 25). The relay allows at most 4 polls per endpoint, so two leaves room for a restart while an old process's polls are still open.

**Routing of relay items.** This was the harness's one routing change:
- `describe`, `submit_order`, `order_status`, health checks and probes are answered **inline** on the poller's warm keep-alive connection.
- `deliver` and webhooks are **acked, then run on a 16-thread pool**.
- Why: the first version acked first and opened a new TLS connection for every reply, about 2 s each. The health check failed its 5 s deadline.
- Effect: after the change the contract check passed 9 of 9, and both Halden runs answered 48 of 48 deliveries in time (Sim Hours availability axis).

**Other front-door behaviour:**
- `submit_order` is acknowledged at once and the build runs in a background thread (`factory.submit_order` starts a thread and returns). The relay must get an answer within 10 s.
- The harness hot-reloads the molds and the factory when their files change. A fix goes live without dropping the relay polls.

## Discovery and the mold
A *mold* is one client's app: a Python module with one interface (`discover`, `policy_from_order`, `self_check`, `handle`, `on_webhook`). [apps.py](apps.py) picks the mold from the order (`halden` → `refund_desk`, `larkspur` → `larkspur_desk`, and anything else → `larkspur_desk`). The choice is stored on the product, so deliveries and webhooks reach the same mold after a restart.

**Discovery steps:**
1. `view` (brief, people, components).
2. `tools/list` (world schemas).
3. Every policy page, where the world has `policy_*`.
4. Questions through `ask_person`.

Halden used a fixed list per person. Larkspur uses ten open questions per person. Follow-ups come from [ask_more.py](ask_more.py). Every answer is saved to `conversations/<run>_<order>.json`, and each rule in the mold names the clause or person it came from:
- **Halden:** `R1`–`R12` from the policy pages and answers.
- **Defaults:** where nobody said, the rule is marked *default* in the code comment and in CLAIMS.md.

## Stages and how each is routed
Each stage is logged to `ledger/`. Stages, in order:
1. `discovery`
2. `build` (policy values from the order and conversation)
3. `test` (the mold's `self_check`)
4. `practice` (the **release gate**: a first release waits for the file `RELEASE_OK`, so the app can be tried on the practice copy before the shift; the virtual clock is frozen during phase 1)
5. `deploy`
6. `live`

All stages run in-process with **no model**. The builder is the coding assistant plus a person, working between runs and during the gate. I chose rules over a model for delivery decisions for three reasons:
- money decisions must be exact to the cent;
- they must give the same answer when a request is sent again (consistency);
- they cost $0 per delivery.

The trade-off is that a new client needs its mold written during the gate.

## Where the checks live
- `self_check()` in each mold runs the brief's worked examples on every build. Halden: E1–E9 plus the holiday-change checks. A failed check stops the order at `test` with state `failed`, so nothing is deployed.
- `tests/test_examples.py` runs the same cases against a fake world, including the duplicate approval.
- **Limit:** the checks are in the same repository as the mold, so the builder can read them. They are not hidden from the builder. See CLAIMS.md, gap G2.

## Deployment, the traffic channel and the change-over
Each product keeps `versions{}` and a `live` pointer in `state/products/`.

**Deploying** writes the new version beside the old one, then switches `live` in one write (blue-green) and records the switch in `switches[]`.

**`deliver`:**
- reads the live version at the start of each request, so in-flight requests finish on the version that took them;
- records `served_by_version` in its reply and in `deliveries/`;
- is idempotent per `run_id:request_id`: a repeat returns the stored result and moves no money.

**Inside the mold, exactly-once:**
- money calls carry an idempotency key, a sha256 of order + line + action;
- webhooks are de-duplicated by `webhook_id`;
- a second `approval.decided` for the same approval changes nothing.

**A change order** (`submit_order`, kind `change`):
1. It skips the gate.
2. It builds the next minor version (for example 1.0.0 → 1.1.0) from the change text.
3. It runs the checks, switches `live`, then calls `report_change_live`.

Halden run 2 went live with the change 3 min 50 s after its first delivery (first delivery 20:52:48, change live 20:56:38). It served 24 deliveries on 1.0.0 and 23 on 1.1.0 with none missed ([deliveries/](deliveries/)).

Larkspur's change shows the limit of step 2. Its three new rules (an approval threshold that depends on the complaint type, a new refund route, a moved cutoff) had no matching setting in the mold, so 1.1.0 went live in 10 s with the old behaviour. A person added `change_rules`, which reads the rules from the change text, and the new behaviour served from 1 min 40 s after the change arrived ([RELEASES.md](RELEASES.md)). A better gate would hold `report_change_live` until the mold's checks cover the change.
