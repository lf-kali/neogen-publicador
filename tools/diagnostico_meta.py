"""
Diagnóstico local do token da Meta, sem imprimir nenhum token.

Lê o .env da raiz do repositório (as variáveis de ambiente têm prioridade) e mostra:
  - de qual variável veio o token (META_ACCESS_TOKEN ou IG_TOKEN, a reserva);
  - tipo, validade e escopos do token via /debug_token, e para quais IDs cada escopo vale;
  - as contas do Instagram atribuídas;
  - se os insights funcionam (instagram_manage_insights) no post mais recente;
  - se o token da Página (FB_PAGE_ID) foi obtido, por qual rota, e o nome da Página.

Usa a mesma GRAPH_VERSION e a mesma função do publicador (redes.token_da_pagina).

Uso:
  python tools/diagnostico_meta.py
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))


def carregar_env(arquivo: Path) -> None:
    if not arquivo.exists():
        return
    for linha in arquivo.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        nome, valor = linha.split("=", 1)
        valor = valor.strip().strip('"').strip("'")
        if valor and nome.strip() not in os.environ:   # variável já definida (mesmo vazia) vence o .env
            os.environ[nome.strip()] = valor


carregar_env(RAIZ / ".env")

import requests  # noqa: E402

import redes  # noqa: E402  (lê GRAPH_VERSION depois do .env)

SEGREDOS: list[str] = []


def limpo(texto: object) -> str:
    """Tira qualquer token conhecido do texto antes de imprimir."""
    s = str(texto)
    for seg in SEGREDOS:
        if seg:
            s = s.replace(seg, "***")
    return s


def get(caminho: str, params: dict) -> dict:
    r = requests.get(f"{redes.GRAPH}/{caminho}", params=params, timeout=30)
    corpo = r.json() if r.content else {}
    if r.status_code >= 400 or "error" in corpo:
        erro = corpo.get("error", {})
        raise RuntimeError(erro.get("message", r.status_code) if isinstance(erro, dict) else erro)
    return corpo


def debug(token: str, rotulo: str) -> list[str]:
    app_id, app_secret = os.environ.get("META_APP_ID", ""), os.environ.get("META_APP_SECRET", "")
    if app_secret:
        SEGREDOS.append(app_secret)
    chave = f"{app_id}|{app_secret}" if app_id and app_secret else token
    try:
        d = get("debug_token", {"input_token": token, "access_token": chave}).get("data", {})
    except RuntimeError as e:
        print(f"  {rotulo}: /debug_token falhou: {limpo(e)}")
        return []
    expira = int(d.get("expires_at") or 0)
    quando = "não vence" if not expira else datetime.fromtimestamp(expira, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"  {rotulo}: tipo={d.get('type')} válido={d.get('is_valid')} app={d.get('application')} validade={quando}")
    print(f"    escopos: {', '.join(sorted(d.get('scopes', []))) or '(nenhum)'}")
    for g in d.get("granular_scopes", []):
        alvos = g.get("target_ids")
        print(f"    {g.get('scope')}: {', '.join(alvos) if alvos else 'todos os ativos concedidos'}")
    return list(d.get("scopes", []))


METRICAS_TESTE = ("reach", "views", "saved", "shares")


def checar_insights(token: str, ig_id: str) -> bool:
    """Lê as métricas do post mais recente, uma a uma. True se reach saiu."""
    try:
        posts = get(f"{ig_id}/media", {"fields": "id,media_type,media_product_type,timestamp,like_count,comments_count",
                                       "limit": 1, "access_token": token}).get("data", [])
    except RuntimeError as e:
        print(f"Insights: não consegui listar os posts: {limpo(e)}")
        return False
    if not posts:
        print("Insights: a conta não tem posts para testar.")
        return False
    p = posts[0]
    print(f"Insights: post mais recente {p.get('id')} ({p.get('media_product_type')}/{p.get('media_type')}, "
          f"{p.get('timestamp')}): curtidas={p.get('like_count')} comentários={p.get('comments_count')}")
    ok = False
    for m in METRICAS_TESTE:
        try:
            dados = get(f"{p['id']}/insights", {"metric": m, "access_token": token}).get("data", [])
            valor = (dados[0].get("values") or [{}])[0].get("value") if dados else None
            print(f"  {m}: {valor}")
            ok = ok or (m == "reach" and valor is not None)
        except RuntimeError as e:
            print(f"  {m}: recusada: {limpo(e)}")
    return ok


def main() -> int:
    print(f"Graph: {redes.GRAPH}")
    origem = next((n for n in ("META_ACCESS_TOKEN", "IG_TOKEN") if os.environ.get(n, "").strip()), None)
    if not origem:
        print("Falta META_ACCESS_TOKEN no .env (ou IG_TOKEN, a reserva).")
        return 2
    token = os.environ[origem].strip()
    SEGREDOS.append(token)
    print(f"Token lido de: {origem}")
    escopos = debug(token, "token")
    if escopos:
        tem = "instagram_manage_insights" in escopos
        print(f"instagram_manage_insights no token: {'sim' if tem else 'NÃO'}")

    page_id = os.environ.get("FB_PAGE_ID", "").strip()
    codigo = 0

    try:
        contas = get("me/assigned_instagram_accounts", {"fields": "id,username", "access_token": token}).get("data", [])
        print(f"Instagram: {', '.join('@' + str(c.get('username')) for c in contas) or 'nenhuma conta atribuída'}")
        ig_id = os.environ.get("IG_USER_ID", "").strip() or (contas[0]["id"] if len(contas) == 1 else "")
        if ig_id:
            if not checar_insights(token, ig_id):
                codigo = 1
        else:
            print("Insights: defina IG_USER_ID (o token tem mais de uma conta) para testar.")
    except RuntimeError as e:
        print(f"Instagram: falhou: {limpo(e)}")
        codigo = 1

    if not page_id:
        print("FB_PAGE_ID vazio: Página não conferida.")
        return codigo

    fixo = os.environ.get("FB_PAGE_TOKEN", "").strip()
    if fixo:
        SEGREDOS.append(fixo)
        print("Página: FB_PAGE_TOKEN definido; o publicador usa ele (prioridade). Conferindo também o META_ACCESS_TOKEN.")
    try:
        page_token, rota = redes.token_da_pagina(page_id, token)
        SEGREDOS.append(page_token)
        print(f"Página {page_id}: token da Página obtido por {rota}")
        nome = get(page_id, {"fields": "name", "access_token": page_token}).get("name")
        print(f"Página {page_id}: nome = {nome}")
        debug(page_token, "token da Página")
    except (redes.RedeErro, RuntimeError) as e:
        print(f"Página {page_id}: token da Página NÃO obtido: {limpo(e)}")
        codigo = 1
    return codigo


if __name__ == "__main__":
    sys.exit(main())
