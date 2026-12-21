"""A conditional paying-account proxy illustration from a prior aggregate report.
This cannot establish causal demand, actual contribution margin or profits.
"""
from __future__ import annotations
from pathlib import Path
import math
import pandas as pd


def latest_membership_proxy(project_root):
    parent=Path(project_root)/'outputs'/'financial_decision_sprint'
    if not parent.exists():return None
    for p in sorted(parent.glob('*/monthly_membership_revenue_aggregate.csv'),reverse=True):
        try:
            t=pd.read_csv(p)
            if not {'monthly_frequency_membership_revenue_usd','positive_paying_client_months','month'}.issubset(t):continue
            n=float(pd.to_numeric(t['monthly_frequency_membership_revenue_usd']).sum())
            d=float(pd.to_numeric(t['positive_paying_client_months']).sum())
            if n>0 and d>0:
                return dict(amount=n/d,months=', '.join(t['month'].astype(str)),path=p.name)
        except (OSError,ValueError,TypeError,KeyError):pass
    return None


def render_membership_break_even(root, extra):
    import streamlit as st
    # Historical payment proxies are allowed ONLY in explicitly scoped Facility 1 history.
    from v20_workspace import _evidence_context
    context=_evidence_context()
    eligible=context.get('location_id')=='facility_1' and context.get('dataset_kind') not in ('synthetic',None)
    info=latest_membership_proxy(root or Path(__file__).resolve().parents[1]) if eligible else None
    if info:
        st.caption(f'Facility 1 historical payment proxy: ${info["amount"]:,.2f}/positive paying client-month. Not contribution margin.')
        a,b=st.columns(2)
        with a:share=st.select_slider('Assumed contribution share (%)',options=[20,40,60,80,100],value=60,key='wp_retention_contribution')/100
        with b:months=st.selectbox('Additional paying-account months assumed',[1,3,6],key='wp_retention_months')
        value=info['amount']*share*months
    else:
        st.caption('Hypothetical inputs only · no historical payment proxy applied')
        a,b=st.columns(2)
        amount=a.number_input('Assumed contribution per account-month ($)',min_value=0.,value=None,key='wp_manual_contribution')
        months=b.selectbox('Assumed additional months',[1,3,6],key='wp_manual_months')
        if amount is None or amount<=0:return
        value=amount*months
    needed=math.ceil(max(0,extra)/value) if value>0 else None
    st.caption(f'Under these assumptions: {needed} additional paying-account equivalents offset ${max(0,extra):,.0f} in modeled wages. Not actual retained memberships or verified profit.')
