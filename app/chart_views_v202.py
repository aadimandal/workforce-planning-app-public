"""Read-only chart preparation: facility-local calendar, explicit gaps, native totals."""
from html import escape
import numpy as np
import pandas as pd
from practicum.replanning_validation import operating_slots
from practicum.utils import strftime_portable

def local_times(values,timezone):
    t=pd.to_datetime(values,errors='raise')
    if getattr(t.dt,'tz',None) is not None:t=t.dt.tz_convert(timezone).dt.tz_localize(None)
    return t

def coverage_view(run,q=None,policy=None):
    s=run['settings'];q=q or s.quantile;policy=policy or s.policy
    c=run['coverage'].loc[lambda x:(x.scenario==q)&(x.policy==policy)].copy()
    c['block_start_dt']=local_times(c.block_start_dt,(run.get('location_context') or {}).get('timezone','America/New_York'))
    if c.block_start_dt.isna().any() or c.block_start_dt.duplicated().any():raise ValueError('Chart intervals must have unique valid local timestamps.')
    for col in ('required_trainers','scheduled_trainers'):
        c[col]=pd.to_numeric(c[col],errors='raise')
        if np.isinf(c[col]).any() or c[col].dropna().lt(0).any() or c[col].dropna().mod(1).ne(0).any():raise ValueError('Trainer counts must be finite nonnegative whole numbers or explicitly missing.')
    return c.sort_values('block_start_dt')

def calendar_cells(run,week,q=None,policy=None,*,days=7):
    s=run['settings'];c=coverage_view(run,q,policy);start=pd.Timestamp(week).normalize()
    slots=operating_slots(s,start=start,days=days,exceptions=run.get('calendar_exceptions'))
    # Full local day axes expose closed cells explicitly, without imputing activity.
    c=c[(c.block_start_dt>=start)&(c.block_start_dt<start+pd.Timedelta(days=days))]
    if not c.block_start_dt.isin(slots).all():raise ValueError('Chart coverage falls outside the selected facility calendar.')
    observed=c.set_index('block_start_dt');expected=set(slots);rows=[]
    for day in pd.date_range(start,periods=days):
        for minute in range(0,1440,30):
            t=day+pd.Timedelta(minutes=minute);is_open=t in expected
            row=observed.loc[t] if t in observed.index else None
            required=int(row.required_trainers) if is_open and row is not None and pd.notna(row.required_trainers) else None
            scheduled=int(row.scheduled_trainers) if is_open and row is not None and pd.notna(row.scheduled_trainers) else None
            valid=required is not None and scheduled is not None
            rows.append(dict(timestamp=t,date=str(day.date()),day=day.strftime('%a'),minute=minute,time=strftime_portable(t, '%-I:%M %p'),status='Closed' if not is_open else 'Open' if valid else 'Missing',required=required,scheduled=scheduled))
    return pd.DataFrame(rows)

def daily_profile(run,day,q=None,policy=None):
    start=pd.Timestamp(day).normalize();cells=calendar_cells(run,start-pd.Timedelta(days=start.weekday()),q,policy)
    d=cells[cells.date==str(start.date())].copy()
    d['segment']=(d.status.ne('Open')|d.status.shift().ne('Open')).cumsum()
    return d

def weekly_summary(run,q=None,policy=None):
    s=run['settings'];q=q or s.quantile;policy=policy or s.policy
    w=run['weekly'].loc[lambda x:(x.scenario==q)&(x.policy==policy)].copy().sort_values('week_start')
    w['Week']=pd.to_datetime(w.week_start).dt.strftime('%b %d')+'–'+(pd.to_datetime(w.week_start)+pd.Timedelta(days=6)).dt.strftime('%b %d')
    return w

def chart_style(chart):
    return chart.configure(font='Nexa, Avenir Next, Segoe UI, sans-serif').configure_view(stroke=None).configure_axis(labelColor='#50565C',titleColor='#20252A',gridColor='#EDF0F2',labelFontSize=12,titleFontSize=12).configure_legend(labelColor='#50565C',titleColor='#20252A',orient='bottom')

def heatmap(run,week,q=None,policy=None):
    import altair as alt
    cells=calendar_cells(run,week,q,policy)
    active=cells[cells.status!='Closed'].minute
    if len(active):cells=cells[cells.minute.between(max(0,int(active.min())-30),min(1410,int(active.max())+30))]
    # A nominal local-time axis avoids Vega/browser UTC conversion.
    order=cells[['minute','time']].drop_duplicates().sort_values('minute').time.tolist()
    x=alt.X('time:N',sort=order,title='Facility-local time',axis=alt.Axis(labelAngle=0,values=order[::6]))
    y=alt.Y('day:N',sort=['Mon','Tue','Wed','Thu','Fri','Sat','Sun'],title=None,axis=alt.Axis(labelOverlap=False))
    base=alt.Chart(cells).encode(x=x,y=y,tooltip=['date:N','time:N','status:N',alt.Tooltip('required:Q',title='Forecast trainers')])
    backdrop=base.mark_rect(stroke='#FFFFFF',strokeWidth=1).encode(color=alt.Color('status:N',scale=alt.Scale(domain=['Closed','Missing','Open'],range=['#EEF0F2','#F3D8B0','#FFFFFF']),legend=None))
    values=base.transform_filter(alt.datum.status=='Open').mark_rect(stroke='#FFFFFF',strokeWidth=1).encode(color=alt.Color('required:Q',title='Forecast trainers',legend=alt.Legend(orient='bottom',gradientLength=120),scale=alt.Scale(range=['#ECF8E9','#30BE20','#215E19'],domainMin=0)))
    return chart_style(alt.layer(backdrop,values).resolve_scale(color='independent').properties(height=310))

def week_label(run, day):
    """Use the saved audit's boundary for the selected date."""
    lock = (run.get('audit') or {}).get('lock_end_exclusive')
    if not lock:
        return None
    day = pd.Timestamp(day)
    if day < pd.Timestamp(lock):
        return 'Committed'
    if day >= pd.Timestamp(run['settings'].start) + pd.Timedelta(days=21):
        return 'Added week'
    return 'Editable'


def coverage_detail(frame):
    """Exact chart input at interval grain, including closed and unknown values."""
    detail = frame[['time', 'scheduled', 'required', 'status']].copy()
    detail['scheduled'] = detail.scheduled.astype('Int64')
    detail['required'] = detail.required.astype('Int64')
    detail['status'] = detail.status.map({'Open': 'Open', 'Closed': 'Closed', 'Missing': 'Unavailable'})
    return detail.rename(columns={
        'time': 'Local interval start', 'scheduled': 'Planned trainers',
        'required': 'Forecast requirement', 'status': 'Status',
    })


def review_periods(frame, capacity):
    """Usual coverage arithmetic at the saved plan's half-hour resolution."""
    above = frame.required.gt(capacity)
    short = frame.required.gt(frame.scheduled)
    rows = frame.loc[above | short, ['timestamp', 'date', 'scheduled', 'required']].copy()
    if rows.empty:
        return rows.assign(end=rows.timestamp, issue=pd.Series(dtype=str))
    rows['issue'] = np.where(above.loc[rows.index], 'Above staffing limit', 'Forecast shortfall')
    comparison = rows[['date', 'scheduled', 'required', 'issue']].astype(object).fillna('Unavailable')
    begins = comparison.ne(comparison.shift()).any(axis=1) | rows.timestamp.diff().ne(pd.Timedelta(minutes=30))
    rows['end'] = rows.timestamp + pd.Timedelta(minutes=30)
    return rows.groupby(begins.cumsum(), sort=False).agg(
        timestamp=('timestamp', 'first'), end=('end', 'last'), date=('date', 'first'),
        scheduled=('scheduled', 'first'), required=('required', 'first'), issue=('issue', 'first'),
    ).reset_index(drop=True)


def profile_chart(frame, capacity):
    import altair as alt

    # Both measures come directly from coverage. The forecast column contains
    # the uncapped requirement; scheduled_trainers excludes non-active pay.
    observed = frame[frame.status.ne('Closed')]
    left = int(observed.minute.min()) if len(observed) else 0
    right = int(observed.minute.max()) + 30 if len(observed) else 1440
    names = ['Planned trainers', 'Forecast requirement', 'Staffing limit']
    data = []
    for column, name in zip(('scheduled', 'required'), names):
        series = observed.loc[observed[column].notna(), ['minute', 'time', column]].copy()
        # A known value can stay visible when the other series is unavailable.
        # Missing successive starts split the line for this measure.
        series['segment'] = series.minute.diff().ne(30).cumsum()
        ends = series.groupby('segment').tail(1).copy()
        ends['minute'] += 30
        points = pd.concat([series, ends], ignore_index=True).sort_values(['segment', 'minute'])
        points = points.rename(columns={column: 'trainers'})
        data.append(points.assign(series=name))
    data.append(pd.DataFrame({
        'minute': [left, right], 'time': ['Operating window', 'Operating window'],
        'trainers': [capacity, capacity], 'series': names[2], 'segment': [1, 1],
    }))
    points = pd.concat(data, ignore_index=True)
    upper = int(points.trainers.max())
    tick_stride = max(1, (upper + 9) // 10)
    ticks = list(range(0, upper + 1, tick_stride))
    if ticks[-1] != upper:
        ticks.append(upper)
    clock = ("(floor(datum.value/60)%12 || 12) + (datum.value%60 ? ':' + "
             "format(datum.value%60, '02d') : '') + (datum.value%1440<720 ? ' AM' : ' PM')")
    minutes = 60 if right - left <= 420 else 120
    x = alt.X('minute:Q', title='Local time',
              scale=alt.Scale(zero=False, domain=[left, right]),
              axis=alt.Axis(values=list(range(left, right + 1, minutes)), labelExpr=clock))
    y = alt.Y('trainers:Q', title='Trainers', scale=alt.Scale(domain=[0, upper], zero=True),
              axis=alt.Axis(values=ticks))
    gap = observed.loc[observed.required.gt(observed.scheduled)].copy()
    gap['end_minute'] = gap.minute + 30
    shortfalls = alt.Chart(gap).mark_rect(color='#F0CE9F', opacity=.75).encode(
        x=x, x2='end_minute:Q', y=alt.Y('scheduled:Q', title='Trainers'), y2='required:Q',
        tooltip=[alt.Tooltip('time:N', title='Shortfall interval'),
                 alt.Tooltip('scheduled:Q', title=names[0]),
                 alt.Tooltip('required:Q', title=names[1])],
    )
    line = alt.Chart(points).mark_line(strokeWidth=2.5, interpolate='step-after').encode(
        x=x, y=y, order='minute:Q', detail='segment:N',
        color=alt.Color('series:N', title=None, scale=alt.Scale(
            domain=names, range=['#1A7134', '#172A3B', '#697780'],
        ), legend=alt.Legend(symbolType='stroke', symbolStrokeWidth=2.5)),
        strokeDash=alt.StrokeDash('series:N', title=None, scale=alt.Scale(
            domain=names, range=[[1, 0], [7, 3], [2, 4]],
        )),
        tooltip=[alt.Tooltip('time:N', title='Local interval start'), alt.Tooltip('series:N', title=None),
                 alt.Tooltip('trainers:Q', title='Trainers')],
    )
    return chart_style(alt.layer(shortfalls, line).properties(
        height=252,
        description='Facility-local half-hour headcount. Solid planned coverage, dashed forecast requirement, and dotted staffing limit.',
    ))


def render_daily(run,day,key,q=None,policy=None,*,frame=None):
    import streamlit as st

    d = daily_profile(run, day, q, policy) if frame is None else frame
    if d.status.eq('Closed').all():
        st.info('Closed on the operating calendar.')
    else:
        if d.status.eq('Missing').any():
            st.warning('Some operating intervals have unavailable values. Check the half-hour details.')
        if d[['scheduled', 'required']].notna().any().any():
            st.altair_chart(profile_chart(d, run['settings'].capacity), width='stretch', key=key)
            if d.required.gt(d.scheduled).any():
                st.caption('Shaded intervals show forecast shortfalls.')
        else:
            st.info('Staffing coverage is unavailable for this date.')

def weekly_chart(run,q=None,policy=None):
    import altair as alt
    w=weekly_summary(run,q,policy)
    base=alt.Chart(w).encode(x=alt.X('Week:N',sort=w.Week.tolist(),title=None,axis=alt.Axis(labelAngle=0)),y=alt.Y('modeled_paid_hours:Q',title='Paid trainer-hours',scale=alt.Scale(zero=True)),tooltip=['Week:N',alt.Tooltip('modeled_paid_hours:Q',title='Paid hours',format=',.1f'),alt.Tooltip('estimated_labor_cost_usd:Q',title='Estimated wages',format='$,.0f')])
    bars=base.mark_bar(color='#30BE20',size=34,cornerRadiusTopLeft=3,cornerRadiusTopRight=3)
    labels=base.mark_text(dy=-9,color='#20252A',fontSize=12).encode(text=alt.Text('modeled_paid_hours:Q',format=',.1f'))
    return chart_style(alt.layer(bars,labels).properties(height=230))

def render_weekly(run,q=None,policy=None,key='weekly'):
    import altair as alt
    import streamlit as st
    st.altair_chart(weekly_chart(run,q,policy),width='stretch',key=key)

def matrix_html(run,week,q=None,policy=None):
    c=calendar_cells(run,week,q,policy);opened=c[c.status!='Closed'];minutes=sorted(opened.minute.unique())
    if not minutes:return '<p>Closed this week</p>'
    # Keep contextual closed periods between earliest/latest open slots.
    c=c[(c.minute>=min(minutes))&(c.minute<=max(minutes))]
    days=c[['date','day']].drop_duplicates();out='<div class="wp-matrix-scroll" role="region" tabindex="0" aria-label="Weekly trainer headcounts; scroll for all days and times"><table class="wp-matrix"><caption>Recommended trainers · 30-minute intervals</caption><thead><tr><th scope="col">Local time</th>'
    for row in days.itertuples():out+='<th scope="col">'+escape(row.day)+'<small>'+pd.Timestamp(row.date).strftime('%b %d')+'</small></th>'
    out+='</tr></thead><tbody>'
    for minute in sorted(c.minute.unique()):
        group=c[c.minute==minute];out+='<tr><th scope="row">'+escape(group.time.iloc[0])+'</th>'
        for row in group.itertuples():
            value=str(int(row.scheduled)) if row.status=='Open' else 'Closed' if row.status=='Closed' else 'Missing'
            alpha=.06+.22*row.scheduled/max(1,run['settings'].capacity) if row.status=='Open' else 0
            shortage=row.status=='Open' and row.required>row.scheduled
            title=f'{row.date} {row.time} · {value}'+(f' · Forecast needs {int(row.required)}' if shortage else '')
            shown=value+'<small>Gap '+str(int(row.required-row.scheduled))+'</small>' if shortage else value
            out+=f'<td class="{row.status.lower()}{" shortage" if shortage else ""}" title="{escape(title)}" style="background:rgba(48,190,32,{alpha:.3f})">{shown}</td>'
        out+='</tr>'
    return out+'</tbody></table></div>'
