# Releases

Source: [ledger/releases.jsonl](ledger/releases.jsonl), copied from the private `logs/releases.jsonl` by `make_records.py`. Times are EAT (UTC+3).

**Commit:** the commit of **this harness repository** that was checked out when the version was deployed. It comes from `git rev-parse HEAD` in `factory.py`. The products were not given repositories of their own (gap G1 in [CLAIMS.md](CLAIMS.md)).

## Halden Trail refund desk (`refund-desk`)

| Version | What changed | Commit | Released (EAT) | Sim Hours run | Order |
|---|---|---|---|---|---|
| 1.0.0 | Returns policy v1 (R1–R12), approvals over $250 | `19dd4de` | 2026-12-16 20:28:26 | `01a27fe1-226b-705d-8c75-224d61a4314f` (rehearsal) | halden-order-1 |
| 1.1.0 | Holiday change: 45-day window for Nov 15–Dec 31 deliveries, +10% on late-return credit, approvals over $150 | `19dd4de` | 2026-12-16 20:32:42 | `01a27fe1-226b-705d-8c75-224d61a4314f` (rehearsal) | halden-change-1 |
| 1.0.0 | Same rules plus the fixes from the rehearsal (`4c14f0d`, `e9c151a`, `f6e40cd`, `dbf7ccc`) | `dbf7ccc` | 2026-12-16 20:52:28 | `01a27ff9-84fe-7646-b28d-ef9483eabd01` (**submitted**, 97) | halden-order-1 |
| 1.1.0 | Holiday change, as above | `dbf7ccc` | 2026-12-16 20:56:39 | `01a27ff9-84fe-7646-b28d-ef9483eabd01` (**submitted**, 97) | halden-change-1 |

**Why a change shares its base version's commit:** a change order sets new values in the same code (window, bonus, approval limit) that the mold already supports. It does not need new code, so the commit stays the same and the version number goes up.

## Larkspur Pantry box desk

| Version | Commit | Released | Sim Hours run |
|---|---|---|---|
| none yet | n/a | n/a | `01a28f94-e18e-73a9-b4b6-134e048e7c20` is in discovery: the order arrived 21:33 EAT, 19 Dec. Sim Hours was overloaded (timeouts) at the time of this commit. |
