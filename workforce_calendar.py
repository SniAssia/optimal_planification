"""Fixed office calendar, nominal SAP workforce and optional declared adjustments."""
from collections import Counter
from datetime import datetime,timedelta
import csv
from office_calendar import bounds
from model import prefix4

def positive_int(value):
    v=float(value)
    if not v.is_integer() or v<=0:raise ValueError('Expected positive integer')
    return int(v)

def build_calendar(headcounts,start,days,step,exceptions=None):
    lo,hi=bounds(step);D=1440//step;H=days*D
    N=Counter({(k,d*D+t):n for k,n in headcounts.items() for d in range(days) if (start+timedelta(days=d)).weekday()<5 for t in range(lo,hi)})
    B=Counter();locations=set();reductions=Counter()
    if exceptions:
        with open(exceptions,newline='',encoding='utf-8-sig') as f:
            for r in csv.DictReader(f):
                k=r['center'].strip();kind=r['kind'].strip().upper()
                if k not in headcounts:raise ValueError(f'Unknown or unused center: {k}')
                if kind not in ('UNAVAILABLE','FIXED'):raise ValueError(f'Invalid exception: {r}')
                n=positive_int(r['workers']) if r.get('workers','').strip() else headcounts[k]
                a=(datetime.fromisoformat(r['start'])-start).total_seconds()/(step*60);b=(datetime.fromisoformat(r['finish'])-start).total_seconds()/(step*60)
                if not a.is_integer() or not b.is_integer() or not 0<=a<b<=H:raise ValueError(f'Unaligned/out-of-horizon exception: {r}')
                e=prefix4(r['installation_prefix']) if r.get('installation_prefix','').strip() else None
                for t in range(int(a),int(b)):
                    if not N[k,t]:raise ValueError(f'Exception outside working calendar: {r}')
                    if kind=='UNAVAILABLE':reductions[k,t]+=n
                    else:
                        B[k,t]+=n
                        if e:
                            key=k,e,t
                            if key in locations:raise ValueError(f'Overlapping fixed commitments at same prefix: {r}')
                            locations.add(key)
    for key,n in reductions.items():
        if n>N[key]:raise ValueError(f'Absence exceeds nominal headcount: {key}')
        N[key]-=n
    if any(n>N[key] for key,n in B.items()):raise ValueError('Fixed commitments exceed available workforce')
    return N,B,locations
