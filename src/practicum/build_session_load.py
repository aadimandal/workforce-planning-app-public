from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[2]

RAW = ROOT / "data" / "raw"
INTERIM = ROOT / "data" / "interim" / "integration"
OUTPUTS = ROOT / "outputs" / "newsvendor_readiness"

INTERIM.mkdir(parents=True, exist_ok=True)
OUTPUTS.mkdir(parents=True, exist_ok=True)


ANALYSIS_START = pd.Timestamp("2025-01-01")
ANALYSIS_END = pd.Timestamp("2026-08-31")

SETUP_BUFFER_MINUTES = 15
CLEANUP_BUFFER_MINUTES = 15
INTERNAL_INTERVAL_MINUTES = 15

CORE_MAX_DURATION_MINUTES = 60


def clean_plain(series):
    return (
        series.astype("string")
        .str.strip()
        .str.replace(r"\.0$", "", regex=True)
    )


def clean_session_id(series):
    return (
        clean_plain(series)
        .str.replace(",", "", regex=False)
    )


def load_sources():
    sessions = pd.read_csv(
        RAW / "bookings" / "session_dim__2026-09-05.csv",
        dtype=str,
    )

    registrations = pd.read_csv(
        RAW / "bookings" / "registration_fact__2026-09-05.csv",
        dtype=str,
        usecols=[
            "Registration ID",
            "Customer ID",
            "Session ID",
            "Attendance ID",
        ],
    )

    attendance = pd.read_csv(
        RAW / "bookings" / "attendance_dim__2026-09-05.csv",
        dtype=str,
        usecols=[
            "Attendance ID",
            "Attendance Status",
        ],
    )

    dates = pd.read_csv(
        RAW / "lookups" / "date_dim__2026-09-05.csv",
        dtype=str,
    )

    times = pd.read_csv(
        RAW / "lookups" / "time_dim__2026-09-05.csv",
        dtype=str,
    )

    facility_1_membership = pd.read_csv(
        ROOT
        / "data"
        / "interim"
        / "facility_1"
        / "monthly_active_members.csv",
        dtype=str,
        usecols=["customer_id"],
    )

    return (
        sessions,
        registrations,
        attendance,
        dates,
        times,
        facility_1_membership,
    )


def build_session_table():
    (
        sessions,
        registrations,
        attendance,
        dates,
        times,
        facility_1_membership,
    ) = load_sources()

    # --------------------------------------------------------
    # Normalize keys
    # --------------------------------------------------------

    sessions["session_id_norm"] = clean_plain(
        sessions["Session ID"]
    )

    sessions["date_id_norm"] = clean_plain(
        sessions["Session Date ID"]
    )

    sessions["start_time_id_norm"] = clean_plain(
        sessions["Session Start Time ID"]
    )

    sessions["end_time_id_norm"] = clean_plain(
        sessions["Session End Time ID"]
    )

    registrations["session_id_norm"] = clean_session_id(
        registrations["Session ID"]
    )

    registrations["customer_id_norm"] = clean_plain(
        registrations["Customer ID"]
    )

    registrations["attendance_id_norm"] = clean_plain(
        registrations["Attendance ID"]
    )

    attendance["attendance_id_norm"] = clean_plain(
        attendance["Attendance ID"]
    )

    dates["date_id_norm"] = clean_plain(
        dates["Date ID"]
    )

    times["time_id_norm"] = clean_plain(
        times["Time ID"]
    )

    facility_1_customers = set(
        clean_plain(
            facility_1_membership["customer_id"]
        ).dropna()
    )

    # --------------------------------------------------------
    # Date lookup
    # --------------------------------------------------------

    dates["session_date"] = pd.to_datetime(
        dates["Full Date"],
        errors="coerce",
    )

    # --------------------------------------------------------
    # Time lookup
    # --------------------------------------------------------

    time_lookup = times[
        [
            "time_id_norm",
            "Hour",
            "Minute",
            "Second",
        ]
    ].copy()

    for column in [
        "Hour",
        "Minute",
        "Second",
    ]:
        time_lookup[column] = pd.to_numeric(
            time_lookup[column],
            errors="coerce",
        )

    start_lookup = time_lookup.rename(
        columns={
            "time_id_norm": "start_time_id_norm",
            "Hour": "start_hour",
            "Minute": "start_minute",
            "Second": "start_second",
        }
    )

    end_lookup = time_lookup.rename(
        columns={
            "time_id_norm": "end_time_id_norm",
            "Hour": "end_hour",
            "Minute": "end_minute",
            "Second": "end_second",
        }
    )

    # --------------------------------------------------------
    # Session timing
    # --------------------------------------------------------

    session_table = sessions.merge(
        dates[
            [
                "date_id_norm",
                "session_date",
            ]
        ],
        on="date_id_norm",
        how="left",
        validate="many_to_one",
    )

    session_table = session_table.merge(
        start_lookup,
        on="start_time_id_norm",
        how="left",
        validate="many_to_one",
    )

    session_table = session_table.merge(
        end_lookup,
        on="end_time_id_norm",
        how="left",
        validate="many_to_one",
    )

    session_table["start_dt"] = (
        session_table["session_date"]
        + pd.to_timedelta(
            session_table["start_hour"],
            unit="h",
        )
        + pd.to_timedelta(
            session_table["start_minute"],
            unit="m",
        )
        + pd.to_timedelta(
            session_table["start_second"],
            unit="s",
        )
    )

    session_table["end_dt"] = (
        session_table["session_date"]
        + pd.to_timedelta(
            session_table["end_hour"],
            unit="h",
        )
        + pd.to_timedelta(
            session_table["end_minute"],
            unit="m",
        )
        + pd.to_timedelta(
            session_table["end_second"],
            unit="s",
        )
    )

    session_table["duration_minutes"] = (
        session_table["end_dt"]
        - session_table["start_dt"]
    ).dt.total_seconds() / 60

    # --------------------------------------------------------
    # Facility 1 registrations and attendance
    # --------------------------------------------------------

    registration_table = registrations.merge(
        attendance[
            [
                "attendance_id_norm",
                "Attendance Status",
            ]
        ],
        on="attendance_id_norm",
        how="left",
        validate="many_to_one",
    )

    registration_table = registration_table.loc[
        registration_table[
            "customer_id_norm"
        ].isin(facility_1_customers)
    ].copy()

    session_demand = (
        registration_table
        .groupby(
            "session_id_norm",
            as_index=False,
        )
        .agg(
            registrations=(
                "Registration ID",
                "count",
            ),
            checked_in=(
                "Attendance Status",
                lambda x:
                    (x == "Checked In").sum(),
            ),
            booked=(
                "Attendance Status",
                lambda x:
                    (x == "Booked").sum(),
            ),
            no_show=(
                "Attendance Status",
                lambda x:
                    (x == "No Show").sum(),
            ),
        )
    )

    session_table = session_table.merge(
        session_demand,
        on="session_id_norm",
        how="inner",
        validate="one_to_one",
    )

    # --------------------------------------------------------
    # Analysis window and valid intervals
    # --------------------------------------------------------

    session_table = session_table.loc[
        session_table["session_date"].between(
            ANALYSIS_START,
            ANALYSIS_END,
        )
        & session_table[
            "duration_minutes"
        ].gt(0)
    ].copy()

    session_table["is_core_short_format"] = (
        session_table[
            "duration_minutes"
        ]
        <= CORE_MAX_DURATION_MINUTES
    )

    session_table["is_long_format"] = (
        ~session_table[
            "is_core_short_format"
        ]
    )

    session_table["is_realized"] = (
        session_table["checked_in"] > 0
    )

    # Sponsor-confirmed setup / cleanup buffer.
    session_table["coverage_start_dt"] = (
        session_table["start_dt"]
        - pd.Timedelta(
            minutes=SETUP_BUFFER_MINUTES
        )
    )

    session_table["coverage_end_dt"] = (
        session_table["end_dt"]
        + pd.Timedelta(
            minutes=CLEANUP_BUFFER_MINUTES
        )
    )

    return session_table


def expand_to_intervals(session_table):
    rows = []

    interval = pd.Timedelta(
        minutes=INTERNAL_INTERVAL_MINUTES
    )

    for row in session_table.itertuples(
        index=False
    ):
        final_start = (
            row.coverage_end_dt
            - interval
        )

        interval_starts = pd.date_range(
            start=row.coverage_start_dt,
            end=final_start,
            freq=f"{INTERNAL_INTERVAL_MINUTES}min",
        )

        for slot_start in interval_starts:
            rows.append(
                {
                    "slot_start_dt": slot_start,
                    "is_core_short_format":
                        int(
                            row.is_core_short_format
                        ),
                    "is_long_format":
                        int(
                            row.is_long_format
                        ),
                    "is_realized":
                        int(
                            row.is_realized
                        ),
                    "registrations":
                        int(
                            row.registrations
                        ),
                    "checked_in":
                        int(
                            row.checked_in
                        ),
                    "booked":
                        int(
                            row.booked
                        ),
                    "no_show":
                        int(
                            row.no_show
                        ),
                }
            )

    expanded = pd.DataFrame(rows)

    if expanded.empty:
        raise ValueError(
            "No session intervals were generated."
        )

    # --------------------------------------------------------
    # Build explicit load measures
    # --------------------------------------------------------

    expanded[
        "all_active_sessions"
    ] = 1

    expanded[
        "all_realized_sessions"
    ] = expanded["is_realized"]

    expanded[
        "core_active_sessions"
    ] = expanded[
        "is_core_short_format"
    ]

    expanded[
        "core_realized_sessions"
    ] = (
        expanded[
            "is_core_short_format"
        ]
        * expanded[
            "is_realized"
        ]
    )

    expanded[
        "long_active_sessions"
    ] = expanded[
        "is_long_format"
    ]

    expanded[
        "long_realized_sessions"
    ] = (
        expanded[
            "is_long_format"
        ]
        * expanded[
            "is_realized"
        ]
    )

    for measure in [
        "registrations",
        "checked_in",
        "booked",
        "no_show",
    ]:
        expanded[
            f"core_{measure}_load"
        ] = (
            expanded[measure]
            * expanded[
                "is_core_short_format"
            ]
        )

        expanded[
            f"long_{measure}_load"
        ] = (
            expanded[measure]
            * expanded[
                "is_long_format"
            ]
        )

    # --------------------------------------------------------
    # Aggregate to 15-minute service-load panel
    # --------------------------------------------------------

    sum_columns = [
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

    load_15 = (
        expanded
        .groupby(
            "slot_start_dt",
            as_index=False,
        )[sum_columns]
        .sum()
    )

    load_15["slot_date"] = (
        load_15["slot_start_dt"]
        .dt.normalize()
    )

    load_15["weekday"] = (
        load_15["slot_start_dt"]
        .dt.day_name()
    )

    load_15["hour"] = (
        load_15["slot_start_dt"]
        .dt.hour
    )

    load_15["minute"] = (
        load_15["slot_start_dt"]
        .dt.minute
    )

    load_15["slot_time"] = (
        load_15["slot_start_dt"]
        .dt.strftime("%H:%M")
    )

    return load_15


def build_30_minute_view(load_15):
    panel = load_15.copy()

    panel["block_start_dt"] = (
        panel["slot_start_dt"]
        .dt.floor("30min")
    )

    load_columns = [
        c
        for c in panel.columns
        if c not in {
            "slot_start_dt",
            "slot_date",
            "weekday",
            "hour",
            "minute",
            "slot_time",
            "block_start_dt",
        }
    ]

    # Maximum concurrent load within each 30-minute block.
    load_30 = (
        panel
        .groupby(
            "block_start_dt",
            as_index=False,
        )[load_columns]
        .max()
    )

    subslot_counts = (
        panel
        .groupby(
            "block_start_dt"
        )["slot_start_dt"]
        .nunique()
        .rename(
            "observed_15min_subslots"
        )
        .reset_index()
    )

    load_30 = load_30.merge(
        subslot_counts,
        on="block_start_dt",
        how="left",
        validate="one_to_one",
    )

    load_30["slot_date"] = (
        load_30[
            "block_start_dt"
        ].dt.normalize()
    )

    load_30["weekday"] = (
        load_30[
            "block_start_dt"
        ].dt.day_name()
    )

    load_30["slot_time"] = (
        load_30[
            "block_start_dt"
        ].dt.strftime("%H:%M")
    )

    return load_30


def write_outputs(
    session_table,
    load_15,
    load_30,
):
    file_15 = (
        INTERIM
        / "facility_1_session_load_15min_2025_2026.csv"
    )

    file_30 = (
        INTERIM
        / "facility_1_session_load_30min_2025_2026.csv"
    )

    load_15.to_csv(
        file_15,
        index=False,
    )

    load_30.to_csv(
        file_30,
        index=False,
    )

    total_sessions = (
        session_table[
            "session_id_norm"
        ].nunique()
    )

    core_sessions = int(
        session_table[
            "is_core_short_format"
        ].sum()
    )

    long_sessions = int(
        session_table[
            "is_long_format"
        ].sum()
    )

    realized_sessions = int(
        session_table[
            "is_realized"
        ].sum()
    )

    report_lines = [
        "FACILITY 1 SESSION LOAD PIPELINE",
        "",
        (
            f"Analysis window: "
            f"{ANALYSIS_START.date()} through "
            f"{ANALYSIS_END.date()}"
        ),
        "",
        "SESSION INPUT",
        (
            f"  sessions with registrations: "
            f"{total_sessions:,}"
        ),
        (
            f"  realized sessions: "
            f"{realized_sessions:,}"
        ),
        (
            f"  core <=60-minute sessions: "
            f"{core_sessions:,}"
        ),
        (
            f"  long-format >60-minute sessions: "
            f"{long_sessions:,}"
        ),
        "",
        "MODELING RULES",
        (
            f"  setup buffer: "
            f"{SETUP_BUFFER_MINUTES} minutes"
        ),
        (
            f"  cleanup buffer: "
            f"{CLEANUP_BUFFER_MINUTES} minutes"
        ),
        (
            f"  internal interval: "
            f"{INTERNAL_INTERVAL_MINUTES} minutes"
        ),
        (
            f"  core duration threshold: "
            f"<= {CORE_MAX_DURATION_MINUTES} minutes"
        ),
        "",
        "OUTPUT",
        (
            f"  15-minute interval rows: "
            f"{len(load_15):,}"
        ),
        (
            f"  30-minute interval rows: "
            f"{len(load_30):,}"
        ),
        "",
        "IMPORTANT",
        (
            "  Active-session counts are service-load measures, "
            "not yet verified trainer requirements."
        ),
        (
            "  Long-format activity is preserved separately "
            "rather than deleted."
        ),
        (
            "  Missing date/time intervals are not yet converted "
            "to zero demand."
        ),
    ]

    report = "\n".join(
        report_lines
    )

    report_file = (
        OUTPUTS
        / "facility_1_session_load_pipeline_qa.txt"
    )

    report_file.write_text(
        report + "\n"
    )

    print(
        "\n=== FACILITY 1 SESSION LOAD PIPELINE ==="
    )

    print(report)

    print()
    print("Saved:")
    print(f"  {file_15}")
    print(f"  {file_30}")
    print(f"  {report_file}")


def main():
    session_table = (
        build_session_table()
    )

    load_15 = (
        expand_to_intervals(
            session_table
        )
    )

    load_30 = (
        build_30_minute_view(
            load_15
        )
    )

    write_outputs(
        session_table,
        load_15,
        load_30,
    )


if __name__ == "__main__":
    main()
