"""Concise financial views; no saved-plan writes or implicit historical baselines."""
from html import escape
import hashlib
import pandas as pd
import streamlit as st
from financial_decisions_v203 import ComparableBaseline, alternative_comparison, baseline_comparison, plan_totals


def plan_namespace(run):
    s=run['settings'];ctx=run.get('location_context') or {}
    basis=(ctx.get('location_id','facility_1'),ctx.get('dataset_kind'),str(s),run.get('calendar_exceptions'))
    if ctx.get('model_profile') == 'registration_hgb_v1':
        basis += (ctx['model_profile'],)
    return 'v203_'+hashlib.sha256(repr(basis).encode()).hexdigest()[:12]


def render_advantage(run):
    try:
        result = alternative_comparison(run)
    except ValueError as exc:
        st.caption(f'Financial comparison unavailable. {exc}')
        return
    if result is None:
        return
    baseline = result['baseline']
    amount, hours = result['wage_difference'], result['paid_hour_difference']
    risk, pct = result['uncovered_hour_change'], result['expense_difference_pct']
    wage_label = ('Lower estimated wages' if amount > 0 else 'Higher estimated wages' if amount < 0
                  else 'Same estimated wages')
    hour_label = 'Fewer paid hours' if hours > 0 else 'Additional paid hours' if hours < 0 else 'Same paid hours'
    figures = [
        (f'${abs(amount):,.2f}'.removesuffix('.00'), wage_label),
        (f'{abs(hours):,.1f}'.removesuffix('.0') + 'h', hour_label),
        ('Unavailable' if pct is None else f'{abs(pct):.1f}%', 'Percentage expense difference'),
    ]
    with st.expander('Wage and coverage comparison'):
        st.header('Financial advantage' if result['financial_advantage'] else 'Financial trade-off')
        html = '<div class="wp-advantage-grid">' + ''.join(
            '<div><strong>' + escape(value) + '</strong><small>' + escape(label) + '</small></div>'
            for value, label in figures
        ) + '</div>'
        st.markdown(html, unsafe_allow_html=True)
        change = f'{risk:+,.1f}' if abs(risk) > 1e-6 else '0'
        st.caption(f"Versus {baseline['policy']} at the same staffing priority · {change} modeled uncovered-hour change. "
                   'Actual payroll savings require separate evidence.')
        if risk > 1e-6:
            st.warning('The selected option has more modeled uncovered hours. Review the staffing gaps before choosing.')


def expense_chart_html(result):
    a=result['selected'];b=result['baseline'];rows=sorted([a,b],key=lambda x:0 if x['policy']=='Cost-efficient' else 1);maximum=max(1.,*[x['wages'] for x in rows])
    html='<section class="wp-expense-comparison" aria-label="Staffing expense comparison from zero baseline">'
    for row in rows:
        color='#30BE20' if row['policy']==a['policy'] else '#A7B2BE';width=100*row['wages']/maximum
        wages = f'${row["wages"]:,.2f}'.removesuffix('.00')
        html+=f'<div class="wp-expense-label"><strong>{escape(row["policy"])}</strong><strong>{wages}</strong></div><div class="wp-expense-track"><div role="img" aria-label="{escape(row["policy"])}: estimated wages ${row["wages"]:,.2f}" style="width:{width:.6f}%;background:{color}"></div></div>'
    html+='<table><thead><tr><th scope="col">Metric</th>'+''.join('<th scope="col">'+escape(x['policy'])+'</th>' for x in rows)+'</tr></thead><tbody>'
    for label,key,fmt in [('Paid hours','paid_hours',',.1f'),('Uncovered hours','uncovered_hours',',.1f'),('Estimated wages','wages',',.2f'),('Late weekday active-block starts','late_starts',',.0f')]:
        if key=='late_starts' and any(x.get(key) is None for x in rows):continue
        html+='<tr><th scope="row">'+label+'</th>'+''.join('<td>'+('$' if key=='wages' else '')+format(x[key],fmt).removesuffix('.00' if key=='wages' else '.0')+'</td>' for x in rows)+'</tr>'
    return html+'</tbody></table></section>'


def render_policy_comparison(run):
    st.header('Staffing expense comparison')
    try:
        result = alternative_comparison(run)
    except ValueError as exc:
        st.caption(f'Comparable scheduling approach unavailable. {exc}')
        return
    if result is None:
        st.caption('A second scheduling approach is unavailable for this plan at the same staffing strategy.')
        return
    st.markdown(expense_chart_html(result), unsafe_allow_html=True)
    selected, baseline = result['selected'], result['baseline']
    amount, gap_change = result['wage_difference'], result['uncovered_hour_change']
    if abs(amount) <= 1e-6:
        st.caption('Both scheduling approaches have the same estimated wages.')
    else:
        direction = 'lower' if amount > 0 else 'higher'
        difference = f'${abs(amount):,.2f}'.removesuffix('.00')
        st.caption(f"Selected {selected['policy']} has {difference} {direction} estimated wages than {baseline['policy']}.")
    if gap_change > 1e-6:
        st.warning('The selected option has more modeled uncovered hours. Review the staffing gaps before choosing.')
    elif gap_change < -1e-6:
        st.caption('The selected option has fewer modeled uncovered hours.')
    else:
        st.caption('Both scheduling approaches have the same modeled uncovered hours.')
    st.caption('Same facility, four-week dates, staffing priority, operating calendar and wage basis. '
               'Use modeled gaps to judge the staffing trade-off. Actual payroll savings require separate evidence.')


def render_baseline(run):
    from product_design_v201 import date_span

    st.header('Potential modeled labor expense reduction')
    plan = plan_totals(run)
    prefix = plan_namespace(run)
    ctx = run.get('location_context') or {}
    facility = ctx.get('facility_display_name', plan['facility'])
    wage_basis = plan['hourly_wage']
    st.caption(rf"Selected plan · {facility} · {date_span(plan['start'], plan['end'])} · \${wage_basis:g}/hour")
    st.caption('Compare estimated wages with a baseline you supply for the same facility, dates, duties and wage basis. '
               'Review staffing coverage before choosing a plan. Actual payroll savings require separate evidence.')
    a, b = st.columns(2)
    start = a.date_input('Baseline period starts', value=pd.Timestamp(plan['start']).date(), key=prefix+'_baseline_start')
    end = b.date_input('Baseline period ends', value=pd.Timestamp(plan['end']).date(), key=prefix+'_baseline_end')
    mode = st.radio('Baseline quantity', ['Paid trainer-hours', 'Wage expense'], horizontal=True,
                    key=prefix+'_baseline_mode')
    a, b = st.columns(2)
    use_hours = mode == 'Paid trainer-hours'
    quantity = a.number_input('Comparable paid hours' if use_hours else 'Comparable wage expense ($)',
                              min_value=0., value=None,
                              key=prefix+('_baseline_hours' if use_hours else '_baseline_expense'))
    wage = b.number_input('Baseline hourly wage ($)', min_value=.01, value=None, key=prefix+'_baseline_wage',
                          help=f'Use the selected plan wage (${wage_basis:g}/hour). Exclude employer overhead.')
    confirmed = st.checkbox(
        'I confirm the same facility, membership-training duties, calendar, wage basis and paid preparation/cleanup',
        key=prefix+'_baseline_confirm',
    )
    if start is None or end is None:
        st.caption('Enter both dates for a comparable baseline.')
        return
    if quantity is None or wage is None:
        st.caption('Enter the comparable baseline and wage, then confirm its scope.')
        return
    try:
        baseline = ComparableBaseline(plan['facility'], str(start), str(end), wage, confirmed,
                                      paid_hours=quantity if use_hours else None,
                                      wage_expense=None if use_hours else quantity)
        result = baseline_comparison(run, baseline)
    except ValueError as exc:
        st.caption(str(exc))
        return
    delta = result['expense_difference']
    label = 'Modeled wage reduction' if delta > 0 else 'Modeled wage increase' if delta < 0 else 'No modeled wage change'
    hours, percent = result['paid_hour_difference'], result['expense_difference_pct']
    a, b, c = st.columns(3)
    a.metric(label, f'${abs(delta):,.2f}'.removesuffix('.00'))
    b.metric('Paid-hour difference', 'Unavailable' if hours is None else f'{hours:+,.1f}',
             help='Baseline paid hours minus selected plan paid hours. Enter baseline hours to compare this quantity.')
    c.metric('Expense difference', 'Unavailable' if percent is None else f'{percent:+.1f}%',
             help='Baseline wages minus selected plan wages, divided by baseline wages. A zero baseline has no percentage.')
    baseline_expense = f"{result['baseline_expense']:,.2f}".removesuffix('.00')
    plan_expense = f"{result['plan_expense']:,.2f}".removesuffix('.00')
    st.caption(rf'Entered baseline \${baseline_expense} · Selected plan \${plan_expense}')
    st.caption(f"The selected plan has {plan['uncovered_hours']:,.1f} modeled uncovered trainer-hours. "
               'Baseline coverage is unverified.')


def weekly_expense_rows(run):
    from chart_views_v202 import week_label, weekly_summary

    weeks = weekly_summary(run)
    rows = weeks[['Week', 'modeled_paid_hours', 'estimated_labor_cost_usd']].rename(columns={
        'modeled_paid_hours': 'Modeled paid hours', 'estimated_labor_cost_usd': 'Estimated wages',
    })
    treatments = weeks.week_start.map(lambda day: week_label(run, day))
    if treatments.notna().any():
        rows.insert(1, 'Status', treatments)
    return rows


def render_paid_weeks(run):
    from product_design_v201 import date_span

    st.header('Paid hours by week')
    rows = weekly_expense_rows(run)
    st.table(rows.style.format({
        'Modeled paid hours': lambda hours: f'{hours:,.1f}'.removesuffix('.0'),
        'Estimated wages': lambda wages: f'${wages:,.2f}'.removesuffix('.00'),
    }), border='horizontal', hide_index=True)

    cost = (run.get('audit') or {}).get('like_date_cost') or {}
    comp = cost.get('editable_overlap')
    if comp:
        end = pd.Timestamp(comp['end_exclusive']) - pd.Timedelta(days=1)
        retained = rf"\${comp['retained_wages_usd']:,.2f}".removesuffix('.00')
        revised = rf"\${comp['revised_wages_usd']:,.2f}".removesuffix('.00')
        st.caption(f"Same editable dates · {date_span(comp['start'], end)} · Prior {retained} · Updated {revised}")
    added = cost.get('appended_week')
    if added:
        end = pd.Timestamp(added['end_exclusive']) - pd.Timedelta(days=1)
        wages = rf"\${added['revised_wages_usd']:,.2f}".removesuffix('.00')
        st.caption(f"Added week · {date_span(added['start'], end)} · Estimated wages {wages}")


def render_economics(run,header):
    from visual_design_v202 import context_line
    header('','Business Insights','')
    if run is None:
        st.caption('Generate or reopen a plan to review modeled staffing costs.')
        st.button('Go to Staffing Planner',key='v203_business_empty',on_click=lambda:st.session_state.update(v2_nav='Setup & Run'))
        return
    context_line(run);plan=plan_totals(run);a,b,c=st.columns(3)
    a.metric('Estimated wages', f"${plan['wages']:,.2f}".removesuffix('.00'))
    b.metric('Paid trainer-hours', f"{plan['paid_hours']:,.1f}".removesuffix('.0'))
    c.metric('Modeled uncovered hours', f"{plan['uncovered_hours']:,.1f}".removesuffix('.0'))
    st.caption(f"Four-week total at ${plan['hourly_wage']:g}/hour · Excludes employer overhead")
    render_paid_weeks(run)
    reference = (run.get('location_context') or {}).get('optional_tables') or {}
    if reference.keys() & {'payment_fact', 'paid_shift_fact', 'credit_ledger'}:
        st.caption('Uploaded payment, payroll and credit tables are reference data. Estimates use modeled paid hours and the selected hourly wage.')
    if plan['capacity_limited_hours']>1e-6:st.warning(f"Forecast requirement exceeds the configured staffing limit by {plan['capacity_limited_hours']:,.1f} trainer-hours; this is included in the reported gap.")
    render_policy_comparison(run)
    with st.expander('Compare a manager-entered baseline'):
        render_baseline(run)
