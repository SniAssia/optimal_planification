# V9 — Event-driven installation replanning

This extension preserves the V9 mathematical rules and existing solver. It is a **restricted repair workflow**, not a new scheduling model or an unattended SAP integration. `replan.py` reads the previous exported plan, its validated OT backlog, a previous installation authorization input, the complete updated authorization list for specified future dates, and confirmed execution history. It compares availability slot by slot (first four hyphen-separated components), fixes unaffected assignments, and runs the existing Greedy + LNS + CP-SAT (or SciPy MILP) on affected/unlocked OTs and newly available eligible candidates. All candidate schedules are audited by the V9 validator. No plan is automatically published.

## 1. Run the included KS02 demonstration

From this project directory with the existing environment activated:

```bash
python replan.py \
  --previous outputs_v9 \
  --previous-synthetic \
  --updated-availability replan_examples/wednesday_availability.csv \
  --update-date 2026-12-23 \
  --as-of '2026-12-22 12:00' \
  --assume-executed-as-planned \
  --approve-exception \
  --backend cp-sat --seconds 120 \
  --output outputs_replan_01
python visualize.py outputs_replan_01
open outputs_replan_01/planning_interactive.html
```

Choose a **new output directory** on every run. The included original plan starts Monday 21 December 2026; the scenario is Tuesday 22 December at noon and the installation change affects Wednesday 23 December. The old plan uses synthetic availability. `replan_examples/wednesday_availability.csv` is the complete Wednesday list with `KS02-PH-SHUM-CONVHQ` removed. No other date is changed. This is not actual execution or actual installation authorization. The reference run `replan_demo/` used SciPy MILP with a 25-second budget; results can differ with CP-SAT and different limits. CP-SAT is the intended default but was not installed in the environment where this extension was tested.

## 2. Real inputs

Run `pilot.py` with `--availability previous.csv` for a real initial plan. Keep the original installation file and calendar exceptions. Replace the synthetic/demo flags above with:

```bash
--previous-availability previous.csv \
--actual-execution actual_execution.csv
```

Use `--calendar-exceptions original_calendar.csv` if the original run used one. The previous planning folder must contain `pilot_schedule.csv`, `pilot_input.csv`, `pilot_summary.json`, and `daily_load.csv` (for older exports without the start date). The actual execution CSV uses the schedule segment columns `ot,operation,center,installation_prefix,required_workers,start,finish` and must record every executed segment from the original horizon start up to (but not including) `--as-of`, using the same time grid. Clip a segment currently in progress at the as-of boundary. This version checks that actual execution matches the published past exactly; missing or divergent actual execution blocks repair rather than silently treating planned work as completed. The demo flag explicitly assumes exact execution and must not be used for live publication.

The new installation file uses `installation_prefix,start,finish`, with end-exclusive intervals and local calendar timestamps. **It is a complete replacement of authorizations on each `--update-date`, not an incremental list of changed installations.** Missing prefixes are unavailable on that date. Include all unchanged authorized installations for those dates. Use repeated `--update-date` flags for multiple dates. All other dates retain their old authorization. This command only accepts complete future dates during the original modeled calendar, and the event as-of must be within the published first week. No change to previous calendar dates or actual execution is permitted. The timestamp is the actual repair boundary; new work may begin from that point onward if otherwise feasible. The newly opened OTs come from the existing validated backlog, not fresh SAP arrivals.

## 3. Repair policy

* Detect 1→0 and 0→1, with exact slot-level differences. Identify affected operation assignments, and release the whole **unstarted** affected OT to preserve all-or-nothing selection and sequencing.
* Keep all started OTs and unaffected published assignments (including continuations) locked. Unaffected provisional work is also retained in this conservative repair, unless it belongs to the authorized candidate set. Existing scope/priority weights are retained; no changes to the hard 80% cap, team sizes, SAP priority/FIFO, office hours, compatibility, or flexible quota rules.
* Newly available eligible OTs can enter the current week as an explicitly approved exception. Reconsider affected and newly feasible OTs, respecting the whole remaining horizon. Reuse the previous feasible retained plan, generate a Greedy repair seed, then optimize permitted neighborhoods. No global optimality or guaranteed insertion is claimed. The objective can select a later date or postpone an OT.
* A closure affecting an already-started OT or a retained plan that loses its necessary quota-supported continuation causes `recovery_required.json` and no replacement schedule. An engineer-approved residual recovery/wider repair interface is still needed; it is not safe to reset an ongoing OT. Actual deviations and week rollover are likewise not automated in this version.
* For a subsequent event in the same published week, use the last **engineer-approved** output folder as `--previous` and its `installation_availability.csv` as `--previous-availability`, not `--previous-synthetic`. Obtain fresh actual execution through the new as-of time. Preserve the same calendar exception file.

## 4. Output and validation

`availability_changes.csv`: exact transitions by prefix and interval. `replan_changes.csv`: moved, added or postponed OTs and old/new dates. `pilot_schedule.csv`: revised segments, compatible with the existing Gantt. `daily_load.csv`: recomputed person-hour capacity, reserve, load, and zones. `postponed.csv`: unselected and original data exclusions. `pilot_summary.json`: validation results, scope, objective and approval status. `installation_availability.csv`: effective snapshot. A successful output remains `DRAFT_REQUIRES_ENGINEER_VALIDATION`. Failed runs contain `recovery_required.json` and no usable schedule export. The original folder is not overwritten.

Run regression tests:

```bash
python run_replan_tests.py --backend cp-sat
python run_workforce_tests.py --backend cp-sat
```

SciPy tests actually run: core transition, protected history/ongoing and unaffected work, mandatory interruption block, and 28/28 existing workforce tests. The KS02 reference repair preserved 428 selected OTs, moved OT 4002289568 from Tuesday 17:00–Wednesday 13:00 to Tuesday 12:00–18:00 (execution segments as exported), with 0 hard violations and 80% maximum daily load. The prior run was synthetic and actual execution simulated. See logs in `replan_examples/`. No automatic monitoring, SAP writeback, rolling-week rollover, new-arrival ingestion, or reconciliation of divergent actuals is claimed.
