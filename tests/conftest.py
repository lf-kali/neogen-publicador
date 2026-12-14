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


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def sem_email_de_verdade(monkeypatch):
    """Nenhum teste manda e-mail: limpa as variáveis de SMTP e bloqueia o smtplib.
    Os testes de e-mail trocam o SMTP por um falso (tests/test_aviso_email.py)."""
    import smtplib
    for nome in ("SMTP_USUARIO", "SMTP_SENHA", "AVISO_EMAIL_PARA", "SMTP_HOST", "SMTP_PORTA"):
        monkeypatch.delenv(nome, raising=False)

    def bloqueado(*a, **k):
        raise AssertionError("teste tentou abrir conexão SMTP de verdade")
    monkeypatch.setattr(smtplib, "SMTP_SSL", bloqueado)
    monkeypatch.setattr(smtplib, "SMTP", bloqueado)
