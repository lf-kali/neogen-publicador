"""
Coleta semanal do analytics do Instagram para o Supabase (workflow insights.yml).

Para cada post da conta publicado nos últimos INSIGHTS_DIAS dias (padrão 90):
  - ig_posts: tipo (reels, carrossel, foto, video), data, dia da semana e hora de Brasília, link;
  - ig_insights: uma linha por post e por semana (segunda-feira da coleta), com alcance,
    visualizações, salvamentos, compartilhamentos, curtidas, comentários e a idade do post.

Só coleta: não muda a grade. Métrica que a Meta recusar para um tipo de post fica vazia
(null) e o resto é gravado. Nunca loga tokens.

Uso:
  python insights.py            # coleta e grava
  python insights.py --dry-run  # coleta e só mostra (não grava)
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime, timedelta, timezone

import requests

import fila
from redes import GRAPH, Instagram, RedeErro, _Graph

# métrica da Graph -> coluna em ig_insights
METRICAS = {"reach": "alcance", "views": "visualizacoes", "saved": "salvamentos", "shares": "compartilhamentos"}
CAMPOS_POST = "id,caption,media_type,media_product_type,timestamp,permalink,like_count,comments_count"


def tipo_do_post(media: dict) -> str:
    if media.get("media_product_type") == "REELS":
        return "reels"
    return {"CAROUSEL_ALBUM": "carrossel", "IMAGE": "foto", "VIDEO": "video"}.get(media.get("media_type"), "foto")


def ler_timestamp(texto: str) -> datetime:
    # a Graph devolve "2026-12-12T22:00:00+0000"
    if len(texto) > 5 and texto[-5] in "+-" and texto[-3] != ":":
        texto = texto[:-2] + ":" + texto[-2:]
    return datetime.fromisoformat(texto.replace("Z", "+00:00"))


def segunda_da_semana(dia: date) -> date:
    return dia - timedelta(days=dia.weekday())


class Coletor:
    def __init__(self, token: str, ig_user_id: str | None = None):
        self.g = _Graph(token)
        self.g.nome = "insights"
        self.ig = ig_user_id or Instagram(token).user_id

    def posts(self, desde: datetime) -> list[dict]:
        """Posts publicados a partir de `desde`, do mais novo para o mais antigo."""
        saida, params = [], {"fields": CAMPOS_POST, "limit": 50}
        for _ in range(40):   # até 2000 posts
            corpo = self.g._get(f"{self.ig}/media", params)
            for m in corpo.get("data", []):
                if ler_timestamp(m["timestamp"]) < desde:
                    return saida
                saida.append(m)
            paging = corpo.get("paging") or {}
            depois = (paging.get("cursors") or {}).get("after")
            if not (paging.get("next") and depois):
                break
            params = {**params, "after": depois}
        return saida

    def metricas(self, media_id: str) -> dict[str, int | None]:
        """Pede todas de uma vez; se a Meta recusar, pede uma a uma e deixa vazia a recusada."""
        try:
            return self._ler(self.g._get(f"{media_id}/insights", {"metric": ",".join(METRICAS)}))
        except RedeErro:
            pass
        valores: dict[str, int | None] = {}
        for m in METRICAS:
            try:
                valores.update(self._ler(self.g._get(f"{media_id}/insights", {"metric": m})))
            except RedeErro as e:
                print(f"  {media_id}: {m} recusada ({str(e)[:160]})")
                valores[METRICAS[m]] = None
        return valores

    @staticmethod
    def _ler(corpo: dict) -> dict[str, int | None]:
        valores: dict[str, int | None] = {}
        for item in corpo.get("data", []):
            coluna = METRICAS.get(item.get("name"))
            if not coluna:
                continue
            if "total_value" in item:
                valor = (item.get("total_value") or {}).get("value")
            else:
                valor = ((item.get("values") or [{}])[0]).get("value")
            valores[coluna] = int(valor) if isinstance(valor, (int, float)) else None
        return valores


def linhas(media: dict, metricas: dict, agora: datetime) -> tuple[dict, dict]:
    publicado = ler_timestamp(media["timestamp"])
    local = publicado.astimezone(fila.TZ)
    post = {
        "media_id": media["id"],
        "tipo": tipo_do_post(media),
        "publicado_em": publicado.astimezone(timezone.utc).isoformat(),
        "dia_semana": local.weekday(),
        "dia_semana_nome": fila.NOMES_DIA[local.weekday()],
        "hora_local": local.strftime("%H:%M"),
        "permalink": media.get("permalink"),
        "legenda_inicio": (media.get("caption") or "").split("\n")[0][:120] or None,
        "atualizado_em": agora.isoformat(),
    }
    leitura = {
        "media_id": media["id"],
        "semana": segunda_da_semana(agora.astimezone(fila.TZ).date()).isoformat(),
        "coletado_em": agora.isoformat(),
        "idade_dias": (agora - publicado).days,
        **{col: metricas.get(col) for col in METRICAS.values()},
        "curtidas": media.get("like_count"),
        "comentarios": media.get("comments_count"),
    }
    return post, leitura


class Banco:
    """PostgREST do Supabase com a service key (RLS sem política: só ela acessa)."""

    def __init__(self, url: str, key: str):
        self.url = url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {key}", "apikey": key, "Content-Type": "application/json",
                        "Prefer": "resolution=merge-duplicates,return=minimal"}

    def upsert(self, tabela: str, chave: str, linhas: list[dict]) -> None:
        if not linhas:
            return
        r = requests.post(f"{self.url}/rest/v1/{tabela}", params={"on_conflict": chave},
                          headers=self.headers, json=linhas, timeout=60)
        if r.status_code >= 300:
            raise RuntimeError(f"Supabase recusou {tabela}: {r.status_code} {r.text[:300]}")


def _var(nome: str) -> str:
    return os.environ.get(nome, "").strip()


def main(argv: list[str] | None = None, agora: datetime | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    token = _var("META_ACCESS_TOKEN") or _var("IG_TOKEN")
    if not token:
        raise SystemExit("Variável de ambiente ausente: META_ACCESS_TOKEN")
    print(f"Graph: {GRAPH}; token de {'META_ACCESS_TOKEN' if _var('META_ACCESS_TOKEN') else 'IG_TOKEN (reserva)'}")
    banco = None
    if not args.dry_run:
        url, key = _var("SUPABASE_URL"), _var("SUPABASE_SERVICE_KEY")
        if not (url and key):
            raise SystemExit("Faltam SUPABASE_URL e SUPABASE_SERVICE_KEY (ou use --dry-run)")
        banco = Banco(url, key)

    agora = agora or datetime.now(timezone.utc)
    dias = int(_var("INSIGHTS_DIAS") or "90")
    try:
        coletor = Coletor(token, _var("IG_USER_ID") or None)
        medias = coletor.posts(agora - timedelta(days=dias))
    except RedeErro as e:
        raise SystemExit(f"Não consegui listar os posts: {e}")
    print(f"{len(medias)} post(s) dos últimos {dias} dias")

    posts, leituras, falhas = [], [], 0
    for m in medias:
        try:
            post, leitura = linhas(m, coletor.metricas(m["id"]), agora)
        except Exception as e:  # um post ruim não derruba a coleta
            falhas += 1
            print(f"✘ {m.get('id')}: {e}")
            continue
        posts.append(post)
        leituras.append(leitura)
        print(f"- {post['dia_semana_nome']} {post['hora_local']} {post['tipo']:<9} "
              f"alcance={leitura['alcance']} views={leitura['visualizacoes']} "
              f"salv={leitura['salvamentos']} comp={leitura['compartilhamentos']} "
              f"curt={leitura['curtidas']} coment={leitura['comentarios']}")

    if banco:
        banco.upsert("ig_posts", "media_id", posts)
        banco.upsert("ig_insights", "media_id,semana", leituras)
        print(f"Gravado: {len(posts)} post(s), semana de {leituras[0]['semana'] if leituras else '-'}")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
