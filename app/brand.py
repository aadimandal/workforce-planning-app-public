"""Shared local branding. Proprietary fonts fall back without network requests."""
from pathlib import Path

GREEN = '#30BE20'
BLACK = '#000000'
WHITE = '#FFFFFF'
APP_DISPLAY_NAME = 'Workforce Planning'


def apply_brand():
    import streamlit as st
    css = Path(__file__).with_name('styles.css').read_text()
    st.markdown('<style>'+css+'</style>', unsafe_allow_html=True)
