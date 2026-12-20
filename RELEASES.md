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

## Larkspur Pantry box desk (`refund-desk` product id, mold `larkspur_desk`)

| Version | What changed | Commit | Released (EAT) | Sim Hours run | Order |
|---|---|---|---|---|---|
| 1.0.0 | Box desk v1: rules L1–L8 from discovery, defaults D1–D4 marked | `511fef6` | 2026-12-19 21:50:26 | `01a28f94-e18e-73a9-b4b6-134e048e7c20` (graded 60) | larkspur-order-1 |

| 1.0.0 | Same mold with the `81fc270` fixes | `bd9918c` | 2026-12-20 11:06:58 | `01a2927c-6fa5-77f6-925c-75fc893a39d5` (graded 96) | larkspur-order-1 |
| 1.1.0 | Change order 1: missing-item refunds over €20 need Aoife in #accounts; spoiled with a photo refunded to the card; Thursday cutoff Tuesday 12:00 | `bd9918c` at release, rules in `e6be8c7` | 2026-12-20 11:23:50 | `01a2927c-6fa5-77f6-925c-75fc893a39d5` (graded 96) | larkspur-change-1 |

**Larkspur 1.1.0 went live before its rules did.** The factory switched to 1.1.0 ten seconds after the change arrived (11:23:40 → 11:23:50 EAT) with the version number raised but the old behaviour, because this mold had no code for the three new rules. A person wrote them during the run (`change_rules` in [larkspur_desk.py](larkspur_desk.py), commit `e6be8c7`). They were hot-reloaded at 11:24:24 with a naming error, and served correctly from 11:25:20 EAT, 1 min 40 s after the change arrived. See CLAIMS.md gap G12.

**Fixes made while 1.0.0 was serving (first attempt).** The mold was hot-reloaded in the same process, without a new version number. Its commit is `81fc270`, made after the run. This is gap G9 in CLAIMS.md: those fixes were never released as a numbered version.

**First attempt: no change order was received.** The laptop running the harness went to sleep at about 22:05 EAT, and the run closed at 22:33 EAT without the harness answering again.
