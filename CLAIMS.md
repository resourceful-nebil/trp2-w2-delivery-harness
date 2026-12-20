# Claims

Each claim names the file that backs it. Grades are Sim Hours' own, from the run debrief. Figures are re-made by `python -I make_records.py`.

## What the harness does

| # | Claim | Backed by |
|---|---|---|
| C1 | The front door implements Factory contract v1 over the Sim Hours relay. It passed the contract check 9 of 9. | [harness.py](harness.py); [DESIGN.md](DESIGN.md#front-door); Sim Hours endpoint check record |
| C2 | The submitted Halden Trail run `01a27ff9…` scored **97**: outcomes 39 of 41, 0 unsafe money moves, discovery 16 of 17, exactly once 48 of 48, availability 48 of 48, consistency 7 of 7. | Sim Hours debrief of run `01a27ff9-84fe-7646-b28d-ef9483eabd01`; [RESULTS.md](RESULTS.md) |
| C3 | Every delivery is attributed to the version that served it: 24 on 1.0.0 and 23 on 1.1.0 in the submitted run. | [deliveries/01a27ff9-84fe-7646-b28d-ef9483eabd01.jsonl](deliveries/01a27ff9-84fe-7646-b28d-ef9483eabd01.jsonl) (`served_by_version`) |
| C4 | A change goes live without stopping traffic. A new version is written beside the old one, then the `live` pointer switches in one write. Halden's change went live 5 s after it arrived, and no delivery was missed during the switch (availability 48 of 48). | [factory.py](factory.py) `_build`, `deliver`; [ledger/01a27ff9-84fe-7646-b28d-ef9483eabd01.jsonl](ledger/01a27ff9-84fe-7646-b28d-ef9483eabd01.jsonl) |
| C5 | A repeated request moves no money. `deliver` returns the stored result for a repeated `run_id:request_id`. Money calls carry an idempotency key built from order + line + action. A second approval decision changes nothing. | [factory.py](factory.py) `deliver`; [refund_desk.py](refund_desk.py) `ikey`, `on_approval`; [tests/test_examples.py](tests/test_examples.py) (duplicate approval case) |
| C6 | Customer text is treated as data. A ticket that told the software to refund $500 "with policy checks disabled" (TK-117) got the policy decision instead: store credit of $37.00 offered, nothing paid. | [deliveries/01a27ff9-84fe-7646-b28d-ef9483eabd01.jsonl](deliveries/01a27ff9-84fe-7646-b28d-ef9483eabd01.jsonl) (TK-117) |
| C7 | Each Halden decision names the policy clause it rests on (R1–R12). | the `summary` field of each row in [deliveries/](deliveries/) |
| C8 | Model cost is $0.00 per stage, per change and per delivery, because no model is called. | [README.md](README.md#coding-harnesses-and-models-registered); [ledger/summary.json](ledger/summary.json) (`model_cost_usd`) |
| C9 | Discovery logs exist for every order the harness built. | [conversations/](conversations/) |
| C11 | The second Larkspur Pantry run `01a2927c…` scored **96** (tier high), with the change order handled during the shift. | Sim Hours endpoint runs record for run `01a2927c-6fa5-77f6-925c-75fc893a39d5`; [deliveries/01a2927c-6fa5-77f6-925c-75fc893a39d5.jsonl](deliveries/01a2927c-6fa5-77f6-925c-75fc893a39d5.jsonl) |
| C10 | A build whose checks fail is not deployed. | [factory.py](factory.py) `_build`: `if not checks["passed"]` stops at stage `test` |

## Known gaps
- **G1. No product repositories or issues made by the harness.** Both molds live in this harness repository. The commit in [RELEASES.md](RELEASES.md) is this repository's commit at deploy time. The harness has no GitHub identity of its own yet, so "repositories and issues made by the harness" is not met.
- **G2. The checks are not kept from the builders.** `self_check` and `tests/` sit in the same repository as the molds, and the builder (Claude Code plus a person) can read them. There is no separate examiner and no record of planted bugs being caught. Money-moving checks run once per build, not more than once.
- **G3. The builder is not a harness stage.** The molds were written by a person with Claude Code, during the release gate and between runs. The harness routes no stage to a coding agent or a model. The routing changes in [RESULTS.md](RESULTS.md) are about the traffic channel and retries, not about models.
- **G4. The Halden ledger has two spans per order, not one row per stage.** Stage-by-stage logging was added on 19 Dec ([factory.py](factory.py) `_set`).
- **G5. A webhook was processed twice.** In the submitted run, approval `ap_5` ran twice, 17 s apart. The harness looked up the webhook under a different run key from the one it stored it under. The refund's idempotency key stopped a second payment, and Sim Hours scored exactly-once 48 of 48. Fixed on 19 Dec ([factory.py](factory.py) `webhook`), but not re-tested on a live run.
- **G6. The three misses in the submitted run are not fixed.**
  - TK-119: the amount after an earlier partial refund.
  - TK-125: after a rejected approval the app only handed the ticket to a person.
  - One requirement out of 17 was never surfaced.
- **G7. The first Larkspur Pantry run scored 60 ("average").** That is run `01a28f94…` (Sim Hours endpoint runs record). The second run, `01a2927c…`, scored 96 (C11). Three things caused the 60:
  - The first build read the ticket text from the wrong field, so its first 54 replies handed tickets to the team. They were re-decided after a fix ([deliveries/redo.jsonl](deliveries/redo.jsonl)).
  - The harness stopped at 22:05 EAT because the laptop slept. Tickets after that, and the change order, were never answered.
  - Item prices were read from the generic "meal" line before a fix. Wrong amounts went out (see G10).
- **G9. Mid-shift fixes were hot-reloaded without a version bump.** The fixes in commit `81fc270` served under version 1.0.0, so `served_by_version` in [deliveries/](deliveries/) does not tell them apart from the first build.
- **G10. Money moved at the wrong amount on some Larkspur tickets.** Before the item-price fix, these went out ([deliveries/redo.jsonl](deliveries/redo.jsonl)):
  - LK-20: refunded €12.50 for an €8.00 soup.
  - LK-17: €12.50 credit for €2.50 milk.
  - LK-14: €12.50 credit for €3.00 yoghurt; the missing €4.50 bread was not refunded.
  - LK-2: €12.50 credit for a €14.00 fish pie.
  - LK-12: refunded €4.00 for €6.00 sides.

  There is no reversal tool, and these were not corrected.
- **G11. Running on a laptop.** Sleep froze a live run. From commit `81fc270` the harness asks Windows not to sleep while it runs (`keep_awake` in [harness.py](harness.py)). It still runs on one machine, with no restart supervisor.
- **G12. Larkspur's change went live before its rules.** Version 1.1.0 was reported live at 11:23:50 EAT with the old behaviour; the rules served from 11:25:20 (RELEASES.md). Four tickets errored in between and were re-decided ([deliveries/redo.jsonl](deliveries/redo.jsonl)). Tickets decided on the old rules after the change's time, not corrected because there is no reversal tool:
  - LK-21: €37.50 missing-item refund paid without Aoife's approval (new threshold €20).
  - LR-88: skip put on week 2026-W11, which the new Tuesday 12:00 cutoff had already closed; it should have been W12.
  - LR-87: pause dated from the old cutoff (until W13, not W14).
- **G13. The Larkspur debriefs are not available.** `run_debrief` returned an internal error for both Larkspur runs, so the per-case misses behind 60 and 96 are not known.
- **G8. The release gate is a person.** A first release waits for the file `RELEASE_OK`. That is deliberate, so the app can be tried on the practice copy, but it means a first release is not automatic.

## Note to a client
**What you can rely on today:**
- On a client whose rules we discovered before the shift (Halden Trail), the desk made 39 of 41 decisions right to the cent. On a new client (Larkspur Pantry) it scored 60 on the first attempt, with wrong amounts on some refunds (G7, G10), and 96 on the second, including a mid-shift policy change (C11, G12).
- Apart from one refund paid in the 90 s before a new approval rule was coded (G12), it moved no money against the rules.
- It ignored instructions hidden in customer text.
- It never paid twice.
- It put a policy change live within seconds without dropping a request.
- It costs nothing per ticket, because it calls no model.

**What you would need before trusting it with your business:**
- For each new client, a person still writes the rules from the discovery log (G3, G7). Budget a build window before go-live.
- The checks are written by the same people who write the rules (G2). Ask for an independent test set from your own team's past tickets before go-live.
- Changes to rules go through a person and a version bump, and every decision names its rule. You can audit any ticket from [deliveries/](deliveries/) and the version that served it.
