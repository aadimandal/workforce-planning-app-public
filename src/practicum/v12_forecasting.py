"""Fixed-configuration, chronological forecast/decision comparison (research only)."""
from dataclasses import replace
from time import perf_counter
import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingRegressor, RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import mean_pinball_loss

from practicum.stage2_engine import Settings, build_forecast, optimize_week, assign_week, QCOLS
from practicum.backtest_athlete_load import FEATURES, TARGET, prepare_features, add_calendar_features
from practicum.backtest_athlete_quantile_load import build_quantile_model
from practicum.stage2_engine import MEM_COLS
from practicum.replanning_validation import operating_slots

QUANTILES=(.5,.8,.9,.95)
MODELS=('seasonal_empirical','recent_empirical','recent_weighted','ridge_residual',
        'hist_gradient_boosting','quantile_gradient_boosting','quantile_forest')


def weighted_quantile(values, weights, quantiles):
    order=np.argsort(values);y=np.asarray(values)[order];w=np.asarray(weights)[order]
    if not len(y) or not np.isfinite(y).all() or (w<0).any() or w.sum()<=0:
        raise ValueError('Weighted quantiles require finite observations and positive total weight.')
    return np.interp(quantiles,np.cumsum(w)/w.sum(),y)


def feature_frames(history, settings, days=28, member_scenario=None):
    """Use only pre-origin data; future slot statistics stay frozen at origin."""
    origin=pd.Timestamp(settings.start)
    h=history[history.block_start_dt<origin].copy().sort_values('block_start_dt')
    if len(h)<1000:raise ValueError('At least 1000 pre-origin observations required.')
    train=prepare_features(h.copy())
    stamps=operating_slots(settings,days=days)
    future=pd.DataFrame({'block_start_dt':stamps,'slot_date':stamps.normalize(),
                         'week_start':stamps.normalize()-pd.to_timedelta(stamps.dayofweek,unit='D'),
                         'month':stamps.to_period('M').to_timestamp(),'weekday_num':stamps.dayofweek,
                         'hour':stamps.hour,'minute':stamps.minute,'clock':stamps.strftime('%H:%M:%S')})
    future=add_calendar_features(future)
    future['trend_days']=(future.block_start_dt-h.block_start_dt.min()).dt.days
    hist=h.assign(clock=h.block_start_dt.dt.strftime('%H:%M:%S'))
    stats={}
    for key,g in hist.groupby(['weekday_num','clock']):
        y=g[TARGET]
        stats[key]=[y.mean(),y.tail(4).mean() if len(y)>=2 else np.nan,
                    y.tail(8).mean() if len(y)>=3 else np.nan,y.tail(8).std() if len(y)>=3 else np.nan]
    for i,col in enumerate(['slot_mean_prior','slot_mean_4_prior','slot_mean_8_prior','slot_std_8_prior']):
        future[col]=[stats.get((r.weekday_num,r.clock),[np.nan]*4)[i] for r in future.itertuples()]
    monthly=h[['month',*MEM_COLS]].sort_values('month').drop_duplicates('month',keep='last')
    monthly=monthly[monthly.month<origin.to_period('M').to_timestamp()]
    if monthly.empty:raise ValueError('No completed membership month before origin.')
    source=monthly.iloc[-1]
    for col in MEM_COLS:future['lag1_'+col]=source[col]
    future['membership_feature_source_month']=source['month']
    if member_scenario is not None:
        if not np.isfinite(member_scenario) or member_scenario<=0:raise ValueError('Membership scenario must be positive.')
        future['lag1_active_members']=float(member_scenario)
    return h,train,future


def predict_candidates(history,settings,models=MODELS):
    h,train,future=feature_frames(history,settings)
    X=train[FEATURES];y=train[TARGET];XF=future[FEATURES]
    predictions={};runtimes={}
    for name in models:
        t=perf_counter()
        if name in ('seasonal_empirical','recent_empirical','recent_weighted'):
            lookup={}
            for key,g in h.groupby(['weekday_num','slot_time']):
                sample=g if name=='seasonal_empirical' else g.tail(8)
                weights=np.ones(len(sample)) if name!='recent_weighted' else .85**np.arange(len(sample)-1,-1,-1)
                lookup[key]=weighted_quantile(sample[TARGET].to_numpy(),weights,QUANTILES)
            fallback=np.quantile(y,QUANTILES)
            pred=np.array([lookup.get((r.weekday_num,r.clock[:5]),fallback) for r in future.itertuples()])
        elif name=='ridge_residual':
            cutoff=pd.Timestamp(settings.start)-pd.Timedelta(weeks=8)
            fit=train.block_start_dt<cutoff
            if fit.sum()<500:raise ValueError('Insufficient chronological Ridge calibration history.')
            model=make_pipeline(SimpleImputer(add_indicator=True),StandardScaler(),Ridge(alpha=10.))
            model.fit(X.loc[fit],y.loc[fit]);res=y.loc[~fit].to_numpy()-model.predict(X.loc[~fit])
            pred=model.predict(XF)[:,None]+np.quantile(res,QUANTILES)[None,:]
        elif name=='hist_gradient_boosting':
            # Production quantiles come directly from the preserved engine.
            official,_=build_forecast(h,settings)
            median=build_quantile_model(.5).fit(X,y).predict(XF)
            pred=np.column_stack([median,*[official[q].to_numpy() for q in QCOLS]])
        elif name=='quantile_gradient_boosting':
            imputer=SimpleImputer(add_indicator=True);xt=imputer.fit_transform(X);xf=imputer.transform(XF)
            pred=np.column_stack([GradientBoostingRegressor(loss='quantile',alpha=q,n_estimators=100,
                learning_rate=.05,max_depth=2,min_samples_leaf=25,random_state=42).fit(xt,y).predict(xf) for q in QUANTILES])
        elif name=='quantile_forest':
            imputer=SimpleImputer(add_indicator=True);xt=imputer.fit_transform(X);xf=imputer.transform(XF)
            forest=RandomForestRegressor(n_estimators=48,max_depth=8,min_samples_leaf=25,random_state=42,n_jobs=1).fit(xt,y)
            leaves=forest.apply(xt);new=forest.apply(xf);target=y.to_numpy();maps=[]
            for j in range(leaves.shape[1]):maps.append({leaf:target[leaves[:,j]==leaf] for leaf in np.unique(leaves[:,j])})
            rows=[]
            for row in new:
                samples=[maps[j][leaf] for j,leaf in enumerate(row)]
                values=np.concatenate(samples);weights=np.concatenate([np.full(len(v),1/len(v)) for v in samples])
                rows.append(weighted_quantile(values,weights,QUANTILES))
            pred=np.asarray(rows)
        else:raise ValueError('Unknown forecasting candidate: '+name)
        pred=np.maximum(0,pred)
        # Preserve the production engine's three sorted quantiles exactly.
        if name!='hist_gradient_boosting':pred=np.sort(pred,axis=1)
        result=future[['block_start_dt','week_start','membership_feature_source_month']].copy()
        result[['point','q80','q90','q95']]=pred
        for q in QCOLS:result[q+'_trainers']=np.maximum(settings.min_trainers,np.ceil(result[q]/settings.athletes_per_trainer)).astype(int)
        predictions[name]=result;runtimes[name]=perf_counter()-t
    return predictions,runtimes


def statistical_metrics(frame):
    actual=frame.actual.to_numpy(float);point=frame.point.to_numpy(float);error=point-actual
    out=dict(intervals=len(frame),mae=float(np.abs(error).mean()),rmse=float(np.sqrt(np.mean(error**2))),
             wape=float(np.abs(error).sum()/actual.sum()) if actual.sum()>0 else None)
    for q,nominal in [('q80',.8),('q90',.9),('q95',.95)]:
        out[q+'_pinball']=float(mean_pinball_loss(actual,frame[q],alpha=nominal))
        out[q+'_calibration']=float(np.mean(actual<=frame[q]))
    return out


def operational_metrics(forecast,observed,settings,q):
    paid=0.;coverage=[];started=perf_counter()
    for _,week in forecast.groupby('week_start'):
        shifts,cov=optimize_week(week,q,settings.capacity,settings.min_shift_hours,settings.hourly_rate,settings.policy)
        assigned,workers=assign_week(shifts);paid+=workers.total_paid_hours.sum();coverage.append(cov)
    cov=pd.concat(coverage).sort_values('block_start_dt')
    joined=cov.merge(observed[['block_start_dt',TARGET]],on='block_start_dt',validate='one_to_one')
    actual=np.maximum(settings.min_trainers,np.ceil(joined[TARGET].to_numpy()/settings.athletes_per_trainer))
    scheduled=joined.scheduled_trainers.to_numpy();unmet=np.maximum(actual-scheduled,0)
    return dict(intervals=len(cov),shortage_trainer_hours=float(unmet.sum()*.5),
        excess_trainer_hours=float(np.maximum(scheduled-actual,0).sum()*.5),paid_hours=float(paid),
        modeled_cost_usd=float(paid*settings.hourly_rate),observed_proxy_coverage=float(np.mean(unmet==0)),
        above_capacity_hours=float(np.maximum(actual-settings.capacity,0).sum()*.5),
        capacity_violations=int((scheduled>settings.capacity).sum()),runtime_seconds=perf_counter()-started)


def compare_forecasts(history,origins=('2026-04-20','2026-05-18','2026-07-20'),models=MODELS,progress=print):
    stats=[];operations=[];all_predictions=[];audits=[]
    for index,origin in enumerate(origins):
        s=Settings(start=origin,compare_all_quantiles=False,compare_policies=False)
        expected=operating_slots(s);observed=history[history.block_start_dt.isin(expected)]
        if len(observed)!=len(expected):raise ValueError('Missing evaluation outcomes; choose complete historical horizons.')
        progress('Forecast comparison origin '+origin,flush=True)
        preds,times=predict_candidates(history,s,models)
        past=history[history.block_start_dt<pd.Timestamp(origin)]
        recent=past[past.block_start_dt>=pd.Timestamp(origin)-pd.Timedelta(weeks=8)]
        earlier=recent[recent.block_start_dt<pd.Timestamp(origin)-pd.Timedelta(weeks=4)][TARGET].mean()
        latest=recent[recent.block_start_dt>=pd.Timestamp(origin)-pd.Timedelta(weeks=4)][TARGET].mean()
        regime='rising' if latest>earlier*1.15 else 'falling' if latest<earlier*.85 else 'stable'
        for name,f in preds.items():
            progress('  candidate '+name,flush=True)
            joined=f.merge(observed[['block_start_dt',TARGET]],on='block_start_dt',validate='one_to_one').rename(columns={TARGET:'actual'})
            joined['model']=name;joined['origin']=origin;joined['split']='holdout' if index==len(origins)-1 else 'validation'
            joined['horizon_week']=((joined.block_start_dt-pd.Timestamp(origin)).dt.days//7+1)
            joined['day_type']=np.where(joined.block_start_dt.dt.dayofweek<5,'weekday','weekend')
            t=joined.block_start_dt.dt;joined['peak']=np.where(((t.dayofweek<5)&t.hour.between(16,18))|((t.dayofweek>=5)&t.hour.between(10,12)),'proposed_peak','other')
            joined['regime']=regime;all_predictions.append(joined)
            for segment,group in [('overall',joined),*[(f'horizon_{k}',g) for k,g in joined.groupby('horizon_week')],*joined.groupby('day_type'),*joined.groupby('peak')]:
                stats.append(dict(origin=origin,split=joined.split.iloc[0],model=name,segment=segment,regime=regime,fit_predict_seconds=times[name],**statistical_metrics(group)))
            for q in QCOLS:
                operations.append(dict(origin=origin,split=joined.split.iloc[0],model=name,scenario=q,policy=s.policy,**operational_metrics(f,observed,s,q)))
            audits.append(dict(origin=origin,model=name,training_max=str(past.block_start_dt.max()),
                               membership_source=str(f.membership_feature_source_month.max()),evaluation_start=str(f.block_start_dt.min()),
                               training_rows=len(past),future_outcomes_used_for_fit=False))
    return dict(statistics=pd.DataFrame(stats),operations=pd.DataFrame(operations),predictions=pd.concat(all_predictions,ignore_index=True),audit=pd.DataFrame(audits))
