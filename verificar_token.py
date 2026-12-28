"""
Confere os tokens do publicador e renova o do Threads.

Instagram (META_ACCESS_TOKEN, login unificado; IG_TOKEN é o nome antigo, aceito como reserva): é um "Business Integration System User Access
Token". Pelo padrão da Meta nunca vence; se a configuração do app foi feita com
validade de 60 dias, ele vence e precisa ser gerado de novo no painel. Este script:
  - testa o token chamando /me/assigned_instagram_accounts;
  - se META_APP_ID e META_APP_SECRET existirem: lê a validade em /debug_token
    e falha quando faltam menos de AVISAR_DIAS dias (padrão 10).

Facebook (se FB_PAGE_ID existir): confere se o token da Página (FB_PAGE_TOKEN, ou o
pedido com META_ACCESS_TOKEN) ainda abre a Página.

Threads (se THREADS_TOKEN existir): o token vale 60 dias e só se renova pela API
(precisa ter mais de 24 h). O script renova e grava o novo token no arquivo
NOVO_THREADS_TOKEN_ARQUIVO (GitHub: o workflow salva no secret com o PAT GH_PAT_SECRETS)
ou direto no Secret Manager, se THREADS_TOKEN_SECRET existir (Cloud Run).

Quando algo falha, o rodar.py manda e-mail (no GitHub, o próprio Actions manda).

Uso:
  python verificar_token.py
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone

import requests

GRAPH_VERSION = os.environ.get("GRAPH_VERSION", "v27.0").strip() or "v27.0"
GRAPH = f"https://graph.facebook.com/{GRAPH_VERSION}"
THREADS_HOST = (os.environ.get("THREADS_HOST", "").strip() or "https://graph.threads.com").rstrip("/")


def _json(r) -> dict:
    return r.json() if r.content else {}


def checar_contas(token: str) -> list[dict]:
    r = requests.get(f"{GRAPH}/me/assigned_instagram_accounts",
                     params={"fields": "id,username", "access_token": token}, timeout=30)
    corpo = _json(r)
    if r.status_code >= 400 or "error" in corpo:
        erro = corpo.get("error", {})
        raise SystemExit(f"Token recusado pela Meta: {erro.get('message', r.status_code)}")
    return corpo.get("data", [])


def validade(token: str, app_id: str, app_secret: str) -> int:
    """Devolve expires_at (epoch). 0 = não vence."""
    r = requests.get(f"{GRAPH}/debug_token",
                     params={"input_token": token, "access_token": f"{app_id}|{app_secret}"}, timeout=30)
    corpo = _json(r)
    dados = corpo.get("data") or {}
    if r.status_code >= 400 or "error" in corpo or not dados.get("is_valid", False):
        raise SystemExit("debug_token diz que o token não é válido")
    return int(dados.get("expires_at") or 0)


def _msg(corpo: dict, r) -> str:
    erro = corpo.get("error", {})
    return erro.get("message", str(r.status_code)) if isinstance(erro, dict) else str(erro)


def token_da_pagina(page_id: str, token: str) -> tuple[str, str]:
    """Token da Página pedido com o token do usuário do sistema: primeiro
    GET /{page_id}?fields=access_token, depois GET /me/accounts. Devolve (token, rota)."""
    r = requests.get(f"{GRAPH}/{page_id}", params={"fields": "access_token", "access_token": token}, timeout=30)
    corpo = _json(r)
    if corpo.get("access_token"):
        return corpo["access_token"], f"GET /{page_id}?fields=access_token"
    erro_direto = _msg(corpo, r) if (r.status_code >= 400 or "error" in corpo) else "sem access_token"
    r = requests.get(f"{GRAPH}/me/accounts",
                     params={"fields": "id,name,access_token", "limit": 100, "access_token": token}, timeout=30)
    corpo = _json(r)
    if r.status_code >= 400 or "error" in corpo:
        raise RuntimeError(f"o META_ACCESS_TOKEN não deu o token da Página. Direto: {erro_direto} | "
                           f"/me/accounts: {_msg(corpo, r)}")
    for conta in corpo.get("data", []):
        if str(conta.get("id")) == str(page_id) and conta.get("access_token"):
            return conta["access_token"], "GET /me/accounts"
    raise RuntimeError(f"a Página {page_id} não está em /me/accounts do META_ACCESS_TOKEN "
                       f"(direto: {erro_direto}). Atribua a Página ao usuário do sistema ou use FB_PAGE_TOKEN.")


def checar_pagina(page_id: str, page_token: str | None, meta_token: str) -> str:
    """Devolve o nome da Página ou levanta RuntimeError. Avisa qual token foi usado."""
    if page_token:
        token = page_token
        print("Facebook: usando FB_PAGE_TOKEN (tem prioridade sobre META_ACCESS_TOKEN)")
    else:
        token, rota = token_da_pagina(page_id, meta_token)
        print(f"Facebook: token da Página obtido por {rota}")
    r = requests.get(f"{GRAPH}/{page_id}", params={"fields": "name", "access_token": token}, timeout=30)
    corpo = _json(r)
    if r.status_code >= 400 or "error" in corpo:
        raise RuntimeError(f"token da Página recusado: {corpo.get('error', {}).get('message', r.status_code)}")
    return corpo.get("name", page_id)


def renovar_threads(token: str) -> tuple[str, int]:
    """Devolve (novo token, dias de validade)."""
    r = requests.get(f"{THREADS_HOST}/refresh_access_token",
                     params={"grant_type": "th_refresh_token", "access_token": token}, timeout=30)
    corpo = _json(r)
    if r.status_code >= 400 or "error" in corpo or "access_token" not in corpo:
        erro = corpo.get("error", {})
        msg = erro.get("message", r.status_code) if isinstance(erro, dict) else erro
        raise RuntimeError(f"o Threads recusou a renovação: {msg} "
                           "(o token precisa ter mais de 24 h e não pode ter vencido)")
    return corpo["access_token"], int(corpo.get("expires_in", 0)) // 86400


def salvar_no_secret_manager(segredo: str, token: str) -> None:
    """Grava o token como versão nova de projects/P/secrets/S e destrói a antepenúltima."""
    import base64

    import google.auth
    from google.auth.transport.requests import AuthorizedSession

    credenciais, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    sessao = AuthorizedSession(credenciais)
    api = "https://secretmanager.googleapis.com/v1"
    r = sessao.post(f"{api}/{segredo}:addVersion", timeout=30,
                    json={"payload": {"data": base64.b64encode(token.encode()).decode()}})
    if r.status_code >= 400:
        raise RuntimeError(f"o Secret Manager recusou o token novo (HTTP {r.status_code})")
    versao = int(r.json()["name"].rsplit("/", 1)[1])
    if versao > 2:   # versão guardada é cobrada; fica só a atual e a anterior
        sessao.post(f"{api}/{segredo}/versions/{versao - 2}:destroy", json={}, timeout=30)


def main(agora: datetime | None = None) -> int:
    token = os.environ.get("META_ACCESS_TOKEN", "").strip()
    if token:
        print("Usando META_ACCESS_TOKEN.")
    else:
        token = os.environ.get("IG_TOKEN", "").strip()   # nome antigo, reserva durante a transição
        if not token:
            raise SystemExit("Variável de ambiente ausente: META_ACCESS_TOKEN")
        print("Aviso: META_ACCESS_TOKEN vazio; usando IG_TOKEN (nome antigo, pode não ter permissão de Página).")
    agora = agora or datetime.now(timezone.utc)
    codigo = 0

    contas = checar_contas(token)
    if not contas:
        raise SystemExit("O token funciona, mas não tem nenhuma conta do Instagram atribuída")
    print("Token OK para: " + ", ".join(f"@{c.get('username')}" for c in contas))

    app_id = os.environ.get("META_APP_ID", "").strip()
    app_secret = os.environ.get("META_APP_SECRET", "").strip()
    if not (app_id and app_secret):
        print("META_APP_ID/META_APP_SECRET não configurados: validade não conferida.")
    else:
        expira = validade(token, app_id, app_secret)
        if expira == 0:
            print("O token não vence.")
        else:
            dias = (datetime.fromtimestamp(expira, timezone.utc) - agora).days
            limite = int(os.environ.get("AVISAR_DIAS", "10"))
            print(f"O token vence em {dias} dia(s).")
            if dias < limite:
                print(f"Faltam menos de {limite} dias: gere um token novo no painel da Meta "
                      "e atualize o secret META_ACCESS_TOKEN.")
                codigo = 1

    page_id = os.environ.get("FB_PAGE_ID", "").strip()
    if page_id:
        try:
            print(f"Página do Facebook OK: {checar_pagina(page_id, os.environ.get('FB_PAGE_TOKEN', '').strip(), token)}")
        except RuntimeError as e:
            print(f"Facebook: {e}")
            codigo = 1

    threads = os.environ.get("THREADS_TOKEN", "").strip()
    if threads:
        try:
            novo, dias = renovar_threads(threads)
            arquivo = os.environ.get("NOVO_THREADS_TOKEN_ARQUIVO", "").strip()
            segredo = os.environ.get("THREADS_TOKEN_SECRET", "").strip()
            if segredo:
                salvar_no_secret_manager(segredo, novo)
                print(f"Token do Threads renovado e salvo no Secret Manager: vale mais {dias} dia(s).")
            elif arquivo:
                fd = os.open(arquivo, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(novo)
                print(f"Token do Threads renovado: vale mais {dias} dia(s).")
            else:
                print("Token do Threads renovado, mas sem NOVO_THREADS_TOKEN_ARQUIVO para salvar.")
                codigo = 1
        except RuntimeError as e:
            print(f"Threads: {e}")
            codigo = 1
    return codigo


if __name__ == "__main__":
    sys.exit(main())
