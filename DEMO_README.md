# V9 planning demo — installation change and restricted repair

Copy `demo_planning.py` and `demo_planning_template.html` beside `pilot.py` and `replan.py`.
No additional Python dependencies beyond the existing V9 environment. The original solver,
constraints and source dashboard are unchanged. Use a new output folder for each run.

## Live solver demonstration

From the existing project directory, activate `.venv`.

```bash
python -u pilot.py ./data \
  --synthetic-availability --start 2026-12-21 --days 49 \
  --backend cp-sat --method hybrid --slot-minutes 6 \
  --start-stride-minutes 60 --seconds 600 --workers 4 \
  --neighborhood-size 24 --pattern-limit 80 --iterations 100 \
  --local-seconds 20 --output demo_initial_v9
python demo_planning.py prepare --previous demo_initial_v9 --output demo_video
open demo_video/initial.html
```

Click Global site planning, then each work-center card. Choose Week 1 for a readable
Gantt; choose Entire schedule to inspect the complete horizon. Global load heatmap stays
site-wide. Work-center scope cards show operations/person-hours in the selection, and
period utilization from exported load and capacity. The same schedule is filtered, not
optimized independently for each center.

Click Show installation change notification. This is a simulated one-day closure
automatically selected from an actual scheduled unstarted OT in the first published week,
not a live feed. The new CSV is the complete list of authorized prefixes for that date,
excluding the closed prefix. The helper intentionally refuses to force an unsafe
closure if none is available. Click Show affected OT in Gantt and record the old time.

In a terminal, execute:
```bash
python -u demo_planning.py repair --output demo_video --backend cp-sat --seconds 120
```
This actually invokes the existing `replan.py` with synthetic previous availability,
explicit simulated execution history and exception authorization. It never overwrites
the original baseline. If repair fails, examine `demo_video/replanned/recovery_required.json`;
do not publish a replacement. On success, refresh `initial.html`, reveal the notification
again and click Open validated replanning draft, or open `demo_video/replanned.html`.
Click Show repair results and inspect the old/new dates. The output remains a draft.
Use the same work-center cards to inspect the revised schedule.

## Fast recording using archived solver results (no fresh optimization)

The supplied archive already includes a full-site baseline and a successful matching
repair. Generate the same UI from these real saved outputs:
```bash
python demo_planning.py prepare --previous deep_validation_run/baseline --output demo_replay
python demo_planning.py dashboard --output demo_replay --existing-repair deep_validation_run/full_closure_repair
open demo_replay/initial.html
```
Use the notification and repair link to replay the saved event, explicitly describe
this as a replay rather than a live computation. Archived baseline: 429 OTs, 1,174
operations, 13 work centers, 0 hard violations, max daily load 80%. On 22 Dec 2026,
KS02-BA-AMAI-MECANI becomes unavailable; OT 4003104339 (M-UB-EL) moves from
22 Dec 08:00–11:00 to 31 Dec 08:00–11:00. Fresh solver runs can differ.

## Regression suite
```bash
python -u deep_validation_v9.py --backend cp-sat --seconds 600 --repair-seconds 120 --output demo_validation
```
Optional use `--previous demo_initial_v9` to audit the newly generated initial synthetic
schedule instead of generating it again. Choose a new output path. Inspect
`demo_validation/results.csv`. The supplied archived report contains 18/18 PASS;
this addon does not re-execute those tests on installation.

## Limitations
Simulation only: no live SAP notifications, no automated publication, no actual availability
or execution claims. The existing V9 repair freezes protected work and blocks if an ongoing
OT requires recovery. New availability cannot automatically be assumed operationally.
The UI was checked with the archived baseline/repair in Chromium (13 center filters,
event and repair table, OT focus), and JavaScript syntax checked. The actual solver was
not rerun for this addon; run the commands above locally for a fresh end-to-end test.
