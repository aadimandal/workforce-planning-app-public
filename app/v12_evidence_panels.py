"""Read local aggregate findings on existing pages; research stays separate."""
from pathlib import Path
import json
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]

def latest_release(root=ROOT):
    for p in sorted((Path(root)/'outputs/final_release_v12').glob('*/analytics_index.json'),reverse=True):
        try:
            info=json.loads(p.read_text())
            if info.get('version')=='V12':return p.parent,info
        except (OSError,ValueError):continue
    return None,None

def render_business():
    import streamlit as st
    folder,info=latest_release()
    if not folder:return
    st.subheader('Business evidence and planning assumptions')
    st.caption('Archived Facility 1 reference findings. These are not another facility\'s results or the active plan\'s realized outcomes.')
    st.caption('Observed exports, modeled staffing costs and conditional financial scenarios are shown separately.')
    f=json.loads((folder/'experiments/finance/summary.json').read_text())
    with st.expander('Observed financial evidence'):
        st.write('Trainer-only payroll totals cannot be verified because trainer/front-desk roles are incomplete. Transaction and membership-payment streams overlap and are not added together.')
        frame=pd.read_csv(folder/'experiments/finance/observed_monthly_financials.csv')
        st.dataframe(frame.tail(12),hide_index=True,width='stretch')
        st.caption('Known-value export subtotals; rows with incomplete payroll have unavailable ratios. These are not audited trainer-profit measures.')
    with st.expander('Conditional financial break-even'):
        a,b,c=st.columns(3)
        extra=a.number_input('Additional staffing cost ($)',min_value=0.,value=500.,key='v12_extra')
        contribution=b.number_input('Contribution per genuinely incremental paid booking ($)',min_value=0.,value=20.,key='v12_booking_margin')
        member_margin=c.number_input('Assumed incremental contribution per retained member-month ($)',min_value=0.,value=100.,key='v12_member_margin')
        months=st.number_input('Additional retained months assumed',min_value=1,value=3,key='v12_months')
        if contribution>0 and member_margin>0:
            from practicum.v12_business import break_even
            result=break_even(extra,contribution,member_margin,months)
            st.write(f"Break-even requires {result['incremental_paid_bookings']} genuinely incremental paid bookings, or {result['incremental_retained_members']} additional memberships retained under these assumptions.")
        else:st.info('A positive incremental contribution is required to calculate break-even.')
        st.caption('These contributions are editable assumptions. An extra membership-credit visit does not itself create extra revenue. No monetary value is assigned to shortages.')
    with st.expander('Membership growth and capacity scenarios'):
        count=st.number_input('Active membership count',min_value=1,value=350,step=1,key='v12_membership_count')
        st.caption('A forward planning assumption. Historical membership snapshots remain unchanged.')
        table=pd.read_csv(folder/'experiments/strategy/membership_capacity.csv')
        exact=table[table.members==count]
        if exact.empty:st.info('This completed study uses 50-member steps from 200 to 500. No measured estimate is available for the entered value.')
        else:
            simple=exact[['capacity','paid_hours','modeled_cost_usd','forecast_gap_hours','forecast_coverage','outside_training_membership']].rename(columns={'capacity':'Capacity','paid_hours':'Paid trainer-hours','modeled_cost_usd':'Modeled cost ($)','forecast_gap_hours':'Forecast gap (h)','forecast_coverage':'Forecast need covered','outside_training_membership':'Outside training range'})
            st.dataframe(simple,hide_index=True,width='stretch')
            with st.expander('Full scenario assumptions and outputs'):st.dataframe(exact,hide_index=True,width='stretch')
        st.warning('Capacities 9–12 require hypothetical expansion or another facility. Current Facility 1 capacity is eight. Flat forecasts beyond the training range do not prove growth can be absorbed.')
        with st.expander('Prepare one vendor-neutral interval export'):
            upload=st.file_uploader('Consolidated membership activity (CSV .csv)',type=['csv'],key='v12_neutral_upload')
            location=st.text_input('Location identifier in the file',value='facility_1',key='v12_neutral_location')
            if upload:
                try:
                    from practicum.vendor_neutral import compile_interval_export
                    from practicum.stage2_engine import Settings,read_and_validate_panel
                    history,_=read_and_validate_panel()
                    current=st.session_state.get('stage2_v2_run')
                    settings=current['settings'] if current else Settings(start='2026-11-16')
                    prepared=compile_interval_export(upload.getvalue(),settings,location,count,history)
                    for message in prepared['warnings']:st.warning(message)
                    st.dataframe(prepared['panel'][['block_start_dt','core_registrations_load']].head(12),hide_index=True)
                    st.download_button('Download prepared operating history (CSV .csv)',prepared['panel'].to_csv(index=False).encode(),file_name='prepared_operating_history.csv',mime='text/csv',key='v12_neutral_download')
                    st.caption('Use the prepared file in Setup & Run. Historical monthly snapshots are still required; missing snapshots stop forecasting. The entered current count stays a labeled scenario assumption.')
                except (ValueError,KeyError,TypeError,OSError) as error:st.error('Export could not be prepared: '+str(error))
    st.subheader('Recommended decisions')
    for i,r in enumerate(info['recommendations'],1):
        with st.expander(f'{i}. '+r['action']):
            for key,label in [('evidence','Evidence'),('modeled_benefit','Modeled benefit'),('tradeoff','Tradeoff'),('assumptions','Assumptions'),('limitations','Limitations')]:st.write(f"**{label}:** {r[key]}")

def render_model_evidence():
    import streamlit as st
    folder,info=latest_release()
    if not folder:return
    st.subheader('Historical model and staffing evaluation')
    st.caption('Facility 1 reference evaluation; other facilities need their own validation.')
    st.write('Keep the current forecaster with provisional Q90 protection. Refresh the data and monitor observed coverage before changing the forecasting method.')
    stat=pd.read_csv(folder/'experiments/forecasting/statistics.csv')
    main=stat[stat.segment=='overall'].groupby(['split','model'])[['mae','rmse','wape','q80_pinball','q90_pinball','q95_pinball','q80_calibration','q90_calibration','q95_calibration']].mean().reset_index()
    simple=main[['split','model','mae','q90_calibration']].copy()
    simple['model']=simple.model.replace({'hist_gradient_boosting':'Current forecaster','quantile_forest':'Leaf-distribution forest','quantile_gradient_boosting':'Quantile boosting','seasonal_empirical':'Seasonal history','recent_empirical':'Recent history','recent_weighted':'Weighted recent history','ridge_residual':'Regularized regression'})
    simple=simple.rename(columns={'split':'Evaluation','model':'Forecast method','mae':'Mean error','q90_calibration':'Q90 coverage'})
    st.dataframe(simple,hide_index=True,width='stretch',column_config={'Mean error':st.column_config.NumberColumn(format='%.2f'),'Q90 coverage':st.column_config.NumberColumn(format='percent')})
    st.caption('Mean error is the average absolute error in concurrent athlete load. Q90 coverage is the observed share of loads below the Q90 forecast.')
    st.caption('Validation: April 20 and May 18, 2026. Later holdout: July 20, 2026. All candidates use the same historical intervals.')
    with st.expander('Full statistical metrics and model-selection detail'):
        st.write(info['model_selection']['production_recommendation']);st.dataframe(main,hide_index=True,width='stretch')
    st.caption('Calibration is observed quantile coverage on specified historical periods. It is not an overall confidence score.')
    with st.expander('Errors by horizon, day type and peak period'):
        st.dataframe(stat[['origin','split','model','segment','intervals','mae','rmse','q90_calibration']],hide_index=True,width='stretch')
    with st.expander('Downstream staffing outcomes'):
        st.dataframe(pd.read_csv(folder/'experiments/forecasting/operations.csv'),hide_index=True,width='stretch')
    with st.expander('Sequential, rule-based and experimental RL results'):
        st.dataframe(pd.read_csv(folder/'experiments/adaptive/metrics.csv'),hide_index=True,width='stretch')
        st.dataframe(pd.read_csv(folder/'experiments/adaptive/matched_budget_coverage.csv'),hide_index=True,width='stretch')
        st.write('The four-profile RL action set did not beat the tested rule-control envelope at matched budget or coverage. Sequential MILP remains recommended. Reward preferences are dimensionless research choices.')
    st.caption('Finalized bookings are a demand proxy. Missing payroll roles, censored demand, stale inputs, limited held-out periods and out-of-range membership scenarios limit business conclusions.')
