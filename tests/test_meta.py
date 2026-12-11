"""Testes do adapter do Instagram (login unificado) e do verificar_token, sem rede."""
import json
from datetime import datetime, timezone

import pytest

import publicar as p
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

    def _resp(self, metodo, url, dados):
        self.chamadas.append((metodo, url, dados))
        for trecho, resposta in self.rotas.items():
            if trecho in url:
                return resposta(dados) if callable(resposta) else resposta
        raise AssertionError(f"rota inesperada: {metodo} {url}")

    def get(self, url, params=None, timeout=None):
        return self._resp("GET", url, params)

    def post(self, url, data=None, timeout=None):
        return self._resp("POST", url, data)


CONTA = Resp({"data": [{"id": "1789", "username": "neogen"}], "paging": {}})


def test_host_e_graph_facebook():
    assert p.GRAPH.startswith("https://graph.facebook.com/v")
    assert v.GRAPH.startswith("https://graph.facebook.com/v")


def test_descobre_conta_por_assigned_instagram_accounts(monkeypatch):
    fake = FakeRequests({"me/assigned_instagram_accounts": CONTA})
    monkeypatch.setattr(p, "requests", fake)
    ig = p.Instagram("tok")
    assert ig.user_id == "1789"
    metodo, url, params = fake.chamadas[0]
    assert url.endswith("/me/assigned_instagram_accounts") and params["access_token"] == "tok"


def test_ig_user_id_evita_a_descoberta(monkeypatch):
    fake = FakeRequests({})
    monkeypatch.setattr(p, "requests", fake)
    assert p.Instagram("tok", "42").user_id == "42" and fake.chamadas == []


def test_sem_conta_ou_varias_contas_da_erro(monkeypatch):
    monkeypatch.setattr(p, "requests", FakeRequests({"assigned": Resp({"data": []})}))
    with pytest.raises(p.InstagramErro, match="nenhuma conta"):
        p.Instagram("tok")
    duas = Resp({"data": [{"id": "1", "username": "a"}, {"id": "2", "username": "b"}]})
    monkeypatch.setattr(p, "requests", FakeRequests({"assigned": duas}))
    with pytest.raises(p.InstagramErro, match="IG_USER_ID"):
        p.Instagram("tok")


def test_fluxo_de_publicacao_no_host_novo(monkeypatch):
    fake = FakeRequests({
        "/1789/media_publish": Resp({"id": "m9"}),
        "/1789/media": Resp({"id": "c1"}),
        "/c1": Resp({"status_code": "FINISHED"}),
        "/m9": Resp({"permalink": "https://www.instagram.com/p/x/"}),
    })
    monkeypatch.setattr(p, "requests", fake)
    ig = p.Instagram("tok", "1789")
    cid = ig.container(image_url="https://u/1.jpg", caption="oi", is_ai_generated=True, alt_text=None)
    ig.esperar(cid)
    assert ig.publicar(cid) == ("m9", "https://www.instagram.com/p/x/")
    post_media = fake.chamadas[0]
    assert post_media[1] == f"{p.GRAPH}/1789/media"
    assert post_media[2]["is_ai_generated"] == "true" and "alt_text" not in post_media[2]
    assert fake.chamadas[2][1] == f"{p.GRAPH}/1789/media_publish"
    assert fake.chamadas[2][2]["creation_id"] == "c1"


def test_erro_da_graph_api_vira_instagram_erro(monkeypatch):
    fake = FakeRequests({"/1789/media": Resp({"error": {"message": "bad", "code": 100}}, 400)})
    monkeypatch.setattr(p, "requests", fake)
    with pytest.raises(p.InstagramErro, match="bad"):
        p.Instagram("tok", "1789").container(image_url="x")


# ------------------------------------------------------------ verificar_token ---

AGORA = datetime(2026, 12, 11, tzinfo=timezone.utc)


def env(monkeypatch, **valores):
    for k in ("IG_TOKEN", "META_APP_ID", "META_APP_SECRET", "AVISAR_DIAS"):
        monkeypatch.delenv(k, raising=False)
    for k, val in valores.items():
        monkeypatch.setenv(k, val)


def test_verificar_sem_app_secret_so_testa_o_token(monkeypatch, capsys):
    env(monkeypatch, IG_TOKEN="tok")
    monkeypatch.setattr(v, "requests", FakeRequests({"assigned": CONTA}))
    assert v.main(AGORA) == 0
    assert "@neogen" in capsys.readouterr().out


def test_verificar_token_recusado(monkeypatch):
    env(monkeypatch, IG_TOKEN="tok")
    monkeypatch.setattr(v, "requests", FakeRequests({"assigned": Resp({"error": {"message": "expirou"}}, 400)}))
    with pytest.raises(SystemExit, match="expirou"):
        v.main(AGORA)


@pytest.mark.parametrize("expires_at,codigo", [
    (0, 0),                                                     # não vence
    (int(datetime(2027, 2, 1, tzinfo=timezone.utc).timestamp()), 0),   # longe
    (int(datetime(2026, 12, 15, tzinfo=timezone.utc).timestamp()), 1),  # 4 dias
])
def test_verificar_validade(monkeypatch, expires_at, codigo):
    env(monkeypatch, IG_TOKEN="tok", META_APP_ID="1", META_APP_SECRET="s")
    fake = FakeRequests({"assigned": CONTA,
                         "debug_token": Resp({"data": {"is_valid": True, "expires_at": expires_at}})})
    monkeypatch.setattr(v, "requests", fake)
    assert v.main(AGORA) == codigo
    assert fake.chamadas[1][2]["access_token"] == "1|s"
