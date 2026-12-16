from zipfile import ZipFile
import xml.etree.ElementTree as E
from pathlib import Path
from collections import Counter,defaultdict
from datetime import datetime,timedelta
import re, json
NS='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
def rows(path, wanted):
    with ZipFile(path) as z:
        ss=[]
        if 'xl/sharedStrings.xml' in z.namelist():
            ss=[''.join(t.text or '' for t in s.iter(NS+'t')) for s in E.fromstring(z.read('xl/sharedStrings.xml'))]
        for _,el in E.iterparse(z.open('xl/worksheets/sheet1.xml'),events=('end',)):
            if el.tag!=NS+'row': continue
            r={}
            for c in el:
                col=re.match('[A-Z]+',c.get('r','')).group()
                if col not in wanted: continue
                v=c.find(NS+'v'); a=v.text if v is not None else ''.join(t.text or '' for t in c.iter(NS+'t'))
                r[col]=ss[int(a)] if c.get('t')=='s' and a else a
            if el.get('r')!='1': yield r
            el.clear()
def date(a):
    try: return (datetime(1899,12,30)+timedelta(days=float(a))).date().isoformat()
    except: return a

def extract(folder):
    p=Path(folder)
    def get(pat):
        paths=sorted(p.glob(pat))
        if len(paths)!=1:
            raise ValueError(f'Expected exactly one workbook matching {pat!r} in {p.resolve()}, found {len(paths)}: {[x.name for x in paths]}')
        return paths[0]
    orders={r['D']:r for r in rows(get('ORDRE DE TRAVAIL*.xlsx'),set('BDEFIOL')) if r.get('D') and 'ATPL' in r.get('B','').split() and 'SOPL' not in r.get('B','').split() and r.get('F','').startswith('LANC') and r.get('E')!='120'}
    centers={r['A']:r for r in rows(get('Postes de travail*.xlsx'),set('ADEF')) if r.get('A')}
    ops=defaultdict(list)
    for r in rows(get('OPERATION*.xlsx'),set('ACDEGHIKMNQ')):
        if r.get('A') in orders: ops[r['A']].append(r)
    return orders,centers,ops
if __name__=='__main__':
    orders,centers,ops=extract('/mnt/data')
    print('orders',len(orders),'centers',len(centers),'ops',sum(map(len,ops.values())))
    print('priority',Counter(r.get('E') for v in ops.values() for r in v)); print('statuses',Counter(r.get('K') for v in ops.values() for r in v).most_common(12))
    print('center examples',list(centers.items())[:5]); print('order sample',next(iter(orders.values())))
    for j,rs in ops.items():
        if any(float(r.get('H') or 0)>=40 for r in rs): print(j,orders[j],rs[:4])
