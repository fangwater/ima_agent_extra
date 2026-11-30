"""Deterministic SVG time/seasonal rendering with explicit axes and gaps."""
from datetime import date
from decimal import Decimal
import calendar
import html
import json
from .storage import canonical, project_path, ROOT

COLORS=['#186ca3','#c35c2b','#418244','#8761a8','#bc3d65','#288c91']
def seasonal_day(value, leap_policy='preserve'):
    d=date.fromisoformat(value)
    if leap_policy not in {'preserve','drop'}: raise ValueError('leap_policy preserve/drop only')
    if d.month==2 and d.day==29 and leap_policy=='drop': return None
    return (date(2000,d.month,d.day)-date(2000,1,1)).days

def render(data,path):
    config=data['template']['config']; kind=config.get('type','time_series')
    allowed={'type','x_scale','y_scale','missing_policy','description','leap_policy','max_gap_days'}
    if set(config)-allowed or kind not in {'time_series','seasonal','scatter','points'} or config.get('y_scale','linear')!='linear' or config.get('missing_policy','gaps')!='gaps' or config.get('x_scale','time')!='time': raise ValueError('Unsupported chart transform/configuration')
    groups={}
    for series in data['series']: groups.setdefault(series['binding']['panel'],[]).append(series)
    esc=lambda x:html.escape(str(x),quote=True)
    svg=[f'<svg xmlns="http://www.w3.org/2000/svg" width="1100" height="{120+320*len(groups)}">','<rect width="100%" height="100%" fill="white"/>','<style>text{font-family:Arial,sans-serif;font-size:12px}</style>',f'<text x="35" y="28" font-size="20">{esc(data["template"]["title"])}</text>','<text x="35" y="52">Sourced points only; gaps retained. Orange outlined points are estimates. Input versions in .data.json.</text>',f'<metadata>{esc(canonical({"render_id":data["render_id"]}))}</metadata>']
    for pi,(panel,series_list) in enumerate(groups.items()):
        top=90+pi*320; axes={}; lines=[]
        for si,s in enumerate(series_list):
            axis=s['binding']['axis']; units=axes.setdefault(axis,{'units':set(),'values':[]}); units['units'].add(s['series']['unit'])
            for p in s['points']: units['values'].append(Decimal(p['value']))
            split={}
            for p in sorted(s['points'],key=lambda p:p['period_end']):
                d=date.fromisoformat(p['period_end']); x=seasonal_day(p['period_end'],config.get('leap_policy','preserve')) if kind=='seasonal' else d.toordinal()
                if x is None: continue
                split.setdefault(str(d.year) if kind=='seasonal' else '',[]).append((x,p))
            for year,points in split.items(): lines.append((s,year,points,COLORS[len(lines)%len(COLORS)]))
        for axis,a in axes.items():
            if len(a['units'])>1: raise ValueError('Different units require distinct panel or axis')
            vals=a['values'] or [Decimal(0),Decimal(1)]; lo,hi=min(vals),max(vals); span=hi-lo or Decimal(1); a['lo']=lo-span/10; a['hi']=hi+span/10
            xpos=110 if axis=='left' else 960
            axis_lines=[entry for entry in lines if entry[0]['binding']['axis']==axis]
            colors={entry[3] for entry in axis_lines}; color=next(iter(colors)) if len(colors)==1 else '#253348'
            labels=list(dict.fromkeys(entry[0]['binding']['label'] for entry in axis_lines))
            subjects={'copper':'铜','aluminium':'铝','crude_oil':'原油'}
            names=list(dict.fromkeys(subjects.get(entry[0]['series']['dimensions'].get('subject'),'') for entry in axis_lines))
            title=('Left / 左轴: ' if axis=='left' else 'Right / 右轴: ')+(' / '.join(n for n in names if n) or ' / '.join(labels))+' ('+' / '.join(a['units'])+')'
            anchor='start' if axis=='left' else 'end'
            svg.append(f'<path d="M{xpos},{top+20} V{top+210}" stroke="{color}" fill="none"/>')
            svg.append(f'<text x="{xpos}" y="{top+8}" text-anchor="{anchor}" fill="{color}">{esc(title)}</text>')
            tick_x=xpos-10 if axis=='left' else xpos+10
            tick_anchor='end' if axis=='left' else 'start'
            for t in range(3):
                value=a['lo']+(a['hi']-a['lo'])*Decimal(t)/2; y=top+210-t*90
                svg.append(f'<text x="{tick_x}" y="{y}" text-anchor="{tick_anchor}" fill="{color}">{esc(format(value,".5g"))}</text>')
        xs=[x for _,_,ps,_ in lines for x,_ in ps]; xmin,xmax=(0,365) if kind=='seasonal' else (min(xs or [0]),max(xs or [1]))
        ticks=[]
        if kind=='seasonal':
            ticks=[(seasonal_day(date(2000,m,calendar.monthrange(2000,m)[1]).isoformat()),f'{m:02d}月') for m in range(1,13)]
        elif xs:
            first,last=date.fromordinal(xmin),date.fromordinal(xmax)
            if first.year!=last.year:
                step=max(1,(last.year-first.year+1+7)//8)
                ticks=[(date(y,1,1).toordinal(),str(y)) for y in range(first.year,last.year+1,step) if xmin<=date(y,1,1).toordinal()<=xmax]
                if not ticks or ticks[0][1]!=str(first.year): ticks.insert(0,(xmin,str(first.year)))
            else:
                ticks=[(date(first.year,m,1).toordinal(),f'{m:02d}月') for m in range(1,13) if xmin<=date(first.year,m,1).toordinal()<=xmax]
        svg.append(f'<path d="M110,{top+210} H960" stroke="#9baaba" fill="none"/>')
        for value,label in ticks:
            tx=110+(value-xmin)/(xmax-xmin or 1)*850
            svg.append(f'<path d="M{tx:.2f},{top+210} v5" stroke="#9baaba"/><text x="{tx:.2f}" y="{top+230}" text-anchor="middle">{esc(label)}</text>')
        for li,(s,year,ps,color) in enumerate(lines):
            a=axes[s['binding']['axis']]; prev=None
            svg.append(f'<text x="{100+(li%4)*230}" y="{top+245+(li//4)*17}" fill="{color}">{esc(s["binding"]["label"]+" "+year)}</text>')
            for x,p in ps:
                px=110+(x-xmin)/(xmax-xmin or 1)*850; py=top+210-float((Decimal(p['value'])-a['lo'])/(a['hi']-a['lo']))*180
                gap=config.get('max_gap_days',45 if s['series']['dimensions'].get('frequency')=='monthly' else 1)
                if not isinstance(gap,int) or gap<1: raise ValueError('max_gap_days requires positive integer')
                if kind not in {'scatter','points'} and prev and 0<x-prev[0]<=gap:
                    svg.append(f'<path d="M{prev[1]:.2f},{prev[2]:.2f} L{px:.2f},{py:.2f}" stroke="{color}" fill="none"/>')
                stroke='#d87916' if p['quality_kind']!='source_exact' else color
                svg.append(f'<circle cx="{px:.2f}" cy="{py:.2f}" r="3" fill="{color}" stroke="{stroke}" stroke-width="2"><title>{esc(canonical({k:p[k] for k in ("id","value","period_end","quality_kind")}))}</title></circle>')
                prev=(x,px,py)
        svg.append(f'<text x="100" y="{top+285}">{esc("Month-end positions / 月末对齐; leap calendar 2000" if kind=="seasonal" else (date.fromordinal(xmin).isoformat()+" — "+date.fromordinal(xmax).isoformat()) if xs else "No selected data")}</text>')
        svg.append(f'<text x="35" y="{top-8}">{esc(panel)}</text>')
    svg.append('</svg>'); output=project_path(path,must_exist=False); output.parent.mkdir(parents=True,exist_ok=True); output.write_text('\n'.join(svg)); side=output.with_suffix('.data.json'); side.write_text(json.dumps(data,ensure_ascii=False,indent=2))
    return {'svg_path':str(output.relative_to(ROOT)),'data_path':str(side.relative_to(ROOT)),'render_id':data['render_id']}
