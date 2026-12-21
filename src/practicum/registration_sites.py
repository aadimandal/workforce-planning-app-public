"""Facility enrollment for historical registration planning."""

from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class HistoricalApproval:
    """Locally reviewed historical evidence, kept in the release source."""

    planning_rules: tuple[tuple[str, object], ...]
    package_sha256: frozenset[str]
    evidence_reference: str


@dataclass(frozen=True)
class HistoricalSite:
    label: str
    studios: int
    timezone: str | None
    pending: str | None
    approval: HistoricalApproval | None = None


# The faculty edition retains the facility contract keys and uses fictional studio counts.
HISTORICAL_SITES = MappingProxyType({
    "facility_1": HistoricalSite("Practice Facility 1", 6, "America/New_York", None),
    "facility_2": HistoricalSite("Practice Facility 2", 6, "America/Chicago",
                               "Verify the operating history and approve the local staffing rules."),
    "facility_3": HistoricalSite("Practice Facility 3", 6, "America/New_York",
                             "Confirm the provider mapping, operating history and local staffing rules."),
    "facility_4": HistoricalSite("Practice Facility 4", 6, "America/New_York",
                              "Confirm the provider mapping, operating history and local staffing rules."),
    "facility_5": HistoricalSite("Practice Facility 5", 6, None,
                                   "Confirm the site identity, timezone, operating history and local staffing rules."),
    "facility_6": HistoricalSite("Practice Facility 6", 6, None,
                                "Confirm the site identity, timezone, operating history and local staffing rules."),
    "facility_7": HistoricalSite("Practice Facility 7", 6, None,
                             "Confirm the site identity, timezone, operating history and local staffing rules."),
})


OPERATING_RULES = (
    "capacity", "hourly_rate", "athletes_per_trainer", "min_trainers", "min_shift_hours",
    "weekday_open", "weekday_close", "weekend_open", "weekend_close", "closed_dates",
)


def historical_site_ready(facility_id):
    site = HISTORICAL_SITES[facility_id]
    return site.pending is None and bool(site.timezone) and (facility_id == "facility_1" or site.approval is not None)


def require_historical_approval(facility, settings, package_sha256):
    site = HISTORICAL_SITES.get(facility.location_id)
    if site is None or site.approval is None:
        raise ValueError("This facility is pending review of its own historical data and operating rules.")
    if site.timezone is None or facility.timezone != site.timezone:
        raise ValueError("The selected facility timezone must match its approved historical timezone.")
    approval = site.approval
    rules = {name: getattr(settings, name) for name in OPERATING_RULES}
    if rules != dict(approval.planning_rules):
        raise ValueError("Planning settings must match the approved historical operating rules for this facility.")
    if settings.policy != "Cost-efficient" or settings.compare_policies:
        raise ValueError("Additional facilities currently support Cost-efficient historical evaluation only.")
    if package_sha256 not in approval.package_sha256:
        raise ValueError("This registration ZIP has not been reviewed for the selected facility. Ask the data team to verify its source.")
    return approval
