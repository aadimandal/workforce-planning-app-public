from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[2]

INTERIM = ROOT / "data" / "interim" / "integration"
OUTPUTS = ROOT / "outputs" / "newsvendor_readiness"

INTERIM.mkdir(parents=True, exist_ok=True)
OUTPUTS.mkdir(parents=True, exist_ok=True)


def load_inputs():
    backtest = pd.read_csv(
        INTERIM
        / "facility_1_backtest_panel_30min_2025_2026.csv",
        parse_dates=[
            "block_start_dt",
            "slot_date",
            "month",
            "week_start",
        ],
    )

    staffing = pd.read_csv(
        INTERIM
        / "facility_1_provisional_staffed_slot_calendar_2025_2026.csv"
    )

    return backtest, staffing


def prepare_staffing(staffing):
    staffing = staffing.copy()

    # Build local wall-clock timestamps directly from
    # shift_date + hour + minute.
    #
    # Do not parse slot_start here because historical values
    # may contain different UTC offsets across DST periods.

    staffing["shift_date"] = pd.to_datetime(
        staffing["shift_date"]
        .astype(str)
        .str.slice(0, 10),
        format="%Y-%m-%d",
        errors="coerce",
    )

    staffing["hour"] = pd.to_numeric(
        staffing["hour"],
        errors="coerce",
    )

    staffing["minute"] = pd.to_numeric(
        staffing["minute"],
        errors="coerce",
    )

    bad_components = (
        staffing["shift_date"].isna()
        | staffing["hour"].isna()
        | staffing["minute"].isna()
    )

    if bad_components.any():
        bad = int(
            bad_components.sum()
        )

        raise ValueError(
            f"{bad:,} staffing rows have invalid "
            "date/hour/minute components."
        )

    staffing["block_start_dt"] = (
        staffing["shift_date"]
        + pd.to_timedelta(
            staffing["hour"],
            unit="h",
        )
        + pd.to_timedelta(
            staffing["minute"],
            unit="m",
        )
    )

    if staffing["block_start_dt"].duplicated().any():
        duplicates = int(
            staffing["block_start_dt"]
            .duplicated()
            .sum()
        )

        raise ValueError(
            f"Staffing calendar contains "
            f"{duplicates:,} duplicate date-slots."
        )

    for column in [
        "all_shift_capacity",
        "staff_only_capacity",
    ]:
        staffing[column] = pd.to_numeric(
            staffing[column],
            errors="coerce",
        ).fillna(0)

    staffing["staffing_record_present"] = 1

    staffing["any_shift_evidence"] = (
        staffing["all_shift_capacity"] > 0
    ).astype(int)

    staffing["staff_type_evidence"] = (
        staffing["staff_only_capacity"] > 0
    ).astype(int)

    return staffing[
        [
            "block_start_dt",
            "all_shift_capacity",
            "staff_only_capacity",
            "staffing_record_present",
            "any_shift_evidence",
            "staff_type_evidence",
        ]
    ]


def build_operating_frame():
    backtest, staffing = load_inputs()

    staffing = prepare_staffing(
        staffing
    )

    frame = backtest.merge(
        staffing,
        on="block_start_dt",
        how="left",
        validate="one_to_one",
    )

    for column in [
        "all_shift_capacity",
        "staff_only_capacity",
        "staffing_record_present",
        "any_shift_evidence",
        "staff_type_evidence",
    ]:
        frame[column] = (
            frame[column]
            .fillna(0)
        )

    for column in [
        "staffing_record_present",
        "any_shift_evidence",
        "staff_type_evidence",
    ]:
        frame[column] = (
            frame[column]
            .astype(int)
        )

    # --------------------------------------------------------
    # Historical operating evidence
    #
    # This is intentionally NOT called "bookable".
    #
    # Evidence exists if:
    #   1. some historical shift coverage is recorded, OR
    #   2. core short-format service activity is observed.
    #
    # Long-format activity alone does not establish inclusion
    # in the core short-format modeling frame.
    # --------------------------------------------------------

    frame["core_service_evidence"] = (
        frame["core_active_sessions"] > 0
    ).astype(int)

    frame["historical_operating_evidence"] = (
        (
            frame["any_shift_evidence"] > 0
        )
        |
        (
            frame["core_service_evidence"] > 0
        )
    ).astype(int)

    # --------------------------------------------------------
    # Source of operating evidence
    # --------------------------------------------------------

    shift = (
        frame["any_shift_evidence"] > 0
    )

    service = (
        frame["core_service_evidence"] > 0
    )

    frame["operating_evidence_source"] = "none"

    frame.loc[
        shift & ~service,
        "operating_evidence_source",
    ] = "shift_only"

    frame.loc[
        ~shift & service,
        "operating_evidence_source",
    ] = "service_only"

    frame.loc[
        shift & service,
        "operating_evidence_source",
    ] = "shift_and_service"

    # --------------------------------------------------------
    # Modeling frame
    #
    # Includes both positive and zero core service load where
    # historical operating evidence exists.
    #
    # This models OBSERVED service workload.
    # It does not recover latent/unconstrained demand.
    # --------------------------------------------------------

    modeling = frame.loc[
        frame[
            "historical_operating_evidence"
        ].eq(1)
    ].copy()

    modeling["observed_core_zero"] = (
        modeling["core_active_sessions"]
        .eq(0)
    ).astype(int)

    return frame, modeling


def build_recurring_support(modeling):
    recurring = (
        modeling
        .groupby(
            [
                "weekday_num",
                "weekday",
                "slot_time",
            ],
            as_index=False,
        )
        .agg(
            observed_dates=(
                "slot_date",
                "nunique",
            ),
            dates_with_shift_evidence=(
                "any_shift_evidence",
                "sum",
            ),
            dates_with_core_service=(
                "core_service_evidence",
                "sum",
            ),
            dates_with_zero_core_load=(
                "observed_core_zero",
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
            mean_active_members=(
                "active_members",
                "mean",
            ),
        )
    )

    recurring[
        "share_dates_with_core_service"
    ] = (
        recurring[
            "dates_with_core_service"
        ]
        / recurring[
            "observed_dates"
        ]
    )

    recurring[
        "share_dates_zero_core_load"
    ] = (
        recurring[
            "dates_with_zero_core_load"
        ]
        / recurring[
            "observed_dates"
        ]
    )

    return recurring.sort_values(
        [
            "weekday_num",
            "slot_time",
        ]
    )


def write_outputs(
    full_frame,
    modeling,
    recurring,
):
    model_file = (
        INTERIM
        / "facility_1_core_operating_frame_30min_2025_2026.csv"
    )

    recurring_file = (
        INTERIM
        / "facility_1_core_recurring_operating_support_2025_2026.csv"
    )

    modeling.to_csv(
        model_file,
        index=False,
    )

    recurring.to_csv(
        recurring_file,
        index=False,
    )

    source_counts = (
        modeling[
            "operating_evidence_source"
        ]
        .value_counts()
    )

    zero_count = int(
        modeling[
            "observed_core_zero"
        ].sum()
    )

    positive_count = int(
        (
            modeling[
                "core_active_sessions"
            ] > 0
        ).sum()
    )

    report_lines = [
        "FACILITY 1 CORE OPERATING FRAME",
        "",
        "PURPOSE",
        (
            "  Restrict service-load modeling to intervals "
            "with historical evidence of operation."
        ),
        (
            "  This avoids treating the full 24-hour calendar "
            "as known open/bookable time."
        ),
        "",
        "ROWS",
        (
            f"  dense calendar rows: "
            f"{len(full_frame):,}"
        ),
        (
            f"  rows with historical operating evidence: "
            f"{len(modeling):,}"
        ),
        (
            f"  unique operating-evidence dates: "
            f"{modeling['slot_date'].nunique():,}"
        ),
        (
            f"  recurring weekday/time combinations: "
            f"{len(recurring):,}"
        ),
        "",
        "OPERATING-EVIDENCE SOURCE",
    ]

    for source, count in (
        source_counts.items()
    ):
        report_lines.append(
            f"  {source}: "
            f"{count:,} "
            f"({count / len(modeling):.2%})"
        )

    report_lines.extend(
        [
            "",
            "OBSERVED CORE SERVICE LOAD",
            (
                f"  positive-load intervals: "
                f"{positive_count:,}"
            ),
            (
                f"  zero-load intervals with "
                f"operating evidence: "
                f"{zero_count:,}"
            ),
            (
                f"  zero-load share: "
                f"{zero_count / len(modeling):.2%}"
            ),
            "",
            "IMPORTANT",
            (
                "  historical_operating_evidence is not "
                "equivalent to confirmed bookability."
            ),
            (
                "  all_shift_capacity is used only as evidence "
                "that operations were occurring, not as the "
                "final trainer-capacity measure."
            ),
            (
                "  historical Staff/Admin classification "
                "remains separate from this operating-evidence "
                "construction."
            ),
            (
                "  long-format activity alone does not define "
                "the core short-format modeling frame."
            ),
            (
                "  This frame represents observed service "
                "workload, not latent unconstrained demand."
            ),
        ]
    )

    report = "\n".join(
        report_lines
    )

    report_file = (
        OUTPUTS
        / "facility_1_core_operating_frame_qa.txt"
    )

    report_file.write_text(
        report + "\n"
    )

    print(
        "\n=== FACILITY 1 CORE OPERATING FRAME ==="
    )

    print(report)

    print()
    print("Saved:")
    print(f"  {model_file}")
    print(f"  {recurring_file}")
    print(f"  {report_file}")


def main():
    (
        full_frame,
        modeling,
    ) = build_operating_frame()

    recurring = (
        build_recurring_support(
            modeling
        )
    )

    write_outputs(
        full_frame,
        modeling,
        recurring,
    )


if __name__ == "__main__":
    main()
