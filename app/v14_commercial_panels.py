"""Optional aggregate evidence; core staffing never depends on commercial data."""
from pathlib import Path
import json
import pandas as pd
ROOT=Path(__file__).resolve().parents[1]

def latest():
    for p in sorted((ROOT/'outputs/final_release_v14').glob('*/analytics_index.json'),reverse=True):
        try:
            data=json.loads(p.read_text())
            if data.get('version')=='V14':return p.parent,data
        except (OSError,ValueError):continue
    return None,None

def business(include_reference=True):
    import streamlit as st
    folder,info=latest()


    with st.expander('Conditional retention economics'):
        a,b,c=st.columns(3)
        eligible=a.number_input('Eligible memberships in the scenario',min_value=1,value=100,key='v14_eligible')
        uplift=b.number_input('Assumed incremental retention improvement (%)',min_value=0.,max_value=100.,value=5.,key='v14_uplift')
        duration=c.number_input('Assumed additional retained months',min_value=1,value=3,key='v14_duration')
        a,b=st.columns(2)
        contribution=a.number_input('Assumed contribution per retained member-month ($)',min_value=0.,value=80.,key='v14_contribution')
        cost=b.number_input('Incremental intervention expenditure ($)',min_value=0.,value=500.,key='v14_intervention')
        from practicum.membership_intelligence import retention_economics
        result=retention_economics(eligible*uplift/100*duration,contribution,cost,eligible,duration)
        st.metric('Conditional net benefit',f"${result['conditional_net_benefit']:,.2f}")
        if result['break_even_incremental_member_months'] is not None:
            st.write(f"Break-even: {result['break_even_incremental_member_months']:.2f} additional retained member-months; required incremental retention improvement {result['required_incremental_retention_share']:.1%} under this assumed duration.")
        else:st.info('A positive incremental contribution is required to calculate break-even.')
        st.caption('Enter assumptions for paying accounts, contribution and intervention cost. Contribution excludes its defined variable costs. Each calculation subtracts intervention expenditure once.')
    if not folder or not include_reference:
        st.caption('Hypothetical assumptions only; not measured profit.')
        return
    with st.expander('Descriptive membership evidence and data gaps'):
        scorecard = pd.read_csv(folder/'membership/membership_scorecard.csv')
        columns = ['month', 'active_members', 'snapshot_net_change', 'reported_purchase_events', 'reported_renewal_events']
        st.dataframe(scorecard.loc[:, scorecard.columns.intersection(columns)].tail(12),hide_index=True,width='stretch')
        st.caption('The monthly counts and purchase and renewal records use different reporting units.')
        st.dataframe(pd.read_csv(folder/'membership/retrospective_account_engagement.csv'),hide_index=True,width='stretch')
        st.caption('All-service registration activity among positive-paying accounts. An account may contain multiple athletes.')
    with st.expander('Cost-service frontier research'):
        f=pd.read_csv(folder/'frontier/results.csv')
        st.dataframe(f[['origin','method','status','modeled_cost_usd','shortage_trainer_hours','paid_hours']],hide_index=True,width='stretch')
        st.caption('Identical origin-time forecasts. Realized outcomes are used only for retrospective evaluation. Infeasible cases are retained. This frontier does not select a plan using future bookings.')
    with st.expander('Interpretable workload sensitivity'):
        f=pd.read_csv(folder/'workload/conditional_workload_scenarios.csv')
        st.dataframe(f[['members','intensity_assumption','capacity','paid_hours','modeled_cost_usd','conditional_workload_gap_hours']],hide_index=True,width='stretch')
        st.caption('Historical workload per active-count proxy and time-of-week shares are held fixed by assumption. This is neither a causal growth forecast nor an expansion threshold. Capacities9–12 require another facility or hypothetical expansion and separate capital-cost assumptions.')
    p=folder/'financial_opportunities.json'
    if p.is_file():
        with st.expander('Financial opportunity register'):
            for row in json.loads(p.read_text()):
                if row['opportunity'] == 'Validate retention data before predictive targeting':
                    continue
                st.write('**'+row['opportunity']+'** — '+row['management_action']);st.caption(row['evidence']+' Validation: '+row['validation_status'])

def evidence():
    import streamlit as st
    folder,info=latest()
    if not folder:return
    st.subheader('Calibration and migration evidence')
    st.caption('Facility 1 retrospective research; not validation of another facility or an entered membership sensitivity.')
    st.write('The unchanged forecaster remains the production candidate. Residual adjustments are research: they can buy protection with extra cost and can worsen specific periods.')
    stat=pd.read_csv(folder/'calibration/statistics.csv');op=pd.read_csv(folder/'calibration/operations.csv')
    q=stat[(stat.segment=='overall')&(stat.scenario=='q90')][['origin','method','empirical_coverage','pinball_loss']].rename(columns={'origin':'Historical origin','method':'Method','empirical_coverage':'Q90 coverage','pinball_loss':'Quantile loss'})
    st.dataframe(q,hide_index=True,width='stretch',column_config={'Q90 coverage':st.column_config.NumberColumn(format='percent'),'Quantile loss':st.column_config.NumberColumn(format='%.2f')})
    st.caption('Retrospective rolling-origin results include previously examined periods and overlapping July/August horizons. This is not independent confirmation or an overall confidence percentage.')
    with st.expander('Q80/Q90/Q95 details and staffing consequences'):
        st.dataframe(stat,hide_index=True,width='stretch');st.dataframe(op,hide_index=True,width='stretch')
    with st.expander('Provider compatibility'):
        st.warning('The legacy target counts registrations in short sessions with15-minute session buffers. A cleaner trainer-led membership-athlete target needs a separately reviewed baseline; the table name alone does not establish semantic compatibility.')
        st.write('Direct CSV/ZIP validation and synthetic/reconstructed-history tests are implemented. A true provider export sample, approved service mapping, historical known-at evidence and migration reconciliation remain acceptance gates.')
