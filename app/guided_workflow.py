"""Shared manager workflow cards and responsive status display."""

from html import escape

import streamlit as st


def progress(stage_labels, complete=(), *, current=None, summaries=None):
    complete = set(complete)
    if current is None:
        current = next((step for step in range(1, len(stage_labels) + 1) if step not in complete), None)
    summaries = summaries or {}
    items = []
    for step, label in enumerate(stage_labels, start=1):
        state = 'complete' if step in complete else 'current' if step == current else 'pending'
        word = {'complete': 'Complete', 'current': 'Next action', 'pending': 'Pending'}[state]
        number = f'{step:02d}'
        marker = '<span class="wp-step-check"></span>' if state == 'complete' else number
        active = ' aria-current="step"' if state == 'current' else ''
        summary = summaries.get(step)
        detail = (f'<span class="wp-step-summary">{escape(summary)}</span>' if summary
                  else '<span class="wp-step-summary">Next action</span>' if state == 'current' else '')
        items.append(
            f'<li class="wp-progress-{state}"{active}>'
            f'<span class="wp-progress-marker" aria-hidden="true">{marker}</span>'
            f'<span><strong>{escape(label)}</strong>'
            f'<span class="wp-sr-only"> {word}</span>{detail}</span></li>'
        )
    st.markdown(
        f'<ol class="wp-workflow-progress" aria-label="Workflow progress">{"".join(items)}</ol>',
        unsafe_allow_html=True,
    )


def card(scope, step, title):
    panel = st.container(key=f'wp_guide_{scope}_{step}', border=True, gap='xsmall')
    panel.markdown(f'### {step:02d} — {title}')
    return panel
