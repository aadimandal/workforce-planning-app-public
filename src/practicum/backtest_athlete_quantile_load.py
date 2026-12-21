from pathlib import Path

import numpy as np
import pandas as pd

from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.metrics import mean_pinball_loss

from practicum.backtest_athlete_load import (
    FEATURES,
    TARGET,
    load_panel,
    prepare_features,
)


ROOT = Path(__file__).resolve().parents[2]

INTERIM = ROOT / "data" / "interim" / "integration"
OUTPUTS = ROOT / "outputs" / "newsvendor_readiness"

INTERIM.mkdir(parents=True, exist_ok=True)
OUTPUTS.mkdir(parents=True, exist_ok=True)


BACKTEST_START = pd.Timestamp("2026-01-05")

QUANTILES = {
    "q80": 0.80,
    "q90": 0.90,
    "q95": 0.95,
}

RANDOM_STATE = 42
INTERVAL_HOURS = 0.5


def build_quantile_model(quantile):
    return HistGradientBoostingRegressor(
        loss="quantile",
        quantile=quantile,
        learning_rate=0.05,
        max_iter=250,
        max_leaf_nodes=15,
        min_samples_leaf=30,
        l2_regularization=1.0,
        random_state=RANDOM_STATE,
    )


def rolling_quantile_backtest(panel):
    test_weeks = sorted(
        panel.loc[
            panel["week_start"] >= BACKTEST_START,
            "week_start",
        ]
        .dropna()
        .unique()
    )

    results = []

    for week_value in test_weeks:
        week_start = pd.Timestamp(
            week_value
        )

        week_end = (
            week_start
            + pd.Timedelta(days=7)
        )

        train = panel.loc[
            panel["block_start_dt"] < week_start
        ].copy()

        test = panel.loc[
            (
                panel["block_start_dt"] >= week_start
            )
            &
            (
                panel["block_start_dt"] < week_end
            )
        ].copy()

        if test.empty:
            continue

        if len(train) < 1000:
            continue

        result = test[
            [
                "block_start_dt",
                "slot_date",
                "week_start",
                "month",
                "weekday",
                "weekday_num",
                "slot_time",
                "operating_evidence_source",
                "active_members",
                TARGET,
            ]
        ].copy()

        raw_predictions = {}

        for name, quantile in QUANTILES.items():
            model = build_quantile_model(
                quantile
            )

            model.fit(
                train[FEATURES],
                train[TARGET],
            )

            pred = model.predict(
                test[FEATURES]
            )

            pred = np.clip(
                pred,
                0,
                None,
            )

            raw_predictions[name] = pred

            result[
                f"{name}_raw"
            ] = pred

        # ----------------------------------------------------
        # Quantile crossing diagnostic
        # ----------------------------------------------------

        result[
            "raw_quantile_crossing"
        ] = (
            (
                result["q80_raw"]
                > result["q90_raw"]
            )
            |
            (
                result["q90_raw"]
                > result["q95_raw"]
            )
        ).astype(int)

        # ----------------------------------------------------
        # Enforce monotonic quantiles
        #
        # q80 <= q90 <= q95
        # ----------------------------------------------------

        stacked = np.column_stack(
            [
                raw_predictions["q80"],
                raw_predictions["q90"],
                raw_predictions["q95"],
            ]
        )

        monotone = np.maximum.accumulate(
            stacked,
            axis=1,
        )

        result["q80"] = monotone[:, 0]
        result["q90"] = monotone[:, 1]
        result["q95"] = monotone[:, 2]

        # ----------------------------------------------------
        # Continuous calibration
        # ----------------------------------------------------

        for name, quantile in QUANTILES.items():
            result[
                f"{name}_continuous_exceed"
            ] = (
                result[TARGET]
                > result[name]
            ).astype(int)

            result[
                f"{name}_continuous_covered"
            ] = (
                result[TARGET]
                <= result[name]
            ).astype(int)

        # ----------------------------------------------------
        # Operational integer coverage
        # ----------------------------------------------------

        for name, quantile in QUANTILES.items():
            base_column = (
                f"{name}_base_service_load"
            )

            result[
                base_column
            ] = np.ceil(
                result[name]
            ).astype(int)

            result[
                f"{name}_reactive_additions"
            ] = np.maximum(
                result[TARGET]
                - result[base_column],
                0,
            )

            result[
                f"{name}_reactive_required"
            ] = (
                result[
                    f"{name}_reactive_additions"
                ] > 0
            ).astype(int)

            result[
                f"{name}_excess_capacity"
            ] = np.maximum(
                result[base_column]
                - result[TARGET],
                0,
            )

        results.append(
            result
        )

    if not results:
        raise ValueError(
            "Quantile backtest produced no predictions."
        )

    return pd.concat(
        results,
        ignore_index=True,
    )


def summarize_quantiles(predictions):
    rows = []

    actual = predictions[TARGET]

    for name, quantile in QUANTILES.items():
        nominal_reactive_rate = (
            1.0 - quantile
        )

        continuous_exceed_rate = (
            predictions[
                f"{name}_continuous_exceed"
            ].mean()
        )

        operational_reactive_rate = (
            predictions[
                f"{name}_reactive_required"
            ].mean()
        )

        base_column = (
            f"{name}_base_service_load"
        )

        reactive_column = (
            f"{name}_reactive_additions"
        )

        excess_column = (
            f"{name}_excess_capacity"
        )

        pinball = mean_pinball_loss(
            actual,
            predictions[name],
            alpha=quantile,
        )

        reactive = predictions[
            reactive_column
        ]

        conditional_reactive = reactive.loc[
            reactive > 0
        ]

        rows.append(
            {
                "quantile_name":
                    name,

                "quantile":
                    quantile,

                "nominal_reactive_rate":
                    nominal_reactive_rate,

                "continuous_exceedance_rate":
                    continuous_exceed_rate,

                "continuous_calibration_error":
                    (
                        continuous_exceed_rate
                        - nominal_reactive_rate
                    ),

                "operational_reactive_rate":
                    operational_reactive_rate,

                "operational_calibration_error":
                    (
                        operational_reactive_rate
                        - nominal_reactive_rate
                    ),

                "pinball_loss":
                    pinball,

                "mean_actual_service_load":
                    actual.mean(),

                "mean_quantile_prediction":
                    predictions[
                        name
                    ].mean(),

                "mean_integer_base_service_load":
                    predictions[
                        base_column
                    ].mean(),

                "mean_excess_capacity":
                    predictions[
                        excess_column
                    ].mean(),

                "mean_reactive_additions_all_intervals":
                    reactive.mean(),

                "mean_reactive_additions_when_required":
                    (
                        conditional_reactive.mean()
                        if len(
                            conditional_reactive
                        ) > 0
                        else 0.0
                    ),

                "max_reactive_additions":
                    reactive.max(),

                "base_service_load_hours":
                    (
                        predictions[
                            base_column
                        ].sum()
                        * INTERVAL_HOURS
                    ),

                "reactive_service_load_hours":
                    (
                        reactive.sum()
                        * INTERVAL_HOURS
                    ),

                "excess_service_load_hours":
                    (
                        predictions[
                            excess_column
                        ].sum()
                        * INTERVAL_HOURS
                    ),
            }
        )

    return pd.DataFrame(
        rows
    )


def build_monthly_summary(
    predictions,
):
    rows = []

    predictions = predictions.copy()

    predictions[
        "evaluation_month"
    ] = (
        predictions[
            "block_start_dt"
        ]
        .dt.to_period("M")
        .astype(str)
    )

    for month, group in (
        predictions.groupby(
            "evaluation_month"
        )
    ):
        for name, quantile in (
            QUANTILES.items()
        ):
            rows.append(
                {
                    "month":
                        month,

                    "quantile_name":
                        name,

                    "quantile":
                        quantile,

                    "intervals":
                        len(group),

                    "continuous_exceedance_rate":
                        group[
                            f"{name}_continuous_exceed"
                        ].mean(),

                    "operational_reactive_rate":
                        group[
                            f"{name}_reactive_required"
                        ].mean(),

                    "mean_actual_service_load":
                        group[
                            TARGET
                        ].mean(),

                    "mean_integer_base_service_load":
                        group[
                            f"{name}_base_service_load"
                        ].mean(),

                    "reactive_service_load_hours":
                        (
                            group[
                                f"{name}_reactive_additions"
                            ].sum()
                            * INTERVAL_HOURS
                        ),

                    "excess_service_load_hours":
                        (
                            group[
                                f"{name}_excess_capacity"
                            ].sum()
                            * INTERVAL_HOURS
                        ),
                }
            )

    return pd.DataFrame(
        rows
    )


def write_outputs(
    predictions,
    summary,
    monthly,
):
    detail_file = (
        INTERIM
        / "facility_1_athlete_conditional_quantile_backtest_2026.csv"
    )

    summary_file = (
        OUTPUTS
        / "facility_1_athlete_conditional_quantile_summary.csv"
    )

    monthly_file = (
        OUTPUTS
        / "facility_1_athlete_conditional_quantile_monthly.csv"
    )

    predictions.to_csv(
        detail_file,
        index=False,
    )

    summary.to_csv(
        summary_file,
        index=False,
    )

    monthly.to_csv(
        monthly_file,
        index=False,
    )

    crossing_rate = (
        predictions[
            "raw_quantile_crossing"
        ].mean()
    )

    report_lines = [
        "FACILITY 1 CONDITIONAL QUANTILE BACKTEST",
        "",
        "PURPOSE",
        (
            "  Estimate context-specific upper service-load "
            "quantiles rather than applying one global "
            "forecast-error buffer."
        ),
        "",
        "BACKTEST DESIGN",
        (
            f"  out-of-sample intervals: "
            f"{len(predictions):,}"
        ),
        (
            f"  out-of-sample weeks: "
            f"{predictions['week_start'].nunique():,}"
        ),
        (
            f"  first test week: "
            f"{predictions['week_start'].min().date()}"
        ),
        (
            f"  last test week: "
            f"{predictions['week_start'].max().date()}"
        ),
        (
            "  each week's models use only observations "
            "available before that week"
        ),
        (
            "  membership-state variables remain lagged "
            "one month"
        ),
        (
            "  historical slot features use only prior "
            "observations"
        ),
        "",
        "QUANTILE MONOTONICITY",
        (
            f"  raw prediction crossing rate: "
            f"{crossing_rate:.2%}"
        ),
        (
            "  final q80/q90/q95 predictions are forced "
            "to be nondecreasing within each interval"
        ),
        "",
        "RESULTS",
    ]

    for _, row in summary.iterrows():
        report_lines.extend(
            [
                "",
                (
                    f"  {row['quantile_name']} "
                    f"(nominal reactive rate "
                    f"{row['nominal_reactive_rate']:.0%})"
                ),
                (
                    f"    continuous exceedance rate: "
                    f"{row['continuous_exceedance_rate']:.2%}"
                ),
                (
                    f"    operational reactive rate "
                    f"after integer rounding: "
                    f"{row['operational_reactive_rate']:.2%}"
                ),
                (
                    f"    pinball loss: "
                    f"{row['pinball_loss']:.4f}"
                ),
                (
                    f"    mean actual service load: "
                    f"{row['mean_actual_service_load']:.3f}"
                ),
                (
                    f"    mean conditional quantile: "
                    f"{row['mean_quantile_prediction']:.3f}"
                ),
                (
                    f"    mean integer base coverage: "
                    f"{row['mean_integer_base_service_load']:.3f}"
                ),
                (
                    f"    mean excess capacity: "
                    f"{row['mean_excess_capacity']:.3f}"
                ),
                (
                    f"    reactive load-hours: "
                    f"{row['reactive_service_load_hours']:.1f}"
                ),
                (
                    f"    excess base load-hours: "
                    f"{row['excess_service_load_hours']:.1f}"
                ),
            ]
        )

    report_lines.extend(
        [
            "",
            "INTERPRETATION RULES",
            (
                "  Continuous exceedance should be compared "
                "with the nominal reactive rate to assess "
                "statistical quantile calibration."
            ),
            (
                "  Operational reactive rate reflects the "
                "actual integer coverage decision after "
                "rounding upward."
            ),
            (
                "  Quantile forecasts remain service-load "
                "requirements, not trainer counts."
            ),
            (
                "  These results can become the uncertainty "
                "input to the scheduling optimizer only after "
                "the service-load-to-trainer mapping and "
                "availability constraints are finalized."
            ),
        ]
    )

    report = "\n".join(
        report_lines
    )

    report_file = (
        OUTPUTS
        / "facility_1_athlete_conditional_quantile_backtest_qa.txt"
    )

    report_file.write_text(
        report + "\n"
    )

    print(
        "\n=== FACILITY 1 CONDITIONAL QUANTILE BACKTEST ==="
    )

    print(report)

    print()
    print("Saved:")
    print(f"  {detail_file}")
    print(f"  {summary_file}")
    print(f"  {monthly_file}")
    print(f"  {report_file}")


def main():
    panel = load_panel()

    panel = prepare_features(
        panel
    )

    predictions = (
        rolling_quantile_backtest(
            panel
        )
    )

    summary = (
        summarize_quantiles(
            predictions
        )
    )

    monthly = (
        build_monthly_summary(
            predictions
        )
    )

    write_outputs(
        predictions,
        summary,
        monthly,
    )


if __name__ == "__main__":
    main()
