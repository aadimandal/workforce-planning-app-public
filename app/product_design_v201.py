"""Presentation only: manager language and views over existing computed results."""
from html import escape
import pandas as pd
import streamlit as st
from gm_guidance_v18 import STAFFING_STRATEGY_LABELS, manager_strategy_label
from practicum.utils import strftime_portable
NAV_LABELS={'Overview':'Overview','Setup & Run':'Staffing Planner','Schedule Calendar':'Staffing Schedule','Booking Review':'Staffing coverage','Business Impact':'Business Insights'}
STRATEGIES={
 'q80':('payments',manager_strategy_label('q80'),'Plan for lower demand, with potentially fewer paid hours.'),
 'q90':('balance',manager_strategy_label('q90'),'Use the starting choice for a balance of wages and booking availability.'),
 'q95':('shield',manager_strategy_label('q95'),'Plan for higher demand, with potentially more paid hours.')}
PROTECTION_LABELS=STAFFING_STRATEGY_LABELS

def line_icon(name):
    shapes={'payments':'M3 5h18v14H3z M3 9h18 M16 14h3','balance':'M12 3v18 M4 7h16 M5 7l-3 7h6z M19 7l-3 7h6z M8 21h8','shield':'M12 2l8 4v6c0 5-8 10-8 10S4 17 4 12V6z','lock':'M6 10h12v11H6z M8 10V6a4 4 0 018 0v4','check':'M4 12l5 5L20 6','edit_calendar':'M4 5h16v15H4z M4 9h16 M8 2v6 M16 2v6 M8 15h8','event_available':'M4 5h16v15H4z M4 9h16 M12 12v6 M9 15h6'}
    return '<svg class="wp-icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="'+shapes.get(name,shapes['edit_calendar'])+'"/></svg>'

def start_update(run):
    context = run.get('location_context') or {}
    demo = context.get('dataset_kind') == 'synthetic'
    st.session_state.update(v2_nav='Setup & Run', v20_action='Try demo' if demo else 'Update an existing plan',
                            v201_view='Plan summary', v20_open_only=False)
    if demo:
        st.session_state['v20_demo_kind'] = 'Built-in sample'
        st.session_state['v20_demo_action'] = 'Update a saved demo plan'
    else:
        st.session_state['v20_pick_active_parent'] = True


def date_span(start, end):
    first, last = pd.Timestamp(start), pd.Timestamp(end)
    start_label = f"{first:%b} {first.day}" if first.year == last.year else f"{first:%b} {first.day}, {first.year}"
    return f"{start_label}–{last:%b} {last.day}, {last.year}"


def strategy_guide(q='q90',policy='Cost-efficient',compact=False):
    icon,title,detail=STRATEGIES[q]
    if not compact:
        st.markdown('<div class="wp-strategy">'+line_icon(icon)+'<strong>'+escape(title)+'</strong></div>',unsafe_allow_html=True)
        st.caption(detail)
    with st.expander('How does staffing protection work?'):
        for _,name,text in STRATEGIES.values():st.markdown(f'**{name}**\n\n{text}')
        st.write('The model estimates a range of potential workloads. Lower protection uses a lower workload threshold; higher protection plans for a higher threshold. Actual demand can exceed any forecast.')
        st.caption('Use Balanced as a starting point. Review the estimated wages and uncovered hours before choosing an option.')

    with st.expander('Scheduling approaches explained'):
        st.write('Protection chooses the workload to plan for. Scheduling approach chooses the permitted staffing pattern. Three protection levels × two approaches produce six alternatives when supported by the facility.')
        # Constraint illustration, rather than a fictional forecast or schedule.
        st.markdown('**Illustration of the reference rule, not a generated schedule**')
        st.markdown('<div class="wp-rule"><span>Cost-efficient<br><small>Feasible starts across opening hours</small></span><span>Peak-ready<br><small>Reference weekday 4–7 PM: no starts strictly inside window</small></span></div>',unsafe_allow_html=True)
        st.caption('The preserved reference Peak-ready rule restricts starts strictly after 4 PM and before 7 PM on weekdays. Existing feasibility rules still apply. This reference policy is not automatically approved for other facilities.')

def facility_summary(v):
    def clock(h):
        if h == 24:
            return '12:00 AM (next day)'
        return strftime_portable(pd.Timestamp('2000-01-01').replace(hour=int(h) % 24), '%-I:%M %p')
    st.caption(f"Weekdays {clock(v['weekday_open'])}–{clock(v['weekday_close'])} · Weekends {clock(v['weekend_open'])}–{clock(v['weekend_close'])}")
    st.caption(f"{v['min_trainers']}–{v['capacity']} trainers · up to {v['athletes_per_trainer']} athletes per trainer · ${v['hourly_rate']:g}/hour estimated cost")

def commitment_timeline(rows):
    stages = [
        ('Committed', rows[1]['From'], rows[2]['Through'], 'lock', 'Staffing stays unchanged.'),
        ('Editable', rows[3]['From'], rows[3]['Through'], 'edit_calendar',
         'Staffing is recalculated using updated booking demand.'),
        ('Added week', rows[4]['From'], rows[4]['Through'], 'event_available',
         'A new week of staffing is planned.'),
    ]
    html = '<div class="wp-timeline" role="list" aria-label="Weekly planning periods">'
    for label, first, last, icon, description in stages:
        css = 'wp-week protected' if label == 'Committed' else 'wp-week'
        html += (f'<div class="{css}" role="listitem"><strong>{line_icon(icon)}{label}</strong>'
                 f'<small>{escape(date_span(first, last))}</small>'
                 f'<small class="wp-week-description">{description}</small></div>')
    st.markdown(html+'</div>',unsafe_allow_html=True)


def comparison_preview(run):
    st.subheader('Compare other staffing options')
    from manager_plan_export import available_choices,manager_excel_bytes
    from workbook_design_v24 import workbook_filename
    rows=[];s=run['settings'];w=run['weekly'];base=w[(w.scenario==s.quantile)&(w.policy==s.policy)].estimated_labor_cost_usd.sum()
    for q,p in sorted(available_choices(run)):
        a=w[(w.scenario==q)&(w.policy==p)];c=run['coverage'];c=c[(c.scenario==q)&(c.policy==p)]
        cost=float(a.estimated_labor_cost_usd.sum())
        rows.append({'Staffing strategy':manager_strategy_label(q),'Scheduling approach':p,'Estimated expense ($)':cost,'Difference from active draft ($)':cost-base,'Paid hours':float(a.modeled_paid_hours.sum()),'Peak trainers':int(c.scheduled_trainers.max()),'Uncovered trainer-hours':float(a.uncovered_trainer_hours.sum())})
    scope=st.radio('Compare options',['All options','Same scheduling approach','Same staffing strategy'],horizontal=True,key='v202_compare_scope')
    shown=pd.DataFrame(rows)
    if scope=='Same scheduling approach':shown=shown[shown['Scheduling approach']==s.policy]
    elif scope=='Same staffing strategy':shown=shown[shown['Staffing strategy']==manager_strategy_label(s.quantile)]
    st.dataframe(shown.round(2),hide_index=True,width='stretch')
    pairs=sorted(available_choices(run));pair=st.selectbox('Preview an alternative',pairs,format_func=lambda x:manager_strategy_label(x[0])+' · '+x[1],key='v201_compare_pair')
    st.caption('Preview only · active and protected staffing stay unchanged.')
    st.download_button('Download alternative headcount preview (Excel .xlsx)',manager_excel_bytes(run,*pair),file_name=workbook_filename(run,*pair).removesuffix('.xlsx')+'_preview.xlsx',key='v201_preview_excel')

def render_demand(run,header):
    from visual_design_v202 import render_demand as render
    render(run,header)

def _application_guidance():
    st.markdown(
        'Use a **booking ZIP** from your data team to create a four-week staffing plan and a cumulative ZIP '
        'to update it each week. Use an optional **expected workload CSV** to review one week separately. '
        'The app recommends how many trainers to schedule. You review costs and coverage and assign employees.'
    )
    with st.expander('Find your way around'):
        st.markdown(
            '- **Overview** shows the selected plan, four-week cost, paid hours, peak recommended trainers, '
            'and gaps. Use **Open a saved plan**, **View schedule**, **Update plan**, or **Review next week’s demand**.\n'
            '- **Staffing Planner** is for creating or updating plans. **Try demo** is a practice workflow. '
            'Select any practice facility and choose **Load synthetic booking data**.\n'
            '- **Staffing Schedule** shows recommended headcounts by local half-hour. Choose a **Staffing option** '
            'and **Week**, then download the schedule.\n'
            '- **Staffing coverage** shows when the recommendation differs from forecast needs. '
            '**Business Insights** explains modeled wages and comparable options.\n'
            '- **Help & Documentation** has these instructions and **Understanding recommendations**. '
            'Use **Technical Evidence** for source checks and technical support. **Back to Overview** returns to the plan.'
        )
    st.header('Create a plan')
    with st.expander('Create a new plan', expanded=True):
        st.markdown(
            '1. Go to **Staffing Planner → Create a new plan**. Choose the **Facility** and confirm its hours '
            'and staffing assumptions in **Edit facility settings** if available.\n'
            '2. Use **Download data requirements (Word .docx)** to tell the data team which booking ZIP to send. '
            'Open it under **Upload booking data (ZIP .zip)** and review validation. '
            '**View data details** shows source and history dates where available.\n'
            '3. Choose a **Staffing strategy** and **Scheduling approach** where available. Under '
            '**Generate your plan**, check **Planning dates** against the intended Monday. In ordinary planning '
            'the validated booking ZIP determines that Monday. Ask for a corrected ZIP if it is wrong. '
            'Enter **Manager name** and confirm the facility settings and supplied data assumptions when prompted.\n'
            '4. Choose **Generate staffing plan**. A successful plan is saved locally. Check the recommended '
            'staffing, modeled gaps and wages. Use **Download headcount schedule (Excel .xlsx)** from the result '
            'or **Staffing Schedule**.\n\n'
            '**Synthetic practice:** choose **Try demo** and use the loaded booking data for April 7–May 4, 2025.'
        )
    with st.expander('Facility settings and closures'):
        st.markdown(
            '- **Facility** selects the operating location and its data scope. Confirm the local timezone '
            'with the data team. Use **Technical Evidence → Facility data and testing** for booking source '
            'details and **Local timezone**. Confirm actual operating hours locally for any future operational use.\n'
            '- Choose **Weekdays opening**, **Weekdays closing**, **Weekend days opening**, and **Weekend days closing** '
            'to set shared hours. **Apply to weekdays** or **Apply to weekend days** copies those hours into the daily rows. '
            'Adjust individual opening and closing times as needed. Choose **Closed** as the opening value for a regular closure.\n'
            '- Use **Special hours and closures** for a holiday or a one-day change. Select an **Exception date** and '
            '**Closed for the day**, or provide **Opening time** and **Closing time**. Choose **Add exception**. '
            'For an existing date, choose **Exception to change**, then **Edit exception** or **Remove exception**. '
            'Use **Save exception** to keep an edit or **Cancel edit** to leave the current entry in place.\n'
            '- **Minimum trainers while open** is the staffing floor. **Maximum concurrent trainers** is the approved '
            'staffing limit at a given time. A studio count describes the facility and cannot establish that limit. '
            '**Maximum workload units per trainer** sets how much booking workload one trainer can cover at a time. '
            '**Minimum active shift (hours)** excludes paid preparation and cleanup. '
            '**Estimated hourly trainer cost ($)** is the assumed wage per paid hour. Confirm locally before use.'
        )
    with st.expander('Update an existing plan'):
        st.markdown(
            '1. Each week ask the data team for one cumulative historical booking ZIP that includes the '
            'newly completed week. Open **Staffing Planner → Update an existing plan**, or choose **Update plan** '
            'in Overview. Select the matching **Saved plan**.\n'
            '2. Upload **Cumulative internal booking data (ZIP .zip)**. '
            'Review **View data details** and the commitment timeline. '
            'Confirm the updated source and the operating assumptions when prompted. Use **Review special hours and '
            'closures** where available, or inspect **Special hours and closures from the ZIP**. Committed '
            'staffing, shifts and protected operating hours stay in place.\n'
            '3. Click **Generate updated plan**. Check **Staffing gaps and changes**, **Same editable dates**, '
            'and **Preview the revised staffing schedule**. Examine the added week’s expense separately.\n'
            '4. Choose **Save weekly update** when satisfied, then **Download revised headcount schedule '
            '(Excel .xlsx)**. Use the saved revision for the next update.\n\n'
            '**Synthetic practice:** use the matching **Weekly_Update.zip** under `examples/` with the April 7–May 4, 2025 plan. April 7–13 elapses. '
            'The new horizon is April 14–May 11. April 14–27 is **Committed**, April 28–May 4 is **Editable**, and '
            'May 5–11 is the **Added week**. Generation automatically recalculates the editable and added weeks.'
        )
    with st.expander("Review next week's demand"):
        st.markdown(
            'Use this optional review when you have newer information about expected bookings. Compare a second '
            'schedule for one week while keeping your saved plan and commitments in place. Ordinary weekly updates '
            'use the cumulative booking ZIP.\n\n'
            '1. Open **Overview → Review next week\'s demand**. Choose **New review** if shown, then select '
            'the **Saved plan** and **Week** you want to review.\n'
            '2. Choose **Download demand-review template (CSV .csv)**. Send it to the data team with the '
            'Word guide. Ask for the total workload they expect, including bookings that are likely to '
            'arrive before the week ends. Bookings already received may be only part of that total.\n'
            '3. Upload the completed file under **Expected workload (CSV .csv)**. Check the **Expected workload '
            'preview** before proceeding. The data team should keep every template row and timestamp unchanged. '
            'A blank keeps the forecast. A whole-number entry supplies the expected total for that half-hour. '
            'Zero means no expected workload, and minimum staffing still applies.\n'
            '4. Choose **Generate proposal**. Compare the staffing gaps, paid hours and estimated wages for both '
            'schedules against the same expected workload. Open **Recommended shifts** to check timing.\n'
            '5. Choose **Save demand proposal** to keep the unapproved review under **Saved proposals**. Use '
            '**Download demand review (Excel .xlsx)** to share it for review.\n\n'
            '**Synthetic practice:** open the April 7–May 4, 2025 plan and download its demand review template. '
            'Enter hypothetical workload for one or more intervals and upload the completed CSV.'
        )
    with st.expander('Save, reopen and export'):
        st.markdown(
            '- Choose **Overview → Open a saved plan**, select **Saved plan**, review **Plan details** and '
            'choose **Open saved plan**. Plans and revisions are stored in the local app profile. '
            'Use the facility, range and option to identify the right record. A revision has a later '
            'four-week range and shows its protected, editable and added periods.\n'
            '- **Staffing option** previews another recommendation where available. It leaves the saved option '
            'and commitments in place. Use **Save this staffing option** where available to save the alternative '
            'separately. In **Overview → Compare other staffing options**, **Compare options** filters by approach '
            'or strategy. **Compare all calculated plans** opens this view from a planner result. '
            '**Detailed comparison charts & tables** expands the schedule comparison. **Preview an alternative** '
            'selects a comparison and **Download alternative headcount '
            'preview (Excel .xlsx)** exports it without saving.\n'
            '- **Download staffing schedule (Excel .xlsx)** in **Overview** exports the option on display. '
            'Use **Download headcount schedule (Excel .xlsx)** in **Staffing Schedule** for the selected '
            'option. In update review, use **Download revised headcount schedule (Excel .xlsx)** for the pending '
            'revision or **Download saved revision (Excel .xlsx)** when it is available for the saved selection.\n'
            '- In Excel, **Summary** gives the dates, plan status, modeled hours and wages. **Staffing Schedule** '
            'gives trainer headcounts by day and local half-hour. **Trainer Shifts** gives anonymous positions and paid '
            'shift details. Confirm availability, qualifications and applicable rules before assigning employees. '
            'Reopen a saved demand review through **Saved proposals → Saved proposal**. Its workbook says **Unapproved '
            'demand proposal**. Use **Technical Evidence** there for the detailed comparison workbook.'
        )
    with st.expander('Troubleshooting'):
        st.markdown(
            '- **Wrong facility or ZIP.** Match the facility in the planner, the upload and the saved plan. '
            'Extract the outer handover archive and upload the inner booking ZIP. Use **Clear uploaded file** '
            'where shown, then select the correct input.\n'
            '- **Missing history, duplicates, or wrong dates.** Open **View data details** if available. Ask the '
            'data team to check the dates, local hours and that every open half-hour appears once. Enter zero '
            'only when records confirm there were no eligible bookings.\n'
            '- **CSV timestamp or value rejected.** Download a fresh template for the correct saved plan and '
            'week. Ask the data team to change only the workload column and use zero, positive whole numbers '
            'or blanks. Upload the completed **.csv** file.\n'
            '- **Saved plan missing.** Open the app profile where the plan was saved and check the facility '
            'and dates. An unapproved proposal appears under **Saved proposals** in demand review.\n'
            '- **Invalid exception or protected staffing.** Check that the exception date is valid and '
            'unique. Leave protected dates unchanged in revisions. Choose opening and closing times on '
            'the hour or half-hour, with opening before closing. Ask the data team to resolve conflicts with the ZIP.\n'
            '- **Infeasible staffing or a forecast gap.** Review the confirmed hours, minimum shift length, '
            'trainer counts and staffing limit. Confirm the inputs with local management. Escalate workload '
            'above capacity and gaps on committed dates without exceeding the approved limit.\n'
            '- **Download missing or failed.** Generate or reopen a plan or proposal, check the export label '
            'and select a writable location. If an error persists, share the data validation message and '
            'the build identifier from **Technical Evidence → Provider & runtime information** with support.'
        )


def _understanding_recommendations():
    st.header('Weekly commitments')
    st.write('The ordinary update advances the plan by seven days. Two weeks of staffing stay committed, '
             'one overlapping week is recalculated, and one week is added. The new forecast can show gaps '
             'during committed staffing. Review those gaps with local management.')
    with st.expander('Staffing priorities and scheduling approaches'):
        st.markdown(
            '- **Control labor cost** plans for a lower workload level. It can use fewer paid hours '
            'and leaves less margin for unexpected demand.\n'
            '- **Balanced** uses a higher estimate of demand. It is the '
            'starting option for balancing staffing cost and availability.\n'
            '- **Prioritize availability** uses a still higher demand estimate. '
            'It can require more paid hours.\n\n'
            'The three strategies plan for different levels of booking demand. Actual coverage depends on '
            'bookings, hours and staffing limits. **Cost-efficient** allows feasible starts throughout open '
            'hours. **Peak-ready**, available at Practice Facility 1, avoids weekday starts after 4 p.m. and before 7 p.m. '
            'Use the approaches shown for your facility.'
        )
    with st.expander('Staffing Schedule and paid time'):
        st.caption('The plan pools eligible bookings. Review any sessions that require an exclusive trainer separately before assigning staff.')
        st.markdown(
            'The **Week** view shows how many trainers are recommended to work with athletes in each '
            'open half-hour. Closed and unavailable periods are labeled. Use the **Trainer Shifts** Excel '
            'sheet to see timing and paid hours for the anonymous positions. **Peak recommended trainers** '
            'is the highest active headcount scheduled in the plan.\n\n'
            '**Active hours** are time covering bookings. **Paid trainer-hours** include active time, '
            '15 minutes of preparation and 15 minutes of cleanup per continuous block, and paid gaps '
            'when successive assignments are less than an hour apart. The modeled paid-time limit is '
            '40 hours per anonymous weekly position. Confirm actual shifts and assignments locally.'
        )
    with st.expander('Staffing coverage and gaps'):
        st.markdown(
            'In **Staffing coverage**, select a **Date**. Solid green shows **Planned trainers**. Dashed '
            'dark navy shows the **Forecast requirement**. Dotted gray shows the **Staffing limit**. '
            'Amber shading marks a forecast shortfall. **Peak forecast requirement** shows the highest '
            'uncapped need in the displayed plan. **Forecast staffing coverage** is the share of forecast '
            'trainer-hours covered across the four weeks. **Uncovered trainer-hours** total the remaining '
            'gaps, including demand above the staffing limit.\n\n'
            'When the planned line meets demand, the estimate is fully staffed for that interval. Above '
            'the forecast line there is excess modeled staffing. Below it there is a gap. One missing '
            'trainer for half an hour is **0.5 modeled uncovered trainer-hours**. Use **Staffing gaps to '
            'review** and its dated buttons to jump to a period. Open **All review periods** if shown, '
            'or **Half-hour details** for exact counts. **View Staffing Schedule** returns to the schedule. '
            'An above-limit period needs operational review because the forecast requirement exceeds '
            'approved capacity. If a gap is within capacity, check whether timing or staffing can be adjusted.\n\n'
            'Historical forecast coverage measures how often past demand was within a forecast threshold. '
            'Feasible staffing coverage measures planned coverage against requirements within the staffing '
            'limit. An upcoming proposal compares both schedules with its supplied expected demand. '
            'Check what each percentage measures and which dates it covers before comparing results.'
        )
    with st.expander('Business Insights and wage comparisons'):
        st.markdown(
            'Open **Business Insights** after you create or reopen the plan. **Estimated wages** equals modeled '
            'paid trainer-hours multiplied by the plan’s hourly wage, excluding taxes, benefits and overhead. '
            '**Paid hours by week** shows wage estimates for each week. Top cards summarize the four-week '
            'plan. Review **Modeled uncovered hours** with every cost. The above-limit note explains any '
            'forecast requirements beyond configured capacity that are included in the gap.\n\n'
            '**Staffing expense comparison** compares Cost-efficient and Peak-ready where both are available '
            'at the same site, priority, dates and wage. Selected option bars are green and the alternative is '
            'gray. Read paid hours, estimated wages and uncovered hours. '
            'Overview’s **Wage and coverage comparison** summarizes the same option trade-off. '
            'Lower modeled wages can come with a higher gap. Compare both measures for the same period.\n\n'
            'For ordinary revisions, **Same editable dates** compares the shared editable week. **Added week** reports the new dates separately.\n\n'
            'Use **Business Insights → Compare a manager-entered baseline** to check '
            '**Potential modeled labor expense reduction**. It compares the selected plan’s estimated wages '
            'with a comparable amount you enter. Review the staffing gaps before deciding whether a lower '
            'estimate is workable. Actual payroll savings require separate evidence.\n'
            '1. Use the same dates in **Baseline period starts** and **Baseline period ends**.\n'
            '2. Choose **Baseline quantity** and enter **Comparable paid hours** or **Comparable wage expense ($)**. '
            'Enter the same wage in **Baseline hourly wage ($)**. Use only amounts that match the site, calendar, '
            'membership-training duties and how paid preparation and cleanup are counted. Confirm the scope with '
            '**I confirm the same facility, membership-training duties, calendar, wage basis and paid '
            'preparation/cleanup**.\n'
            '3. Review **Modeled wage reduction**, **Modeled wage increase**, or **No modeled wage change** '
            'alongside the plan’s gaps. **Paid-hour difference** is baseline hours minus selected plan hours. '
            'It is available when you enter hours. For **Expense difference**, subtract the plan’s estimated '
            'wages from the baseline wages, then divide by the baseline wages. With a $0 baseline, the app '
            'shows the dollar difference and marks the percentage unavailable. Enter a complete, matching baseline to compare.\n\n'
            '**Practice:** enter a comparable hypothetical wage baseline for your synthetic plan and compare the modeled expense and uncovered hours.'
        )
    with st.expander('Limitations and responsibilities'):
        st.write('Forecasts are estimates based on historical registrations. Booking counts can differ from '
                 'attendance and omit unmet or unregistered demand. Wages and expense differences are modeled. '
                 'Optional finance files are references where shown. A GM confirms the local rules, staffing '
                 'coverage, and who can work.')
        st.write('Obtain compliant files from the data team. The app reads local ZIPs. '
                 'This faculty edition contains synthetic inputs. Operational use requires confirmed local data '
                 'and operating rules.')


def render_help():
    """Return the selected section so the entry point can load evidence on demand."""
    st.button('Back to Overview', icon=':material/arrow_back:', key='v201_back',
              on_click=lambda: st.session_state.update(v201_help=False, v2_nav='Overview', v201_view='Plan summary'))
    section = st.selectbox(
        'Documentation section', ['Application guidance', 'Understanding recommendations', 'Technical Evidence'],
        key='v24_help_section',
    )
    if section == 'Application guidance':
        _application_guidance()
    elif section == 'Understanding recommendations':
        _understanding_recommendations()
    return section
