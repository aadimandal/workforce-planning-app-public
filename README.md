# Workforce Planning Application

A Purdue MSBAIM Industry Practicum application for recommending trainer headcounts in 30-minute intervals across a four-week horizon. Managers compare staffing options, review uncovered demand and modeled wages, and export the schedule. Managers assign employees separately. All included bookings and facility profiles are synthetic.

[Project website](https://aadimandal.github.io/workforce-planning-website/) · [Review walkthrough](docs/Faculty_Review.md) · [Input contract](docs/Input_Contract.md) · [Methodology](docs/Methodology.md)

## Business problem

Managers need to schedule enough trainers for uneven booking demand while keeping paid hours within budget. The planner shows the cost and coverage trade-offs of each staffing option before a manager approves a schedule. Weekly updates use newly completed booking history and protect staffing already committed.

## What the application does

- Forecasts eligible buffered registrations using Histogram Gradient Boosting with Q80, Q90 and Q95 demand protection.
- Uses mixed-integer optimization to select pooled trainer coverage with shift-duration and capacity constraints. An anonymous assignment step accounts for paid blocks and weekly paid-hour limits.
- Updates a saved plan weekly. The first two weeks of the new horizon retain their commitments. The third is replanned and the fourth is added.
- Compares strategy, coverage and modeled wages. Exports half-hour headcounts and supporting shifts in Excel. Next-week demand review saves a separate, unapproved proposal.

![Synthetic four-week staffing plan in the Workforce Planning interface](docs/screenshots/synthetic-plan.png)

[View the synthetic strategy comparison screenshot](docs/screenshots/synthetic-comparison.png).

## Technical architecture

| Component | Responsibility |
| --- | --- |
| [Streamlit application](app/workforce_planner.py) | Review bookings, compare options, save plans and export schedules. |
| [Registration model](src/practicum/registration_profile.py) | Validate operating history, build pre-origin features and forecast four weeks of workload. |
| [Staffing engine](src/practicum/stage2_engine.py) | Select feasible shift patterns and calculate paid hours for anonymous trainer positions. |
| [Weekly replanning](app/sequential_replanning_v101.py) | Preserve committed staffing and recalculate editable dates from cumulative history. |
| [Synthetic generator](scripts/generate_practice.py) and [tests](tests/) | Reproduce the practice files and verify the 24 supported staffing combinations. |

## Install and run

Use Python 3.12. The tested environment is Apple silicon macOS. To use an approved source archive, extract it and start in its root folder. For a Git checkout, run:

```sh
git clone https://github.com/aadimandal/workforce-planning-app-public.git
cd workforce-planning-app-public
```

From the project root:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip check
PYTHONPATH=src:app python -m streamlit run app/workforce_planner.py --server.address 127.0.0.1 --server.port 8502 --browser.gatherUsageStats false
```

Open [the local application](http://127.0.0.1:8502/). Keep the terminal running. The app stores plans and proposals in the Git-ignored `outputs/` directory.

## Try the synthetic workflow

1. Select **Staffing Planner → Try demo**, choose a practice facility and load synthetic bookings. Confirm the assumptions and generate a plan.
2. Compare options from **Overview** and export the headcount schedule. Practice Facility 1 supports Cost-efficient and Peak-ready under all three strategies. The other six offer Cost-efficient under all three strategies.
3. Choose **Update an existing plan**. For the first revision use the matching example folder’s `Weekly_Update.zip`. Save the revision, reopen it as the new parent, and upload `Weekly_Update_2.zip` for the next revision.
4. Follow the [review walkthrough](docs/Faculty_Review.md) to verify dates and commitments, reopen saved plans, and try demand review.

Regenerate the 21 synthetic ZIPs and run the verification suite from the activated environment:

```sh
PYTHONPATH=src python scripts/generate_practice.py
git diff --exit-code -- examples/
OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 PYTHONPATH=src:app python -m unittest discover -s tests -v
```

## Interpret the results

In the screenshot, the Balanced / Cost-efficient plan for Practice Facility 1 uses 830 paid trainer-hours at an assumed $20 per hour, or $16,600 in modeled wages. It shows zero uncovered trainer-hours against that synthetic forecast. The example illustrates how to reconcile the Excel totals. It does not measure actual payroll, realized coverage or savings.

Compare options using the same facility, dates, operating hours and wage basis. Review uncovered hours alongside expense. Use the interval schedule to locate gaps and check the protected dates before approving an update. For operational use, confirm local capacity, staffing rules and employee availability.

## Limitations

Registration counts are a workload proxy. Model estimates are conditional on the supplied calendar, capacity, wage and workload assumptions. Estimated wages exclude taxes, benefits and overhead. Synthetic runs do not establish forecast calibration, actual savings, roster feasibility or operational approval. The bundled data uses Eastern and Central time zones to exercise local-time validation. Windows and independent native installation have not been verified.

## Team and faculty advisor

Developed collaboratively by a four-member Purdue MSBAIM Industry Practicum team, integrating business analysis, data preparation, demand forecasting, workforce optimization, application development, validation, and client communication.

- Aaditya Mandal
- Cole Richard Bailey
- Nivedita Sudhir Patil
- Omkar Kulkarni

**Faculty Advisor** Professor Prateek Jaiswal.

## References

- [Scikit-learn Histogram Gradient Boosting](https://scikit-learn.org/stable/modules/generated/sklearn.ensemble.HistGradientBoostingRegressor.html)
- Virtanen et al. (2020), *SciPy 1.0: Fundamental algorithms for scientific computing in Python*. [DOI](https://doi.org/10.1038/s41592-019-0686-2)
- Huangfu and Hall (2018), *Parallelizing the dual revised simplex method*. [DOI](https://doi.org/10.1007/s12532-017-0130-5)
- Dantzig (1954), *A comment on Edie’s “Traffic delays at toll booths”*. [DOI](https://doi.org/10.1287/opre.2.3.339)
