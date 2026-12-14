"""Coleta do analytics do Instagram com a Graph e o Supabase falsos (sem rede)."""
import json
from datetime import datetime, timezone

import pytest

import insights as ins
import redes


class Resp:
    def __init__(self, corpo, status=200):
        self.status_code, self._corpo = status, corpo
        self.content = json.dumps(corpo).encode()
        self.text = json.dumps(corpo)

    def json(self):
        return self._corpo


AGORA = datetime(2026, 12, 14, 13, 23, tzinfo=timezone.utc)   # segunda 10h23 em Brasília

MEDIAS = [
    # sexta 21:00 de Brasília = sábado 00:00 UTC
    {"id": "r1", "media_type": "VIDEO", "media_product_type": "REELS", "timestamp": "2026-12-12T00:00:00+0000",
     "permalink": "https://instagram.com/reel/r1", "caption": "Dica de bateria\n#neogen", "like_count": 30,
     "comments_count": 4},
    {"id": "c1", "media_type": "CAROUSEL_ALBUM", "media_product_type": "FEED", "timestamp": "2026-12-09T15:00:00+0000",
     "permalink": "https://instagram.com/p/c1", "caption": "Carrossel", "like_count": 12, "comments_count": 1},
    {"id": "f1", "media_type": "IMAGE", "media_product_type": "FEED", "timestamp": "2026-12-07T22:00:00+0000",
     "permalink": "https://instagram.com/p/f1", "caption": None, "like_count": 5, "comments_count": 0},
    {"id": "velho", "media_type": "IMAGE", "media_product_type": "FEED", "timestamp": "2026-08-01T12:00:00+0000"},
]


class Mundo:
    """Graph + Supabase falsos. Carrossel recusa 'shares' (como a Meta faz com algumas métricas)."""

    def __init__(self, pagina=2):
        self.pagina, self.gravado, self.chamadas = pagina, {}, []

    def get(self, url, params=None, timeout=None):
        params = params or {}
        self.chamadas.append(("GET", url, dict(params)))
        if url.endswith("/me/assigned_instagram_accounts"):
            return Resp({"data": [{"id": "1789", "username": "neogen"}]})
        if url.endswith("/1789/media"):
            inicio = int(params.get("after", 0))
            fatia = MEDIAS[inicio:inicio + self.pagina]
            fim = inicio + self.pagina
            paging = {"cursors": {"after": str(fim)}, "next": "x"} if fim < len(MEDIAS) else {}
            return Resp({"data": fatia, "paging": paging})
        if url.endswith("/insights"):
            mid = url.rsplit("/", 2)[-2]
            pedidas = params["metric"].split(",")
            if mid == "c1" and "shares" in pedidas:
                return Resp({"error": {"message": "(#100) metric shares not supported", "code": 100}}, 400)
            base = {"r1": 1000, "c1": 300, "f1": 80}[mid]
            return Resp({"data": [{"name": m, "period": "lifetime", "values": [{"value": base + i}]}
                                  for i, m in enumerate(pedidas)]})
        raise AssertionError(f"rota inesperada: {url}")

    def post(self, url, params=None, headers=None, json=None, timeout=None):
        self.chamadas.append(("POST", url, dict(params or {})))
        assert headers["Prefer"].startswith("resolution=merge-duplicates")
        tabela = url.rsplit("/", 1)[-1]
        chave = params["on_conflict"].split(",")
        destino = self.gravado.setdefault(tabela, {})
        for linha in json:
            destino[tuple(linha[c] for c in chave)] = linha
        return Resp({}, 201)


@pytest.fixture
def mundo(monkeypatch):
    m = Mundo()
    monkeypatch.setattr(redes, "requests", m)
    monkeypatch.setattr(ins, "requests", m)
    for k in ("IG_TOKEN", "IG_USER_ID", "INSIGHTS_DIAS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("META_ACCESS_TOKEN", "TOKEN_SECRETO")
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "chave-servico")
    return m


@pytest.mark.parametrize("media,tipo", [
    ({"media_type": "VIDEO", "media_product_type": "REELS"}, "reels"),
    ({"media_type": "CAROUSEL_ALBUM", "media_product_type": "FEED"}, "carrossel"),
    ({"media_type": "IMAGE", "media_product_type": "FEED"}, "foto"),
    ({"media_type": "VIDEO", "media_product_type": "FEED"}, "video"),
])
def test_tipo_do_post(media, tipo):
    assert ins.tipo_do_post(media) == tipo


def test_dia_e_hora_em_brasilia_e_semana():
    post, leitura = ins.linhas(MEDIAS[0], {"alcance": 10}, AGORA)
    assert (post["dia_semana"], post["dia_semana_nome"], post["hora_local"]) == (4, "sex", "21:00")
    assert post["tipo"] == "reels" and post["legenda_inicio"] == "Dica de bateria"
    assert leitura["semana"] == "2026-12-14" and leitura["idade_dias"] == 2
    assert (leitura["curtidas"], leitura["comentarios"], leitura["visualizacoes"]) == (30, 4, None)


def test_valor_em_total_value_tambem_e_lido():
    assert ins.Coletor._ler({"data": [{"name": "reach", "total_value": {"value": 7}}]}) == {"alcance": 7}


def test_coleta_grava_posts_e_leituras_e_para_nos_90_dias(mundo, capsys):
    assert ins.main([], AGORA) == 0
    posts, leituras = mundo.gravado["ig_posts"], mundo.gravado["ig_insights"]
    assert set(k[0] for k in posts) == {"r1", "c1", "f1"}            # "velho" ficou de fora
    r1 = leituras[("r1", "2026-12-14")]
    assert (r1["alcance"], r1["visualizacoes"], r1["salvamentos"], r1["compartilhamentos"]) == (1000, 1001, 1002, 1003)
    c1 = leituras[("c1", "2026-12-14")]
    assert c1["compartilhamentos"] is None and c1["alcance"] == 300   # métrica recusada fica vazia
    assert posts[("f1",)]["dia_semana_nome"] == "seg" and posts[("f1",)]["hora_local"] == "19:00"
    assert "TOKEN_SECRETO" not in capsys.readouterr().out
    graph = [c for c in mundo.chamadas if c[0] == "GET"]
    assert all(c[1].startswith(redes.GRAPH + "/") for c in graph)


def test_segunda_coleta_na_mesma_semana_nao_duplica(mundo):
    ins.main([], AGORA)
    ins.main([], AGORA.replace(hour=20))
    assert len(mundo.gravado["ig_insights"]) == 3


def test_semana_seguinte_acumula(mundo):
    ins.main([], AGORA)
    ins.main([], datetime(2026, 12, 21, 13, 23, tzinfo=timezone.utc))
    assert len(mundo.gravado["ig_insights"]) == 6 and len(mundo.gravado["ig_posts"]) == 3


def test_dry_run_nao_grava(mundo, monkeypatch):
    monkeypatch.delenv("SUPABASE_SERVICE_KEY")
    assert ins.main(["--dry-run"], AGORA) == 0
    assert mundo.gravado == {}


def test_sem_supabase_pede_as_variaveis(mundo, monkeypatch):
    monkeypatch.delenv("SUPABASE_SERVICE_KEY")
    with pytest.raises(SystemExit, match="SUPABASE_SERVICE_KEY"):
        ins.main([], AGORA)


def test_supabase_recusou_e_erro(mundo, monkeypatch):
    monkeypatch.setattr(mundo, "post", lambda *a, **k: Resp({"message": "permission denied"}, 401))
    with pytest.raises(RuntimeError, match="Supabase recusou ig_posts: 401"):
        ins.main([], AGORA)


def test_ig_user_id_evita_descoberta(mundo, monkeypatch):
    monkeypatch.setenv("IG_USER_ID", "1789")
    ins.main(["--dry-run"], AGORA)
    assert not any("assigned_instagram_accounts" in c[1] for c in mundo.chamadas)


def test_migracao_tem_as_colunas_que_o_coletor_grava():
    from pathlib import Path
    sql = next((Path(__file__).resolve().parent.parent / "supabase/migrations").glob("*ig_insights.sql")).read_text()
    post, leitura = ins.linhas(MEDIAS[0], {}, AGORA)
    for coluna in list(post) + list(leitura):
        assert f"  {coluna} " in sql, coluna


def test_migracoes_dao_acesso_ao_service_role():
    """Sem o grant, o upsert volta 403 (42501 permission denied) mesmo com a service key."""
    from pathlib import Path
    sql = " ".join(p.read_text() for p in (Path(__file__).resolve().parent.parent / "supabase/migrations").glob("*.sql"))
    for tabela in ("ig_posts", "ig_insights"):
        assert f"grant select, insert, update on public.{tabela} to service_role" in sql
