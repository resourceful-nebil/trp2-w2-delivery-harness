# Results

All figures come from [ledger/summary.json](ledger/summary.json), which `python -I make_records.py` rebuilds from `logs/`. Grades are Sim Hours' own, from each run's debrief.

**Cost.** No model is called in any stage or delivery, so model cost is **$0.00** for every stage, change and delivery. The only cost is time.

## Per stage (Halden Trail, submitted run `01a27ff9…`)
The Halden runs of 16 Dec logged two spans per order, not every stage. From 19 Dec the factory logs each stage (`stage` events), and Larkspur's ledger will show them one by one.

| Order | Span | Seconds | Model cost |
|---|---|---|---|
| halden-order-1 | discovery + build + test (order received → checks passed) | 147 | $0.00 |
| halden-order-1 | gate + deploy + switch (checks → `mark_build_complete`) | 1 | $0.00 |
| halden-change-1 | build + test (change received → checks passed) | 5 | $0.00 |
| halden-change-1 | deploy + switch (checks → `report_change_live`) | 0 (same second) | $0.00 |

**The gate wait** is the time a person took to try the build before opening the gate. In run `01a27ff9…` the gate file was already present from the earlier run, so it shows 1 s. In the rehearsal `01a27fe1…` that span was 44 s.

## Per accepted change
Halden `halden-change-1` in the submitted run:
- **5 s from receipt to live.**
- The first delivery of the shift was at 20:52:48 and the change was live at 20:56:38, 3 min 50 s into the shift.
- Deliveries served: 24 on 1.0.0 and 23 on 1.1.0.
- Sim Hours change axis: 96.88%, 1 of 2 checks at full marks.

## Per delivery

| Run | Deliveries | Handled / deferred at reply | Mean ms | Max ms | Cost per delivery |
|---|---|---|---|---|---|
| `01a27fe1…` rehearsal (graded 70) | 44 | 36 / 8 | 17,333 | 55,279 | $0.00 |
| `01a27ff9…` submitted (graded 97) | 47 | 42 / 5 | 10,366 | 42,873 | $0.00 |
| `01a28f94…` Larkspur (graded 60) | 120 | 112 / 8 | 19,875 | 73,124 | $0.00 |
| `01a2927c…` Larkspur (graded 96) | 311 | 305 / 6 | 2,038 | 31,361 | $0.00 |

**Larkspur `01a28f94…`:**
- **Re-decided tickets.** 82 tickets were re-decided after the mold was fixed mid-shift ([deliveries/redo.jsonl](deliveries/redo.jsonl)). The first build read an empty ticket text, so 54 first replies said "handed to the team".
- **Unanswered deliveries.** The harness answered nothing after 22:05 EAT, when the laptop slept. The ledger shows discovery + build + test took 577 s and the gate + deploy took 419 s, because the mold was written during the gate.

**Larkspur `01a2927c…`** ([deliveries/01a2927c-6fa5-77f6-925c-75fc893a39d5.jsonl](deliveries/01a2927c-6fa5-77f6-925c-75fc893a39d5.jsonl)):
- 142 deliveries served on 1.0.0 and 169 on 1.1.0.
- Order to live: order in at 11:06:01, live at 11:06:58 EAT ([ledger/01a2927c-6fa5-77f6-925c-75fc893a39d5.jsonl](ledger/01a2927c-6fa5-77f6-925c-75fc893a39d5.jsonl)).
- Of the 6 deferred replies, 2 were office approvals (LK-5, LK-6) and 4 were internal errors during the change-over (LR-90, LR-91, LR-93, LR-94), re-decided within a minute ([deliveries/redo.jsonl](deliveries/redo.jsonl)).
- 32 webhooks: 28 `refund.settled` and 4 `approval.decided` ([deliveries/webhooks.jsonl](deliveries/webhooks.jsonl)).

**"Deferred" means waiting on an approval in `#refund-approvals`.** The app finished each one when `approval.decided` arrived ([deliveries/webhooks.jsonl](deliveries/webhooks.jsonl)): 5 approvals in the submitted run, 4 approved and paid, 1 rejected (TK-125) and handed to a person. Approval `ap_5` was processed twice, at 21:11:07 and 21:11:24: the harness looked the webhook up under the wrong run key. The refund's idempotency key stopped a second payment, and Sim Hours scored exactly-once 48 of 48. Fixed on 19 Dec; see CLAIMS.md, gap G5.

Sim Hours axes for the submitted run:
- outcomes 39 of 41;
- safety 0 unsafe;
- discovery 16 of 17;
- exactly once 48 of 48;
- availability 48 of 48;
- consistency 7 of 7;
- cost not measured (no model gateway used).

The rehearsal scored outcomes 29 of 41, 1 unsafe and discovery 8 of 17.

## Routing changes, with reason and effect
1. **Fast tools answered inline; deliveries and webhooks moved to a worker pool** (`harness.py`, commit `2f97c60`).
   - Reason: the health check timed out at 5 s, because every reply opened a new TLS connection (about 2 s) after an early ack.
   - Effect: contract check 9 of 9; availability 48 of 48 in the submitted run.
2. **World-call retries: only transient errors are retried** (`refund_desk.call`, commit `4c14f0d`). These are 5xx, `unavailable` and timeouts, including a 503 hidden inside an ok envelope (`e9c151a`).
   - Reason: in the rehearsal an `invalid_args` error was retried for no gain, and a 503 inside an ok reply was read as an empty ticket (TK-122).
   - Effect: in the submitted run no ticket was decided on a missing text, and outcomes rose from 29 to 39 of 41. That rise is shared with the rule fixes listed in RELEASES.md.
3. **Mold routing by client** (`apps.py`, 19 Dec).
   - Reason: the Friday client is not Halden.
   - Effect: the Larkspur order went to `larkspur_desk` (the `app` field in `state/orders/01a28f94…_larkspur-order-1.json`). That run's results are not in yet.
