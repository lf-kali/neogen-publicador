import io
import json
import sys
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

import publicar as p


def png(w=1080, h=1350, modo="RGBA"):
    buf = io.BytesIO()
    Image.new(modo, (w, h), (255, 0, 0, 0) if modo == "RGBA" else (255, 0, 0)).save(buf, "PNG")
    return buf.getvalue()


class FakeDrive:
    def __init__(self, arvore, conteudo):
        self.arvore, self.conteudo = arvore, conteudo
        self.marcas, self.movidos = [], []

    def listar(self, pasta_id, so_pastas=False):
        return [dict(i) for i in self.arvore.get(pasta_id, [])]

    def baixar(self, arquivo_id):
        return self.conteudo[arquivo_id]

    def marcar(self, pasta, props, novo_nome=None):
        self.marcas.append((pasta["id"], props, novo_nome))

    def mover(self, pasta, destino_id):
        self.movidos.append((pasta["id"], destino_id))


class FakeStorage:
    def __init__(self):
        self.vivos, self.subidos = set(), []

    def subir(self, caminho, dados):
        assert dados[:2] == b"\xff\xd8", "deveria subir JPEG"
        self.vivos.add(caminho)
        self.subidos.append(caminho)
        return f"https://x.supabase.co/storage/v1/object/public/instagram-tmp/{caminho}"

    def apagar(self, caminhos):
        self.vivos -= set(caminhos)


class FakeIG:
    def __init__(self, falhar_em=None):
        self.containers, self.publicados, self.falhar_em, self.n = [], [], falhar_em, 0

    def container(self, **campos):
        self.n += 1
        if self.falhar_em == self.n:
            raise p.InstagramErro("falha simulada")
        self.containers.append(campos)
        return f"c{self.n}"

    def esperar(self, cid):
        pass

    def publicar(self, cid):
        self.publicados.append(cid)
        return "m1", "https://www.instagram.com/p/abc/"


def montar(pastas, post_json=None, imagens=None):
    """pastas: lista de dicts de pasta em Aprovados; cada uma recebe os mesmos arquivos."""
    arvore = {"APROV": pastas}
    conteudo = {}
    for pasta in pastas:
        arquivos = []
        if post_json is not None:
            fid = f"{pasta['id']}-json"
            arquivos.append({"id": fid, "name": "post.json"})
            conteudo[fid] = json.dumps(post_json).encode()
        for nome, dados in (imagens or {}).items():
            fid = f"{pasta['id']}-{nome}"
            arquivos.append({"id": fid, "name": nome})
            conteudo[fid] = dados
        arvore[pasta["id"]] = arquivos
    return FakeDrive(arvore, conteudo)


@pytest.fixture
def rodar(monkeypatch):
    def _rodar(drive, ig=None, storage=None, args=()):
        storage = storage or FakeStorage()
        ig = ig or FakeIG()
        monkeypatch.setattr(p.Config, "do_ambiente", classmethod(lambda cls: p.Config(
            ig_token="t", ig_user_id=None, aprovados_ids=["APROV"], publicados_id="PUBL", sa_info={},
            supabase_url="https://x.supabase.co", supabase_key="k")))
        monkeypatch.setattr(p, "Drive", lambda sa: drive)
        monkeypatch.setattr(p, "Storage", lambda *a: storage)
        monkeypatch.setattr(p, "Instagram", lambda token, user_id=None: ig)
        monkeypatch.setattr(sys, "argv", ["publicar.py", *args])
        return p.main(), drive, storage, ig
    return _rodar


POST = {"imagens": ["01.png"], "legenda": "Teste #neogen", "ia": True}


def test_pasta_sem_post_json_e_ignorada(rodar, capsys):
    drive = montar([{"id": "A", "name": "2026-12-10-x"}], post_json=None, imagens={"01.png": png()})
    codigo, drive, storage, ig = rodar(drive)
    assert codigo == 0 and ig.publicados == [] and drive.marcas == []
    assert "Nada para publicar" in capsys.readouterr().out


@pytest.mark.parametrize("pasta", [
    {"id": "A", "name": "✅ 2026-12-10-x"},
    {"id": "A", "name": "2026-12-10-x", "appProperties": {"ig_status": "publicado"}},
    {"id": "A", "name": "2026-12-10-x", "appProperties": {"ig_status": "publicando"}},
])
def test_pasta_ja_publicada_ou_em_andamento_e_pulada(rodar, pasta):
    drive = montar([pasta], post_json=POST, imagens={"01.png": png()})
    codigo, drive, _, ig = rodar(drive)
    assert codigo == 0 and ig.publicados == [] and drive.marcas == []


def test_agendamento_futuro_espera(rodar, capsys):
    futuro = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    drive = montar([{"id": "A", "name": "x"}], post_json={**POST, "publicar_em": futuro},
                   imagens={"01.png": png()})
    codigo, drive, _, ig = rodar(drive)
    assert codigo == 0 and ig.publicados == []
    assert "agendado" in capsys.readouterr().out


def test_post_simples_publica_marca_move_e_limpa(rodar):
    drive = montar([{"id": "A", "name": "2026-12-10-x", "parents": ["APROV"]}],
                   post_json=POST, imagens={"01.png": png()})
    codigo, drive, storage, ig = rodar(drive)
    assert codigo == 0
    assert ig.publicados == ["c1"]
    assert ig.containers[0]["is_ai_generated"] is True
    assert drive.marcas[0] == ("A", {"ig_status": "publicando"}, None)
    assert drive.marcas[1] == ("A", {"ig_status": "publicado", "ig_media_id": "m1"}, "✅ 2026-12-10-x")
    assert drive.movidos == [("A", "PUBL")]
    assert storage.vivos == set()


def test_carrossel_com_tres_imagens(rodar):
    imgs = {f"0{i}.png": png() for i in (1, 2, 3)}
    drive = montar([{"id": "A", "name": "c"}], post_json={**POST, "imagens": list(imgs)}, imagens=imgs)
    codigo, _, storage, ig = rodar(drive)
    assert codigo == 0
    filhos = [c for c in ig.containers if c.get("is_carousel_item")]
    assert len(filhos) == 3
    assert ig.containers[-1]["media_type"] == "CAROUSEL"
    assert ig.containers[-1]["children"] == "c1,c2,c3"
    assert storage.subidos == ["c/01.jpg", "c/02.jpg", "c/03.jpg"] and storage.vivos == set()


def test_png_com_alfa_vira_jpeg_sem_alfa():
    jpeg, prop = p.para_jpeg(png(modo="RGBA"))
    img = Image.open(io.BytesIO(jpeg))
    assert img.format == "JPEG" and img.mode == "RGB" and abs(prop - 0.8) < 0.001


def test_imagem_9x16_e_rejeitada(rodar):
    drive = montar([{"id": "A", "name": "s"}], post_json=POST, imagens={"01.png": png(1080, 1920)})
    codigo, drive, storage, ig = rodar(drive)
    assert codigo == 1 and ig.publicados == [] and storage.subidos == []
    assert drive.marcas[-1][1]["ig_status"] == "erro"


def test_erro_no_instagram_limpa_o_bucket(rodar):
    imgs = {"01.png": png(), "02.png": png()}
    drive = montar([{"id": "A", "name": "e"}], post_json={**POST, "imagens": list(imgs)}, imagens=imgs)
    codigo, drive, storage, ig = rodar(drive, ig=FakeIG(falhar_em=2))
    assert codigo == 1
    assert storage.subidos and storage.vivos == set()
    assert drive.marcas[-1][1]["ig_status"] == "erro"


def test_dry_run_nao_marca_nem_publica(rodar, capsys):
    drive = montar([{"id": "A", "name": "d"}], post_json=POST, imagens={"01.png": png()})
    codigo, drive, storage, ig = rodar(drive, args=("--dry-run",))
    assert codigo == 0 and drive.marcas == [] and storage.subidos == [] and ig.publicados == []
    assert "publicaria 1 imagem" in capsys.readouterr().out


def test_imagem_faltando_na_pasta(rodar):
    drive = montar([{"id": "A", "name": "f"}], post_json={**POST, "imagens": ["01.png", "02.png"]},
                   imagens={"01.png": png()})
    codigo, drive, storage, _ = rodar(drive)
    assert codigo == 1 and storage.vivos == set()


@pytest.mark.parametrize("campo,valor", [
    ("imagens", []),
    ("imagens", [f"{i:02d}.png" for i in range(11)]),
    ("legenda", "x" * 2201),
    ("legenda", "#a " * 31),
])
def test_validacao(campo, valor):
    post = p.Post.de_json({"id": "A", "name": "v"}, {**POST, campo: valor})
    with pytest.raises(ValueError):
        post.validar()
