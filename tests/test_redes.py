"""Testes dos adapters (Instagram com login unificado, Facebook, Threads), sem rede."""
import json

import pytest

import redes as r


class Resp:
    def __init__(self, corpo, status=200):
        self.status_code, self._corpo = status, corpo
        self.content = json.dumps(corpo).encode()

    def json(self):
        return self._corpo


class FakeRequests:
    def __init__(self, rotas):
        self.rotas, self.chamadas = rotas, []

    def _resp(self, metodo, url, dados, headers=None):
        self.chamadas.append((metodo, url, dados, headers))
        for trecho, resposta in self.rotas.items():
            if trecho in url:
                return resposta(dados) if callable(resposta) else resposta
        raise AssertionError(f"rota inesperada: {metodo} {url}")

    def get(self, url, params=None, timeout=None):
        return self._resp("GET", url, params)

    def post(self, url, data=None, json=None, headers=None, timeout=None):
        return self._resp("POST", url, data if data is not None else json, headers)


@pytest.fixture(autouse=True)
def sem_espera(monkeypatch):
    monkeypatch.setattr(r.time, "sleep", lambda s: None)


CONTA = Resp({"data": [{"id": "1789", "username": "neogen"}], "paging": {}})


def test_host_e_graph_facebook():
    assert r.GRAPH.startswith("https://graph.facebook.com/v")
    assert r.THREADS.startswith("https://graph.threads.com/")


def test_descobre_conta_por_assigned_instagram_accounts(monkeypatch):
    fake = FakeRequests({"me/assigned_instagram_accounts": CONTA})
    monkeypatch.setattr(r, "requests", fake)
    assert r.Instagram("tok").user_id == "1789"
    _, url, params, _ = fake.chamadas[0]
    assert url.endswith("/me/assigned_instagram_accounts") and params["access_token"] == "tok"


def test_ig_user_id_evita_a_descoberta(monkeypatch):
    fake = FakeRequests({})
    monkeypatch.setattr(r, "requests", fake)
    assert r.Instagram("tok", "42").user_id == "42" and fake.chamadas == []


def test_sem_conta_ou_varias_contas_da_erro(monkeypatch):
    monkeypatch.setattr(r, "requests", FakeRequests({"assigned": Resp({"data": []})}))
    with pytest.raises(r.RedeErro, match="nenhuma conta"):
        r.Instagram("tok")
    duas = Resp({"data": [{"id": "1", "username": "a"}, {"id": "2", "username": "b"}]})
    monkeypatch.setattr(r, "requests", FakeRequests({"assigned": duas}))
    with pytest.raises(r.RedeErro, match="IG_USER_ID"):
        r.Instagram("tok")


def ig_fake():
    n = {"c": 0}

    def novo(dados):
        n["c"] += 1
        return Resp({"id": f"c{n['c']}"})
    return FakeRequests({
        "/1789/media_publish": Resp({"id": "m9"}),
        "/1789/media": novo,
        "/c": Resp({"status_code": "FINISHED"}),
        "/m9": Resp({"permalink": "https://www.instagram.com/p/x/"}),
    })


def posts(fake, trecho):
    return [d for m, u, d, _ in fake.chamadas if m == "POST" and u.endswith(trecho)]


def test_imagem_unica_no_instagram(monkeypatch):
    fake = ig_fake()
    monkeypatch.setattr(r, "requests", fake)
    res = r.Instagram("tok", "1789").publicar_post(
        "imagem", [{"url": "https://u/1.jpg", "video": False, "alt": None}], "oi", True)
    assert res == ("m9", "https://www.instagram.com/p/x/")
    criado = posts(fake, "/1789/media")[0]
    assert criado["is_ai_generated"] == "true" and "alt_text" not in criado
    assert posts(fake, "/media_publish")[0]["creation_id"] == "c1"


def test_reels_no_instagram(monkeypatch):
    fake = ig_fake()
    monkeypatch.setattr(r, "requests", fake)
    r.Instagram("tok", "1789").publicar_post(
        "reels", [{"url": "https://u/v.mp4", "video": True, "alt": None}], "reel", False, "https://u/capa.jpg")
    criado = posts(fake, "/1789/media")[0]
    assert criado["media_type"] == "REELS" and criado["video_url"] == "https://u/v.mp4"
    assert criado["cover_url"] == "https://u/capa.jpg" and criado["share_to_feed"] == "true"
    assert "is_ai_generated" not in criado


def test_carrossel_com_video_no_instagram(monkeypatch):
    fake = ig_fake()
    monkeypatch.setattr(r, "requests", fake)
    r.Instagram("tok", "1789").publicar_post("carrossel", [
        {"url": "https://u/1.jpg", "video": False, "alt": "card"},
        {"url": "https://u/2.mp4", "video": True, "alt": None}], "c", True)
    filho_img, filho_vid, pai = posts(fake, "/1789/media")
    assert filho_img["is_carousel_item"] == "true" and filho_img["alt_text"] == "card"
    assert filho_vid["media_type"] == "VIDEO" and "is_ai_generated" not in filho_vid
    assert pai["media_type"] == "CAROUSEL" and pai["children"] == "c1,c2" and pai["is_ai_generated"] == "true"


def test_erro_da_graph_api_vira_rede_erro(monkeypatch):
    fake = FakeRequests({"/1789/media": Resp({"error": {"message": "bad", "code": 100}}, 400)})
    monkeypatch.setattr(r, "requests", fake)
    with pytest.raises(r.InstagramErro, match="bad"):
        r.Instagram("tok", "1789").container(image_url="x")


def test_container_com_erro(monkeypatch):
    monkeypatch.setattr(r, "requests", FakeRequests({"/c1": Resp({"status_code": "ERROR"})}))
    with pytest.raises(r.RedeErro, match="ERROR"):
        r.Instagram("tok", "1789").esperar("c1")


# ---------------------------------------------------------------- facebook ---

def test_facebook_pega_token_da_pagina_com_token_do_sistema(monkeypatch):
    fake = FakeRequests({"/555": Resp({"access_token": "PAGE", "id": "555"})})
    monkeypatch.setattr(r, "requests", fake)
    fb = r.Facebook("555", None, "SISTEMA")
    assert fb.token == "PAGE" and fake.chamadas[0][2]["access_token"] == "SISTEMA"


def test_facebook_cai_para_me_accounts_quando_o_pedido_direto_falha(monkeypatch):
    erro = Resp({"error": {"message": "(#100) requires the 'pages_read_engagement' permission", "code": 100}}, 400)
    contas = Resp({"data": [{"id": "999", "access_token": "OUTRA"}, {"id": "555", "name": "NeoGen",
                                                                     "access_token": "PAGE"}], "paging": {}})
    fake = FakeRequests({"/me/accounts": contas, "/555": erro})
    monkeypatch.setattr(r, "requests", fake)
    fb = r.Facebook("555", None, "SISTEMA")
    assert fb.token == "PAGE" and fb.origem_token == "token da Página obtido por GET /me/accounts"
    assert all(c[2]["access_token"] == "SISTEMA" for c in fake.chamadas)
    assert all(c[1].startswith(r.GRAPH + "/") for c in fake.chamadas)


def test_facebook_pagina_fora_de_me_accounts_explica(monkeypatch):
    fake = FakeRequests({"/me/accounts": Resp({"data": [{"id": "999", "access_token": "OUTRA"}]}),
                         "/555": Resp({"error": {"message": "(#100) Object does not exist"}}, 400)})
    monkeypatch.setattr(r, "requests", fake)
    with pytest.raises(r.RedeErro, match="não está entre as Páginas") as e:
        r.Facebook("555", None, "SISTEMA")
    assert "SISTEMA" not in str(e.value) and "OUTRA" not in str(e.value)


def test_facebook_page_token_tem_prioridade(monkeypatch):
    fake = FakeRequests({})
    monkeypatch.setattr(r, "requests", fake)
    fb = r.Facebook("555", "PAGE", "SISTEMA")
    assert fb.token == "PAGE" and fb.origem_token == "FB_PAGE_TOKEN" and fake.chamadas == []


def test_facebook_foto_e_album(monkeypatch):
    n = {"f": 0}

    def foto(dados):
        n["f"] += 1
        return Resp({"id": f"f{n['f']}", "post_id": "555_9"})
    fake = FakeRequests({"/555/photos": foto, "/555/feed": Resp({"id": "555_10"}),
                         "/555_": Resp({"permalink_url": "https://facebook.com/p"})})
    monkeypatch.setattr(r, "requests", fake)
    fb = r.Facebook("555", "PAGE")
    assert fb.publicar_post("imagem", [{"url": "u1", "video": False}], "oi", False) == ("555_9", "https://facebook.com/p")
    fb.publicar_post("carrossel", [{"url": "u1", "video": False}, {"url": "u2", "video": False}], "oi", False)
    soltas = posts(fake, "/555/photos")[1:]
    assert all(d["published"] == "false" for d in soltas)
    feed = posts(fake, "/555/feed")[0]
    assert feed["message"] == "oi" and json.loads(feed["attached_media[1]"]) == {"media_fbid": "f3"}


def test_facebook_reel_tres_fases(monkeypatch):
    fake = FakeRequests({
        "rupload.facebook.com": Resp({"success": True}),
        "/555/video_reels": lambda d: Resp({"video_id": "v1", "upload_url": "x"} if d.get("upload_phase") == "start"
                                           else {"success": True}),
        "/v1": Resp({"status": {"video_status": "upload_complete"}}),
    })
    monkeypatch.setattr(r, "requests", fake)
    vid, link = r.Facebook("555", "PAGE").publicar_post("reels", [{"url": "https://u/v.mp4", "video": True}],
                                                        "reel", True)
    assert vid == "v1" and link.endswith("/reel/v1")
    envio = [c for c in fake.chamadas if "rupload" in c[1]][0]
    assert envio[3]["file_url"] == "https://u/v.mp4" and envio[3]["Authorization"] == "OAuth PAGE"
    fim = posts(fake, "/555/video_reels")[-1]
    assert fim["upload_phase"] == "finish" and fim["video_state"] == "PUBLISHED" and fim["is_ai_generated"] == "true"


def test_facebook_recusa_carrossel_com_video(monkeypatch):
    monkeypatch.setattr(r, "requests", FakeRequests({}))
    with pytest.raises(r.RedeErro):
        r.Facebook("555", "PAGE").publicar_post("carrossel", [{"url": "a", "video": False},
                                                              {"url": "b", "video": True}], "x", False)


# ----------------------------------------------------------------- threads ---

def test_threads_carrossel(monkeypatch):
    n = {"c": 0}

    def novo(dados):
        n["c"] += 1
        return Resp({"id": f"t{n['c']}"})
    fake = FakeRequests({"/me/threads_publish": Resp({"id": "pub1"}), "/me/threads": novo,
                         "/t": Resp({"status": "FINISHED"}), "/pub1": Resp({"permalink": "https://threads.com/x"})})
    monkeypatch.setattr(r, "requests", fake)
    res = r.Threads("TH").publicar_post("carrossel", [{"url": "u1", "video": False}, {"url": "u2", "video": True}],
                                        "texto", False)
    assert res == ("pub1", "https://threads.com/x")
    f1, f2, pai = posts(fake, "/me/threads")
    assert f1 == {"media_type": "IMAGE", "image_url": "u1", "is_carousel_item": "true", "access_token": "TH"}
    assert f2["media_type"] == "VIDEO" and pai["media_type"] == "CAROUSEL" and pai["children"] == "t1,t2"
    assert pai["text"] == "texto"
    assert all(u.startswith("https://graph.threads.com/v1.0/") for _, u, _, _ in fake.chamadas)


def test_threads_container_com_erro(monkeypatch):
    monkeypatch.setattr(r, "requests", FakeRequests({"/t1": Resp({"status": "ERROR", "error_message": "mídia"})}))
    with pytest.raises(r.RedeErro, match="mídia"):
        r.Threads("TH").esperar("t1")
