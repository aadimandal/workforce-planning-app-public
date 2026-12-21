"""Historical facility setup editor kept separate from reviewed inputs."""

from datetime import date, datetime, time

import streamlit as st

from practicum.registration_sites import HISTORICAL_SITES
from practicum.replanning_validation import normalize_exceptions
from practicum.utils import strftime_portable
from practicum.facility_testing_defaults import (
    CLOCK, CLOSED, DAYS, EDITOR_TIMEZONES, MINIMUM_ACTIVE_HOURS,
    WEEKLY_HOURS, staffing_defaults, testing_setup,
)

_PROFILE_TEXT_FIELDS = (
    "timezone", "source_system", "provider_customer_id", "provider_location_id",
    "source_version", "calendar_version", "configuration_version",
)


def _select(label, options, default, key, **kwargs):
    index = options.index(default) if key not in st.session_state and default is not None else None
    return st.selectbox(label, options, index=index, key=key, **kwargs)


def _number(column, label, key, default, **bounds):
    value = None if key in st.session_state else default
    return column.number_input(label, value=value, key=key, **bounds)


def _text(column, label, key, default="", **kwargs):
    return column.text_input(label, value="" if key in st.session_state else default, key=key, **kwargs)


def apply_profile(profile, prefix, *, include_source_class=True):
    """Load a validated editable profile before drawing its widgets or from a callback."""
    form = prefix + "_testing_"
    for day, rule in profile["weekly_hours"].items():
        st.session_state[form + day + "_open"] = CLOSED if rule.get("closed") else rule["open"]
        st.session_state[form + day + "_close"] = rule.get("close")
    for name, value in profile["staffing_assumptions"].items():
        # Keep the confirmed JSON representation when an unchanged number is displayed.
        if name in ("hourly_rate", "min_shift_hours"):
            st.session_state[form + "exact_" + name] = value
            value = float(value)
        st.session_state[form + name] = value
    for name in _PROFILE_TEXT_FIELDS:
        st.session_state[form + name] = profile[name]
        st.session_state[form + "source_value_" + name] = profile[name]
    if include_source_class:
        st.session_state[form + "source_data_class"] = profile["source_data_class"]
    st.session_state[form + "exception_rules"] = dict(profile["dated_exceptions"])
    st.session_state.pop(form + "exception_selected", None)
    _edit_exception_fields(form)


def _apply_hours(form, days, start_key, end_key):
    opens = st.session_state[start_key]
    closes = None if opens == CLOSED else st.session_state[end_key]
    for day in days:
        st.session_state[form + day + "_open"] = opens
        st.session_state[form + day + "_close"] = closes


def _bulk_hours(form, days, name, defaults):
    opening, closing, action = st.columns((2, 2, 2), vertical_alignment="bottom")
    start_key = form + name + "_bulk_open"
    end_key = form + name + "_bulk_close"
    with opening:
        opens = _select(f"{name} opening", (*CLOCK[:-1], CLOSED), defaults[0], start_key,
                        placeholder="Choose a time")
    with closing:
        closes = _select(f"{name} closing", CLOCK[1:], defaults[1], end_key,
                         placeholder="Choose a time", disabled=opens == CLOSED)
    valid = opens == CLOSED or (opens is not None and closes is not None and opens < closes)
    action.button(f"Apply to {name.lower()}", key=form + name + "_bulk_apply", disabled=not valid,
                  help="Replace the daily hours shown below for these days.",
                  on_click=_apply_hours, args=(form, days, start_key, end_key))


def _source_defaults(facility_id, internal):
    site = HISTORICAL_SITES[facility_id]
    timezone = site.timezone or (EDITOR_TIMEZONES.get(facility_id, "") if internal else "")
    return dict(timezone=timezone, source_system="", provider_customer_id="", provider_location_id="",
                source_version="", calendar_version="", configuration_version="")


def _source_values(facility_id, form, source_class, internal):
    defaults = _source_defaults(facility_id, internal)
    return {name: st.session_state.get(form + "source_value_" + name, default)
            for name, default in defaults.items()}


def _record_source_input(form, name):
    st.session_state[form + "source_value_" + name] = st.session_state[form + name].strip()


def render_facility_source_details(facility_id, prefix, *, source_class="genuine", internal=True):
    """Edit booking identifiers in the technical workflow using the facility draft."""
    form = prefix + "_testing_"
    values = _source_values(facility_id, form, source_class, internal)
    if internal and facility_id == "facility_7" and source_class == "genuine":
        st.caption("Confirm the booking provider, source and IDs for planning.")
    labels = {
        "timezone": "Local timezone", "source_system": "Booking provider",
        "provider_customer_id": "Provider customer ID", "provider_location_id": "Provider location ID",
        "source_version": "Source report version", "calendar_version": "Calendar version",
        "configuration_version": "Staffing configuration version",
    }
    columns = st.columns(2)
    for index, (name, label) in enumerate(labels.items()):
        _text(columns[index % 2], label, form + name, values[name] or "",
              on_change=_record_source_input, args=(form, name))
    return _source_values(facility_id, form, source_class, internal)


def _exception_date_label(value):
    return strftime_portable(date.fromisoformat(value), "%B %-d, %Y")


def _exception_time_label(value):
    if value == "24:00":
        return "12:00 AM (next day)"
    return strftime_portable(time.fromisoformat(value), "%-I:%M %p")


def exception_rows(rules):
    """Format local calendar rules consistently across initial and weekly views."""
    return [
        {"Date": _exception_date_label(day),
         "Operating status": "Closed" if rule.get("closed") else "Modified hours",
         "Opening": "—" if rule.get("closed") else _exception_time_label(rule["open"]),
         "Closing": "—" if rule.get("closed") else _exception_time_label(rule["close"])}
        for day, rule in sorted(rules.items())
    ]


def _edit_exception_fields(form, selected=None):
    rules = st.session_state.get(form + "exception_rules", {})
    rule = rules[selected] if selected else {}
    st.session_state[form + "exception_editing"] = selected
    st.session_state[form + "exception_date"] = date.fromisoformat(selected) if selected else None
    st.session_state[form + "exception_closed"] = rule.get("closed", False)
    st.session_state[form + "exception_open"] = rule.get("open")
    st.session_state[form + "exception_close"] = rule.get("close")
    st.session_state.pop(form + "exception_error", None)


def _validate_exception_date(day, protected, allowed):
    if day in protected:
        raise ValueError("This date is in the two-week commitment period. Its hours are protected.")
    if allowed and not allowed[0] <= day <= allowed[1]:
        raise ValueError("Choose a date within the allowed planning period.")


def _remove_exception(form, selected, protected, allowed):
    try:
        _validate_exception_date(selected, protected, allowed)
    except ValueError as error:
        st.session_state[form + "exception_error"] = str(error)
        return
    rules = dict(st.session_state[form + "exception_rules"])
    rules.pop(selected)
    st.session_state[form + "exception_rules"] = rules
    st.session_state.pop(form + "exception_selected", None)
    _edit_exception_fields(form)


def _add_or_edit_exception(form, min_shift_hours, protected, allowed):
    rules = dict(st.session_state.get(form + "exception_rules", {}))
    selected = st.session_state.get(form + "exception_date")
    editing = st.session_state.get(form + "exception_editing")
    try:
        if selected is None:
            raise ValueError("Choose a date.")
        selected = selected.isoformat()
        _validate_exception_date(selected, protected, allowed)
        if editing:
            _validate_exception_date(editing, protected, allowed)
        if selected in rules and selected != editing:
            raise ValueError("This date already has an exception. Select it to edit the existing entry.")
        if st.session_state[form + "exception_closed"]:
            rule = {"closed": True}
        else:
            opening, closing = (st.session_state.get(form + "exception_" + field)
                                for field in ("open", "close"))
            if not opening or not closing:
                raise ValueError("Choose opening and closing times.")
            rule = {"open": opening, "close": closing}
        rule = normalize_exceptions({selected: rule})[selected]
        _validate_exception_duration(selected, rule, min_shift_hours)
        if editing:
            rules.pop(editing)
        rules[selected] = rule
        if len(rules) > 3660:
            raise ValueError("Remove an existing exception before adding another.")
    except ValueError as error:
        st.session_state[form + "exception_error"] = str(error)
        return
    st.session_state[form + "exception_rules"] = rules
    _edit_exception_fields(form)


def _validate_exception_duration(day, rule, minimum):
    if (minimum is not None and not rule.get("closed")
            and (CLOCK.index(rule["close"]) - CLOCK.index(rule["open"])) / 2 < minimum):
        raise ValueError(f"Hours on {_exception_date_label(day)} must allow the {minimum:g}-hour minimum active shift.")


def _date_key(value):
    if isinstance(value, datetime):
        value = value.date()
    return str(value)


def render_calendar_exceptions(prefix, min_shift_hours, *, protected_dates=(), allowed_dates=None):
    """Review and edit local calendar exceptions without replacing committed hours."""
    form = prefix
    protected = frozenset(_date_key(value) for value in protected_dates)
    allowed = tuple(_date_key(value) for value in allowed_dates) if allowed_dates else None
    rules = st.session_state.get(form + "exception_rules", {})
    editing = st.session_state.get(form + "exception_editing")

    st.markdown("**Special hours and closures**")
    if rules:
        st.dataframe(exception_rows(rules), hide_index=True)
        if not editing:
            select, edit, remove = st.columns((2, 1, 1), vertical_alignment="bottom")
            with select:
                selected = st.selectbox("Exception to change", sorted(rules), index=None,
                                        format_func=_exception_date_label, key=form + "exception_selected",
                                        placeholder="Select a date")
            edit.button("Edit exception", disabled=not selected, key=form + "exception_edit",
                        on_click=_edit_exception_fields, args=(form, selected))
            remove.button("Remove exception", disabled=not selected, key=form + "exception_remove",
                          on_click=_remove_exception, args=(form, selected, protected, allowed))
    if editing:
        st.caption(f"Editing {_exception_date_label(editing)}")
    calendar, status = st.columns((2, 1), vertical_alignment="bottom")
    with calendar:
        st.date_input("Exception date", value=None, format="YYYY-MM-DD", key=form + "exception_date")
    closed = status.checkbox("Closed for the day", key=form + "exception_closed")
    if not closed:
        left, right = st.columns(2)
        with left:
            _select("Opening time", CLOCK[:-1], None, form + "exception_open",
                    format_func=_exception_time_label, placeholder="Choose a time")
        with right:
            _select("Closing time", CLOCK[1:], None, form + "exception_close",
                    format_func=_exception_time_label, placeholder="Choose a time")
    save, cancel = st.columns((1, 1)) if editing else (st.container(), None)
    save.button("Save exception" if editing else "Add exception", key=form + "exception_save",
                on_click=_add_or_edit_exception, args=(form, min_shift_hours, protected, allowed))
    if cancel:
        cancel.button("Cancel edit", key=form + "exception_cancel", on_click=_edit_exception_fields, args=(form,))
    if error := st.session_state.get(form + "exception_error"):
        st.error(error)
    try:
        for day, rule in rules.items():
            _validate_exception_date(day, protected, allowed)
            _validate_exception_duration(day, rule, min_shift_hours)
    except ValueError as error:
        st.error(str(error))
        return None
    return rules


def render_facility_testing_defaults(facility_id, prefix, *, expanded=False, internal=False,
                                     source_class=None, show_source_details=None):
    """Return the draft configuration for the data team from the entered settings."""
    defaults = staffing_defaults(facility_id)
    proposed = WEEKLY_HOURS[facility_id]
    form_prefix = prefix
    prefix += "_testing_"
    source_class = source_class or "genuine"
    show_source_details = not internal if show_source_details is None else show_source_details
    title = "Operating hours and staffing assumptions" if internal else "Provisional facility defaults"
    with st.container() if internal else st.expander(title, expanded=expanded):
        if internal:
            st.markdown(f"**{title}**")
            st.caption(f"{HISTORICAL_SITES[facility_id].studios} studios on record. Set the trainer limit independently.")
            if facility_id == "facility_7":
                if source_class == "synthetic":
                    st.warning("Facility 7 QA hours are synthetic suggestions for testing. Actual operating hours remain unverified.")
                else:
                    st.info("Facility 7 has no verified hours on file. Enter the actual hours below.")
            _bulk_hours(prefix, DAYS[:5], "Weekdays", proposed[0])
            _bulk_hours(prefix, DAYS[5:], "Weekend days", proposed[5])
        else:
            st.caption("These draft settings go to your data team for review. The app uses approved settings for planning.")
            if facility_id == "facility_7":
                st.info("Facility 7 hours are unconfirmed. Enter each day's hours or mark it closed.")
        hours = []
        for day, (default_open, default_close) in zip(DAYS, proposed, strict=True):
            opening, closing = st.columns(2)
            with opening:
                opens = _select(f"{day} opening", (*CLOCK[:-1], CLOSED), default_open,
                                prefix + day + "_open", placeholder="Choose a time")
            with closing:
                closes = _select(f"{day} closing", CLOCK[1:], default_close,
                                 prefix + day + "_close", placeholder="Choose a time",
                                 disabled=opens == CLOSED)
            hours.append((opens, closes))
        st.markdown("**Staffing assumptions**")
        left, right = st.columns(2)
        staffing = {
            "capacity": _number(left, "Maximum concurrent trainers", prefix + "capacity", defaults["capacity"],
                                min_value=2, max_value=12, step=1),
            "min_trainers": _number(right, "Minimum trainers while open", prefix + "min_trainers", defaults["min_trainers"],
                                    min_value=1, max_value=12, step=1),
            "athletes_per_trainer": _number(left, "Maximum workload units per trainer", prefix + "athletes_per_trainer",
                                            defaults["athletes_per_trainer"], min_value=1, max_value=15, step=1),
            "hourly_rate": _number(right, "Estimated hourly trainer cost ($)", prefix + "hourly_rate",
                                   defaults["hourly_rate"], min_value=0.0, max_value=500.0, step=0.5),
        }
        staffing["min_shift_hours"] = _select(
            "Minimum active shift (hours)", MINIMUM_ACTIVE_HOURS, defaults["min_shift_hours"], prefix + "min_shift_hours",
        )
        st.caption("Paid preparation and cleanup remain 15 minutes each per continuous paid block.")
        fields = _source_values(facility_id, prefix, source_class, internal)
        if show_source_details:
            st.markdown("**Booking source details**")
            fields = render_facility_source_details(facility_id, form_prefix, source_class=source_class, internal=internal)
        dated = render_calendar_exceptions(prefix, staffing["min_shift_hours"])
        if dated is None:
            return None
        try:
            if any(value is None for value in staffing.values()):
                raise ValueError("Enter all staffing assumptions.")
            for name in ("hourly_rate", "min_shift_hours"):
                exact = st.session_state.get(prefix + "exact_" + name)
                if exact == staffing[name]:
                    staffing[name] = exact
            setup = testing_setup(facility_id, hours, staffing)
            profile = {name: setup[name] for name in ("location_id", "weekly_hours", "staffing_assumptions")}
            profile.update(fields, dated_exceptions=dated, source_data_class=source_class or "genuine")
            setup["profile"] = profile
        except ValueError as error:
            st.info(str(error))
            return None
    return setup
