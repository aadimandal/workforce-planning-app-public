"""Refresh changed presentation modules without reloading analytical engines/state."""
import hashlib
import importlib
from pathlib import Path

# Explicit dependency order; no engine, optimizer, persistence or data modules.
FRONTEND_MODULES=('gm_guidance_v18','operational_views_v22','manager_finance_panel','v14_commercial_panels','chart_views_v202','financial_decisions_v203','financial_ui_v203','visual_design_v202','product_design_v201','technical_evidence_v24','v20_workspace','setup_run_component')
def refresh_frontend():
    root=Path(__file__).parent
    changed=False
    for name in FRONTEND_MODULES:
        digest=hashlib.sha256((root/(name+'.py')).read_bytes()).hexdigest()
        module=importlib.import_module(name)
        changed=changed or getattr(module,'_wp_frontend_source_digest',None)!=digest
        if changed:
            module=importlib.reload(module)
            module._wp_frontend_source_digest=digest
