"""
Adapters das redes da Meta: Instagram (login unificado), Página do Facebook e Threads.

Todos recebem URLs públicas temporárias (Supabase) e devolvem (id, link).
Nunca logam tokens.
"""

from __future__ import annotations

import json
import os
import time

import requests

GRAPH_VERSION = os.environ.get("GRAPH_VERSION", "v27.0").strip() or "v27.0"
GRAPH = f"https://graph.facebook.com/{GRAPH_VERSION}"
RUPLOAD = f"https://rupload.facebook.com/video-upload/{GRAPH_VERSION}"
THREADS = (os.environ.get("THREADS_API", "").strip()
           or "https://graph.threads.com/v1.0").rstrip("/")


class RedeErro(RuntimeError):
    pass


# nome antigo, os testes e o resto do código ainda usam
InstagramErro = RedeErro


def _bools(campos: dict) -> dict:
    # booleans viram "true"/"false", que é o que a Graph API espera; None sai
    return {k: (str(v).lower() if isinstance(v, bool) else v) for k, v in campos.items() if v is not None}


class _Graph:
    base = GRAPH
    nome = "graph"

    def __init__(self, token: str):
        self.token = token

    def _get(self, caminho: str, params: dict | None = None) -> dict:
        r = requests.get(f"{self.base}/{caminho}", params={**(params or {}), "access_token": self.token},
                         timeout=30)
        return self._checar(r)

    def _post(self, caminho: str, dados: dict) -> dict:
        r = requests.post(f"{self.base}/{caminho}", data={**_bools(dados), "access_token": self.token},
                          timeout=60)
        return self._checar(r)

    def _checar(self, r) -> dict:
        corpo = r.json() if r.content else {}
        if r.status_code >= 400 or (isinstance(corpo, dict) and "error" in corpo):
            erro = corpo.get("error", corpo) if isinstance(corpo, dict) else corpo
            raise RedeErro(f"{self.nome}: {json.dumps(erro, ensure_ascii=False)}")
        return corpo


# -------------------------------------------------------------- instagram ---

class Instagram(_Graph):
    nome = "instagram"

    def __init__(self, token: str, user_id: str | None = None):
        super().__init__(token)
        self.user_id = user_id or self._descobrir_conta()

    def _descobrir_conta(self) -> str:
        # No login unificado o /me não devolve a conta do Instagram; ela vem de
        # /me/assigned_instagram_accounts (contas que o cliente compartilhou com o app).
        contas = self._get("me/assigned_instagram_accounts", {"fields": "id,username"}).get("data", [])
        if not contas:
            raise RedeErro("o token não tem nenhuma conta do Instagram atribuída")
        if len(contas) > 1:
            nomes = ", ".join(f"{c.get('username')}={c['id']}" for c in contas)
            raise RedeErro(f"o token tem mais de uma conta ({nomes}); defina IG_USER_ID")
        return contas[0]["id"]

    def container(self, **campos) -> str:
        return self._post(f"{self.user_id}/media", campos)["id"]

    def esperar(self, container_id: str, tentativas: int = 60, intervalo: int = 10) -> None:
        for _ in range(tentativas):
            status = self._get(container_id, {"fields": "status_code"}).get("status_code")
            if status == "FINISHED":
                return
            if status in ("ERROR", "EXPIRED"):
                raise RedeErro(f"instagram: container {container_id} ficou {status}")
            time.sleep(intervalo)
        raise RedeErro(f"instagram: container {container_id} não ficou pronto a tempo")

    def publicar(self, creation_id: str) -> tuple[str, str]:
        media_id = self._post(f"{self.user_id}/media_publish", {"creation_id": creation_id})["id"]
        link = self._get(media_id, {"fields": "permalink"}).get("permalink", "")
        return media_id, link

    def publicar_post(self, tipo: str, itens: list[dict], legenda: str, ia: bool,
                      capa_url: str | None = None) -> tuple[str, str]:
        """itens: [{"url", "video": bool, "alt": str|None}]"""
        marca_ia = True if ia else None
        if tipo == "reels":
            criacao = self.container(media_type="REELS", video_url=itens[0]["url"], caption=legenda,
                                     share_to_feed=True, cover_url=capa_url, is_ai_generated=marca_ia)
        elif len(itens) == 1:
            criacao = self.container(image_url=itens[0]["url"], caption=legenda,
                                     alt_text=itens[0].get("alt"), is_ai_generated=marca_ia)
        else:
            filhos = []
            for it in itens:
                if it["video"]:
                    filhos.append(self.container(media_type="VIDEO", video_url=it["url"],
                                                 is_carousel_item=True))
                else:
                    filhos.append(self.container(image_url=it["url"], is_carousel_item=True,
                                                 alt_text=it.get("alt")))
            for f in filhos:
                self.esperar(f)
            criacao = self.container(media_type="CAROUSEL", children=",".join(filhos),
                                     caption=legenda, is_ai_generated=marca_ia)
        self.esperar(criacao)
        return self.publicar(criacao)


# --------------------------------------------------------------- facebook ---

def token_da_pagina(page_id: str, token_usuario: str) -> tuple[str, str]:
    """Pede o token da Página com um token de usuário do sistema (ou de usuário).

    Tenta GET /{page_id}?fields=access_token; se falhar, procura a Página pelo ID em
    GET /me/accounts. Devolve (token da Página, rota usada). Nunca loga o token.
    """
    g = _Graph(token_usuario)
    g.nome = "facebook"
    erro_direto = ""
    try:
        token = g._get(page_id, {"fields": "access_token"}).get("access_token")
        if token:
            return token, f"GET /{page_id}?fields=access_token"
        erro_direto = "a resposta veio sem access_token"
    except RedeErro as e:
        erro_direto = str(e)
    params: dict = {"fields": "id,name,access_token", "limit": 100}
    for _ in range(20):   # até 2000 Páginas
        try:
            corpo = g._get("me/accounts", params)
        except RedeErro as e:
            raise RedeErro(f"facebook: não consegui o token da Página {page_id}. "
                           f"Direto: {erro_direto} | /me/accounts: {e}") from None
        for conta in corpo.get("data", []):
            if str(conta.get("id")) == str(page_id) and conta.get("access_token"):
                return conta["access_token"], "GET /me/accounts"
        depois = (corpo.get("paging") or {}).get("cursors", {}).get("after")
        if not depois or not (corpo.get("paging") or {}).get("next"):
            break
        params = {**params, "after": depois}
    raise RedeErro(f"facebook: a Página {page_id} não está entre as Páginas do token "
                   f"(/me/accounts). Direto: {erro_direto}. Confira se a Página foi atribuída ao "
                   "usuário do sistema no portfólio empresarial, com pages_show_list e pages_manage_posts.")


class Facebook(_Graph):
    """Página do Facebook. Precisa de um token de Página com pages_manage_posts,
    pages_read_engagement e pages_show_list."""
    nome = "facebook"

    def __init__(self, page_id: str, page_token: str | None = None, token_usuario: str | None = None):
        if page_token:
            self.origem_token = "FB_PAGE_TOKEN"
        else:
            if not token_usuario:
                raise RedeErro("facebook: falta META_ACCESS_TOKEN (ou FB_PAGE_TOKEN)")
            page_token, rota = token_da_pagina(page_id, token_usuario)
            self.origem_token = f"token da Página obtido por {rota}"
        super().__init__(page_token)
        self.page_id = page_id

    def _link_post(self, post_id: str) -> str:
        try:
            return self._get(post_id, {"fields": "permalink_url"}).get("permalink_url", "")
        except RedeErro:
            return ""

    def foto(self, url: str, legenda: str) -> tuple[str, str]:
        r = self._post(f"{self.page_id}/photos", {"url": url, "message": legenda, "published": True})
        post_id = r.get("post_id") or r["id"]
        return post_id, self._link_post(post_id)

    def album(self, urls: list[str], legenda: str) -> tuple[str, str]:
        dados: dict = {"message": legenda}
        for i, url in enumerate(urls):
            foto_id = self._post(f"{self.page_id}/photos", {"url": url, "published": False})["id"]
            dados[f"attached_media[{i}]"] = json.dumps({"media_fbid": foto_id})
        post_id = self._post(f"{self.page_id}/feed", dados)["id"]
        return post_id, self._link_post(post_id)

    def reel(self, video_url: str, legenda: str, ia: bool,
             tentativas: int = 60, intervalo: int = 10) -> tuple[str, str]:
        inicio = requests.post(f"{self.base}/{self.page_id}/video_reels",
                               json={"upload_phase": "start", "access_token": self.token}, timeout=30)
        video_id = self._checar(inicio)["video_id"]
        envio = requests.post(f"{RUPLOAD}/{video_id}",
                              headers={"Authorization": f"OAuth {self.token}", "file_url": video_url},
                              timeout=120)
        if not self._checar(envio).get("success"):
            raise RedeErro("facebook: upload do reel não confirmou")
        for _ in range(tentativas):
            status = self._get(video_id, {"fields": "status"}).get("status") or {}
            situacao = status.get("video_status")
            fase = (status.get("uploading_phase") or {}).get("status")
            if situacao in ("upload_failed", "error", "expired"):
                raise RedeErro(f"facebook: reel ficou {situacao}")
            if situacao in ("upload_complete", "ready") or fase == "complete":
                break
            time.sleep(intervalo)
        else:
            raise RedeErro("facebook: o upload do reel não terminou a tempo")
        self._post(f"{self.page_id}/video_reels", {"upload_phase": "finish", "video_id": video_id,
                                                   "video_state": "PUBLISHED", "description": legenda,
                                                   "is_ai_generated": True if ia else None})
        return video_id, f"https://www.facebook.com/reel/{video_id}"

    def publicar_post(self, tipo: str, itens: list[dict], legenda: str, ia: bool,
                      capa_url: str | None = None) -> tuple[str, str]:
        if tipo == "reels":
            return self.reel(itens[0]["url"], legenda, ia)
        if any(it["video"] for it in itens):
            raise RedeErro("facebook: carrossel com vídeo não é suportado")
        if len(itens) == 1:
            return self.foto(itens[0]["url"], legenda)
        return self.album([it["url"] for it in itens], legenda)


# ---------------------------------------------------------------- threads ---

class Threads(_Graph):
    """Threads API (graph.threads.com). Token de usuário do Threads com threads_basic
    e threads_content_publish; vale 60 dias e o verificar_token.py renova."""
    base = THREADS
    nome = "threads"

    def __init__(self, token: str, user_id: str | None = None):
        super().__init__(token)
        self.user_id = user_id or "me"

    def container(self, **campos) -> str:
        return self._post(f"{self.user_id}/threads", campos)["id"]

    def esperar(self, container_id: str, tentativas: int = 30, intervalo: int = 10) -> None:
        for _ in range(tentativas):
            corpo = self._get(container_id, {"fields": "status,error_message"})
            status = corpo.get("status")
            if status in ("FINISHED", "PUBLISHED"):
                return
            if status in ("ERROR", "EXPIRED"):
                raise RedeErro(f"threads: container {status} {corpo.get('error_message', '')}".strip())
            time.sleep(intervalo)
        raise RedeErro(f"threads: container {container_id} não ficou pronto a tempo")

    def publicar_post(self, tipo: str, itens: list[dict], legenda: str, ia: bool,
                      capa_url: str | None = None) -> tuple[str, str]:
        def campo(it):
            return {"media_type": "VIDEO", "video_url": it["url"]} if it["video"] \
                else {"media_type": "IMAGE", "image_url": it["url"]}

        if len(itens) == 1:
            criacao = self.container(**campo(itens[0]), text=legenda)
        else:
            filhos = [self.container(**campo(it), is_carousel_item=True) for it in itens]
            for f in filhos:
                self.esperar(f)
            criacao = self.container(media_type="CAROUSEL", children=",".join(filhos), text=legenda)
        self.esperar(criacao)
        media_id = self._post(f"{self.user_id}/threads_publish", {"creation_id": criacao})["id"]
        try:
            link = self._get(media_id, {"fields": "permalink"}).get("permalink", "")
        except RedeErro:
            link = ""
        return media_id, link
