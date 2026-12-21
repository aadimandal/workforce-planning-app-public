from pathlib import Path

import numpy as np
import pandas as pd

from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.metrics import (
    mean_absolute_error,
    mean_squared_error,
)


ROOT = Path(__file__).resolve().parents[2]

INTERIM = ROOT / "data" / "interim" / "integration"
OUTPUTS = ROOT / "outputs" / "newsvendor_readiness"

INTERIM.mkdir(parents=True, exist_ok=True)
OUTPUTS.mkdir(parents=True, exist_ok=True)


INPUT_FILE = (
    INTERIM
    / "facility_1_core_operating_frame_30min_2025_2026.csv"
)

TARGET = "core_registrations_load"

BACKTEST_START = pd.Timestamp("2026-01-05")

RANDOM_STATE = 42


def load_panel():
    panel = pd.read_csv(
        INPUT_FILE,
        parse_dates=[
            "block_start_dt",
            "slot_date",
            "month",
            "week_start",
        ],
    )

    panel = panel.sort_values(
        "block_start_dt"
    ).reset_index(drop=True)

    panel[TARGET] = pd.to_numeric(
        panel[TARGET],
        errors="coerce",
    )

    if panel[TARGET].isna().any():
        raise ValueError(
            "Target contains missing values."
        )

    if (panel[TARGET] < 0).any():
        raise ValueError(
            "Target contains negative values."
        )

    return panel


def add_membership_lags(panel):
    state_columns = [
        "active_members",
        "membership_change_1m",
        "membership_change_3m",
        "membership_change_6m",
    ]

    monthly = (
        panel[
            ["month"] + state_columns
        ]
        .drop_duplicates(
            subset=["month"]
        )
        .sort_values("month")
        .reset_index(drop=True)
    )

    for column in state_columns:
        monthly[
            f"lag1_{column}"
        ] = (
            pd.to_numeric(
                monthly[column],
                errors="coerce",
            )
            .shift(1)
        )

    lag_columns = [
        "month"
    ] + [
        f"lag1_{c}"
        for c in state_columns
    ]

    panel = panel.merge(
        monthly[lag_columns],
        on="month",
        how="left",
        validate="many_to_one",
    )

    return panel


def add_calendar_features(panel):
    panel = panel.copy()

    panel["slot_index"] = (
        panel["hour"] * 2
        + panel["minute"] / 30
    )

    panel["weekday_sin"] = np.sin(
        2
        * np.pi
        * panel["weekday_num"]
        / 7
    )

    panel["weekday_cos"] = np.cos(
        2
        * np.pi
        * panel["weekday_num"]
        / 7
    )

    panel["slot_sin"] = np.sin(
        2
        * np.pi
        * panel["slot_index"]
        / 48
    )

    panel["slot_cos"] = np.cos(
        2
        * np.pi
        * panel["slot_index"]
        / 48
    )

    month_num = (
        panel["block_start_dt"].dt.month
    )

    panel["month_sin"] = np.sin(
        2
        * np.pi
        * month_num
        / 12
    )

    panel["month_cos"] = np.cos(
        2
        * np.pi
        * month_num
        / 12
    )

    panel["trend_days"] = (
        panel["block_start_dt"]
        - panel["block_start_dt"].min()
    ).dt.days

    panel["is_weekend"] = (
        panel["weekday_num"] >= 5
    ).astype(int)

    return panel


def add_historical_slot_features(panel):
    panel = panel.copy()

    panel["slot_key"] = (
        panel["weekday_num"]
        .astype(str)
        + "_"
        + panel["slot_time"]
        .astype(str)
    )

    grouped = panel.groupby(
        "slot_key",
        sort=False,
    )[TARGET]

    panel[
        "slot_mean_prior"
    ] = grouped.transform(
        lambda s:
            s.shift(1)
            .expanding(
                min_periods=1
            )
            .mean()
    )

    panel[
        "slot_mean_4_prior"
    ] = grouped.transform(
        lambda s:
            s.shift(1)
            .rolling(
                window=4,
                min_periods=2,
            )
            .mean()
    )

    panel[
        "slot_mean_8_prior"
    ] = grouped.transform(
        lambda s:
            s.shift(1)
            .rolling(
                window=8,
                min_periods=3,
            )
            .mean()
    )

    panel[
        "slot_std_8_prior"
    ] = grouped.transform(
        lambda s:
            s.shift(1)
            .rolling(
                window=8,
                min_periods=3,
            )
            .std()
    )

    return panel


def prepare_features(panel):
    panel = add_membership_lags(
        panel
    )

    panel = add_calendar_features(
        panel
    )

    panel = add_historical_slot_features(
        panel
    )

    return panel


FEATURES = [
    "weekday_num",
    "slot_index",
    "weekday_sin",
    "weekday_cos",
    "slot_sin",
    "slot_cos",
    "month_sin",
    "month_cos",
    "trend_days",
    "is_weekend",
    "lag1_active_members",
    "lag1_membership_change_1m",
    "lag1_membership_change_3m",
    "lag1_membership_change_6m",
    "slot_mean_prior",
    "slot_mean_4_prior",
    "slot_mean_8_prior",
    "slot_std_8_prior",
]


def build_model():
    return HistGradientBoostingRegressor(
        loss="poisson",
        learning_rate=0.05,
        max_iter=200,
        max_leaf_nodes=15,
        min_samples_leaf=30,
        l2_regularization=1.0,
        random_state=RANDOM_STATE,
    )


def rolling_backtest(panel):
    test_weeks = sorted(
        panel.loc[
            panel["week_start"]
            >= BACKTEST_START,
            "week_start",
        ]
        .dropna()
        .unique()
    )

    predictions = []

    for week_value in test_weeks:
        week_start = pd.Timestamp(
            week_value
        )

        week_end = (
            week_start
            + pd.Timedelta(days=7)
        )

        train = panel.loc[
            panel["block_start_dt"]
            < week_start
        ].copy()

        test = panel.loc[
            (
                panel["block_start_dt"]
                >= week_start
            )
            &
            (
                panel["block_start_dt"]
                < week_end
            )
        ].copy()

        if test.empty:
            continue

        if len(train) < 1000:
            continue

        # ----------------------------------------------------
        # Historical recurring-slot baseline
        # ----------------------------------------------------

        global_train_mean = (
            train[TARGET].mean()
        )

        baseline_pred = (
            test["slot_mean_prior"]
            .fillna(global_train_mean)
            .clip(lower=0)
        )

        # ----------------------------------------------------
        # State-aware nonlinear count model
        # ----------------------------------------------------

        model = build_model()

        model.fit(
            train[FEATURES],
            train[TARGET],
        )

        model_pred = model.predict(
            test[FEATURES]
        )

        model_pred = np.clip(
            model_pred,
            0,
            None,
        )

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

        result[
            "baseline_prediction"
        ] = baseline_pred.to_numpy()

        result[
            "model_prediction"
        ] = model_pred

        result[
            "baseline_residual"
        ] = (
            result[TARGET]
            - result[
                "baseline_prediction"
            ]
        )

        result[
            "model_residual"
        ] = (
            result[TARGET]
            - result[
                "model_prediction"
            ]
        )

        result[
            "baseline_absolute_error"
        ] = (
            result[
                "baseline_residual"
            ].abs()
        )

        result[
            "model_absolute_error"
        ] = (
            result[
                "model_residual"
            ].abs()
        )

        predictions.append(
            result
        )

    if not predictions:
        raise ValueError(
            "Rolling backtest produced no predictions."
        )

    return pd.concat(
        predictions,
        ignore_index=True,
    )


def calculate_metrics(predictions):
    actual = predictions[TARGET]

    baseline = predictions[
        "baseline_prediction"
    ]

    model = predictions[
        "model_prediction"
    ]

    baseline_mae = (
        mean_absolute_error(
            actual,
            baseline,
        )
    )

    model_mae = (
        mean_absolute_error(
            actual,
            model,
        )
    )

    baseline_rmse = np.sqrt(
        mean_squared_error(
            actual,
            baseline,
        )
    )

    model_rmse = np.sqrt(
        mean_squared_error(
            actual,
            model,
        )
    )

    baseline_bias = (
        baseline - actual
    ).mean()

    model_bias = (
        model - actual
    ).mean()

    metrics = pd.DataFrame(
        [
            {
                "model":
                    "recurring_slot_baseline",
                "mae":
                    baseline_mae,
                "rmse":
                    baseline_rmse,
                "bias_pred_minus_actual":
                    baseline_bias,
            },
            {
                "model":
                    "state_aware_hist_gradient_boosting",
                "mae":
                    model_mae,
                "rmse":
                    model_rmse,
                "bias_pred_minus_actual":
                    model_bias,
            },
        ]
    )

    mae_improvement = (
        (
            baseline_mae
            - model_mae
        )
        / baseline_mae
        if baseline_mae > 0
        else np.nan
    )

    rmse_improvement = (
        (
            baseline_rmse
            - model_rmse
        )
        / baseline_rmse
        if baseline_rmse > 0
        else np.nan
    )

    return (
        metrics,
        mae_improvement,
        rmse_improvement,
    )


def build_monthly_metrics(
    predictions,
):
    rows = []

    for month, group in (
        predictions.groupby(
            predictions[
                "block_start_dt"
            ].dt.to_period("M")
        )
    ):
        actual = group[TARGET]

        for name, column in [
            (
                "recurring_slot_baseline",
                "baseline_prediction",
            ),
            (
                "state_aware_hist_gradient_boosting",
                "model_prediction",
            ),
        ]:
            pred = group[column]

            rows.append(
                {
                    "month": str(month),
                    "model": name,
                    "rows": len(group),
                    "mae":
                        mean_absolute_error(
                            actual,
                            pred,
                        ),
                    "rmse":
                        np.sqrt(
                            mean_squared_error(
                                actual,
                                pred,
                            )
                        ),
                    "bias_pred_minus_actual":
                        (
                            pred
                            - actual
                        ).mean(),
                }
            )

    return pd.DataFrame(rows)


def write_outputs(
    predictions,
    metrics,
    monthly_metrics,
    mae_improvement,
    rmse_improvement,
):
    prediction_file = (
        INTERIM
        / "facility_1_athlete_load_backtest_predictions_2026.csv"
    )

    metric_file = (
        OUTPUTS
        / "facility_1_athlete_load_backtest_metrics.csv"
    )

    monthly_file = (
        OUTPUTS
        / "facility_1_athlete_load_backtest_monthly_metrics.csv"
    )

    predictions.to_csv(
        prediction_file,
        index=False,
    )

    metrics.to_csv(
        metric_file,
        index=False,
    )

    monthly_metrics.to_csv(
        monthly_file,
        index=False,
    )

    baseline = metrics.loc[
        metrics["model"]
        .eq(
            "recurring_slot_baseline"
        )
    ].iloc[0]

    model = metrics.loc[
        metrics["model"]
        .eq(
            "state_aware_hist_gradient_boosting"
        )
    ].iloc[0]

    report_lines = [
        "FACILITY 1 SERVICE-LOAD ROLLING BACKTEST",
        "",
        "TARGET",
        (
            "  core_active_sessions: concurrent buffered "
            "short-format session load in each 30-minute block"
        ),
        (
            "  This is a service-load target, NOT a verified "
            "trainer requirement."
        ),
        "",
        "BACKTEST DESIGN",
        (
            f"  first test week: "
            f"{BACKTEST_START.date()}"
        ),
        (
            f"  out-of-sample rows: "
            f"{len(predictions):,}"
        ),
        (
            f"  out-of-sample weeks: "
            f"{predictions['week_start'].nunique():,}"
        ),
        (
            "  each week's model is trained only on observations "
            "before that week"
        ),
        (
            "  membership-state inputs are lagged one month "
            "to avoid using future monthly information"
        ),
        (
            "  recurring-slot history features use only "
            "prior observations"
        ),
        "",
        "RECURRING-SLOT BASELINE",
        (
            f"  MAE: "
            f"{baseline['mae']:.4f}"
        ),
        (
            f"  RMSE: "
            f"{baseline['rmse']:.4f}"
        ),
        (
            f"  bias (prediction - actual): "
            f"{baseline['bias_pred_minus_actual']:.4f}"
        ),
        "",
        "STATE-AWARE MODEL",
        (
            f"  MAE: "
            f"{model['mae']:.4f}"
        ),
        (
            f"  RMSE: "
            f"{model['rmse']:.4f}"
        ),
        (
            f"  bias (prediction - actual): "
            f"{model['bias_pred_minus_actual']:.4f}"
        ),
        "",
        "CHANGE VS BASELINE",
        (
            f"  MAE improvement: "
            f"{mae_improvement:.2%}"
        ),
        (
            f"  RMSE improvement: "
            f"{rmse_improvement:.2%}"
        ),
        "",
        "NEXT USE",
        (
            "  Out-of-sample model residuals are preserved "
            "for uncertainty/distribution estimation."
        ),
        (
            "  No trainer count, service-level target, "
            "or staffing recommendation is produced here."
        ),
    ]

    report = "\n".join(
        report_lines
    )

    report_file = (
        OUTPUTS
        / "facility_1_athlete_load_backtest_qa.txt"
    )

    report_file.write_text(
        report + "\n"
    )

    print(
        "\n=== FACILITY 1 SERVICE-LOAD ROLLING BACKTEST ==="
    )

    print(report)

    print()
    print("Saved:")
    print(f"  {prediction_file}")
    print(f"  {metric_file}")
    print(f"  {monthly_file}")
    print(f"  {report_file}")


def main():
    panel = load_panel()

    panel = prepare_features(
        panel
    )

    predictions = rolling_backtest(
        panel
    )

    (
        metrics,
        mae_improvement,
        rmse_improvement,
    ) = calculate_metrics(
        predictions
    )

    monthly_metrics = (
        build_monthly_metrics(
            predictions
        )
    )

    write_outputs(
        predictions,
        metrics,
        monthly_metrics,
        mae_improvement,
        rmse_improvement,
    )


if __name__ == "__main__":
    main()
