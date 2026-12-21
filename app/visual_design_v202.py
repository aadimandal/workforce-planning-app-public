"""Compact manager surfaces; calculations and persistence stay in validated services."""
from html import escape
import pandas as pd
import streamlit as st
from gm_guidance_v18 import manager_strategy_label
from practicum.utils import strftime_portable
from chart_views_v202 import (
    calendar_cells, coverage_detail, coverage_view, matrix_html, render_daily,
    review_periods, week_label, weekly_summary,
)

def context_line(run,q=None,policy=None):
    from product_design_v201 import date_span
    from registration_evidence import registration_plan

    settings=run['settings']
    context=run.get('location_context') or {}
    title=context.get('facility_display_name',context.get('location_id','Facility 1'))
    badge=('Current shadow' if context.get('purpose') == 'current_shadow'
           else 'Historical evaluation' if registration_plan(run)
           else 'Demo data' if context.get('dataset_kind')=='synthetic' else 'Proposed draft')
    if context.get('source_data_class') == 'synthetic':
        badge = 'Synthetic QA'
    if context.get('purpose') == 'internal_planning':
        badge = 'Internal planning recommendation'
        if context.get('source_data_class') == 'synthetic':
            badge += ' · Synthetic QA'
        elif context.get('historical_replay'):
            badge += ' · Historical replay'
    if run.get('workspace_option_preview'):
        badge += ' · Option preview'
    chosen=q or settings.quantile
    dates=date_span(settings.start,pd.Timestamp(settings.start)+pd.Timedelta(days=27))
    st.markdown(f'<div class="wp-context"><strong>{escape(title)} · {dates}</strong>'
                f'<span class="wp-pill">{badge}</span>'
                f'<span>{escape(manager_strategy_label(chosen)+" · "+(policy or settings.policy))}</span></div>',
                unsafe_allow_html=True)


def open_planner(action, open_only=False):
    st.session_state.update(v2_nav='Setup & Run', v20_action=action, v20_open_only=open_only)
    if not open_only:
        st.session_state.pop('v20_intake', None)


def render_plan_metrics(run,q=None,policy=None):
    weekly=weekly_summary(run,q,policy)
    coverage=coverage_view(run,q,policy)
    a,b,c,d=st.columns(4)
    a.metric('Estimated wages',f'${weekly.estimated_labor_cost_usd.sum():,.2f}')
    b.metric('Paid trainer-hours',f'{weekly.modeled_paid_hours.sum():,.1f}'.removesuffix('.0'))
    c.metric('Peak recommended trainers',f'{coverage.scheduled_trainers.max():.0f}')
    d.metric('Modeled uncovered hours',f'{weekly.uncovered_trainer_hours.sum():,.1f}'.removesuffix('.0'))


def plan_notice(run,q=None,policy=None):
    s=run['settings'];w=run['weekly'];w=w[(w.scenario==(q or s.quantile))&(w.policy==(policy or s.policy))];gap=float(w.uncovered_trainer_hours.sum())
    warnings=list(dict.fromkeys(str(x) for x in run.get('warnings',[])))
    if (run.get('location_context') or {}).get('purpose') == 'internal_planning':
        st.info('Manager and data-owner confirmations recorded. Operational use requires the business’s approval.')
    actionable=[x for x in warnings if any(t in x.lower() for t in ('capacity exceeded','infeasible','missing','outside','uncovered')) and 'synthetic' not in x.lower()]
    if gap>1e-7:st.warning(f'{gap:,.1f} modeled trainer-hours uncovered. Review capacity and protected staffing.')
    for message in actionable:st.warning(message)

def render_overview(run,header,show_header=True):
    from demand_review_ui import overview_action

    if show_header:header('','Your staffing plan','')
    if run is None:
        st.caption('Create or reopen a four-week trainer headcount plan for your facility.')
        a,b=st.columns([1,1])
        a.button('Create a plan',type='primary',icon=':material/add:',key='v24_create_plan',
                 on_click=open_planner,args=('Create a new plan',))
        b.button('Open a saved plan',key='v24_open_saved',on_click=open_planner,args=('Update an existing plan',True))
        overview_action()
        return
    context_line(run)
    s=run['settings']
    render_plan_metrics(run)
    st.caption(f"At ${s.hourly_rate:g}/hour · excludes employer overhead")
    plan_notice(run)
    from manager_plan_export import manager_download_bytes
    from product_design_v201 import start_update
    a,b,d=st.columns(3)
    a.button('View schedule',icon=':material/calendar_month:',type='primary',width='stretch',on_click=lambda:st.session_state.update(v2_nav='Schedule Calendar'))
    from workbook_design_v24 import workbook_filename
    b.download_button('Download staffing schedule (Excel .xlsx)',manager_download_bytes(run,s.quantile,s.policy),file_name=workbook_filename(run,s.quantile,s.policy),key='v201_overview_excel',width='stretch')
    preview = bool(run.get('workspace_option_preview'))
    d.button('Update plan',icon=':material/refresh:',key='v201_update',on_click=start_update,args=(run,),
             width='stretch',disabled=preview)
    if preview:
        from practicum.registration_profile import CURRENT_SHADOW
        from v20_workspace import save_preview_option

        original=st.session_state['stage2_v2_run']
        if (original.get('location_context') or {}).get('purpose') != CURRENT_SHADOW:
            st.caption('Save this staffing option as a separate plan before updating it.')
        if save_preview_option(original,s,'v20_save_overview_option'):
            st.session_state['v20_overview_option_saved'] = True
            st.rerun()
    if st.session_state.pop('v20_overview_option_saved',False):
        st.success('Staffing option saved as a separate plan.')
    saved, demand = st.columns(2)
    saved.button('Open a saved plan',key='v24_open_saved',on_click=open_planner,args=('Update an existing plan',True))
    with demand:
        overview_action(run)
    from financial_ui_v203 import render_advantage
    render_advantage(run)

def render_demand(run,header):
    header('', 'Staffing coverage', '')
    if run is None:
        st.info('Create or reopen a plan to review staffing coverage.')
        st.button('Go to Staffing Planner', key='v202_demand_empty', on_click=open_planner,
                  args=('Create a new plan',))
        return

    context_line(run)
    settings = run['settings']
    start = pd.Timestamp(settings.start)
    try:
        cells = calendar_cells(run, start, days=28)
    except ValueError as exc:
        st.warning('Staffing coverage is unavailable for this saved plan. Reopen a complete plan or ask support.')
        with st.expander('Technical details'):
            st.write(str(exc))
        return

    periods = review_periods(cells, settings.capacity)
    peak = cells.required.max()
    forecast, limit = st.columns(2)
    forecast.metric('Peak forecast requirement', 'Unavailable' if pd.isna(peak) else f'{peak:.0f}')
    limit.metric('Staffing limit', str(settings.capacity), help='Maximum concurrent trainers configured for this plan.')
    unavailable = cells.status.eq('Missing').any()
    open_cells = cells[cells.status.eq('Open')]
    required = open_cells.required.sum()
    forecast_coverage = uncovered_hours = 'Unavailable'
    if unavailable:
        st.warning('Some operating intervals have unavailable coverage values.')
    elif required > 0:
        uncovered = (open_cells.required - open_cells.scheduled).clip(lower=0).sum()
        forecast_coverage = f'{(required - uncovered) / required:.1%}'
        uncovered_hours = f'{uncovered / 2:,.1f}'.removesuffix('.0')
    covered, uncovered_metric = st.columns(2)
    covered.metric('Forecast staffing coverage', forecast_coverage,
                   help='Share of four-week forecast trainer-hours covered by the plan, including demand above the staffing limit.')
    uncovered_metric.metric('Uncovered trainer-hours', uncovered_hours,
                            help='Four-week forecast staffing shortfall, including demand above the staffing limit.')

    st.subheader('Planned trainers and forecast requirement')
    days = pd.date_range(start, periods=28).date
    date_key = f'v202_coverage_date_{settings.start}'
    first = pd.Timestamp(periods.iloc[0].date).date() if len(periods) else days[0]
    day = st.selectbox('Date', list(days), index=list(days).index(first), key=date_key,
                       format_func=lambda value:strftime_portable(value, '%a, %b %-d'))
    treatment = week_label(run, day)
    if treatment:
        st.caption({'Committed': 'Committed staffing', 'Editable': 'Editable week', 'Added week': 'Added week'}[treatment])
    selected_day = cells[cells.date.eq(day.isoformat())]
    render_daily(run, day, 'v202_coverage_chart', frame=selected_day)
    if selected_day[['scheduled', 'required']].notna().any().any():
        st.markdown('**How to read this chart**')
        st.write('The solid line shows planned trainers. The dashed line shows the headcount needed for forecast demand. '
                 'The dotted line is the facility’s staffing limit.')
        st.caption('A gap of two means the plan has two fewer trainers than the forecast calls for. '
                   'Review gaps first, then look for periods where excess coverage may add to labor costs. '
                   'Actual attendance and service availability can differ.')

    st.subheader('Staffing gaps to review')
    st.caption('This section highlights periods when planned staffing may not meet forecast demand. '
               'Review these periods when assigning trainers.')
    if periods.empty:
        if cells.status.eq('Missing').any():
            st.write('No forecast shortfalls in intervals with available coverage.')
        else:
            st.write('No forecast shortfalls for this option.')
    else:
        if periods.issue.eq('Above staffing limit').any():
            st.caption('Above staffing limit means the forecast calls for more trainers than the facility allows. '
                       'A forecast shortfall is a gap within that limit.')
        affected_weeks = (periods.timestamp.dt.normalize() - start).dt.days // 7
        first_in_week = periods.loc[~affected_weeks.duplicated()]
        if len(periods) > len(first_in_week):
            st.caption('Showing the first review period in each affected week.')
        for period in first_in_week.itertuples():
            period_day = period.timestamp.date()
            start_label = strftime_portable(period.timestamp, '%-I:%M %p')
            end_label = strftime_portable(period.end, '%-I:%M %p')
            window = f"{start_label}–{end_label}"
            visit, summary = st.columns([1, 1.2], vertical_alignment='center')
            day_label = strftime_portable(period.timestamp, '%b %-d')
            visit.button(f'View {day_label} · {window}',
                         key=f'v202_review_{period.timestamp.isoformat()}',
                         on_click=st.session_state.update, kwargs={date_key: period_day})
            planned = 'Unavailable' if pd.isna(period.scheduled) else f'{period.scheduled:.0f}'
            summary.write(f'**{period.issue}** · {planned} planned · {period.required:.0f} required')
        if len(periods) > len(first_in_week):
            with st.expander('All review periods'):
                start_labels = periods.timestamp.map(
                    lambda value: strftime_portable(value, '%-I:%M %p'), na_action='ignore').astype('str')
                end_labels = periods.end.map(
                    lambda value: strftime_portable(value, '%-I:%M %p'), na_action='ignore').astype('str')
                st.dataframe(pd.DataFrame({
                    'Date': periods.timestamp.map(
                        lambda value: strftime_portable(value, '%b %-d, %Y'), na_action='ignore').astype('str'),
                    'Local time': start_labels + '–' + end_labels,
                    'Planned trainers': periods.scheduled.astype('Int64'),
                    'Forecast requirement': periods.required.astype('Int64'),
                    'Issue': periods.issue,
                }), hide_index=True, width='stretch')

    with st.expander('Half-hour details'):
        st.dataframe(coverage_detail(selected_day), hide_index=True, width='stretch')
    st.button('View Staffing Schedule', key='v202_coverage_schedule',
              on_click=st.session_state.update, kwargs={'v2_nav': 'Schedule Calendar'})
    with st.expander('How this is calculated'):
        st.write('The app forecasts booking demand and applies your facility’s staffing rules to estimate how many '
                 'trainers are needed. It recommends shifts within the staffing limit while controlling estimated '
                 'wages and flags remaining gaps.')
        st.write('The forecast uses qualifying registrations, including the 15 minutes before and after each session. '
                 'Higher staffing priorities plan for higher demand. Actual attendance can differ.')
        st.write('The chart counts trainers working with athletes. Business Insights also includes paid preparation, '
                 'cleanup and gaps between assignments.')


def render_schedule(run,header):
    header('','Staffing Schedule','')
    if run is None:
        st.caption('Generate or reopen a plan to view recommended trainer headcount.')
        st.button('Go to Staffing Planner',key='v202_schedule_empty',on_click=lambda:st.session_state.update(v2_nav='Setup & Run'))
        return
    s=run['settings']
    from manager_plan_export import available_choices,manager_download_bytes
    from v20_workspace import review_option_picker
    pairs=sorted(available_choices(run));a,b=st.columns([1.5,1])
    with a:
        pair=review_option_picker(run,pairs,'Staffing option','v202_schedule_pair')
    context_line(run,*pair)
    if pair!=(s.quantile,s.policy):
        st.caption('You’re previewing a staffing option. Updates still use the saved plan’s option.')
    w=weekly_summary(run,*pair);weeks=pd.to_datetime(w.week_start).tolist();week=b.selectbox('Week',weeks,format_func=lambda x:f'{x:%b %d}–{x+pd.Timedelta(days=6):%b %d}',key='v202_schedule_week')
    # Primary output is numerical interval headcount, never worker assignments.
    from workbook_design_v24 import workbook_filename
    st.download_button('Download headcount schedule (Excel .xlsx)',manager_download_bytes(run,*pair),file_name=workbook_filename(run,*pair),key='v202_schedule_excel',type='primary')
    audit=run.get('audit') or {}
    if audit.get('lock_end_exclusive'):
        lock=pd.Timestamp(audit['lock_end_exclusive'])
        stage = 'Protected week' if week<lock else 'Appended week' if week==weeks[-1] else 'Editable week'
        st.caption(f"{stage} · protected through {lock-pd.Timedelta(days=1):%b %d}")
    plan_notice(run,*pair)
    st.markdown(matrix_html(run,week,*pair),unsafe_allow_html=True)

def render_business(run,header):
    from financial_ui_v203 import render_economics
    render_economics(run,header)


def render_revision_calendar(run):
    """Review proposed headcounts without exposing worker identifiers or raw fields."""
    weeks=pd.to_datetime(weekly_summary(run).week_start).tolist()
    week=st.selectbox('Proposed week',weeks,format_func=lambda x:f'{x:%b %d}–{x+pd.Timedelta(days=6):%b %d}',key='v24_revision_week')
    st.markdown(matrix_html(run,week),unsafe_allow_html=True)
