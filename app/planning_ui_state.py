"""Session draft retention and profile-local facility preferences."""
# WP_V5_SHARED_STATE
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from practicum.registration_sites import HISTORICAL_SITES

FORM_DEFAULTS = {
    "v2_q": "q90",
    "v2_policy": "Cost-efficient",
    "v2_cap": 8,
    "v2_min": 2,
    "v2_ratio": 4,
    "v2_wage": 16.0,
    "v2_shift": 2.0,
    "v2_wo": 14,
    "v2_wc": 20,
    "v2_eo": 10,
    "v2_ec": 16,
    "v2_closed": "",
    "v2_allq": True,
    "v2_allp": True,
    "v2_demo": False,
}

DRAFT_KEY = "wp_draft_settings"
UPLOAD_KEY = "wp_draft_upload_cache"

def restore_form(state, default_start):
    if not isinstance(default_start, date):
        raise ValueError("Invalid start date")
    saved = state.setdefault(DRAFT_KEY, {})
    for key, default in {
        "v2_start": default_start,
        **FORM_DEFAULTS
    }.items():
        if key not in state:
            state[key] = saved.get(key, default)

def remember_form(state):
    saved = state.setdefault(DRAFT_KEY, {})
    for key in ["v2_start", *FORM_DEFAULTS]:
        if key in state:
            saved[key] = state[key]

def on_upload_change(state, key):
    if key not in {
        "v2_frame", "v2_members", "v2_workers"
    }:
        raise ValueError("Unknown upload input")

    cache = state.setdefault(UPLOAD_KEY, {})
    upload = state.get(key)

    if upload is None:
        cache.pop(key, None)
    else:
        raw = upload.getvalue()

        if len(raw) > 25_000_000:
            cache.pop(key, None)
        else:
            cache[key] = {
                "name": upload.name,
                "content": raw
            }

def effective_upload_bytes(state, key, upload):
    if upload is not None:
        on_upload_change(state, key)
        return upload.getvalue()

    return state.get(
        UPLOAD_KEY, {}
    ).get(key, {}).get("content")

def retained_upload_name(state, key, upload):
    if upload is not None:
        return None
    return state.get(
        UPLOAD_KEY, {}
    ).get(key, {}).get("name")


def _facility_preference(workspace, mode):
    if mode not in {"historical", "shadow"}:
        raise ValueError("Unsupported facility preference.")
    outputs = Path(workspace).resolve() / "outputs"
    preferences = outputs / "manager_preferences"
    path = preferences / f"{mode}-facility.txt"
    if any(part.is_symlink() for part in (outputs, preferences, path)):
        raise OSError("The facility preference location contains a linked path.")
    return path


def read_facility_preference(workspace, mode):
    path = _facility_preference(workspace, mode)
    if not path.is_file():
        return None
    with path.open("r", encoding="ascii") as stream:
        facility = stream.read(64).strip()
    return facility if facility in HISTORICAL_SITES else None


def save_facility_preference(workspace, mode, facility):
    if facility not in HISTORICAL_SITES:
        raise ValueError("Choose a supported facility.")
    path = _facility_preference(workspace, mode)
    if read_facility_preference(workspace, mode) == facility:
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent, prefix=".selection-") as temp:
        staged = Path(temp) / "facility"
        staged.write_text(facility + "\n", encoding="ascii")
        staged.chmod(0o600)
        staged.replace(path)
