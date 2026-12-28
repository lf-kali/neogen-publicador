import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

import fila
import midia
import publicar as p


def png(w=1080, h=1350, modo="RGBA"):
    buf = io.BytesIO()
    Image.new(modo, (w, h), (255, 0, 0, 0) if modo == "RGBA" else (255, 0, 0)).save(buf, "PNG")
    return buf.getvalue()


VIDEO = b"\x00\x00\x00\x18ftypmp42video-falso"


@pytest.fixture(autouse=True)
def video_falso(monkeypatch):
    """ffprobe falso: vídeo 1080x1920 de 20 s em H.264, a menos que o teste troque."""
    info = {"largura": 1080, "altura": 1920, "duracao": 20.0, "codec": "h264"}
    monkeypatch.setattr(midia, "sondar_video", lambda dados, nome: dict(info))
    return info


class FakeDrive:
    def __init__(self, arvore, conteudo):
        self.arvore, self.conteudo = arvore, conteudo
        self.marcas, self.movidos = [], []

    def listar(self, pasta_id, so_pastas=False):
        return self.arvore.get(pasta_id, [])   # mesma referência: as marcas ficam na pasta

    def pasta(self, pasta_id):
        return next(x for filhos in self.arvore.values() for x in filhos if x["id"] == pasta_id)

    def baixar(self, arquivo_id):
        return self.conteudo[arquivo_id]

    def marcar(self, pasta, props, novo_nome=None):
        self.marcas.append((pasta["id"], dict(props), novo_nome))

    def mover(self, pasta, destino_id):
        self.movidos.append((pasta["id"], destino_id))


class FakeStorage:
    def __init__(self):
        self.vivos, self.subidos, self.tipos = set(), [], {}

    def subir(self, caminho, dados, tipo="image/jpeg"):
        if tipo == "image/jpeg":
            assert dados[:2] == b"\xff\xd8", "deveria subir JPEG"
        self.vivos.add(caminho)
        self.subidos.append(caminho)
        self.tipos[caminho] = tipo
        return f"https://x.supabase.co/storage/v1/object/public/instagram-tmp/{caminho}"

    def apagar(self, caminhos):
        self.vivos -= set(caminhos)


class FakeRede:
    def __init__(self, nome, falhar=False):
        self.nome, self.falhar, self.chamadas = nome, falhar, []

    def publicar_post(self, tipo, itens, legenda, ia, capa_url=None):
        self.chamadas.append({"tipo": tipo, "itens": itens, "legenda": legenda, "ia": ia, "capa": capa_url})
        if self.falhar:
            raise p.RedeErro(f"{self.nome}: falha simulada")
        return f"{self.nome}-1", f"https://{self.nome}.example/p/1"


def montar(pastas, post_json=None, imagens=None):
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
    def _rodar(drive, redes=None, falhar=(), args=(), **cfg):
        storage = FakeStorage()
        clientes = {r: FakeRede(r, r in falhar) for r in ("instagram", "facebook", "threads")}
        base = dict(aprovados_ids=["APROV"], publicados_id="PUBL", sa_info={}, ig_token="t",
                    supabase_url="https://x.supabase.co", supabase_key="k",
                    redes_ativas=redes or ["instagram"])
        base.update(cfg)
        monkeypatch.setattr(p.Config, "do_ambiente", classmethod(lambda cls, publicar=True: p.Config(**base)))
        monkeypatch.setattr(p, "Drive", lambda sa: drive)
        monkeypatch.setattr(p, "Storage", lambda *a: storage)
        monkeypatch.setattr(p, "Clientes", lambda c: lambda rede: clientes[rede])
        return p.main(list(args)), drive, storage, clientes
    return _rodar


POST = {"imagens": ["01.png"], "legenda": "Teste #neogen", "ia": True}


# ------------------------------------------------------------- básico ---

def test_pasta_sem_post_json_e_ignorada(rodar, capsys):
    drive = montar([{"id": "A", "name": "2026-12-10-x"}], post_json=None, imagens={"01.png": png()})
    codigo, drive, _, cli = rodar(drive)
    assert codigo == 0 and cli["instagram"].chamadas == [] and drive.marcas == []
    assert "Nada para publicar" in capsys.readouterr().out


@pytest.mark.parametrize("pasta", [
    {"id": "A", "name": "✅ 2026-12-10-x"},
    {"id": "A", "name": "2026-12-10-x", "appProperties": {"ig_status": "publicado"}},   # versão antiga
    {"id": "A", "name": "2026-12-10-x", "appProperties": {"ig_status": "publicando", "pub_redes": "instagram"}},
    {"id": "A", "name": "2026-12-10-x", "appProperties": {"pub_status": "publicado"}},
])
def test_pasta_ja_publicada_ou_em_andamento_e_pulada(rodar, pasta):
    drive = montar([pasta], post_json=POST, imagens={"01.png": png()})
    codigo, drive, _, cli = rodar(drive, redes=["instagram", "facebook"])
    assert codigo == 0 and drive.marcas == []
    assert all(c.chamadas == [] for c in cli.values())


def test_post_simples_publica_marca_move_e_limpa(rodar):
    drive = montar([{"id": "A", "name": "2026-12-10-x", "parents": ["APROV"]}],
                   post_json=POST, imagens={"01.png": png()})
    codigo, drive, storage, cli = rodar(drive)
    assert codigo == 0
    chamada = cli["instagram"].chamadas[0]
    assert chamada["tipo"] == "imagem" and chamada["ia"] is True and chamada["legenda"] == "Teste #neogen"
    assert drive.marcas[0] == ("A", {"ig_status": "publicando", "pub_redes": "instagram"}, None)
    assert drive.marcas[1][1]["ig_status"] == "publicado" and drive.marcas[1][1]["ig_media_id"] == "instagram-1"
    assert drive.marcas[-1] == ("A", {"pub_status": "publicado"}, "✅ 2026-12-10-x")
    assert drive.movidos == [("A", "PUBL")]
    assert storage.vivos == set()


def test_carrossel_com_tres_imagens(rodar):
    imgs = {f"0{i}.png": png() for i in (1, 2, 3)}
    drive = montar([{"id": "A", "name": "c"}], post_json={**POST, "imagens": list(imgs),
                                                          "alt_text": ["a", "b", "c"]}, imagens=imgs)
    codigo, _, storage, cli = rodar(drive)
    assert codigo == 0
    chamada = cli["instagram"].chamadas[0]
    assert chamada["tipo"] == "carrossel" and [i["alt"] for i in chamada["itens"]] == ["a", "b", "c"]
    assert storage.subidos == ["c/01.jpg", "c/02.jpg", "c/03.jpg"] and storage.vivos == set()


def test_png_com_alfa_vira_jpeg_sem_alfa():
    jpeg, prop = p.para_jpeg(png(modo="RGBA"))
    img = Image.open(io.BytesIO(jpeg))
    assert img.format == "JPEG" and img.mode == "RGB" and abs(prop - 0.8) < 0.001


def test_imagem_9x16_e_rejeitada_e_nao_repete(rodar):
    drive = montar([{"id": "A", "name": "s"}], post_json=POST, imagens={"01.png": png(1080, 1920)})
    codigo, drive, storage, cli = rodar(drive)
    assert codigo == 1 and cli["instagram"].chamadas == [] and storage.subidos == []
    assert drive.marcas[-1][1]["pub_status"] == "invalido"
    # mesmo post.json na rodada seguinte: não tenta nem avisa de novo
    drive.marcas.clear()
    codigo, drive, _, _ = rodar(drive)
    assert codigo == 0 and drive.marcas == []


def test_erro_na_rede_limpa_o_bucket_e_conta_tentativa(rodar):
    imgs = {"01.png": png(), "02.png": png()}
    drive = montar([{"id": "A", "name": "e"}], post_json={**POST, "imagens": list(imgs)}, imagens=imgs)
    codigo, drive, storage, _ = rodar(drive, falhar=("instagram",))
    assert codigo == 1
    assert storage.subidos and storage.vivos == set()
    ultima = drive.marcas[-1][1]
    assert ultima["ig_status"] == "erro" and ultima["ig_tentativas"] == "1"


def test_para_de_tentar_depois_do_limite(rodar):
    pasta = {"id": "A", "name": "e", "appProperties": {"ig_status": "erro", "ig_tentativas": "3",
                                                       "pub_redes": "instagram"}}
    drive = montar([pasta], post_json=POST, imagens={"01.png": png()})
    codigo, drive, _, cli = rodar(drive)
    assert codigo == 0 and cli["instagram"].chamadas == [] and drive.marcas == []


def test_dry_run_nao_marca_nem_publica(rodar, capsys):
    drive = montar([{"id": "A", "name": "d"}], post_json=POST, imagens={"01.png": png()})
    codigo, drive, storage, cli = rodar(drive, args=("--dry-run",))
    assert codigo == 0 and drive.marcas == [] and storage.subidos == [] and cli["instagram"].chamadas == []
    assert "publicaria imagem com 1 item" in capsys.readouterr().out


def test_imagem_faltando_na_pasta(rodar):
    drive = montar([{"id": "A", "name": "f"}], post_json={**POST, "imagens": ["01.png", "02.png"]},
                   imagens={"01.png": png()})
    codigo, drive, storage, _ = rodar(drive)
    assert codigo == 1 and storage.subidos == [] and "02.png" in drive.marcas[-1][1]["pub_erro"]


def test_post_json_quebrado_vira_erro_de_validacao(rodar):
    drive = montar([{"id": "A", "name": "q"}], post_json={"imagens": ["01.png"]}, imagens={"01.png": png()})
    codigo, drive, _, _ = rodar(drive)
    assert codigo == 1 and "legenda" in drive.marcas[-1][1]["pub_erro"]


# ---------------------------------------------------------------- fuso ---

def test_publicar_em_sem_fuso_nao_quebra_e_vale_hora_de_brasilia(rodar, capsys):
    amanha = (datetime.now(fila.TZ) + timedelta(days=1)).replace(tzinfo=None, microsecond=0)
    drive = montar([{"id": "A", "name": "x"}], post_json={**POST, "publicar_em": amanha.isoformat()},
                   imagens={"01.png": png()})
    codigo, _, _, cli = rodar(drive)
    assert codigo == 0 and cli["instagram"].chamadas == []
    assert "agendado" in capsys.readouterr().out


def test_publicar_em_sem_fuso_no_passado_publica(rodar):
    ontem = (datetime.now(fila.TZ) - timedelta(days=1)).replace(tzinfo=None)
    drive = montar([{"id": "A", "name": "x"}], post_json={**POST, "publicar_em": ontem.isoformat()},
                   imagens={"01.png": png()})
    codigo, _, _, cli = rodar(drive)
    assert codigo == 0 and len(cli["instagram"].chamadas) == 1


def test_agendamento_futuro_com_fuso_espera(rodar, capsys):
    futuro = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    drive = montar([{"id": "A", "name": "x"}], post_json={**POST, "publicar_em": futuro},
                   imagens={"01.png": png()})
    codigo, _, _, cli = rodar(drive)
    assert codigo == 0 and cli["instagram"].chamadas == []


# --------------------------------------------------------------- reels ---

def test_reels_sobe_video_e_capa(rodar):
    drive = montar([{"id": "A", "name": "r"}],
                   post_json={"imagens": ["video.mp4"], "capa": "capa.png", "legenda": "Reel", "ia": False},
                   imagens={"video.mp4": VIDEO, "capa.png": png(1080, 1920)})
    codigo, _, storage, cli = rodar(drive)
    assert codigo == 0
    chamada = cli["instagram"].chamadas[0]
    assert chamada["tipo"] == "reels" and chamada["itens"][0]["video"] is True
    assert chamada["capa"].endswith("r/capa.jpg")
    assert storage.tipos["r/01.mp4"] == "video/mp4" and storage.vivos == set()


def test_reels_curto_demais_e_recusado(rodar, video_falso):
    video_falso["duracao"] = 2.0
    drive = montar([{"id": "A", "name": "r"}], post_json={"imagens": ["v.mp4"], "legenda": "x"},
                   imagens={"v.mp4": VIDEO})
    codigo, drive, storage, _ = rodar(drive)
    assert codigo == 1 and storage.subidos == [] and "3 s" in drive.marcas[-1][1]["pub_erro"]


def test_video_no_carrossel(rodar):
    drive = montar([{"id": "A", "name": "c"}],
                   post_json={"imagens": ["01.png", "02.mp4"], "legenda": "x"},
                   imagens={"01.png": png(), "02.mp4": VIDEO})
    codigo, _, _, cli = rodar(drive)
    itens = cli["instagram"].chamadas[0]["itens"]
    assert codigo == 0 and [i["video"] for i in itens] == [False, True]


# ------------------------------------------------- facebook e threads ---

def test_publica_nas_tres_redes_e_aviso_de_ia_fora_do_instagram(rodar, monkeypatch):
    monkeypatch.delenv("AVISO_IA_TEXTO", raising=False)
    drive = montar([{"id": "A", "name": "t"}], post_json=POST, imagens={"01.png": png()})
    codigo, drive, _, cli = rodar(drive, redes=["instagram", "facebook", "threads"])
    assert codigo == 0
    assert cli["instagram"].chamadas[0]["legenda"] == "Teste #neogen"
    assert cli["facebook"].chamadas[0]["legenda"].endswith("Imagem criada com IA.")
    assert cli["threads"].chamadas[0]["legenda"].endswith("Imagem criada com IA.")
    assert drive.marcas[-1][2] == "✅ t"


def test_redes_do_post_e_desligadas_por_variavel(rodar, capsys):
    drive = montar([{"id": "A", "name": "t"}], post_json={**POST, "redes": ["instagram", "threads"]},
                   imagens={"01.png": png()})
    codigo, _, _, cli = rodar(drive, redes=["instagram", "facebook"])   # threads desligado
    assert codigo == 0
    assert len(cli["instagram"].chamadas) == 1
    assert cli["facebook"].chamadas == [] and cli["threads"].chamadas == []


def test_falha_numa_rede_nao_repete_a_outra(rodar):
    drive = montar([{"id": "A", "name": "t"}], post_json=POST, imagens={"01.png": png()})
    codigo, drive, _, cli = rodar(drive, redes=["instagram", "facebook"], falhar=("facebook",))
    assert codigo == 1 and len(cli["instagram"].chamadas) == 1
    assert drive.movidos == []          # não terminou: fica em Aprovados
    # próxima rodada: só o Facebook é tentado de novo
    codigo, drive, _, cli = rodar(drive, redes=["instagram", "facebook"])
    assert codigo == 0 and cli["instagram"].chamadas == [] and len(cli["facebook"].chamadas) == 1
    assert drive.movidos == [("A", "PUBL")]


def test_threads_com_texto_longo_pede_legenda_threads(rodar):
    drive = montar([{"id": "A", "name": "t"}], post_json={**POST, "legenda": "x" * 600},
                   imagens={"01.png": png()})
    codigo, drive, _, _ = rodar(drive, redes=["instagram", "threads"])
    assert codigo == 1 and "legenda_threads" in drive.marcas[-1][1]["pub_erro"]
    drive2 = montar([{"id": "B", "name": "t"}],
                    post_json={**POST, "legenda": "x" * 600, "legenda_threads": "curta"},
                    imagens={"01.png": png()})
    codigo, _, _, cli = rodar(drive2, redes=["instagram", "threads"])
    assert codigo == 0 and cli["threads"].chamadas[0]["legenda"].startswith("curta")


# --------------------------------------------------------------- fila ---

def test_fila_reserva_vaga_sem_duplicar_e_espera(rodar, capsys):
    grade = fila.ler_grade("seg/ter/qua/qui/sex/sab/dom 07:00")   # fora do ciclo: nunca está na hora agora
    pastas = [{"id": "B", "name": "2026-12-11-b"}, {"id": "A", "name": "2026-12-10-a"}]
    drive = montar(pastas, post_json={k: v for k, v in POST.items()}, imagens={"01.png": png()})
    codigo, drive, _, cli = rodar(drive, grade=grade)
    assert codigo == 0 and cli["instagram"].chamadas == []
    vagas = {pid: props["fila_vaga"] for pid, props, _ in drive.marcas if "fila_vaga" in props}
    assert set(vagas) == {"A", "B"} and vagas["A"] < vagas["B"]   # mais antiga primeiro
    assert len(set(vagas.values())) == 2
    # segunda rodada: lê as vagas guardadas, não reserva de novo
    drive.marcas.clear()
    rodar(drive, grade=grade)
    assert not any("fila_vaga" in props for _, props, _ in drive.marcas)


def test_fila_vaga_vencida_publica(rodar):
    grade = fila.ler_grade("ter 18:00")
    vencida = (datetime.now(fila.TZ) - timedelta(hours=1)).isoformat()
    pasta = {"id": "A", "name": "a", "appProperties": {"fila_vaga": vencida, "fila_grade": grade.assinatura}}
    drive = montar([pasta], post_json=POST, imagens={"01.png": png()})
    codigo, _, _, cli = rodar(drive, grade=grade)
    assert codigo == 0 and len(cli["instagram"].chamadas) == 1


def test_agenda_lista_sem_marcar(rodar, capsys):
    grade = fila.ler_grade("seg/ter/qua/qui/sex/sab/dom 07:00")
    pastas = [{"id": "A", "name": "a"}, {"id": "B", "name": "b"}]
    drive = montar(pastas, post_json=POST, imagens={"01.png": png()})
    codigo, drive, _, _ = rodar(drive, grade=grade, args=("--agenda",))
    saida = capsys.readouterr().out
    assert codigo == 0 and drive.marcas == []
    assert "| a |" in saida and "fila, prevista" in saida and "07:00" in saida


def test_resumo_no_job_summary(rodar, tmp_path, monkeypatch):
    resumo = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(resumo))
    drive = montar([{"id": "A", "name": "a"}], post_json=POST, imagens={"01.png": png()})
    rodar(drive, redes=["instagram", "facebook"], falhar=("facebook",))
    texto = resumo.read_text()
    assert "1 publicado(s), 1 falha(s)" in texto and "Facebook" in texto and "## Agenda" in texto


# ------------------------------------------------------------ validar ---

def test_validar_pasta_local(tmp_path, capsys):
    (tmp_path / "01.png").write_bytes(png())
    (tmp_path / "post.json").write_text(json.dumps({**POST, "legenda": "oi #a #b #c #d #e #f"}))
    assert p.main(["--validar", str(tmp_path)]) == 1
    assert "6 hashtags" in capsys.readouterr().out
    (tmp_path / "post.json").write_text(json.dumps(POST))
    assert p.main(["--validar", str(tmp_path)]) == 0


# ------------------------------------------------------- token da Meta ---

def test_meta_token_prefere_meta_access_token(monkeypatch):
    monkeypatch.setenv("META_ACCESS_TOKEN", "novo")
    monkeypatch.setenv("IG_TOKEN", "antigo")
    assert p.meta_token() == ("novo", "META_ACCESS_TOKEN")


def test_meta_token_usa_ig_token_como_reserva_e_avisa(monkeypatch, capsys):
    monkeypatch.delenv("META_ACCESS_TOKEN", raising=False)
    monkeypatch.setenv("IG_TOKEN", "TOKVELHO")
    assert p.meta_token() == ("TOKVELHO", "IG_TOKEN")
    out = capsys.readouterr().out
    assert "usando IG_TOKEN" in out and "TOKVELHO" not in out


def test_meta_token_ausente(monkeypatch):
    monkeypatch.delenv("META_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("IG_TOKEN", raising=False)
    with pytest.raises(SystemExit, match="META_ACCESS_TOKEN"):
        p.meta_token()


class _FbFalso:
    def __init__(self, page_id, page_token, token_usuario):
        self.args = (page_id, page_token, token_usuario)
        self.origem_token = "FB_PAGE_TOKEN" if page_token else "token da Página obtido por GET /me/accounts"


@pytest.mark.parametrize("page_token,esperado", [
    ("PAGETOK", "facebook: usando FB_PAGE_TOKEN"),
    (None, "facebook: usando token da Página obtido por GET /me/accounts com META_ACCESS_TOKEN"),
])
def test_clientes_facebook_avisa_qual_token(monkeypatch, capsys, page_token, esperado):
    monkeypatch.setattr(p, "Facebook", _FbFalso)
    cfg = p.Config(aprovados_ids=["A"], publicados_id=None, sa_info={}, ig_token="SEGREDO",
                   meta_token_origem="META_ACCESS_TOKEN", fb_page_id="555", fb_page_token=page_token)
    fb = p.Clientes(cfg)("facebook")
    assert fb.args == ("555", page_token, "SEGREDO")
    out = capsys.readouterr().out
    assert esperado in out and "SEGREDO" not in out and "PAGETOK" not in out
