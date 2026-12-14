"""tools/diagnostico_meta.py com a Graph falsa: mostra escopos e insights, nunca tokens."""
import json
import runpy
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "diagnostico_meta.py"


class Resp:
    def __init__(self, corpo, status=200):
        self.status_code, self._corpo = status, corpo
        self.content = json.dumps(corpo).encode()

    def json(self):
        return self._corpo


def graph_falsa(url, params=None, timeout=None):
    params = params or {}
    if "debug_token" in url:
        return Resp({"data": {"type": "SYSTEM_USER", "is_valid": True, "expires_at": 0, "application": "App",
                              "scopes": ["instagram_basic", "instagram_manage_insights", "pages_show_list"]}})
    if "assigned_instagram_accounts" in url:
        return Resp({"data": [{"id": "1789", "username": "neogen"}]})
    if url.endswith("/1789/media"):
        return Resp({"data": [{"id": "m1", "media_type": "VIDEO", "media_product_type": "REELS",
                               "timestamp": "2026-12-12T22:00:00+0000", "like_count": 7, "comments_count": 2}]})
    if url.endswith("/m1/insights"):
        if params["metric"] == "shares":
            return Resp({"error": {"message": "metric não suportada; token SISTEMA_SECRETO"}}, 400)
        return Resp({"data": [{"name": params["metric"], "values": [{"value": 42}]}]})
    if "me/accounts" in url:
        return Resp({"data": [{"id": "555", "access_token": "PAGINA_SECRETA"}]})
    if params.get("fields") == "access_token":
        return Resp({"error": {"message": "(#100) sem permissão"}}, 400)
    return Resp({"name": "NeoGen"})


def test_diagnostico_mostra_insights_sem_tokens(monkeypatch, capsys):
    import requests
    for k in ("IG_TOKEN", "IG_USER_ID", "FB_PAGE_TOKEN", "META_APP_ID", "META_APP_SECRET"):
        monkeypatch.setenv(k, "")
    monkeypatch.setenv("META_ACCESS_TOKEN", "SISTEMA_SECRETO")
    monkeypatch.setenv("FB_PAGE_ID", "555")
    monkeypatch.setattr(requests, "get", graph_falsa)
    monkeypatch.setattr(sys, "argv", ["diagnostico_meta.py"])
    with pytest.raises(SystemExit) as fim:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    out = capsys.readouterr().out
    assert fim.value.code == 0
    assert "instagram_manage_insights no token: sim" in out
    assert "reach: 42" in out and "shares: recusada" in out and "curtidas=7" in out
    assert "obtido por GET /me/accounts" in out
    assert "SECRET" not in out
