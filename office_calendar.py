"""Fixed office hours, declared exceptions, and precomputed routine calendar."""
import csv
from datetime import datetime,timedelta
from collections import defaultdict,Counter

def bounds(step):
    if step<=0 or 1440%step or 480%step or 1080%step:
        raise ValueError('Slot grid must represent 08:00 and 18:00 exactly')
    return 480//step,1080//step

def build_office_calendar(centers,start,days,step,exceptions=None, *, flexible=False):
    lo,hi=bounds(step);D=1440//step;H=days*D
    nominal={d*D+t for d in range(days) if (start+timedelta(days=d)).weekday()<5 for t in range(lo,hi)}
    physical={k:set(nominal) for k in centers};unavailable=defaultdict(set);fixed=set()
    if exceptions:
        with open(exceptions,newline='',encoding='utf-8-sig') as f:
            reader=csv.DictReader(f)
            if not {'center','start','finish','kind'}<=set(reader.fieldnames or []):raise ValueError('Calendar CSV requires center,start,finish,kind')
            for row in reader:
                k=row['center'].strip();kind=row['kind'].strip().upper()
                if k not in physical:raise ValueError(f'Unknown or unused work center: {k}')
                if kind not in ('UNAVAILABLE','FIXED'):raise ValueError(f'Unknown calendar exception kind: {kind}')
                x=datetime.fromisoformat(row['start']);z=datetime.fromisoformat(row['finish'])
                a=(x-start).total_seconds()/(step*60);b=(z-start).total_seconds()/(step*60)
                if not a.is_integer() or not b.is_integer() or not 0<=a<b<=H:raise ValueError(f'Calendar exception must be aligned and inside horizon: {row}')
                ts=set(range(int(a),int(b)))
                if kind=='UNAVAILABLE':unavailable[k].update(ts)
                else:
                    if not ts<=nominal:raise ValueError(f'Fixed commitment outside office hours or working days: {row}')
                    fixed.update((k,t) for t in ts)
    for k,ss in unavailable.items():physical[k].difference_update(ss)
    if any(t not in physical[k] for k,t in fixed):raise ValueError('Fixed commitment overlaps declared unavailability')
    fixed_load=Counter((k,t//D) for k,t in fixed);routine={k:set() for k in physical}
    for k,ss in physical.items():
        per_day=defaultdict(list)
        for t in sorted(ss):per_day[t//D].append(t)
        for d,ts in per_day.items():
            remaining=4*len(ts)//5-fixed_load[k,d]
            if remaining<0:raise ValueError(f'Fixed commitments exceed 80%: {k}, {(start+timedelta(days=d)).date()}')
            free=[t for t in ts if (k,t) not in fixed]
            routine[k].update(free if flexible else free[:remaining])
    return physical,routine,fixed
