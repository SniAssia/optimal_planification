# KS02 — V6 scalable scheduling (operation-level formulation)

## Start on your Mac

Keep the original `maintenance_v6` folder and its `data/` and `.venv/`. From that folder, with the ZIP downloaded to Downloads:

```bash
source .venv/bin/activate
unzip -o ~/Downloads/KS02_V6_scalable.zip -d .
cd maintenance_v6_scalable
python run_tests.py --backend cp-sat
python run_scalability_tests.py --backend cp-sat
python pilot.py ../data --synthetic-availability --backend cp-sat --seconds 300 --workers 4 --output outputs_full --log
```

If your environment is not already installed, `python -m pip install -r requirements-ortools.txt`. Do not move or copy an existing virtual environment. Alternatively create your own `.venv` inside this project.

**The default is the complete eligible backlog, not the old four-OT sample.** The three original workbooks are not bundled. Put them in `../data` (relative to this directory), or pass their directory explicitly. There must be one workbook per recognized filename pattern. The source Excel reader uses the original KS02 workbook's first worksheet and fixed column positions.

### Separate data audit and model construction

```bash
python pilot.py ../data --synthetic-availability --preprocess-only --output outputs_audit
python pilot.py ../data --synthetic-availability --backend cp-sat --build-only --output outputs_build --log
```

`--preprocess-only` does not invoke a solver; `--build-only` constructs constraints but does not solve. `--seconds` limits the solver search, not Excel parsing/model construction. On limited RAM, use `--workers 2`; if necessary use an explicitly coarser independent start grid or a priority-ranked `--limit 50` for diagnosis. No manual list is required. The `--ots` option remains available only for debugging explicit subsets.

### Real availability input

```bash
python pilot.py ../data --availability availability_example.csv --backend cp-sat --seconds 300 --output outputs_authorized --log
```

**Replace the example CSV with actual engineer-provided authorization.** The bundled example authorizes only two prefixes and is deliberately not a complete KS02 availability calendar. Missing prefix/interval means unavailable. The CSV columns are `installation_prefix,start,finish`, each interval half-open. Availability must include look-ahead days. `--synthetic-availability` grants simulated authorization to all prefixes, never actual safety authorization. `--start` defaults to 2026-12-21, `--days` to 49 (21 visible days plus 28 look-ahead), `--slot-minutes` to 6 and `--start-stride-minutes` to 60. For a complete 6-minute start grid set `--start-stride-minutes 6`; for minute precision use `--slot-minutes 1 --start-stride-minutes 1`. These finer grids can substantially increase the size of the model and have not been benchmarked at full backlog scale. Durations are rounded up to slots, shift bounds and the hard cap are rounded inward/down. Nominal Mon–Fri calendars are assumptions, not verified actual availability. The 23:59 shift end is kept and rounded inward, not extended silently to midnight.

### Outputs

- `pilot_input.csv`: all remaining operation records of data-valid OTs, priorities and FIFO.
- `backlog_audit.csv`: every requested OT and whether it is valid, outside eligibility or blocked by data quality.
- `data_quality.csv`: specific affected operation records and detected issues.
- `pilot_schedule.csv`: each daily execution segment, full technical location and four-component prefix.
- `daily_load.csv`: capacity, capped routine capacity, scheduled hours, rate and color zone per center/day.
- `postponed.csv`: distinguish ineligible, data-quality blocked, no candidate starts, and valid but not selected. A general not-selected reason is not a proof of individual infeasibility.
- `pilot_summary.json`: solver status, model sizes, input counts, schedule source, gap, independent validation, hours, loads, and OT dates.

`OPTIMAL` and `FEASIBLE` describe actual solver incumbents. `schedule_source=SOLVER` means the exported plan is a solver solution. If search returns no incumbent before its limit, the code may export `schedule_source=GREEDY_VALIDATED_FALLBACK`. This is a constructive feasible schedule, not an optimized solution; its optimality gap is unknown. The greedy seed only considers single-center contiguous chains and leaves multi-chain OTs for the exact solver. It is a hint, never a restriction on the optimization model. No heuristic fallback for mandatory/locked/prior/incompatibility cases. If no solver incumbent or valid fallback exists, `schedule_generated=false`, and no schedule is exported. A failed run cannot retain old generated schedule files in the same output directory.

## Mathematical representation

- `model.py`: original V6 reference model, dataclasses, calendar construction and exhaustive solver retained only for small comparison tests.
- `scalable.py`: new solver. Each OT has a shared selection Boolean. Consecutive same-center operations without an authorized wait are linked algebraically into a contiguous chain on the compressed routine calendar. One independently chosen chain start determines the exact start/finish of each individual operation, including off-grid successors. No cross-operation Cartesian product. Different centers have independent choices and may execute in parallel. Starts are filtered against release, installation prefix availability, frozen/locked patterns and every required continuation slot.
- CP-SAT uses optional fixed-size intervals in each center's compressed routine time and `NoOverlap`. SciPy/HiGHS uses equivalent event-sweep linear non-overlap constraints. Both use cumulative start selectors and exact active-segment expressions. Daily load, OT continuity on the union calendar, installation-prefix occupation, priorities, early completion and stability terms are computed from those expressions. The capped routine calendar and fixed commitments enforce the hard 80% load limit even for look-ahead continuations. The model's objective is the original normalized weighted V6 objective, subject to integer coefficient rounding; the 30–50% band is preferred, not hard.
- `validate_schedule.py`: independent decoded schedule checks, invoked before every exported planning. `run_tests.py`: 24 original tests, now importing the scalable solver. `run_scalability_tests.py`: 7 further tests, including 12-operation chains, off-grid successors, cross-center OT parallelism, unequal-calendar C8, and objective cross-checks against exhaustive reference on tiny full-grid cases.
- `read_sap.py`: SAP extraction. FIFO uses **Date début planifiée** as specified (reference date must be preserved if SAP replanning overwrites the field). P2–P4, ATPL, system status beginning LANC, non-120, exclude mixed SOPL pending validation; operation status CONF is treated as completed. H/HRE are treated as hours. Mixed priority, missing date, invalid duration, missing/invalid installation prefix, duplicate operation sequence, unknown resource are flagged, not silently imputed. The model is all-or-nothing by OT: an invalid operation blocks the OT. AGAR currently allowed provisionally. Priority and status semantics require engineer confirmation.

## Scope / assumptions

The CLI produces an initial plan, not an automatic event listener. The Python solver API supports explicit `routine`, `fixed`, `frozen`, `locked`, `required`, `prior`, `incompat`, `stability_slots`, `dependencies`, `wait` and `gap_exceptions`; tested controlled scenarios cover these rules, but SAP production inputs and persistent execution state are not wired into the CLI. P2 seven-day deadline definition, SAP partial confirmations, technical safety dependencies, overnight isolation, holiday calendars and resource exceptions remain to validate. The look-ahead is finite/configurable, not silently extended if authorization is missing. Routine windows are fixed before solving (default earliest contiguous free window up to 80% minus fixed commitments). Real installation access and safety constraints must be provided before operational use.

## Actual verification in the authoring environment

- SciPy/HiGHS: 24/24 original tests and 7/7 additional tests passed. CP-SAT backend was implemented, but OR-Tools was unavailable in the authoring environment; run both test scripts locally before trusting CP-SAT results. The earlier V6 CP-SAT results are not evidence for this new implementation.
- On the supplied SAP files: 635 status/type candidates, 631 P2–P4 candidates, 2,611 preliminary remaining operations. 470 data-valid OTs / 1,269 operations / 1,750.8 requested hours. 160 priority-eligible OTs blocked by data quality; one has no remaining operation; four are outside priority eligibility. 15 valid-input centers and 101 installation prefixes.
- At default grid/horizon, SciPy full-model construction: 462 OTs with candidate chains; 500 chains, 168,152 candidate chain starts, 267,624 integer variables, 425,069 linear constraints. This demonstrates construction without Cartesian enumeration, not proven full-scale solver convergence. CP-SAT model size differs because native intervals replace center sweep constraints.
- Four-OT pilot: SciPy returned a feasible incumbent (4 OTs, 5 operations, 242 hours, 0 violations, max daily rate 80%), no proof of optimality within 15 seconds.
- Full-backlog run with a 5-second solver limit: SciPy did not find an incumbent; independently validated fallback scheduled 340 OTs / 906 operations / 924.2 h, zero violations, max daily rate 80%. The fallback is not an optimal solution. See `outputs_full_scipy/`, `outputs_four/`, and `outputs/` for actual reports. No ML or LLM has been used.
