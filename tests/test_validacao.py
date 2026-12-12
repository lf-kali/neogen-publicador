import pytest

import midia
import publicar as p
from midia import Midia

IMG = Midia("01.png", "imagem", 1080, 1350, tamanho=1000)


def post(**dados):
    base = {"imagens": ["01.png"], "legenda": "oi"}
    base.update(dados)
    return p.Post.de_json({"id": "A", "name": "v"}, base)


def checar(pst, midias=None, redes=("instagram",), ativas=("instagram", "facebook", "threads")):
    return midia.validar(pst, midias if midias is not None else {"01.png": IMG}, list(redes), list(ativas))


def test_post_ok():
    assert checar(post()).ok


@pytest.mark.parametrize("dados,trecho", [
    ({"imagens": []}, "sem imagens"),
    ({"imagens": [f"{i:02d}.png" for i in range(11)]}, "máx. 10"),
    ({"legenda": "x" * 2201}, "2201"),
    ({"legenda": "#a #b #c #d #e #f"}, "6 hashtags"),
    ({"ia": "sim"}, "true ou false"),
    ({"tipo": "story"}, "tipo"),
    ({"publicar_em": "amanhã"}, "publicar_em"),
    ({"redes": ["tiktok"]}, "rede desconhecida"),
    ({"imagens": ["01.gif"]}, "formato"),
])
def test_erros(dados, trecho):
    nomes = dados.get("imagens", ["01.png"])
    midias = {n: Midia(n, "imagem", 1080, 1350) for n in nomes}
    res = checar(post(**dados), midias)
    assert not res.ok and any(trecho in e for e in res.erros), res.erros


def test_cinco_hashtags_passam_e_limite_configuravel(monkeypatch):
    assert checar(post(legenda="#a #b #c #d #e")).ok
    monkeypatch.setenv("HASHTAGS_MAX", "2")
    assert not checar(post(legenda="#a #b #c")).ok


def test_link_na_legenda_so_avisa():
    res = checar(post(legenda="Chama em wa.me/5551999"))
    assert res.ok and any("link" in a for a in res.avisos)


def test_imagem_9x16_no_feed_e_erro():
    res = checar(post(), {"01.png": Midia("01.png", "imagem", 1080, 1920)})
    assert any("9:16" in e for e in res.erros)


def test_reels_regras():
    v = Midia("v.mp4", "video", 1080, 1920, 20.0, 5_000_000, "h264")
    assert post(imagens=["v.mp4"]).tipo == "reels"
    assert checar(post(imagens=["v.mp4"]), {"v.mp4": v}).ok
    longo = Midia("v.mp4", "video", 1080, 1920, 120.0, 5_000_000, "h264")
    assert checar(post(imagens=["v.mp4"]), {"v.mp4": longo}).ok          # Instagram aceita
    res = checar(post(imagens=["v.mp4"]), {"v.mp4": longo}, redes=("instagram", "facebook"))
    assert any("90 s" in e for e in res.erros)                          # Facebook não
    grande = Midia("v.mp4", "video", 1080, 1920, 20.0, 80 * 1024 * 1024, "h264")
    assert any("MB" in e for e in checar(post(imagens=["v.mp4"]), {"v.mp4": grande}).erros)
    deitado = Midia("v.mp4", "video", 1920, 1080, 20.0, 1000, "vp9")
    avisos = checar(post(imagens=["v.mp4"]), {"v.mp4": deitado}).avisos
    assert any("9:16" in a for a in avisos) and any("codec" in a for a in avisos)


def test_capa_faltando():
    v = Midia("v.mp4", "video", 1080, 1920, 20.0, 1000, "h264")
    res = checar(post(imagens=["v.mp4"], capa="capa.png"), {"v.mp4": v})
    assert any("capa.png" in e for e in res.erros)


def test_threads_conta_o_aviso_de_ia(monkeypatch):
    monkeypatch.delenv("AVISO_IA_TEXTO", raising=False)
    texto = "x" * 490
    assert checar(post(legenda=texto), redes=("threads",)).ok
    assert not checar(post(legenda=texto, ia=True), redes=("threads",)).ok
    monkeypatch.setenv("AVISO_IA_TEXTO", "nenhum")
    assert checar(post(legenda=texto, ia=True), redes=("threads",)).ok


def test_rede_desligada_avisa():
    res = checar(post(redes=["facebook"]), ativas=("instagram",))
    assert res.ok and any("desligada" in a for a in res.avisos)


def test_carrossel_de_proporcoes_diferentes_avisa():
    midias = {"01.png": IMG, "02.png": Midia("02.png", "imagem", 1080, 1080)}
    res = checar(post(imagens=["01.png", "02.png"]), midias)
    assert res.ok and any("proporções" in a for a in res.avisos)


def test_info_de_drive():
    m = midia.info_de_drive({"name": "v.mp4", "size": "10",
                             "videoMediaMetadata": {"width": 1080, "height": 1920, "durationMillis": "15000"}})
    assert m.duracao == 15.0 and m.proporcao == 1080 / 1920
    assert midia.info_de_drive({"name": "01.png"}) is None
