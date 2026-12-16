# Maintenance V9 — Integration Guide

**Scope:** KS02 maintenance planning and event-driven installation replanning  
**Audience:** software engineers, SAP integration teams and maintenance engineers  
**Interface:** Python command-line programs, XLSX/CSV input, CSV/JSON output

This guide describes the actual file contract of `maintenance_v9_workforce` (V9 with `replan.py`). It complements the mathematical formulation and existing developer README. It does not introduce a new API or change the scheduling engine.

## 1. Integration overview

```mermaid
flowchart TD
    A[SAP: work orders, operations, work centers] --> P[pilot.py]
    B[Installation authorizations] --> P
    C[Optional workforce calendar] --> P
    P --> S[Initial schedule + validated backlog + daily load]
    S --> V[Engineer review and publication]
    V --> R[replan.py]
    U[Complete updated daily authorizations] --> R
    H[Confirmed execution history + event timestamp] --> R
    R -->|Valid repair| D[Draft revised schedule + change report]
    R -->|Conflict| E[Blocked / recovery report]
    D --> V
    E --> F[Engineer recovery decision]
```

The initial engine uses Greedy construction, Large Neighborhood Search (LNS) and CP-SAT (or SciPy MILP) to select complete work orders (OTs) and allocate their operations. The regular planning horizon is 21 calendar days; the additional modeled calendar (49 days total by default) allows necessary continuations. Replanning repairs a restricted subset of the previous plan. An external application must orchestrate file preparation, CLI execution, version storage, review, and SAP writeback if required. There is no built-in REST API, database connector, event listener or automatic publication.

### 1.1 Input/output contract at a glance

| Workflow | Required inputs | Optional inputs | Main outputs |
|---|---|---|---|
| Initial planning | 3 SAP XLSX workbooks, installation authorization CSV, start date | Workforce exception CSV, solver settings | `pilot_schedule.csv`, `daily_load.csv`, `pilot_summary.json`, `pilot_input.csv`, exclusion reports |
| Installation replanning | Previous approved output folder, previous effective availability CSV, updated availability CSV, update date(s), event timestamp, actual execution CSV, exception authorization | Same previous workforce exception CSV (mandatory if originally used), solver settings | Revised schedule, daily load, change reports, effective availability snapshot, draft status |
| Recovery conflict | Same replanning inputs, but incompatible with mandatory history/continuation | — | `recovery_required.json` for errors caught after output directory creation; no usable replacement plan |

Synthetic availability and assumed execution history are demonstration alternatives only.

## 2. Installation and execution environment

From the project root (where `pilot.py` and `replan.py` are located):

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-ortools.txt
python -c "from ortools.sat.python import cp_model; print('CP-SAT ready')"
```

Use a Python 3 environment compatible with the supplied dependency requirements (`numpy>=1.26`, `scipy>=1.11`, `ortools>=9.10,<10`). The CP-SAT dependency is installed in addition to the shared NumPy/SciPy requirements. Use `--backend scipy` only if that alternative has been validated for the intended environment. `--workers` specifies solver CPU threads, not maintenance employees.

Suggested integration directory structure (example paths, not hard-coded requirements):

```text
maintenance_v9_workforce/
  pilot.py
  replan.py
  visualize.py
  requirements-ortools.txt
  ... existing engine modules ...
  integration_inputs/
    sap/
      ORDRE DE TRAVAIL KS02.xlsx
      OPERATION KS02.xlsx
      Postes de travail KS02.xlsx
    availability_initial.csv
    calendar_initial.csv
    availability_update_2026-12-23.csv
    actual_execution.csv
  integration_runs/
    plan_001/
    plan_002/
```

## 3. Initial planning inputs

### 3.1 SAP workbooks — mandatory

Place **exactly one** workbook matching each pattern in a single input directory:

- `ORDRE DE TRAVAIL*.xlsx`
- `OPERATION*.xlsx`
- `Postes de travail*.xlsx`

The reader accesses `xl/worksheets/sheet1.xml` in each XLSX and skips row 1. It uses **fixed Excel column letters**, not header lookup. Preserve the native export layout, including unused intervening columns. CSV, XLS, reordered columns, or a differently positioned sheet are not supported directly. If the source is a database or API, an adapter must generate these three XLSX files. Store identifiers as text, preserve leading zeros, use exact matching work-center codes, and supply materialized values rather than relying on formula recalculation. Avoid duplicate OT IDs or center codes (the parser builds dictionaries and can overwrite duplicate records).

#### A. `ORDRE DE TRAVAIL*.xlsx` — one row per work order

| Excel column | SAP header | Type / example | Usage |
|---|---|---|---|
| B | Statut utilisateur | Text: `ATPL ATEI` | Must contain the token `ATPL` and not `SOPL` |
| D | Ordre | Text: `4000000001` | Unique OT key; joins to operations column A |
| E | Type de travail | Text: `100` | `120` excluded |
| F | Statut système | Text: `LANC` | Must begin with `LANC` |
| I | Date de début planifiée | Excel date or ISO `2026-12-21` | ATPL reference for age and earliest release |
| L | Créé le | Excel date | Read by extractor, not used as a fallback by V9 CLI |
| O | Poste technique | Text | Read by extractor; operation location actually drives scheduling |

The other native columns may remain in place. Missing/invalid planned start dates cause exclusion; the implemented CLI does not fall back to creation date. An OT with `ATPL` and `SOPL` is excluded by the parser.

#### B. `OPERATION*.xlsx` — one row per OT operation

| Excel column | SAP header | Type / example | Usage |
|---|---|---|---|
| A | Ordre | Text: `4000000001` | Foreign key to work orders D |
| C | Poste technique | Text: `KS02-SA-FSEC-FSECH7-M01` | Full technical location; prefix determines authorization |
| D | Poste de travail | Text: `M-UB-ME` | Foreign key to work centers A |
| E | Priorité | `2`, `3` or `4` | Routine planning; use one priority for remaining operations of an OT |
| G | Nombre | Positive integer: `3` | Simultaneous workers required |
| H | Durée normale | Positive number: `4` | Execution hours, not person-hours |
| I | Opération | Numeric identifier stored as text: `0010` | Sequence and operation identity within OT |
| K | Statut système | Text: `LANC` | Operations containing status token `CONF` treated as completed |
| M | Unité de charge | `H` or `HRE` | Unit for SAP workload reconciliation |
| N | Travail | Number: `12` | Audit against duration × team size |
| Q | U. durée normale | `H` or `HRE` | Required duration unit |

All operation records associated with an eligible OT must have priorities in 2–4, including records later filtered out as completed. Remaining operations must share one priority; duplicate numeric operation identifiers (e.g. `0010` and `10`) are invalid. The engine sorts operations by numeric sequence. An invalid remaining operation can exclude its entire OT; an OT is selected as a complete remaining-work bundle.

**Duration vs. workload:** an operation requiring 3 workers for 4 hours occupies those 3 workers simultaneously for 4 execution hours, consuming 12 person-hours. Duration is **not** divided by team size. Duration is rounded upward to the configured slot grid; original and modeled values appear in `pilot_input.csv`. SAP `Travail` mismatch or missing workload is flagged, not substituted for the duration/team values. Engineer confirmation of SAP semantics is required.

#### C. `Postes de travail*.xlsx` — one row per work center

| Excel column | SAP header | Type / example | Usage |
|---|---|---|---|
| A | code Poste travail | Text: `M-UB-ME` | Unique work-center key |
| D | heuredébut travail | Excel time fraction | Original shift, audit only |
| E | heure fin travail | Excel time fraction | Original shift, audit only |
| F | nbre de personne | Positive integer: `8` | Nominal simultaneous headcount |

A team cannot require more workers than its center's nominal headcount. The standard calendar is Monday–Friday, 08:00–18:00; SAP shifts are not used to determine eligible hours. Only centers represented by valid operations enter the modeled calendar.

### 3.2 Installation authorization — mandatory for real operation

**Filename:** arbitrary, e.g. `availability_initial.csv`. Pass with `--availability`.

```csv
installation_prefix,start,finish
KS02-SA-FSEC-FSECH7,2026-12-21 00:00,2027-02-08 00:00
KS02-SA-FSEC-FSECH8,2026-12-21 08:00,2026-12-21 18:00
KS02-SA-FSEC-FSECH8,2026-12-22 08:00,2026-12-22 18:00
```

| Field | Type | Meaning |
|---|---|---|
| `installation_prefix` | String | First four nonempty hyphen-separated components of SAP technical location |
| `start` | Local datetime | First authorized instant (inclusive) |
| `finish` | Local datetime | End of authorization (exclusive), greater than start |

This is a **positive authorization list**: a prefix or time not listed is unavailable. There is no `available` Boolean column. Multiple intervals per prefix are allowed and unioned. Full technical location strings are normalized to the first four components (trimmed, uppercase). `KS02-SA-FSEC-FSECH7-M01` maps to `KS02-SA-FSEC-FSECH7`, not FSECH8. The engine intersects authorizations with its workforce calendar and horizon; authorizing a weekend does not make it a working day. Intervals are rounded inward to whole slots and clipped to the modeled horizon. Supply authorization for look-ahead work as well as the first three weeks. The example above is illustrative, not confirmed installation availability.

### 3.3 Workforce exceptions — optional

**Filename:** e.g. `calendar_initial.csv`. Pass with `--calendar-exceptions`.

```csv
center,start,finish,kind,workers,installation_prefix
M-UB-ME,2026-12-22 08:00,2026-12-22 10:00,UNAVAILABLE,2,
M-UB-ME,2026-12-23 12:00,2026-12-23 13:00,FIXED,2,KS02-SA-FSEC-FSECH7
M-UB-ME,2026-12-25 08:00,2026-12-25 18:00,UNAVAILABLE,,
```

| Field | Meaning |
|---|---|
| `center` | Exact code of a modeled work center |
| `start`, `finish` | Grid-aligned, end-exclusive interval within horizon and nominal office hours |
| `kind` | `UNAVAILABLE` subtracts workers; `FIXED` reserves workers for external work |
| `workers` | Positive integer; blank means entire nominal headcount |
| `installation_prefix` | Optional for fixed work; provide when known to check same-center/prefix conflict |

Absences reduce effective capacity. Fixed commitments consume available workforce and count against daily load and the 80% cap. Overlapping reductions cannot exceed headcount; fixed work cannot exceed remaining workforce or the daily quota. Split multi-day exceptions into valid working intervals. Without this file, nominal headcount is assumed throughout every weekday office window; public holidays, breaks and absences are not inferred. Unknown or unused centers in this file are rejected.

### 3.4 Date, time and file conventions

| Item | Convention |
|---|---|
| CSV | UTF-8, comma separated, header row, decimal point, empty cell for missing optional value; no thousands separators |
| Dates | `YYYY-MM-DD` |
| Datetimes | `YYYY-MM-DD HH:MM` (local plant time, no UTC suffix or offsets); use a common timezone externally |
| Intervals | `[start, finish)`; adjacent segments do not overlap |
| Planning start | Monday at midnight recommended and required for subsequent replanning |
| Slot grid | 6 minutes default; must divide 1440, 480 and 1080 minutes exactly |
| Start stride | 60 minutes default; must be a positive multiple of the slot length, at least one slot |
| Quantities | Decimal execution hours / person-hours; integer worker count; IDs are strings |

The engine does not implement timezone conversion or DST policy; the integrator must keep all timestamps consistent.

## 4. Generate initial planning

First validate the SAP data without optimization (does not validate the availability/calendar against a generated schedule):

```bash
python pilot.py integration_inputs/sap \
  --availability integration_inputs/availability_initial.csv \
  --start 2026-12-21 --preprocess-only \
  --output integration_runs/input_audit
```

Run the full engine with real authorizations:

```bash
python pilot.py integration_inputs/sap \
  --availability integration_inputs/availability_initial.csv \
  --calendar-exceptions integration_inputs/calendar_initial.csv \
  --start 2026-12-21 --days 49 \
  --backend cp-sat --method hybrid \
  --slot-minutes 6 --start-stride-minutes 60 \
  --seconds 600 --workers 4 \
  --neighborhood-size 24 --pattern-limit 80 \
  --iterations 100 --local-seconds 20 \
  --output integration_runs/plan_001
```

Omit `--calendar-exceptions` if not supplied. Do not use `--limit` or `--ots` for full-backlog planning. Use `--synthetic-availability` **instead of** `--availability` only for tests. The solver time budget is best effort (preprocessing, model building and validation add time). The start stride and pattern limit restrict the search space; no global optimum is guaranteed.

### Scheduling rules implemented

- Routine P2–P4 urgency and FIFO (80% urgency + 20% normalized backlog age); P1 excluded. No separate guaranteed P2 completion deadline in the current CLI.
- All remaining operations of a selected OT, same-center sequence, continuation across days, parallel teams subject to workforce and installation constraints.
- Daily load limit: 80% of effective aggregate person-hours, including fixed work. Preferred green band: 30–50%; orange: above 50% through 80%; underload below 30%.
- Technical location authorization for every active slot. Same-center operations cannot overlap on the same installation prefix; different centers may overlap absent additional restrictions. Technical dependencies and explicit safety incompatibilities exist at model level but are not exposed as a full SAP CLI input contract. The integrator must not assume arbitrary site-specific safety rules are enforced.

## 5. Initial and revised planning outputs

### 5.1 `pilot_schedule.csv` — primary schedule interface

**Granularity:** one row per continuous execution segment of an operation. An operation may contain several rows (e.g. continuation on another day). Composite segment key: `(ot, operation, segment)` within one plan version. Operation key: `(ot, operation)`.

```csv
ot,operation,center,full_location,installation_prefix,segment,start,finish,hours,required_workers,person_hours,period
4000000001,0010,M-UB-ME,KS02-SA-FSEC-FSECH7-M01,KS02-SA-FSEC-FSECH7,1,2026-12-21 08:00,2026-12-21 18:00,10.0,3,30.0,3-week
4000000001,0010,M-UB-ME,KS02-SA-FSEC-FSECH7-M01,KS02-SA-FSEC-FSECH7,2,2026-12-22 08:00,2026-12-22 10:00,2.0,3,6.0,3-week
```

| Field | Type | Meaning |
|---|---|---|
| `ot`, `operation` | String | Original SAP identifiers |
| `center` | String | Assigned work-center pool (not named employees) |
| `full_location`, `installation_prefix` | String | Original equipment and normalized authorization key |
| `segment` | Integer | Segment sequence, beginning at 1 for each operation |
| `start`, `finish` | Datetime | Segment boundaries |
| `hours` | Decimal | Segment execution duration |
| `required_workers` | Integer | Simultaneous required workers |
| `person_hours` | Decimal | `hours × required_workers` |
| `period` | Enum | `3-week` or `look-ahead` |

Example operation: 12 execution hours, 36 person-hours. Sum segment durations for operation workload; use minimum start and maximum finish for its envelope. Do not treat overnight gaps as work. To display an OT, group all its operations; use minimum start and maximum finish. Do not sum durations to derive elapsed OT span when teams run in parallel. Retain `look-ahead` rows as capacity reservations, not new routine OT starts outside the regular horizon. Segment numbers are not stable across revisions; use plan version + OT/operation and compare actual slot coverage.

### 5.2 `daily_load.csv` — capacity/KPI interface

**Granularity:** work center × calendar date, including look-ahead and zero-capacity days.

```csv
center,date,capacity_hours,routine_cap_hours,routine_window_hours,nominal_headcount,capacity_unit,reserve_hours,fixed_hours,load_hours,load_rate,zone,period
M-UB-ME,2026-12-21,80.0,64.0,10.0,8,person-hours,50.0,0.0,30.0,0.375,GREEN,3-week
```

| Field | Type / meaning |
|---|---|
| `center`, `date` | String keys |
| `capacity_hours` | Effective available person-hours after absences |
| `routine_cap_hours` | 80% effective capacity, rounded down to whole worker-slots; includes fixed work |
| `routine_window_hours` | Eligible clock hours, not person-hours |
| `nominal_headcount` | Integer nominal workers |
| `capacity_unit` | `person-hours` |
| `reserve_hours` | Actual unused effective capacity = capacity minus total load |
| `fixed_hours` | External fixed workload in person-hours, included in load |
| `load_hours` | Total planned plus fixed person-hours |
| `load_rate` | Fraction (0.375 = 37.5%); blank when capacity is zero |
| `zone` | `UNDER`, `GREEN`, `ORANGE`, `NO_CAPACITY`; `FORBIDDEN` indicates an invalid load |
| `period` | `3-week` or `look-ahead` |

`load_rate = load_hours / capacity_hours`. Reserve is flexible, not a fixed daily time window. Aggregate rates across centers or dates using sums of loads / sums of capacities, not an unweighted mean unless that is the desired KPI.

### 5.3 `pilot_summary.json` — machine-readable run metadata

Read this file to decide whether schedule generation succeeded. Initial summary includes input counts, solver status, validation, objective, workload metrics, headcounts and solver configuration. Revised summaries are intentionally different: they retain configuration and repair metrics but do not necessarily include initial preprocessing counters, `hours`, `person_hours`, or zone counts. Treat fields not relevant to a workflow as optional.

| Field | Type / usage |
|---|---|
| `schedule_generated` | Boolean; require `true` for an importable schedule |
| `planning_start`, `planning_days`, `calendar_days` | String, integers; regular and extended horizon |
| `slot_minutes`, `start_stride_minutes` | Integers |
| `backend`, `synthetic_availability`, `initial_planning_only` | Backend string and Boolean provenance |
| `headcounts`, `weights` | Objects keyed by center or objective component |
| `selected_ots`, `operations` | Counts of selected OTs and distinct operations, not CSV rows |
| `hard_violations`, `max_daily_rate` | Require 0 violations and rate ≤ 0.8 (when capacity exists) |
| `solver_message`, `objective`, `model_stats`, `global_optimality_proven` | Initial solver diagnostics; objective uses minimization convention |
| `approval_status`, `as_of`, `history_assumed`, `changes` | Replanning-only approval, time, provenance, change counts |

`HYBRID_FEASIBLE` is a valid feasible result, not an optimality certificate. Do not compare raw initial and revised objective values as equivalent business scores; stability terms differ.

### 5.4 Audit and supporting outputs

| File | Purpose / schema |
|---|---|
| `pilot_input.csv` | Validated operation-level backlog (including unselected eligible OTs); required for future repair. Header below. |
| `backlog_audit.csv` | `ot,remaining_operations,status,reason`; valid input and excluded requested OTs |
| `data_quality.csv` | `ot,operation,center,raw_required_workers,nominal_headcount,raw_duration,issues`; operation-level input errors |
| `postponed.csv` | `ot,reason,category`; exclusions and non-selected OTs |
| `lns_trace.csv` | Iteration, strategy, candidate/accepted objective, solver status, neighborhood size and timing (initial run when trace exists) |
| `hybrid_progress.json` | Initial-run checkpoint with exact slot patterns; diagnostic, not the published plan contract |
| `installation_availability.csv` | Initial real authorization copy or complete effective revised snapshot; not necessarily emitted for synthetic initial run |
| `calendar_exceptions.csv` | Copy of supplied original calendar in initial real/simulated run; preserve separately for all repairs |
| `planning_interactive.html` | Optional offline Gantt and workload dashboard, generated separately |

Exact `pilot_input.csv` header (generated by the engine, not an alternative initial input format):

```csv
ot,operation,work_center,full_location,installation_prefix,duration_hours,modeled_hours,required_workers,nominal_headcount,original_person_hours,modeled_person_hours,sap_work,sap_work_unit,sap_work_matches_duration_times_team,priority,atpl_reference,age_days,global_priority,user_status,nominal_shift,sap_original_shift
```

`postponed.csv` categories include `DATA_QUALITY`, `NOT_ELIGIBLE`, `NO_REMAINING`, `NOT_IN_SAMPLE`, `NO_CHAIN_START` and `NOT_SELECTED` (depending on workflow). `NOT_SELECTED` is not proof of mathematical infeasibility. The backlog audit is scoped to requested status/type candidates, not every row from SAP. Keep the complete output folder, not just the schedule.

Generate the dashboard after successful export:

```bash
python visualize.py integration_runs/plan_001
# macOS only:
open integration_runs/plan_001/planning_interactive.html
```

## 6. Dynamic replanning inputs and execution

Use `replan.py` after an installation availability event. The current repair CLI applies within the first published week of the original Monday-based horizon. It handles installation changes, not new SAP work orders or a changed workforce calendar.

### 6.1 Previous planning and authorization

Provide the last engineer-approved plan directory (`--previous`) containing `pilot_schedule.csv`, `pilot_input.csv`, `pilot_summary.json`, and preferably `daily_load.csv` and all original audit files. `daily_load.csv` is needed as a date fallback for older exports. Supply the exact previous effective authorization CSV via `--previous-availability`. If the previous plan used workforce exceptions, supply the **same** original calendar file with `--calendar-exceptions` (the code does not verify a file checksum; the caller must preserve it).

For a first synthetic demo only, use `--previous-synthetic` instead. For every subsequent event, use the effective snapshot saved by the last approved repair, even if the original plan was synthetic.

### 6.2 Updated installation authorization — complete day replacement

Example: the engineer learns on 22 December at 12:00 that FSECH7 will be unavailable on 23 December, while FSECH8 remains authorized. Assume for this illustrative scenario these are the only two previously authorized prefixes.

`availability_update_2026-12-23.csv`:

```csv
installation_prefix,start,finish
KS02-SA-FSEC-FSECH8,2026-12-23 00:00,2026-12-24 00:00
```

The format is identical to initial availability, but semantics differ: this file replaces **all** authorization intervals on the specified update date(s). Include every still-authorized prefix and interval for those days, even unchanged ones. Omit FSECH7 to close it; add a previously unavailable prefix to open it. A header-only file closes all prefixes on the update dates. All other dates keep previous authorization. Use repeated `--update-date` flags for multiple dates. The supplied intervals must cover only declared update dates (after horizon clipping/slot rounding). Dates must be whole future days within the modeled horizon; the start of each updated day cannot precede the event timestamp. Same-day updates after midnight are not supported by this CLI.

### 6.3 Actual execution feedback — mandatory for live repair

`actual_execution.csv` must represent all executed operation slots from the original planning start up to, but not including, `--as-of`. Use the following columns (same identifiers and team size as the plan):

```csv
ot,operation,center,installation_prefix,required_workers,start,finish
4000000001,0010,M-UB-ME,KS02-SA-FSEC-FSECH7,3,2026-12-21 08:00,2026-12-21 18:00
4000000001,0010,M-UB-ME,KS02-SA-FSEC-FSECH7,3,2026-12-22 08:00,2026-12-22 10:00
```

This example corresponds to the two schedule segments shown above and a boundary of 22 December at 12:00; in a real run include every other executed operation too. Clip ongoing execution at the event timestamp, not the planned finish. If nothing has executed, send a header-only CSV. Do not include future slots, overlapping duplicate segments for the same operation, unknown IDs, changed centers/team sizes or inconsistent installation codes. Actual intervals and event timestamp must align with the original slot grid.

V9 compares actual execution with the published past at slot level. It does **not** reconcile divergent actuals (early finishes, delays, unexpected work or partial execution different from the plan); those trigger a blocked recovery report. `--assume-executed-as-planned` is a mutually exclusive demonstration flag, never a substitute for live feedback.

### 6.4 Execute repair

```bash
python replan.py \
  --previous integration_runs/plan_001 \
  --previous-availability integration_runs/plan_001/installation_availability.csv \
  --calendar-exceptions integration_inputs/calendar_initial.csv \
  --updated-availability integration_inputs/availability_update_2026-12-23.csv \
  --update-date 2026-12-23 \
  --as-of '2026-12-22 12:00' \
  --actual-execution integration_inputs/actual_execution.csv \
  --approve-exception \
  --backend cp-sat --seconds 300 --workers 4 \
  --output integration_runs/plan_002
```

Omit the calendar flag only if no original calendar exceptions were supplied. The output folder must **not already exist**. `--approve-exception` permits proposing a modification to the frozen first week; it does not approve or publish the resulting schedule. The caller must establish engineer authorization before passing the flag. `--as-of` must lie within the original first week.

The repair fixes started OTs and unaffected published commitments, releases affected unstarted OTs, and considers eligible work from the saved backlog associated with newly available installations. Unaffected provisional assignments remain fixed except those in the authorized candidate scope. The engine may move, add or postpone eligible OTs; insertion and earliest possible completion are not guaranteed. A closure affecting a started OT blocks repair. The original output folder is not overwritten.

## 7. Replanning-specific outputs

### 7.1 `availability_changes.csv`

```csv
installation_prefix,change,start,finish,slots
KS02-SA-FSEC-FSECH7,1->0,2026-12-23 00:00,2026-12-24 00:00,240
```

`1->0` denotes lost authorization; `0->1` denotes new authorization. `slots` counts authorization slots, including nonworking time if present in the availability input, not necessarily lost productive hours. Example assumes six-minute slots and an all-day previous authorization.

### 7.2 `replan_changes.csv`

```csv
ot,action,affected_by_closure,newly_available_candidate,old_start,new_start,old_finish,new_finish,in_current_week
4000000002,MOVED,True,False,2026-12-23 08:00,2026-12-24 08:00,2026-12-23 11:00,2026-12-24 11:00,True
```

| Field | Meaning |
|---|---|
| `ot` | Work order ID |
| `action` | `MOVED`: selected before and after with changed slots; `ADDED`: newly selected; `POSTPONED`: previously selected, no longer selected |
| `affected_by_closure` | Boolean: original assignment intersects removed authorization |
| `newly_available_candidate` | Boolean: OT associated with newly authorized eligible slots (does not guarantee selection) |
| `old_start`, `old_finish` | Original OT envelope; blank for added OTs |
| `new_start`, `new_finish` | New OT envelope; blank for postponed OTs |
| `in_current_week` | Boolean: revised OT starts in first published week; false for postponed OTs |

Unchanged OTs are omitted. `MOVED` may include internal execution changes without changed envelope dates. To integrate, import the complete revised `pilot_schedule.csv` as a new plan version rather than applying only OT envelope changes. Keep the `installation_availability.csv` snapshot for the next repair. `pilot_summary.json` includes affected, started, protected, fixed and movable OT lists, and reports `DRAFT_REQUIRES_ENGINEER_VALIDATION` on successful repair.

### 7.3 `recovery_required.json` — blocking condition

Example (illustrative message):

```json
{
  "schedule_generated": false,
  "error": "Installation closure conflicts with mandatory already-started OTs: 4000000001; engineer-approved recovery required. No replacement schedule published.",
  "approval_status": "BLOCKED"
}
```

The repair CLI emits this report for exceptions caught inside its processing block and removes key revised schedule exports. Failures before that block (e.g. missing approval, existing output directory, invalid CLI arguments) can return a nonzero exit status **without** the report. Never assume a missing recovery report implies success. Retain the last approved plan as historical record, flag the conflict, and escalate to a maintenance engineer; do not automatically execute affected future assignments. Automatic residual recovery is not implemented.

## 8. Host-system integration and acceptance gates

Suggested external orchestration (illustrative pseudocode, not a built-in API):

```text
1. Export immutable SAP and availability snapshots; validate schema and IDs.
2. Create a unique run ID and output path; run pilot.py or replan.py as a subprocess.
3. Capture exit status, stdout/stderr, and input/configuration provenance.
4. Reject nonzero exit status, missing summary, or schedule_generated != true.
5. Require pilot_schedule.csv and daily_load.csv with expected schemas.
6. Require hard_violations == 0 and max_daily_rate <= 0.8.
7. For real operation, reject synthetic initial provenance or assumed history
   unless explicitly operating in a test environment.
8. Validate references, durations, capacity, past-slot preservation and safety policy.
9. Present results and changes for engineer approval; record approval externally.
10. Atomically publish the approved version; retain prior versions and snapshots.
```

For an empty or preprocessing-only run, the summary may lack `schedule_generated`; treat it as not publishable. Exit status alone is insufficient. Avoid reusing initial output directories (initial CLI clears certain generated files but not all possible stale artifacts). Do not store input files inside the output folder. Use fresh output paths, archive logs, and never publish partial files while a process is running. The integration layer should own approval state, concurrent-event ordering, user access control and audit trail. Do not retry a blocked event as a new initial plan to bypass history protection.

## 9. Validation evidence and limitations

The user-reported full CP-SAT deep validation on the KS02 SAP backlog passed **18/18 test groups**. Initial generation selected 429 of 453 valid OTs, covering 1,174 operations. A tested single-OT installation closure repair preserved the selected OT and operation counts, moved one OT, and reported zero hard violations and 80% maximum daily load; initial generation took 655.90 s and the repair 60.04 s. These are test results with synthetic initial authorization and nominal workforce, not production SLAs. There were 177 data-quality exclusions and 31 SAP workload reconciliation mismatches. The repair test used generated execution feedback, not live SAP history.

Regression commands:

```bash
python run_workforce_tests.py --backend cp-sat
python run_replan_tests.py --backend cp-sat
# If the separately supplied deep_validation_v9.py has been added:
python deep_validation_v9.py --backend cp-sat --seconds 600 \
  --repair-seconds 300 --fixture-seconds 30 --output deep_validation_run
```

Before live deployment, validate real installation authorizations, SAP field meanings, absences, fixed commitments, operation sequences, priority deadlines, qualifications, safety incompatibilities and engineer-calibrated weights. The following remain outside the current CLI: automatic weekly rollover, new SAP arrivals during repair, dynamic workforce-change repair, reconciliation of actual deviations, automated resolution of interrupted mandatory operations, named-worker assignment, direct SAP writeback and global optimality guarantees. Test multi-installation disruptions at realistic scale before defining operational performance commitments.

## 10. Source of this contract

Based on the supplied `maintenance_v9_workforce(2).zip`: `read_sap.py`, `pilot.py`, `replan.py`, `workforce_calendar.py`, `office_calendar.py`, `model.py`, `visualize.py`, the bundled `README.md`, `REPLANNING.md`, native SAP workbook headers and generated CSV headers. Validation evidence comes from the provided CP-SAT deep-validation logs and initial/revised summaries. All example OT IDs, intervals and small CSV excerpts in this guide are illustrative and are not a complete runnable SAP dataset. No engine changes are required to use this documentation.
