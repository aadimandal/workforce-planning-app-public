"""Manager interface for a separate, saved-plan demand proposal."""
from collections import Counter
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import json
import logging
import re

import pandas as pd
import streamlit as st

from practicum.registration_profile import INTERNAL_PLANNING, REGISTRATION_PROFILE, profile_of
from practicum.registration_sites import HISTORICAL_SITES
from practicum.utils import strftime_portable
from gm_guidance_v18 import manager_strategy_label
from guided_workflow import card, progress
from product_design_v201 import date_span

ROOT = Path(__file__).resolve().parents[1]
TITLE = "Review next week's demand"
ROUTE = 'Demand Review'
_DRAFT = 'demand_review_draft'
_SELECTION = 'demand_review_parent'
_LAUNCH = 'demand_review_launch_id'
_SCOPE = 'demand_review_scope'
_STAGES = ('Select plan and week', 'Upload expected workload CSV', 'Generate and export proposal')
_LOGGER = logging.getLogger(__name__)


def _show_review_error(message, error):
    if isinstance(error, OSError):
        _LOGGER.warning(message, exc_info=error)
        st.error(f'{message} Try again or ask support to check the local application log.')
    else:
        st.error(f'{message} {error}')


def _invalidate():
    st.session_state.pop(_DRAFT, None)


def _open(parent_id=None):
    _invalidate()
    st.session_state.update(v2_nav=ROUTE, v201_help=False)
    st.session_state.pop('demand_review_view', None)
    st.session_state[_LAUNCH] = parent_id


def _parents(root):
    from sequential_replanning_v101 import archived_staffing_record
    from v20_planning import saved_plan_choices

    plans = saved_plan_choices() if root == ROOT else saved_plan_choices(root)
    eligible = []
    for plan in plans:
        if not _can_review(plan):
            continue
        note = plan.folder / 'notes.json'
        try:
            if note.is_file() and not note.is_symlink() and note.stat().st_size <= 200_000:
                context = json.loads(note.read_text()).get('location_context') or {}
                if archived_staffing_record(context):
                    continue
        except (OSError, ValueError, AttributeError):
            continue
        eligible.append(plan)
    return eligible


def _can_review(reference):
    if reference.model_profile != REGISTRATION_PROFILE:
        return False
    if reference.facility_id == 'facility_1':
        return True
    path = reference.folder / 'notes.json'
    try:
        if path.is_symlink() or path.stat().st_size > 200_000:
            return False
        return bool(json.loads(path.read_bytes())['location_context'].get('profile_config_sha256'))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def overview_action(run=None, *, root=ROOT):
    """Offer demand review alongside saved work, including after relaunch."""
    from demand_review import list_proposals

    parent_id = None
    if (run is not None and profile_of(run) == REGISTRATION_PROFILE
            and ((run.get('location_context') or {}).get('location_id', 'facility_1') == 'facility_1'
                 or (run.get('location_context') or {}).get('profile_config_sha256'))):
        parent_id = run.get('workspace_plan_id') or run.get('plan_id')
    try:
        available = parent_id or _parents(root) or list_proposals(root)
    except (OSError, ValueError):
        return
    if available:
        st.button(TITLE, key='demand_review_open', on_click=_open, args=(parent_id,))


def saved_plan_action(reference):
    if _can_review(reference):
        st.button(TITLE, key='demand_review_from_saved', on_click=_open, args=(reference.folder.name,))


def _choose_parent(parents):
    from v20_workspace import _saved_plan_label

    labels = [_saved_plan_label(reference) for reference in parents]
    counts = Counter(labels)
    display = {
        reference: label if counts[label] == 1 else f'{label} · {reference.folder.name}'
        for reference, label in zip(parents, labels)
    }
    requested = st.session_state.pop(_LAUNCH, None)
    if requested:
        selected = next((parent for parent in parents if parent.folder.name == requested), None)
        if selected is not None:
            st.session_state[_SELECTION] = selected
    return st.selectbox('Saved plan', parents, key=_SELECTION, format_func=display.__getitem__,
                        on_change=_invalidate)


def _slot_labels(slots):
    return [strftime_portable(datetime.fromisoformat(slot), '%a, %b %-d · %-I:%M %p') for slot in slots]


def _preview_frame(grid, overrides, comparison=None):
    expected = pd.Series((overrides.get(slot) for slot in grid.slot_start), index=grid.index, dtype='Int64')
    preview = pd.DataFrame({
        'slot': _slot_labels(grid.slot_start),
        'forecast': grid.forecast_workload.astype(float),
        'expected': expected,
        'source': expected.notna().map({True: 'Supplied CSV', False: 'Retained forecast'}),
    })
    if comparison is not None:
        result = comparison.set_index('slot_start').loc[grid.slot_start]
        preview['staffing'] = [
            f'{row.current_trainers} → {row.proposed_trainers} planned · {row.proposed_required} required'
            for row in result.itertuples()
        ]
    return preview


def _help():
    with st.expander('How this is calculated'):
        st.write('Use the same registration count as the forecast. For eligible sessions lasting up to '
                 '60 minutes, each registration counts during the session and through the 15 minutes before and '
                 'after it. The workload is the higher concurrent count of the two 15-minute intervals in each half-hour.')
        st.write('For example, a CSV value of 13 in the 5:30 PM row replaces the forecast for that half-hour with 13.')
        st.write('A blank keeps the forecast. Zero uses zero workload and the staffing minimum still applies. '
                 'A positive whole number is the total expected workload for the interval. '
                 'The proposal uses saved staffing rules and accounts for paid time separately from active staffing.')
        st.write('CSV files use the full week’s open half-hour grid. Keep every slot row and its timezone offset. '
                 'The template belongs to this review. Continue using the ordinary provider ZIP for weekly plan updates.')


def _show_review(result):
    from chart_views_v202 import review_periods

    meta = result['metadata']
    totals = meta['totals']
    compare = result['comparison']
    st.caption(meta['warning'])
    if meta['purpose'] == INTERNAL_PLANNING:
        st.caption('Internal planning recommendation · Recorded confirmations · Operational use requires the business’s approval.')
    if meta['no_change']:
        st.info('No demand changes entered')
    original_gap = (compare.proposed_required - compare.current_trainers).clip(lower=0).sum() * .5
    stats = pd.DataFrame([
        ['Modeled paid hours', f"{totals['original_paid_hours']:,.2f}", f"{totals['proposed_paid_hours']:,.2f}"],
        ['Estimated wages', f"${totals['original_wages']:,.2f}", f"${totals['proposed_wages']:,.2f}"],
        ['Uncovered trainer-hours', f"{original_gap:,.1f}", f"{totals['uncovered_trainer_hours']:,.1f}"],
    ], columns=['Same-week comparison', 'Current plan', 'Proposal'])
    st.table(stats, hide_index=True)
    st.caption('Both staffing gaps use the same expected workload. Review coverage alongside the estimated wages.')
    if totals['above_capacity_trainer_hours'] > 0:
        st.caption(f"{totals['above_capacity_trainer_hours']:,.1f} trainer-hours of demand exceed the staffing limit.")
    difference = totals['wage_difference']
    if abs(difference) < 1e-7:
        st.caption('No modeled wage change for this week.')
    else:
        direction = 'higher' if difference > 0 else 'lower'
        st.caption(f'${abs(difference):,.2f} {direction} in modeled wages for the same week.')
    if compare.committed.any():
        protected_days = compare.loc[compare.committed, 'slot_start'].str[:10]
        st.warning(f'This review includes committed staffing on '
                   f'{date_span(protected_days.min(), protected_days.max())}. '
                   'Saving the proposal leaves those commitments in place.')
    solver = meta.get('solver') or {}
    status = solver.get('status')
    label = {
        'proven_optimal': 'Proven optimum for the shift model',
        'within_mip_tolerance': 'Feasible solution within the solver’s optimality tolerance',
        'feasible_time_limit': 'Feasible solution at time limit',
        'same_requirement': 'Staffing requirement unchanged. The saved schedule was retained.',
        'boundary_staffing_retained': 'The saved schedule was retained to preserve paid time across the week boundary.',
    }.get(status)
    if label:
        st.caption(label)
    if days := meta.get('retained_paid_boundary_dates'):
        dates = ', '.join(strftime_portable(pd.Timestamp(day), '%b %-d') for day in days)
        st.caption(f'Paid obligations from the saved plan remain fixed on {dates}.')

    periods = compare[['slot_start', 'proposed_trainers', 'proposed_required']].rename(
        columns={'proposed_trainers': 'scheduled', 'proposed_required': 'required'}).copy()
    periods['timestamp'] = pd.to_datetime([datetime.fromisoformat(value).replace(tzinfo=None)
                                          for value in periods.slot_start])
    periods['date'] = periods.timestamp.dt.date
    periods = review_periods(periods, meta['settings']['capacity'])
    if not periods.empty:
        st.subheader('Periods to review')
        st.caption(f"{totals['uncovered_trainer_hours']:,.1f} modeled trainer-hours uncovered across this week.")
        for row in periods.head(4).itertuples():
            start_label = strftime_portable(row.timestamp, '%a, %b %-d · %-I:%M %p')
            end_label = strftime_portable(row.end, '%-I:%M %p')
            st.write(f'{start_label}–{end_label} · '
                     f'{row.issue} · {row.scheduled:.0f} planned · {row.required:.0f} required')
        if len(periods) > 4:
            st.caption(f'Showing 4 of {len(periods)} periods. The table and export show every half-hour.')

    with st.expander('Recommended shifts'):
        shifts = result['shifts']
        schedule = pd.DataFrame({
            'Shift start': _slot_labels(shifts.shift_start),
            'Shift end': _slot_labels(shifts.shift_end),
            'Paid trainer-hours': shifts.paid_hours,
        })
        st.dataframe(schedule, hide_index=True, width='stretch')


def _review_filename_suffix(location_id, week):
    facility = re.sub(r'[^A-Za-z0-9_-]+', '-', location_id).strip('-_') or 'facility'
    return f'{facility}_{week}'


def _export(result, *, key, primary=False):
    from demand_review import export_review, export_review_evidence

    review = result['metadata']
    week = review['week_start']
    suffix = _review_filename_suffix(review['location_id'], week)
    st.download_button('Download demand review (Excel .xlsx)', export_review(result), file_name=f'Workforce_Demand_Review_{suffix}.xlsx',
                       mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', key=key,
                       type='primary' if primary else 'secondary')
    with st.expander('Technical Evidence'):
        if review.get('allowance_pct', 0):
            st.write(f"Historical demand allowance · {review['allowance_pct']:g}%")
        st.download_button('Download proposal evidence (Excel .xlsx)', export_review_evidence(result),
                           file_name=f'Workforce_Demand_Review_Evidence_{suffix}.xlsx',
                           mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', key=key+'_evidence')


def _proposal_label(folder):
    path = folder / 'metadata.json'
    try:
        if path.is_symlink() or path.stat().st_size > 20_000:
            return f'Unavailable proposal · {folder.name[-8:]}'
        meta = json.loads(path.read_text())
        from sequential_replanning_v101 import archived_staffing_record

        if archived_staffing_record(meta):
            return f'Previous version required · {folder.name[-6:]}'
        week = date_span(meta['week_start'], pd.Timestamp(meta['week_end_exclusive']) - pd.Timedelta(days=1))
        settings = meta['settings']
        entered = datetime.fromisoformat(meta['entered_utc']).astimezone(ZoneInfo(meta['timezone']))
        return (f"{week} · {manager_strategy_label(settings['quantile'])} · {settings['policy']} · "
                f"{strftime_portable(entered, '%b %-d, %-I:%M:%S %p')} · {folder.name[-6:]}")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ZoneInfoNotFoundError):
        return f'Unavailable proposal · {folder.name[-8:]}'


def _saved_proposals(paths, root):
    from demand_review import load_proposal

    choice = st.selectbox('Saved proposal', paths, key='demand_review_saved_choice',
                          format_func=_proposal_label)
    try:
        result = load_proposal(choice, root)
        meta = result['metadata']
        compare = result['comparison']
        week = date_span(meta['week_start'], pd.Timestamp(meta['week_end_exclusive']) - pd.Timedelta(days=1))
        facility = HISTORICAL_SITES[meta['location_id']].label
        st.caption(f"{facility} · {week} · {manager_strategy_label(meta['settings']['quantile'])} "
                   f"· {meta['settings']['policy']}")
        st.caption('Unapproved demand proposal')
        with st.expander('Proposal details'):
            st.write(f"Parent plan · {meta['parent_id']}")
            st.write(f"Input source · {meta['input_source']}")
            st.write(f"Entry time · {meta['entered_utc']}")
            st.write(f"Timezone · {meta['timezone']}")
        overrides = dict(zip(compare.slot_start, compare.expected_workload))
        frame = _preview_frame(compare, overrides, compare)
        st.dataframe(frame, hide_index=True, width='stretch', column_config=_columns())
        _show_review(result)
        _export(result, key='demand_export_saved')
    except (OSError, ValueError) as error:
        _show_review_error('Could not open this saved proposal.', error)


def _columns():
    return {
        'slot': st.column_config.TextColumn('Date and time', width=147),
        'forecast': st.column_config.NumberColumn('Forecast workload', width=137, format='%.2f'),
        'expected': st.column_config.NumberColumn('Expected workload', width=132, format='%d'),
        'source': st.column_config.TextColumn('Workload source', width=150),
        'staffing': st.column_config.TextColumn('Staffing comparison', width=182),
    }


def _review_week(parents, root):
    from demand_review import week_choices, week_grid
    from v20_planning import load_saved_plan
    from visual_design_v202 import context_line

    reference = _choose_parent(parents)
    try:
        parent = load_saved_plan(reference, root=root)
        if pd.isna(pd.Timestamp(parent['settings'].start)):
            raise ValueError('Choose a saved plan that has a planning start date.')
        weeks = week_choices(parent)
    except (OSError, ValueError) as error:
        _invalidate()
        _show_review_error('Could not review this saved plan.', error)
        return None
    context_line(parent)
    week = st.selectbox('Week', weeks, key=f'demand_review_week_{reference.folder.name}',
                        format_func=lambda day: date_span(day, pd.Timestamp(day) + pd.Timedelta(days=6)),
                        on_change=_invalidate)
    try:
        grid = week_grid(parent, week)
    except (OSError, ValueError) as error:
        _invalidate()
        _show_review_error('Could not load this week.', error)
        return None
    return reference, parent, week, grid


def _workload_entry(parent, week, grid, scope):
    from demand_review import make_template, parse_template

    key = sha256(repr(scope).encode()).hexdigest()[:16]
    st.caption('Current bookings may underestimate final demand. Ask your data team to prepare the expected '
               'total workload, including anticipated additional bookings.')
    template_suffix = _review_filename_suffix(parent['location_context']['location_id'], week)
    st.download_button('Download demand-review template (CSV .csv)', make_template(grid),
                       file_name=f'Workforce_Demand_Template_{template_suffix}.csv',
                       mime='text/csv', key=f'demand_template_{key}')
    upload = st.file_uploader('Expected workload (CSV .csv)', type='csv', max_upload_size=1, key=f'demand_csv_{key}',
                              on_change=_invalidate)
    if upload is None:
        return None, None
    payload = upload.getvalue()
    try:
        overrides = parse_template(payload, grid)
    except ValueError as rejected:
        _invalidate()
        problem = {
            "Use the template's ISO local timestamps with their UTC offsets.":
                "A date or time was changed. Keep the date and time columns as downloaded.",
            "Use the template's valid local half-hour timestamps.":
                "A date or time is invalid. Keep the date and time columns as downloaded.",
            "A CSV timestamp is outside this week or uses the wrong local offset.":
                "A date or time does not match this week. Keep the date and time columns as downloaded.",
            "Use slot_start and expected_workload from the downloaded CSV template.":
                "A column name was changed. Keep the column headings as downloaded.",
        }.get(str(rejected), str(rejected))
        st.error(f'{problem} Remove the file or upload a corrected CSV for this week.')
        return None, None
    st.success('CSV validated for the selected week.')
    return overrides, sha256(payload).hexdigest()


def _new_review(parents, root):
    from demand_review import review, save_proposal

    tracker = st.container()
    with card('demand', 1, _STAGES[0]):
        selection = _review_week(parents, root)
    if selection is None:
        with tracker:
            progress(_STAGES, current=1)
        return
    reference, parent, week, grid = selection
    parent_hashes = parent.get('source_fingerprints') or {}
    scope = (str(reference.folder), week, tuple(sorted(parent_hashes.items())))
    if st.session_state.get(_SCOPE) != scope:
        _invalidate()
        st.session_state[_SCOPE] = scope

    with card('demand', 2, _STAGES[1]):
        overrides, digest = _workload_entry(parent, week, grid, scope)
        inputs = (scope, digest)
        draft = st.session_state.get(_DRAFT)
        if draft and (digest is None or draft['inputs'] != inputs):
            _invalidate()
            draft = None
        if overrides is not None:
            st.subheader('Expected workload preview')
            comparison = draft['result']['comparison'] if draft else None
            st.dataframe(_preview_frame(grid, overrides, comparison), hide_index=True, width='stretch',
                         height=310, column_config=_columns(), alt='Read-only expected workload for each operating half-hour')

    with card('demand', 3, _STAGES[2]):
        if digest is None:
            st.caption('Upload a valid expected workload CSV to generate a proposal.')
        elif not draft:
            st.caption('Review staffing for this week. The saved plan and commitments stay in place.')
        if st.button('Generate proposal', type='secondary' if draft else 'primary',
                     key='demand_generate', disabled=digest is None):
            _invalidate()
            try:
                with st.spinner('Calculating the week’s staffing proposal…'):
                    result = review(reference, week, overrides, 0, root,
                                    input_source='Manager CSV', input_sha256=digest)
                st.session_state[_DRAFT] = {'inputs': inputs, 'result': result}
                st.rerun()
            except (OSError, ValueError) as rejected:
                _show_review_error('Could not generate the proposal.', rejected)
                draft = None
        if draft:
            result = draft['result']
            st.subheader('Unapproved demand proposal')
            _show_review(result)
            saved = bool(draft.get('saved'))
            left, right = st.columns(2)
            with left:
                if st.button('Save demand proposal', type='secondary' if saved else 'primary',
                             key='demand_save', disabled=saved):
                    try:
                        draft['saved'] = save_proposal(result, root)
                    except (OSError, ValueError) as rejected:
                        _show_review_error('Could not save the proposal.', rejected)
                    else:
                        st.rerun()
            if draft.get('saved'):
                st.success('Demand proposal saved. Open it under Saved proposals.')
            with right:
                _export(result, key='demand_export', primary=saved)

    entered_count = sum(value is not None for value in overrides.values()) if overrides is not None else 0
    summaries = {1: date_span(week, pd.Timestamp(week) + pd.Timedelta(days=6))}
    if draft:
        summaries[3] = 'Demand proposal saved' if draft.get('saved') else 'Unapproved proposal ready'
        complete, current = (1, 2, 3), None
    elif digest is not None:
        complete, current = (1, 2), 3
    else:
        complete, current = (1,), 2
    if digest is not None:
        summaries[2] = f'{entered_count} half-hours entered' if entered_count else 'Forecast kept'
    with tracker:
        progress(_STAGES, complete=complete, current=current, summaries=summaries)
    _help()


def render(header, *, root=ROOT):
    from demand_review import list_proposals

    header('', TITLE, '')
    st.button('Back to Overview', key='demand_review_back', on_click=_invalidate_and_back)
    try:
        proposals = list_proposals(root)
        parents = _parents(root)
    except (OSError, ValueError) as error:
        _invalidate()
        _show_review_error('Could not read this review workspace.', error)
        return
    if not parents and not proposals:
        st.info('Create or open a saved registration plan to review demand.')
        _help()
        return
    if proposals:
        modes = ['New review', 'Saved proposals'] if parents else ['Saved proposals']
        mode = st.radio('Demand review view', modes, horizontal=True, label_visibility='collapsed',
                        key='demand_review_view', on_change=_invalidate)
        if mode == 'Saved proposals':
            _saved_proposals(proposals, root)
            return
    _new_review(parents, root)


def _invalidate_and_back():
    _invalidate()
    st.session_state.update(v2_nav='Overview', v201_view='Plan summary', v201_help=False)
