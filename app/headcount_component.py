"""Headcount guidance independent of employee assignments."""
import pandas as pd


def render_headcount_day(coverage, key):
    import streamlit as st
    data = coverage.copy()
    data['block_start_dt'] = pd.to_datetime(data.block_start_dt)
    days = sorted(data.block_start_dt.dt.date.unique())
    if not days:
        st.info('No open intervals in this selection.')
        return None
    day = st.selectbox('Operating day', days, key=key,
                       format_func=lambda d: pd.Timestamp(d).strftime('%a %b %d, %Y'))
    shown = data[data.block_start_dt.dt.date == day].sort_values('block_start_dt')
    a,b,c = st.columns(3)
    a.metric('Peak recommended trainers', int(shown.scheduled_trainers.max()))
    b.metric('Minimum recommended trainers', int(shown.scheduled_trainers.min()))
    c.metric('Forecast shortage', f'{shown.uncovered_trainers.sum()*.5:.1f} trainer-h')
    if shown.uncovered_trainers.sum():
        st.warning('Some intervals have a forecast staffing gap. Review capacity and commitments.')
    st.line_chart(shown.set_index('block_start_dt')[['scheduled_trainers','required_trainers']].rename(
        columns={'scheduled_trainers':'Recommended headcount','required_trainers':'Forecast need'}),
        color=['#30BE20','#000000'],height=250)
    table = shown[['block_start_dt','scheduled_trainers','required_trainers','uncovered_trainers']].copy()
    table.columns = ['Interval starting','Recommended trainers','Forecast need','Potential shortage']
    st.dataframe(table,hide_index=True,width='stretch')
    st.caption('Each recommendation covers the 30 minutes beginning at the displayed local time. Employee assignments are supporting evidence.')
    return day


def render_overview_headcount(run):
    import streamlit as st
    s = run['settings']
    coverage = run['coverage']
    coverage = coverage[(coverage.scenario==s.quantile)&(coverage.policy==s.policy)]
    st.subheader('Recommended trainer headcount')
    from gm_guidance_v18 import manager_strategy_label
    st.caption(f'{manager_strategy_label(s.quantile)} · {s.policy} · four-week planning horizon')
    return render_headcount_day(coverage,'overview_headcount_day')
