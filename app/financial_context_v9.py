
"""Optional financial context, not a profit optimizer."""
from io import BytesIO, TextIOWrapper
from pathlib import Path
import csv
import json
import os
import pandas as pd

FILES = {
    "revenue_fact.csv": (
        "Revenue ID", "Customer ID", "Date ID",
        "Time ID", "Total Without Tax", "Refund ID"
    ),
    "hourly_pay_details.csv": (
        "Customer ID", "Business", "Date",
        "Amount Earned"
    ),
    "membership_revenue.csv": (
        "Customer ID", "Business", "Date", "Revenue"
    ),
}

def normalize(values):
    return (
        values.astype("string").str.strip()
        .str.replace(",", "", regex=False)
        .str.replace(r"\.0$", "", regex=True)
    )

def money(values):
    cleaned = (
        values.astype("string").str.strip()
        .str.replace(r"[,$\s]", "", regex=True)
        .str.replace(
            r"^\((.*)\)$", r"-\1", regex=True
        )
    )
    return pd.to_numeric(cleaned, errors="coerce")

def validate_financial_uploads(uploads):
    if not uploads:
        return None

    if len(uploads) != 3:
        raise ValueError(
            "Financial uploads are optional, but "
            "all three files are required together."
        )

    results = {}
    total = 0

    for item in uploads:
        name = item.name

        if (
            not isinstance(name, str)
            or name not in FILES
            or name in results
        ):
            raise ValueError(
                "Use revenue_fact.csv, "
                "hourly_pay_details.csv and "
                "membership_revenue.csv once each."
            )

        raw = item.getvalue()
        total += len(raw)

        if (
            not raw
            or len(raw) > 60_000_000
            or total > 120_000_000
        ):
            raise ValueError(
                "A financial export is empty or too large."
            )

        try:
            with TextIOWrapper(
                BytesIO(raw),
                encoding="utf-8-sig",
                newline=""
            ) as stream:
                headers = next(csv.reader(stream))
        except (
            UnicodeError, csv.Error, StopIteration
        ) as exc:
            raise ValueError(
                f"Invalid CSV header: {name}"
            ) from exc

        missing = sorted(
            set(FILES[name]) - set(headers)
        )

        if missing:
            raise ValueError(
                f"{name} missing columns: "
                + ", ".join(missing)
            )

        results[name] = raw

    if set(results) != set(FILES):
        raise ValueError(
            "The three financial exports must "
            "all be present."
        )

    return results

def facility_1_account(frame, source):
    ids = normalize(frame["Customer ID"])
    labels = (
        frame["Business"].astype("string")
        .str.strip().str.casefold()
    )

    mapping = pd.DataFrame({
        "id": ids, "label": labels
    }).dropna().drop_duplicates()

    if (
        mapping.groupby("id")["label"]
        .nunique().gt(1).any()
    ):
        raise ValueError(
            f"{source}: conflicting business labels."
        )

    keys = mapping.loc[
        mapping["label"].eq(
            "practice facility 1"
        ), "id"
    ].unique()

    if len(keys) != 1:
        raise ValueError(
            f"{source}: cannot uniquely identify Facility 1."
        )

    return keys[0]

def summarize_financial(files, date_bytes, cutoff):
    def read(name):
        return pd.read_csv(
            BytesIO(files[name]),
            dtype="string",
            usecols=list(FILES[name]),
            low_memory=False
        )

    revenue = read("revenue_fact.csv")
    payroll = read("hourly_pay_details.csv")
    memberships = read("membership_revenue.csv")

    facility_1 = facility_1_account(
        memberships, "Membership"
    )

    if facility_1_account(payroll, "Payroll") != facility_1:
        raise ValueError(
            "Facility 1 account does not match "
            "across financial exports."
        )

    revenue = revenue.loc[
        normalize(revenue["Customer ID"]).eq(facility_1)
    ].copy()

    payroll = payroll.loc[
        normalize(payroll["Customer ID"]).eq(facility_1)
    ].copy()

    if revenue.empty or payroll.empty:
        raise ValueError(
            "Facility 1 revenue or payroll is empty."
        )

    keys = normalize(revenue["Revenue ID"])

    if keys.isna().any() or keys.duplicated().any():
        raise ValueError(
            "Duplicate or missing revenue IDs."
        )

    dates = pd.read_csv(
        BytesIO(date_bytes),
        usecols=["Date ID", "Full Date"],
        dtype="string"
    )

    date_keys = normalize(dates["Date ID"])

    if (
        date_keys.isna().any()
        or date_keys.duplicated().any()
    ):
        raise ValueError(
            "Date lookup contains invalid keys."
        )

    date_values = pd.to_datetime(
        dates["Full Date"],
        errors="coerce"
    )

    date_map = pd.Series(
        date_values.to_numpy(),
        index=date_keys.to_numpy()
    )

    transaction_dates = normalize(
        revenue["Date ID"]
    ).map(date_map)

    if transaction_dates.isna().any():
        raise ValueError(
            "Financial dates do not fully match "
            "the uploaded date lookup."
        )

    payroll_dates = pd.to_datetime(
        payroll["Date"], errors="coerce"
    )

    amounts = money(
        revenue["Total Without Tax"]
    )

    earnings = money(
        payroll["Amount Earned"]
    )

    if amounts.isna().any():
        raise ValueError(
            "Revenue has invalid monetary amounts."
        )

    cutoff_date = pd.Timestamp(
        cutoff
    ).normalize()

    refunds = normalize(
        revenue["Refund ID"]
    )

    refund_flags = (
        refunds.notna() & refunds.ne("")
    )

    after_cutoff = (
        transaction_dates.dt.normalize()
        .gt(cutoff_date)
    )

    return {
        "status":
            "FINANCIAL_CONTEXT_ONLY_NOT_VERIFIED_PROFIT",
        "business": "Practice Facility 1",
        "transaction_rows": int(len(revenue)),
        "payroll_rows": int(len(payroll)),
        "transaction_date_min":
            str(transaction_dates.min().date()),
        "transaction_date_max":
            str(transaction_dates.max().date()),
        "payroll_date_max": (
            str(payroll_dates.max().date())
            if payroll_dates.notna().any()
            else None
        ),
        "payroll_invalid_dates":
            int(payroll_dates.isna().sum()),
        "payroll_missing_earnings":
            int(earnings.isna().sum()),
        "negative_transaction_rows":
            int(amounts.lt(0).sum()),
        "refund_id_rows":
            int(refund_flags.sum()),
        "transaction_rows_after_booking_cutoff":
            int(after_cutoff.sum()),
        "booking_cutoff":
            str(cutoff_date.date()),
        "accounting_reconciled": False,
        "profit_validated": False,
        "recommendations_activated": False,
        "notes": [
            "Do not double-count membership and "
            "transaction revenue.",
            "Refunds and payment accounting "
            "need reconciliation.",
            "Payroll completeness and employee roles "
            "need client verification.",
            "Financial data does not automatically "
            "update the forecast."
        ]
    }

def save_summary(folder, summary):
    path = Path(folder) / "financial_context_v9.json"

    if path.exists():
        raise ValueError(
            "Financial report already exists."
        )

    temp = path.with_name(
        "." + path.name + ".tmp"
    )

    try:
        with temp.open(
            "x", encoding="utf-8"
        ) as handle:
            json.dump(summary, handle, indent=2)
            handle.write("\n")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)

    return path
