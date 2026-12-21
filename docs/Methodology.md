# Methodology and design decisions

## Scope and architecture

The application forecasts pooled booking workload and recommends trainer headcount across a four-week horizon. It uses a fixed quantile model, a rolling commitment policy, and manager-facing Excel workbooks.

| Layer | Entry point | Responsibility |
| --- | --- | --- |
| Streamlit | [workforce_planner.py](../app/workforce_planner.py) | Planner, schedules, coverage, scenario review and Business Insights |
| Service | [v20_planning.py](../app/v20_planning.py) | Intake routing, save and reopen, option selection and revision orchestration |
| Registration | [registration_profile.py](../src/practicum/registration_profile.py) | Package validation, point-in-time features, quantile forecasts and construction of pooled plans |
| Staffing engine | [stage2_engine.py](../src/practicum/stage2_engine.py) | Shift multiset, aggregate half-hour coverage and anonymous paid-time assignment |
| Revisions | [sequential_replanning_v101.py](../app/sequential_replanning_v101.py) | History continuity, commitment protection, lineage and like-date comparison |
| Reporting | [manager_workbook.py](../app/manager_workbook.py) and [demand_review.py](../app/demand_review.py) | Excel reconciliation and separate, unapproved demand proposals |

## Forecasting and staffing requirements

The target is the integer count of eligible buffered registrations in a local operating half-hour. It is a service workload proxy. No membership features or named workers enter the registration model. The application fits a Histogram Gradient Boosting regressor separately for the median and each of Q80, Q90 and Q95. Quantile loss penalizes underprediction more heavily as the quantile rises. The fixed configuration uses a learning rate of 0.05, at most 250 boosting iterations, at most 15 leaves, 30 observations minimum per leaf, L2 regularization of 1 and random seed 42.

Calendar and within-day features are combined with prior same-weekday/time workload statistics, including recent four- and eight-observation summaries. At each planning origin only pre-origin observations supply those statistics. The three planning quantiles are sorted within each interval to prevent crossing. The manager selects a demand-protection strategy, and the application retains the released model and parameters across all three. There is no automatic candidate-model tournament in the planner.

The uncapped requirement is the larger of the minimum number of trainers and the forecast workload divided by the configured units per trainer, rounded up. In the practice data the staffing floor is two trainers and the ratio is four workload units per trainer. Headcount is pooled across eligible work.

## Shift selection and assignment

SciPy's [MILP solver](https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.milp.html) selects integer counts of feasible contiguous shift patterns. Candidate shifts follow the open calendar and minimum duration. Coverage must meet the requirement capped at concurrent capacity and cannot exceed that capacity. Demand above capacity remains visible as uncovered demand. Peak-ready removes weekday starts strictly between 4 p.m. and 7 p.m. where that approach is available. Cost-efficient retains the feasible starts permitted by the open calendar.

The objective charges active hours plus a half-hour allowance per candidate shift and a small per-shift tie-break cost. After shift selection, an anonymous assignment step favors continuity and verifies no overlap and at most 40 paid hours per worker per week. Active time, short paid gaps, and 15 minutes each for preparation and cleanup of each continuous paid block determine final paid hours. The modeling objective and the reported paid-time calculation serve different purposes. The solution uses the configured solver time limit and relative gap tolerance. It does not certify employee availability, breaks, payroll or labor-law compliance.

## Rolling updates and financial interpretation

Advance the origin by one Monday using complete cumulative history. The accepted history prefix and operating times in the protected interval must still match the saved parent. The first two weeks of the revised horizon carry forward the old headcounts, shifts and paid-time assignments. The third week is reoptimized and the fourth week is added. Refreshed demand can increase or reduce measured gaps within unchanged commitments. A revision is saved with parent and root identifiers and input fingerprints. A demand proposal uses separate storage.

Total estimated wages equal paid hours times the assumed hourly rate. Uncovered trainer-hours equal the sum of the positive requirement-minus-staffing gaps times 0.5. Staffing coverage measures how much of the forecast trainer-hour requirement is covered. A capacity-feasible coverage measure instead bounds the requirement by facility capacity. Forecast quantile coverage measures workload observations at or below a predicted quantile. These measures have different denominators. Compare wages on matching dates and wage assumptions, and account for the newly added week separately. Labor expense excludes taxes, benefits and overhead. A modeled difference is not a verified saving.

## Historical evaluation methodology

For an authorized evaluation, freeze the workload definition, calendar, facility settings and release version. Choose Monday origins before looking at outcomes. For each origin use the complete data that would have been available at that cutoff and hold out the ensuing operating intervals. Treat reconstructions from a later export as retrospective when historical source availability is unverified. Compare methods on the same observed intervals. Retain only supported, matched observations and report all exclusions.

Use median MAE and WAPE for point error, with WAPE undefined when observed workload sums to zero. For each quantile report pinball loss and empirical coverage alongside the nominal quantile. A simple same-weekday/time historical median can serve as a point benchmark. Use compatible quantile estimates and the same data cutoff for a probabilistic benchmark. Assess staffing separately by applying the same settings, commitments and cost assumptions to each comparison. Report uncapped gaps, capacity-feasible gaps, paid hours and modeled wages by horizon and facility. Avoid counting shared observations in overlapping windows as independent evidence.

The repository ships a deterministic software exercise and no client evaluation records. A synthetic result cannot establish historical forecast calibration, a realistic hourly wage, a deployment approval or a business outcome.
