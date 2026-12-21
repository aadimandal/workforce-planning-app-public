"""Provisional facility settings for historical testing and calendar review."""

from datetime import timedelta
from types import MappingProxyType

from practicum.registration_sites import HISTORICAL_SITES


DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
CLOCK = tuple(f"{hour:02}:{minute:02}" for hour in range(24) for minute in (0, 30)) + ("24:00",)
CLOSED = "Closed"
WEEKLY_HOURS = MappingProxyType({site_id: (("13:00", "19:00"),) * 7 for site_id in HISTORICAL_SITES})
MINIMUM_ACTIVE_HOURS = (1.0, 1.5, 2.0, 3.0, 4.0)

# Practice timezones for the editor. They do not approve a facility profile.
EDITOR_TIMEZONES = MappingProxyType({
    "facility_5": "America/New_York",
    "facility_6": "America/New_York",
    "facility_7": "America/New_York",
})


def staffing_defaults(facility_id):
    return dict(capacity=HISTORICAL_SITES[facility_id].studios, min_trainers=2,
                athletes_per_trainer=4, hourly_rate=20.0, min_shift_hours=2.0)


def weekly_rules(hours, min_shift_hours):
    """Use the established local half-hour calendar shape, with one window per day."""
    rules = {}
    for day, (opens, closes) in zip(DAYS, hours, strict=True):
        if opens == CLOSED:
            rules[day] = {"closed": True}
            continue
        if opens is None or closes is None:
            raise ValueError(f"Enter operating hours or mark {day} closed.")
        if opens not in CLOCK[:-1] or closes not in CLOCK[1:]:
            raise ValueError(f"Use local half-hour times on {day}.")
        duration = (CLOCK.index(closes) - CLOCK.index(opens)) / 2
        if duration <= 0:
            raise ValueError(f"{day} closing time must follow opening time.")
        if duration < min_shift_hours:
            raise ValueError(f"{day} is shorter than the minimum active shift.")
        rules[day] = {"open": opens, "close": closes}
    if all(rule.get("closed") for rule in rules.values()):
        raise ValueError("Enter at least one operating day.")
    return rules


def reference_calendar(hours, first, end_exclusive, min_shift_hours=2.0):
    """Expand the draft week into dated reference rules without certifying any dates."""
    if end_exclusive <= first:
        raise ValueError("Choose an end date after the start date.")
    rules = weekly_rules(hours, min_shift_hours)
    dated = {}
    for offset in range((end_exclusive - first).days):
        day = first + timedelta(days=offset)
        dated[day.isoformat()] = rules[DAYS[day.weekday()]].copy()
    return dated


def testing_setup(facility_id, hours, staffing):
    site = HISTORICAL_SITES[facility_id]
    if staffing["min_trainers"] > staffing["capacity"]:
        raise ValueError("Minimum trainers must be within the provisional trainer cap.")
    return {
        "purpose": "provisional_historical_testing",
        "location_id": facility_id,
        "timezone": site.timezone,
        "studio_count": site.studios,
        "weekly_hours": weekly_rules(hours, staffing["min_shift_hours"]),
        "staffing_assumptions": dict(staffing),
        "paid_preparation_minutes": 15,
        "paid_cleanup_minutes": 15,
    }
