# KS02 — V9 workforce scheduling

Updated from V8 flexible, aligned with `Groupe_3_Maintenance_OR_Model_V9.pdf`. The current CLI performs **initial planning**, with Greedy + bounded whole-OT pattern LNS and either CP-SAT or SciPy MILP. No fixed reserve window.

## Setup and run (macOS)

```bash
cd ~/Desktop/maintenance_v9_workforce
# Existing V8 virtual environment may be reused:
source ../maintenance_v8_flexible/.venv/bin/activate
# OR create a new environment:
# python3 -m venv .venv
# source .venv/bin/activate
# pip install -r requirements-ortools.txt
# Copy data if not already present:
cp -R ../maintenance_v8_flexible/data ./
python run_workforce_tests.py --backend cp-sat
python pilot.py ./data --synthetic-availability --backend cp-sat --method hybrid --slot-minutes 6 --start-stride-minutes 60 --seconds 300 --workers 4 --neighborhood-size 24 --pattern-limit 80 --iterations 30 --local-seconds 12 --output outputs_v9 2>&1 | tee solver_v9.log
python visualize.py outputs_v9
open outputs_v9/planning_interactive.html
```

`--workers 4` is solver CPU threads, **not** maintenance headcount. The original three SAP workbooks are not redistributed in this archive. Place exactly one each of `ORDRE DE TRAVAIL*.xlsx`, `OPERATION*.xlsx`, `Postes de travail*.xlsx` in `data/`. The parser reads their first sheets and the known KS02 export column layout.

## Adopted rules and input mapping

* Monday–Friday 08:00–18:00, with no default reserve cutoff. Fixed calendar, nominal availability by default; holidays and absences are not inferred.
* Operation `Durée normale` (H) and unit (Q) are fixed execution hours, never divided by team size. The simultaneous team size is `Nombre` (G). Center workforce comes from `nbre de personne` (F) in work-center workbook. These SAP field interpretations require engineer confirmation. No fabricated team sizes or headcounts. Missing/zero/nonintegral fields and teams exceeding nominal capacity cause whole-OT exclusion and audit. `Travail` (N) with unit M is reconciled with duration × team size, but discrepancies are flagged, not automatically used to replace the agreed duration or team count.
* Slot-level workforce: sum of required workers + fixed workers <= available workers. Aggregate daily load is worker-slots × slot hours, hard cap 80% of effective person-hours including fixed commitments. Green 30–50% inclusive, orange >50–80%, under <30%. Reserve may be at any eligible time; an individual team can work all ten hours if the center aggregate cap permits.
* Distinct OTs may overlap on the same center **only on distinct four-part installation prefixes** and if the workforce and safety rules permit. Different centers may overlap on the same prefix. Same OT/center operations remain sequential and contiguous under quota rules. Teams are pooled, not individually named.
* Continuation priority (C2/C3): earlier worker-slot use and active **due** continuations can justify quota-related pauses; new starts cannot. A missing authorization or lack of instantaneous workers does not justify a discretionary pause. A due team resumes at the first eligible slot with quota for it, or the pattern is rejected. C8 retains the strict all-required-centers usable-clock rule, even when one center has completed its part.
* All-or-nothing OT selection, four-component prefix normalization, urgency/FIFO (SAP `Date de début planifiée` as ATPL reference), three-week horizon and completion look-ahead. P1 excluded. Durations rounded up to the slot grid; `pilot_input.csv` records both original and modeled values.
* `--availability file.csv` supplies actual authorized intervals by prefix, instead of `--synthetic-availability`. Missing prefixes are not authorized. `availability_example.csv` is an example, not actual permission.
* Optional `--calendar-exceptions calendar.csv`: `center,start,finish,kind,workers,installation_prefix`. UNAVAILABLE subtracts workers; FIXED reserves workers and counts toward the daily KPI. Blank workers means the entire nominal team. Specify prefix for fixed work if known; without it, installation conflicts with external commitments cannot be checked. Fixed work may not exceed available workforce or aggregate daily cap. Example file included.

## Implementation

`workforce.py`: V9 model, candidate generator, whole-OT pattern optimization and independent decoded-plan validator. `workforce_calendar.py`: headcount calendar. `pilot.py`: SAP preparation and exports. `hybrid.py`: weighted objective, greedy seed and rotating LNS neighborhoods. `scalable.py`: shared MILP/CP-SAT interface, including complete incumbent hints. `model.py`: records and legacy reference. `flexible.py`, `office_calendar.py`, legacy tests: retained V8 regression reference only. `visualize.py` + template: offline interactive Gantt with separate visual lanes for overlapping work, team sizes and person-hours.

Local optimization selects one complete pattern per OT or postpones it. Weighted instantaneous capacity, daily quota, same-center/prefix non-overlap, conditional cumulative quota constraints, known incompatibilities and installation union objective are included. The exact incumbent is retained in each neighborhood. A decoded candidate must pass independent validation before acceptance. The candidate domain is restricted by start stride and pattern limit; global optimality is not claimed. Objective weights are inherited experimental values, not industrially calibrated. Runtime is best-effort; building and validating may add overhead.

## Outputs

- `pilot_schedule.csv`: each row is a continuous execution segment; `hours` is execution duration, `required_workers` is fixed team size, `person_hours` = hours × workers.
- `daily_load.csv`: `capacity_hours`, `routine_cap_hours`, `load_hours`, `fixed_hours`, `reserve_hours` are **person-hours**; `routine_window_hours` alone is eligible clock time. Includes nominal headcount, utilization, zone and look-ahead marker.
- `pilot_input.csv`: input audit including team size, nominal headcount, original/modeled execution and person-hours, SAP workload reconciliation.
- `data_quality.csv`, `backlog_audit.csv`, `postponed.csv`: reasons and input exceptions. Not selected means a search/objective trade-off, not proof of impossibility.
- `pilot_summary.json`, `lns_trace.csv`, `hybrid_progress.json`: result metrics, progress and exact checkpoint patterns. Checkpoints are not a production replanning interface.
- `planning_interactive.html`: generated by `visualize.py`; offline, no network dependencies.

## Validation included

`validation_v9/` contains a full eligible-backlog **SciPy** experiment with synthetic installation availability, nominal workforce, 70-second budget, 3 LNS iterations, 8-second local time, 50 patterns per free OT. It is not a 300-second CP-SAT benchmark. Valid input: 453 OTs / 1252 operations (17 fewer than V8 due to team size > nominal center headcount). 31 valid operation records have mismatching or unavailable SAP Travail reconciliation. Greedy: 428 OTs; final: 425 OTs / 1166 operations / 1279.8 execution hours / 2851.6 person-hours. The objective improves from -7.27852176 to -7.38096278; OT count decreases because objective balances workload, priority and other terms. Zero reported hard violations, peak rate 80%. Actual utilization differs from V8 because the capacity denominator is now workforce-based.

28 V9 tests and 69 legacy tests pass on SciPy (97 total). Logs included. CP-SAT was not installed in the build environment; verify with the command above on your Mac before using that backend. The full output CSV has an additional independent cross-check log. Legacy tests:

```bash
python run_tests.py --backend scipy
python run_scalability_tests.py --backend scipy
python run_hybrid_tests.py --backend scipy
python run_office_tests.py --backend scipy
python run_flexible_tests.py --backend scipy
python run_workforce_tests.py --backend scipy
```

## Limitations / next validation

Real installation authorization, confirmed technical dependencies and safety incompatibilities, individual qualifications, SAP workforce/work semantics and objective weights need engineer validation. The model-level interfaces include locked patterns, required OTs, prior plan and explicit incompatibilities, but the SAP CLI does **not** yet implement production rolling-week freeze/recovery, dynamic rescheduling ingestion or actual-execution feedback. Current V9 supports initial planning only, not a production-approved calendar. Global/exhaustive search and fixed-reserve mode are not supported in V9 CLI. The fixed V8 code is present only for regression testing. The default calendar and illustrative examples do not infer holidays.
