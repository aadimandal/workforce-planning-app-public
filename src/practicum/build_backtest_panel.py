from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[2]

INTERIM = ROOT / "data" / "interim" / "integration"
OUTPUTS = ROOT / "outputs" / "newsvendor_readiness"

INTERIM.mkdir(parents=True, exist_ok=True)
OUTPUTS.mkdir(parents=True, exist_ok=True)


ANALYSIS_START = pd.Timestamp("2025-01-01 00:00:00")
ANALYSIS_END = pd.Timestamp("2026-08-31 23:30:00")
INTERVAL_MINUTES = 30


def load_inputs():
    session_load = pd.read_csv(
        INTERIM
        / "facility_1_session_load_30min_2025_2026.csv",
        parse_dates=[
            "block_start_dt",
            "slot_date",
        ],
    )

    monthly = pd.read_csv(
        INTERIM
        / "monthly_membership_demand_panel.csv",
        parse_dates=["month"],
    )

    return session_load, monthly


def build_dense_calendar():
    grid = pd.DataFrame(
        {
            "block_start_dt": pd.date_range(
                ANALYSIS_START,
                ANALYSIS_END,
                freq=f"{INTERVAL_MINUTES}min",
            )
        }
    )

    grid["slot_date"] = (
        grid["block_start_dt"].dt.normalize()
    )

    grid["month"] = (
        grid["block_start_dt"]
        .dt.to_period("M")
        .dt.to_timestamp()
    )

    grid["week_start"] = (
        grid["slot_date"]
        - pd.to_timedelta(
            grid["slot_date"].dt.weekday,
            unit="D",
        )
    )

    grid["weekday"] = (
        grid["block_start_dt"].dt.day_name()
    )

    grid["weekday_num"] = (
        grid["block_start_dt"].dt.weekday
    )

    grid["slot_time"] = (
        grid["block_start_dt"].dt.strftime("%H:%M")
    )

    grid["hour"] = (
        grid["block_start_dt"].dt.hour
    )

    grid["minute"] = (
        grid["block_start_dt"].dt.minute
    )

    return grid


def build_panel():
    session_load, monthly = load_inputs()

    # --------------------------------------------------------
    # Validate service-load input
    # --------------------------------------------------------

    if session_load[
        "block_start_dt"
    ].duplicated().any():
        raise ValueError(
            "30-minute session-load input contains "
            "duplicate block_start_dt values."
        )

    session_load[
        "had_session_load_record"
    ] = 1

    # --------------------------------------------------------
    # Dense calendar
    # --------------------------------------------------------

    panel = build_dense_calendar()

    panel = panel.merge(
        session_load,
        on="block_start_dt",
        how="left",
        suffixes=("", "_source"),
        validate="one_to_one",
    )

    panel[
        "had_session_load_record"
    ] = (
        panel[
            "had_session_load_record"
        ]
        .fillna(0)
        .astype(int)
    )

    # --------------------------------------------------------
    # Service-load columns
    #
    # A missing row in the sparse session-load file means
    # no session was represented in that interval.
    #
    # We can safely record service load = 0.
    #
    # We CANNOT yet infer that the interval was open/bookable.
    # --------------------------------------------------------

    load_columns = [
        "all_active_sessions",
        "all_realized_sessions",
        "core_active_sessions",
        "core_realized_sessions",
        "long_active_sessions",
        "long_realized_sessions",
        "registrations",
        "checked_in",
        "booked",
        "no_show",
        "core_registrations_load",
        "core_checked_in_load",
        "core_booked_load",
        "core_no_show_load",
        "long_registrations_load",
        "long_checked_in_load",
        "long_booked_load",
        "long_no_show_load",
    ]

    for column in load_columns:
        if column not in panel.columns:
            panel[column] = 0

        panel[column] = (
            panel[column]
            .fillna(0)
        )

    # --------------------------------------------------------
    # Membership / operating-state variables
    # --------------------------------------------------------

    facility_1_monthly = monthly.loc[
        monthly["location"]
        .astype(str)
        .str.casefold()
        .eq("facility_1")
    ].copy()

    membership_columns = [
        "month",
        "active_members",
        "membership_change_1m",
        "membership_change_3m",
        "membership_change_6m",
        "month_num",
        "year",
        "post_2024_regime",
    ]

    facility_1_monthly = (
        facility_1_monthly[
            membership_columns
        ]
        .drop_duplicates(
            subset=["month"]
        )
    )

    panel = panel.merge(
        facility_1_monthly,
        on="month",
        how="left",
        validate="many_to_one",
    )

    # --------------------------------------------------------
    # Useful indicators
    # --------------------------------------------------------

    panel["core_activity_positive"] = (
        panel["core_active_sessions"] > 0
    ).astype(int)

    panel["core_realized_positive"] = (
        panel["core_realized_sessions"] > 0
    ).astype(int)

    panel["long_activity_positive"] = (
        panel["long_active_sessions"] > 0
    ).astype(int)

    panel["long_realized_positive"] = (
        panel["long_realized_sessions"] > 0
    ).astype(int)

    # --------------------------------------------------------
    # IMPORTANT:
    #
    # Do not treat every zero-load interval as an open slot.
    # Bookability / operating availability is a separate state
    # that will be joined later from operational inputs.
    # --------------------------------------------------------

    panel["bookability_known"] = 0

    return panel


def build_recurring_support(panel):
    support = (
        panel
        .groupby(
            [
                "weekday_num",
                "weekday",
                "slot_time",
            ],
            as_index=False,
        )
        .agg(
            calendar_occurrences=(
                "slot_date",
                "nunique",
            ),
            dates_with_any_session_load=(
                "had_session_load_record",
                "sum",
            ),
            dates_with_core_activity=(
                "core_activity_positive",
                "sum",
            ),
            dates_with_core_realized_activity=(
                "core_realized_positive",
                "sum",
            ),
            dates_with_long_activity=(
                "long_activity_positive",
                "sum",
            ),
            total_core_active_session_load=(
                "core_active_sessions",
                "sum",
            ),
            total_core_realized_session_load=(
                "core_realized_sessions",
                "sum",
            ),
        )
    )

    support[
        "share_dates_with_core_activity"
    ] = (
        support[
            "dates_with_core_activity"
        ]
        / support[
            "calendar_occurrences"
        ]
    )

    support[
        "share_dates_with_core_realized_activity"
    ] = (
        support[
            "dates_with_core_realized_activity"
        ]
        / support[
            "calendar_occurrences"
        ]
    )

    support[
        "share_dates_with_long_activity"
    ] = (
        support[
            "dates_with_long_activity"
        ]
        / support[
            "calendar_occurrences"
        ]
    )

    return support.sort_values(
        [
            "weekday_num",
            "slot_time",
        ]
    )


def write_outputs(
    panel,
    support,
):
    panel_file = (
        INTERIM
        / "facility_1_backtest_panel_30min_2025_2026.csv"
    )

    support_file = (
        INTERIM
        / "facility_1_recurring_slot_support_2025_2026.csv"
    )

    panel.to_csv(
        panel_file,
        index=False,
    )

    support.to_csv(
        support_file,
        index=False,
    )

    expected_rows = len(
        pd.date_range(
            ANALYSIS_START,
            ANALYSIS_END,
            freq=f"{INTERVAL_MINUTES}min",
        )
    )

    membership_match = (
        panel[
            "active_members"
        ]
        .notna()
        .mean()
    )

    report_lines = [
        "FACILITY 1 30-MINUTE BACKTEST PANEL",
        "",
        (
            f"Analysis window: "
            f"{ANALYSIS_START.date()} through "
            f"{ANALYSIS_END.date()}"
        ),
        "",
        "DENSE CALENDAR",
        (
            f"  expected interval rows: "
            f"{expected_rows:,}"
        ),
        (
            f"  actual panel rows: "
            f"{len(panel):,}"
        ),
        (
            f"  unique dates: "
            f"{panel['slot_date'].nunique():,}"
        ),
        (
            f"  recurring weekday/time combinations: "
            f"{len(support):,}"
        ),
        "",
        "INTEGRATION",
        (
            f"  membership-state match rate: "
            f"{membership_match:.2%}"
        ),
        (
            f"  intervals represented in sparse "
            f"session-load input: "
            f"{panel['had_session_load_record'].sum():,}"
        ),
        "",
        "CORE SERVICE ACTIVITY",
        (
            f"  intervals with core session activity: "
            f"{panel['core_activity_positive'].sum():,}"
        ),
        (
            f"  intervals with realized core activity: "
            f"{panel['core_realized_positive'].sum():,}"
        ),
        (
            f"  intervals with long-format activity: "
            f"{panel['long_activity_positive'].sum():,}"
        ),
        "",
        "IMPORTANT",
        (
            "  Zero service load does not automatically mean "
            "the interval was open or bookable."
        ),
        (
            "  Bookability remains a separate operational "
            "input and is intentionally not inferred here."
        ),
        (
            "  No final p50/p75/p90 demand distribution or "
            "staffing recommendation is calculated by this module."
        ),
    ]

    report = "\n".join(
        report_lines
    )

    report_file = (
        OUTPUTS
        / "facility_1_backtest_panel_qa.txt"
    )

    report_file.write_text(
        report + "\n"
    )

    print(
        "\n=== FACILITY 1 30-MINUTE BACKTEST PANEL ==="
    )

    print(report)

    print()
    print("Saved:")
    print(f"  {panel_file}")
    print(f"  {support_file}")
    print(f"  {report_file}")


def main():
    panel = build_panel()

    support = (
        build_recurring_support(
            panel
        )
    )

    write_outputs(
        panel,
        support,
    )


if __name__ == "__main__":
    main()
