"""
Confere se o token do Instagram (login unificado) ainda funciona e quando vence.

O token do login unificado é um "Business Integration System User Access Token".
Pelo padrão da Meta ele nunca vence; se a configuração do app foi feita com
validade de 60 dias, ele vence e precisa ser gerado de novo no painel.

Este script não renova nada (renovar pela API exige a permissão
business_management, que o app não pede). Ele só avisa a tempo:
  - sempre: testa o token chamando /me/assigned_instagram_accounts;
  - se META_APP_ID e META_APP_SECRET existirem: lê a validade em /debug_token
    e falha quando faltam menos de AVISAR_DIAS dias (padrão 10).

Quando falha, o GitHub te manda o e-mail de falha do workflow: é o aviso.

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


def checar_contas(token: str) -> list[dict]:
    r = requests.get(f"{GRAPH}/me/assigned_instagram_accounts",
                     params={"fields": "id,username", "access_token": token}, timeout=30)
    corpo = r.json() if r.content else {}
    if r.status_code >= 400 or "error" in corpo:
        erro = corpo.get("error", {})
        raise SystemExit(f"Token recusado pela Meta: {erro.get('message', r.status_code)}")
    return corpo.get("data", [])


def validade(token: str, app_id: str, app_secret: str) -> int:
    """Devolve expires_at (epoch). 0 = não vence."""
    r = requests.get(f"{GRAPH}/debug_token",
                     params={"input_token": token, "access_token": f"{app_id}|{app_secret}"}, timeout=30)
    corpo = r.json() if r.content else {}
    dados = corpo.get("data") or {}
    if r.status_code >= 400 or "error" in corpo or not dados.get("is_valid", False):
        raise SystemExit("debug_token diz que o token não é válido")
    return int(dados.get("expires_at") or 0)


def main(agora: datetime | None = None) -> int:
    token = os.environ.get("IG_TOKEN", "").strip()
    if not token:
        raise SystemExit("Variável de ambiente ausente: IG_TOKEN")
    agora = agora or datetime.now(timezone.utc)

    contas = checar_contas(token)
    if not contas:
        raise SystemExit("O token funciona, mas não tem nenhuma conta do Instagram atribuída")
    print("Token OK para: " + ", ".join(f"@{c.get('username')}" for c in contas))

    app_id = os.environ.get("META_APP_ID", "").strip()
    app_secret = os.environ.get("META_APP_SECRET", "").strip()
    if not (app_id and app_secret):
        print("META_APP_ID/META_APP_SECRET não configurados: validade não conferida.")
        return 0

    expira = validade(token, app_id, app_secret)
    if expira == 0:
        print("O token não vence.")
        return 0
    dias = (datetime.fromtimestamp(expira, timezone.utc) - agora).days
    limite = int(os.environ.get("AVISAR_DIAS", "10"))
    print(f"O token vence em {dias} dia(s).")
    if dias < limite:
        print(f"Faltam menos de {limite} dias: gere um token novo no painel da Meta "
              "e atualize o secret IG_TOKEN.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
