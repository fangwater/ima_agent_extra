"""Deterministic display calculations; output never impersonates raw observations."""
from datetime import date
from decimal import Decimal
import calendar
from .fundamentals import decimal_value, _required
from .storage import canonical

def derive(points, operation, *, other=None):
    if operation not in {'mom','yoy','spread'}: raise ValueError('Unsupported derivation; only mom/yoy/spread')
    if operation=='spread':
        # Public input contract: each point carries explicit period and unit semantics.
        for point in list(points)+list(other or []):
            for field in ('unit','frequency','period_start','period_end'): _required(point.get(field),'spread.'+field)
            if date.fromisoformat(point['period_start'])>date.fromisoformat(point['period_end']): raise ValueError('Invalid spread statistical period')
        units={p['unit'] for p in list(points)+list(other or [])}
        frequencies={p['frequency'] for p in list(points)+list(other or [])}
        if len(units)>1 or len(frequencies)>1: raise ValueError('Spread inputs require identical explicit units and frequencies')
    bydate={p['period_end']:p for p in points}; rhs={p['period_end']:p for p in (other or [])}; output=[]
    if len(bydate)!=len(points) or len(rhs)!=len(other or []): raise ValueError('Resolve duplicate/conflicting dates before derivation')
    if operation in {'mom','yoy'} and any(date.fromisoformat(k).day != calendar.monthrange(date.fromisoformat(k).year,date.fromisoformat(k).month)[1] for k in bydate): raise ValueError('mom/yoy require monthly period-end observations')
    for key,p in sorted(bydate.items()):
        d=date.fromisoformat(key)
        if operation=='spread': previous=rhs.get(key)
        else:
            year=d.year-(1 if operation=='yoy' else d.month==1); month=d.month if operation=='yoy' else (d.month-1 or 12)
            previous=bydate.get(date(year,month,calendar.monthrange(year,month)[1]).isoformat())
        if previous is None: continue
        if operation=='spread' and (p['period_start']!=previous['period_start'] or p.get('kind','observation')!=previous.get('kind','observation') or p.get('context',{})!=previous.get('context',{})):
            raise ValueError('Spread inputs require identical statistical periods, kinds and contexts')
        a,b=decimal_value(p['value']),decimal_value(previous['value'])
        if operation!='spread' and b==0: continue
        value=a-b if operation=='spread' else (a/b-1)*Decimal(100)
        output.append({'period_end':key,'value':str(value),'kind':'derived_inference','operation':operation,'formula_version':'1','input_observation_ids':[p['id'],previous['id']],'missing_policy':'omit','unit':p['unit'] if operation=='spread' else '%'})
    return output

def select_sources(exports, priorities):
    """Explicit same-identity source order, preserving each source's versions.

    Manual selections are visible in their original source and have precedence.
    A missing selected value remains missing; unresolved conflicts aren't averaged.
    """
    identities=[]
    for e in exports:
        s=e['series']; identities.append((s['metric_code'],s['unit'],s['dimensions'],s['standardization_level'],s['comparability']))
    if identities and any(x!=identities[0] for x in identities): raise ValueError('Source selection requires identical verified metric/unit/dimensions')
    if identities and identities[0][-1]!='verified': raise ValueError('Unverified source comparability cannot be combined')
    candidates={}
    for e in exports:
        sid=e['series']['id']
        if sid not in priorities: raise ValueError('Explicit source priority required')
        for p in e['observations']:
            if not p.get('selected'): continue
            key=(p['period_start'],p['period_end'],p['kind'],canonical(p.get('context',{})))
            candidates.setdefault(key,[]).append((0 if p.get('manual_locked') else 1,priorities[sid],sid,p))
    return [{'series_id':winner[2],'observation':winner[3]} for key,values in sorted(candidates.items()) for winner in [sorted(values,key=lambda x:(x[0],x[1],x[2]))[0]]]
