"""Stubs das libs do Google para os testes rodarem sem elas instaladas e sem rede."""
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if "googleapiclient" not in sys.modules:
    try:
        import googleapiclient.discovery  # noqa: F401
        import google.oauth2.service_account  # noqa: F401
    except ImportError:
        google = types.ModuleType("google")
        oauth2 = types.ModuleType("google.oauth2")
        sa = types.ModuleType("google.oauth2.service_account")
        sa.Credentials = object
        oauth2.service_account = sa
        google.oauth2 = oauth2
        gac = types.ModuleType("googleapiclient")
        disc = types.ModuleType("googleapiclient.discovery")
        disc.build = lambda *a, **k: None
        gac.discovery = disc
        sys.modules.update({
            "google": google, "google.oauth2": oauth2, "google.oauth2.service_account": sa,
            "googleapiclient": gac, "googleapiclient.discovery": disc,
        })
