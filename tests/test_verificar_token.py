import json
from datetime import datetime, timezone

import pytest

import verificar_token as v


class Resp:
    def __init__(self, corpo, status=200):
        self.status_code, self._corpo = status, corpo
        self.content = json.dumps(corpo).encode()

    def json(self):
        return self._corpo


class FakeRequests:
    def __init__(self, rotas):
        self.rotas, self.chamadas = rotas, []

    def get(self, url, params=None, timeout=None):
        self.chamadas.append(("GET", url, params))
        for trecho, resposta in self.rotas.items():
            if trecho in url and (not callable(resposta)):
                return resposta
            if trecho in url:
                return resposta(params)
        raise AssertionError(f"rota inesperada: {url}")


CONTA = Resp({"data": [{"id": "1789", "username": "neogen"}], "paging": {}})
AGORA = datetime(2026, 12, 11, tzinfo=timezone.utc)


def env(monkeypatch, **valores):
    for k in ("META_ACCESS_TOKEN", "IG_TOKEN", "META_APP_ID", "META_APP_SECRET", "AVISAR_DIAS", "FB_PAGE_ID", "FB_PAGE_TOKEN",
              "THREADS_TOKEN", "NOVO_THREADS_TOKEN_ARQUIVO"):
        monkeypatch.delenv(k, raising=False)
    for k, val in valores.items():
        monkeypatch.setenv(k, val)


def test_host_e_graph_facebook():
    assert v.GRAPH.startswith("https://graph.facebook.com/v")


def test_verificar_sem_app_secret_so_testa_o_token(monkeypatch, capsys):
    env(monkeypatch, META_ACCESS_TOKEN="tok")
    monkeypatch.setattr(v, "requests", FakeRequests({"assigned": CONTA}))
    assert v.main(AGORA) == 0
    assert "@neogen" in capsys.readouterr().out


def test_ig_token_ainda_funciona_como_reserva(monkeypatch, capsys):
    env(monkeypatch, IG_TOKEN="antigo")
    fake = FakeRequests({"assigned": CONTA})
    monkeypatch.setattr(v, "requests", fake)
    assert v.main(AGORA) == 0
    assert "@neogen" in capsys.readouterr().out
    assert fake.chamadas[0][2]["access_token"] == "antigo"


def test_meta_access_token_tem_preferencia_sobre_ig_token(monkeypatch):
    env(monkeypatch, META_ACCESS_TOKEN="novo", IG_TOKEN="antigo")
    fake = FakeRequests({"assigned": CONTA})
    monkeypatch.setattr(v, "requests", fake)
    assert v.main(AGORA) == 0
    assert fake.chamadas[0][2]["access_token"] == "novo"


def test_sem_token_pede_meta_access_token(monkeypatch):
    env(monkeypatch)
    with pytest.raises(SystemExit, match="META_ACCESS_TOKEN"):
        v.main(AGORA)


def test_verificar_token_recusado(monkeypatch):
    env(monkeypatch, META_ACCESS_TOKEN="tok")
    monkeypatch.setattr(v, "requests", FakeRequests({"assigned": Resp({"error": {"message": "expirou"}}, 400)}))
    with pytest.raises(SystemExit, match="expirou"):
        v.main(AGORA)


@pytest.mark.parametrize("expires_at,codigo", [
    (0, 0),
    (int(datetime(2027, 2, 1, tzinfo=timezone.utc).timestamp()), 0),
    (int(datetime(2026, 12, 15, tzinfo=timezone.utc).timestamp()), 1),
])
def test_verificar_validade(monkeypatch, expires_at, codigo):
    env(monkeypatch, META_ACCESS_TOKEN="tok", META_APP_ID="1", META_APP_SECRET="s")
    fake = FakeRequests({"assigned": CONTA,
                         "debug_token": Resp({"data": {"is_valid": True, "expires_at": expires_at}})})
    monkeypatch.setattr(v, "requests", fake)
    assert v.main(AGORA) == codigo
    assert fake.chamadas[1][2]["access_token"] == "1|s"


def test_pagina_do_facebook(monkeypatch, capsys):
    env(monkeypatch, META_ACCESS_TOKEN="tok", FB_PAGE_ID="555")
    fake = FakeRequests({"assigned": CONTA,
                         "/555": lambda prm: Resp({"access_token": "PAGE"} if prm["fields"] == "access_token"
                                                  else {"name": "NeoGen"})})
    monkeypatch.setattr(v, "requests", fake)
    assert v.main(AGORA) == 0 and "NeoGen" in capsys.readouterr().out


def test_pagina_do_facebook_por_me_accounts(monkeypatch, capsys):
    env(monkeypatch, META_ACCESS_TOKEN="tok", FB_PAGE_ID="555")
    negado = Resp({"error": {"message": "(#100) requires the 'pages_read_engagement' permission"}}, 400)
    fake = FakeRequests({"assigned": CONTA,
                         "/me/accounts": Resp({"data": [{"id": "555", "access_token": "PAGE"}]}),
                         "/555": lambda prm: Resp({"name": "NeoGen"}) if prm["access_token"] == "PAGE" else negado})
    monkeypatch.setattr(v, "requests", fake)
    assert v.main(AGORA) == 0
    out = capsys.readouterr().out
    assert "GET /me/accounts" in out and "NeoGen" in out and "PAGE" not in out.replace("Página", "")


def test_fb_page_token_tem_prioridade_e_avisa(monkeypatch, capsys):
    env(monkeypatch, META_ACCESS_TOKEN="tok", FB_PAGE_ID="555", FB_PAGE_TOKEN="PAGETOK")
    fake = FakeRequests({"assigned": CONTA, "/555": Resp({"name": "NeoGen"})})
    monkeypatch.setattr(v, "requests", fake)
    assert v.main(AGORA) == 0
    out = capsys.readouterr().out
    assert "usando FB_PAGE_TOKEN" in out and "PAGETOK" not in out
    assert [c[2]["access_token"] for c in fake.chamadas if "/555" in c[1]] == ["PAGETOK"]


def test_renova_threads_e_grava_arquivo(monkeypatch, tmp_path):
    arquivo = tmp_path / "th"
    env(monkeypatch, META_ACCESS_TOKEN="tok", THREADS_TOKEN="velho", NOVO_THREADS_TOKEN_ARQUIVO=str(arquivo))
    fake = FakeRequests({"assigned": CONTA,
                         "refresh_access_token": Resp({"access_token": "novo", "expires_in": 5184000})})
    monkeypatch.setattr(v, "requests", fake)
    assert v.main(AGORA) == 0
    assert arquivo.read_text() == "novo" and (arquivo.stat().st_mode & 0o777) == 0o600
    assert fake.chamadas[-1][2] == {"grant_type": "th_refresh_token", "access_token": "velho"}


def test_threads_recusado_falha(monkeypatch, tmp_path):
    env(monkeypatch, META_ACCESS_TOKEN="tok", THREADS_TOKEN="velho", NOVO_THREADS_TOKEN_ARQUIVO=str(tmp_path / "th"))
    monkeypatch.setattr(v, "requests", FakeRequests({
        "assigned": CONTA, "refresh_access_token": Resp({"error": {"message": "expired"}}, 400)}))
    assert v.main(AGORA) == 1
