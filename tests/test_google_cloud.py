"""Deploy no Google Cloud, aviso de falha, vigia e trava entre rodadas (sem rede e sem gcloud)."""
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import fila
import publicar as p
import rodar as r
import verificar_token as v
from deploy import gcp
from test_aviso_email import smtp  # noqa: F401
from test_publicar import POST, montar, png, rodar  # noqa: F401

ENV = {n: f"valor-{n}" for j in gcp.JOBS.values() for n in j.obrigatorias}
ENV.update(REDES_ATIVAS="instagram,facebook", FB_PAGE_ID="1", THREADS_TOKEN="segredo-th",
           GRADE_HORARIOS="seg 19:00, qua 12:00", DRIVE_APROVADOS_IDS="a,b")


class GcloudFalso:
    """Nada existe até ser criado; guarda os comandos e o que entrou por stdin."""
    def __init__(self):
        self.cmds, self.criados, self.valores = [], set(), {}

    def __call__(self, cmd, input=None, **k):
        c = cmd[1:]
        self.cmds.append(c)
        ok = lambda out="": SimpleNamespace(returncode=0, stdout=out, stderr="")  # noqa: E731
        if "describe" in c:
            alvo = next(x for x in c[c.index("describe") + 1:] if not x.startswith("-")).split("@")[0]
            return ok() if (c[0], alvo) in self.criados else SimpleNamespace(returncode=1, stdout="", stderr="x")
        if "create" in c:
            resto = [x for x in c[c.index("create") + 1:] if not x.startswith("-") and x != "http"]
            self.criados.add((c[0], resto[0]))
        if c[:3] == ["secrets", "versions", "add"]:
            self.valores[c[3]] = input
        if c[:3] == ["secrets", "versions", "access"]:
            nome = next(x for x in c if x.startswith("--secret=")).split("=")[1]
            return ok(self.valores[nome]) if nome in self.valores else \
                SimpleNamespace(returncode=1, stdout="", stderr="x")
        return ok()

    def de(self, *inicio):
        return [c for c in self.cmds if c[:len(inicio)] == list(inicio)]


def subir(g, env=ENV):
    n = gcp.Nuvem("proj", "us-central1", executar=g, espera=0)
    n.base(), n.segredos(env, False), n.construir(), n.jobs(env), n.agendar()


def test_segredo_so_vai_por_stdin():
    g = GcloudFalso()
    subir(g)
    tudo = "\n".join(" ".join(c) for c in g.cmds)
    for nome in gcp.SEGREDOS & ENV.keys():
        assert ENV[nome] not in tudo, nome
        assert g.valores[nome] == ENV[nome]


def test_jobs_recebem_variaveis_com_virgula_e_so_os_segredos_que_usam():
    g = GcloudFalso()
    subir(g)
    jobs = {c[3]: c for c in g.de("run", "jobs", "deploy")}
    assert len(jobs) == 4
    env = next(x for x in jobs["publicador-publicar"] if x.startswith("--set-env-vars"))
    assert env.startswith("--set-env-vars=^##^") and "GRADE_HORARIOS=seg 19:00, qua 12:00" in env
    assert "SUPABASE_SERVICE_KEY" not in " ".join(jobs["publicador-vespera"])
    assert "--max-retries=0" in jobs["publicador-publicar"]


def test_agendamento_novo_nasce_pausado_e_repetir_nao_pausa():
    g = GcloudFalso()
    subir(g)
    assert len(g.de("scheduler", "jobs", "pause")) == 4
    g.cmds.clear()
    subir(g)
    assert g.de("scheduler", "jobs", "pause") == [] and len(g.de("scheduler", "jobs", "update")) == 4
    assert g.de("secrets", "versions", "add") == []   # nada mudou


def test_token_do_threads_renovado_na_nuvem_nao_e_sobrescrito():
    g = GcloudFalso()
    subir(g)
    g.valores["THREADS_TOKEN"] = "renovado"
    subir(g)
    assert g.valores["THREADS_TOKEN"] == "renovado"


def test_ler_env_e_conferir():
    env = gcp.ler_env("# c\nA=1\nB='x y'\nVAZIA=\nGDRIVE_SA_JSON='{\n \"a\": 1\n}'\nC=\"z\"\n")
    assert env == {"A": "1", "B": "x y", "GDRIVE_SA_JSON": '{\n "a": 1\n}', "C": "z"}
    assert gcp.conferir(ENV) == []
    assert gcp.conferir({**ENV, "FB_PAGE_ID": "", "SMTP_SENHA": ""}) == ["FB_PAGE_ID", "SMTP_SENHA"]


# ------------------------------------------------------------- rodar.py ---

def test_rodar_avisa_falha_e_devolve_o_codigo(smtp, tmp_path):  # noqa: F811
    s = tmp_path / "x.py"
    s.write_text("import sys; sys.exit(3)")
    assert r.main([str(s)]) == 3 and "Falhou no Google Cloud" in smtp.enviados[0]["Subject"]
    s.write_text("")
    assert r.main([str(s)]) == 0 and len(smtp.enviados) == 1


def test_rodar_avisa_tempo_esgotado(smtp, monkeypatch):  # noqa: F811
    def estoura(*a, **k):
        raise subprocess.TimeoutExpired("x", 1)
    monkeypatch.setattr(r.subprocess, "run", estoura)
    assert r.main(["publicar.py"]) == 124 and len(smtp.enviados) == 1
    assert r.LIMITE_S < 29 * 60


# ------------------------------------------------ trava entre rodadas ---

def test_nao_publica_se_outra_rodada_comecou_depois_da_leitura(rodar):  # noqa: F811
    drive = montar([{"id": "A", "name": "a"}], post_json=POST, imagens={"01.png": png()})
    drive.pasta = lambda pid: {"id": pid, "name": "a", "appProperties": {"ig_status": "publicando"}}
    codigo, _, storage, cli = rodar(drive)
    assert codigo == 0 and cli["instagram"].chamadas == [] and drive.marcas == [] and not storage.vivos


# --------------------------------------------------------------- vigia ---

AGORA = datetime(2026, 12, 28, 23, 0, tzinfo=timezone.utc)
CFG = p.Config(aprovados_ids=[], publicados_id=None, sa_info={})


def item(horas=None, props=None, reservar=False, modificado_h=None):
    post = p.Post(pasta={"id": "A", "name": "a", "appProperties": props or {}}, legenda="x", midias=["1.png"])
    arq = {} if modificado_h is None else \
        {"post.json": {"modifiedTime": (AGORA - timedelta(hours=modificado_h)).isoformat()}}
    return p.Item(post, arq, "h1", ["instagram"], None if horas is None else AGORA - timedelta(hours=horas),
                  reservar=reservar)


@pytest.mark.parametrize("it, avisa", [
    (item(1), True), (item(0.5), False), (item(-1), False), (item(None), False),
    (item(1, {"ig_status": "publicado"}), False),
    (item(1, {"ig_status": "publicando"}), True),                       # rodada que caiu no meio
    (item(1, {"ig_status": "erro", "ig_tentativas": "3"}), False),      # já avisado por e-mail
    (item(1, {"pub_invalido": "h1"}), False),
    (item(-20, reservar=True, modificado_h=13), True),                  # nenhuma rodada reservou
    (item(-20, reservar=True, modificado_h=2), False),
])
def test_atrasados(it, avisa):
    assert bool(p.atrasados([it], CFG, AGORA)) is avisa


def test_vigia_manda_email_e_nao_marca(rodar, smtp):  # noqa: F811
    ontem = (datetime.now(fila.TZ) - timedelta(days=1)).isoformat()
    drive = montar([{"id": "A", "name": "a"}], post_json={**POST, "publicar_em": ontem}, imagens={"01.png": png()})
    codigo, _, _, cli = rodar(drive, args=("--vigia",))
    assert codigo == 0 and drive.marcas == [] and cli["instagram"].chamadas == []
    assert "Post atrasado" in smtp.enviados[0]["Subject"]


# ------------------------------------------------------ token do Threads ---

def test_salva_threads_no_secret_manager_e_destroi_versao_velha(monkeypatch):
    import google.auth
    import google.auth.transport.requests as t
    posts = []

    class Sessao:
        def __init__(self, cred): pass

        def post(self, url, json=None, timeout=None):
            posts.append((url, json))
            return SimpleNamespace(status_code=200, json=lambda: {"name": "projects/1/secrets/T/versions/5"})
    monkeypatch.setattr(google.auth, "default", lambda scopes=None: (None, None))
    monkeypatch.setattr(t, "AuthorizedSession", Sessao)
    v.salvar_no_secret_manager("projects/p/secrets/T", "novo")
    assert posts[0][0].endswith("projects/p/secrets/T:addVersion") and posts[0][1]["payload"]["data"] == "bm92bw=="
    assert posts[1][0].endswith("/versions/3:destroy")
