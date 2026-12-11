"""
Publicador NeoGen — Drive "2 - Aprovados" -> Instagram.

Roda no GitHub Actions (cron). Para cada subpasta de post aprovada que tenha
um post.json e ainda não foi publicada:
  1. baixa as imagens do Drive e converte para JPEG
  2. sobe no Supabase Storage (URL pública temporária)
  3. cria os containers no Instagram e publica
  4. marca a pasta como publicada no Drive (appProperties + prefixo no nome)
  5. apaga as imagens temporárias do Supabase

Uso:
  python publicar.py            # publica de verdade
  python publicar.py --dry-run  # só mostra o que faria
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import requests
from google.oauth2 import service_account
from googleapiclient.discovery import build
from PIL import Image

# ---------------------------------------------------------------- config ---

# Instagram API com login unificado: host graph.facebook.com (não graph.instagram.com)
GRAPH_VERSION = os.environ.get("GRAPH_VERSION", "v27.0").strip() or "v27.0"
GRAPH = f"https://graph.facebook.com/{GRAPH_VERSION}"
FOLDER_MIME = "application/vnd.google-apps.folder"
IMAGEM_EXT = (".png", ".jpg", ".jpeg")
LEGENDA_MAX = 2200          # limite de caracteres da legenda no Instagram
CARROSSEL_MAX = 10          # limite de itens por carrossel na API
PREFIXO_PUBLICADO = "✅ "   # vai no nome da pasta depois de publicar


def env(nome: str) -> str:
    valor = os.environ.get(nome, "").strip()
    if not valor:
        sys.exit(f"Variável de ambiente ausente: {nome}")
    return valor


@dataclass
class Config:
    ig_token: str
    ig_user_id: str | None
    aprovados_ids: list[str]
    publicados_id: str | None
    sa_info: dict
    supabase_url: str
    supabase_key: str
    bucket: str = "instagram-tmp"

    @classmethod
    def do_ambiente(cls) -> "Config":
        return cls(
            ig_token=env("IG_TOKEN"),
            ig_user_id=os.environ.get("IG_USER_ID", "").strip() or None,
            aprovados_ids=[i.strip() for i in env("DRIVE_APROVADOS_IDS").split(",") if i.strip()],
            publicados_id=os.environ.get("DRIVE_PUBLICADOS_ID") or None,
            sa_info=json.loads(env("GDRIVE_SA_JSON")),
            supabase_url=env("SUPABASE_URL").rstrip("/"),
            supabase_key=env("SUPABASE_SERVICE_KEY"),
            bucket=os.environ.get("SUPABASE_BUCKET", "instagram-tmp"),
        )


# ----------------------------------------------------------------- drive ---

class Drive:
    def __init__(self, sa_info: dict):
        creds = service_account.Credentials.from_service_account_info(
            sa_info, scopes=["https://www.googleapis.com/auth/drive"]
        )
        self.svc = build("drive", "v3", credentials=creds, cache_discovery=False)

    def listar(self, pasta_id: str, so_pastas: bool = False) -> list[dict]:
        q = f"'{pasta_id}' in parents and trashed = false"
        if so_pastas:
            q += f" and mimeType = '{FOLDER_MIME}'"
        itens, pagina = [], None
        while True:
            resp = self.svc.files().list(
                q=q,
                fields="nextPageToken, files(id, name, mimeType, appProperties, parents)",
                pageToken=pagina,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            ).execute()
            itens += resp.get("files", [])
            pagina = resp.get("nextPageToken")
            if not pagina:
                return itens

    def baixar(self, arquivo_id: str) -> bytes:
        return self.svc.files().get_media(fileId=arquivo_id, supportsAllDrives=True).execute()

    def marcar(self, pasta: dict, props: dict, novo_nome: str | None = None) -> None:
        # appProperties é metadado: não ocupa cota, então funciona com service account
        corpo: dict = {"appProperties": props}
        if novo_nome:
            corpo["name"] = novo_nome
        self.svc.files().update(fileId=pasta["id"], body=corpo, supportsAllDrives=True).execute()

    def mover(self, pasta: dict, destino_id: str) -> None:
        self.svc.files().update(
            fileId=pasta["id"],
            addParents=destino_id,
            removeParents=",".join(pasta.get("parents", [])),
            supportsAllDrives=True,
        ).execute()


# -------------------------------------------------------------- supabase ---

class Storage:
    def __init__(self, url: str, key: str, bucket: str):
        self.url, self.bucket = url, bucket
        self.headers = {"Authorization": f"Bearer {key}", "apikey": key}

    def subir(self, caminho: str, dados: bytes) -> str:
        r = requests.post(
            f"{self.url}/storage/v1/object/{self.bucket}/{caminho}",
            headers={**self.headers, "Content-Type": "image/jpeg", "x-upsert": "true"},
            data=dados,
            timeout=60,
        )
        r.raise_for_status()
        return f"{self.url}/storage/v1/object/public/{self.bucket}/{caminho}"

    def apagar(self, caminhos: list[str]) -> None:
        if not caminhos:
            return
        requests.delete(
            f"{self.url}/storage/v1/object/{self.bucket}",
            headers=self.headers,
            json={"prefixes": caminhos},
            timeout=30,
        )


# ------------------------------------------------------------- instagram ---

class InstagramErro(RuntimeError):
    pass


class Instagram:
    def __init__(self, token: str, user_id: str | None = None):
        self.token = token
        self.user_id = user_id or self._descobrir_conta()

    def _descobrir_conta(self) -> str:
        # No login unificado o /me não devolve a conta do Instagram; ela vem de
        # /me/assigned_instagram_accounts (contas que o cliente compartilhou com o app).
        contas = self._get("me/assigned_instagram_accounts", {"fields": "id,username"}).get("data", [])
        if not contas:
            raise InstagramErro("o token não tem nenhuma conta do Instagram atribuída")
        if len(contas) > 1:
            nomes = ", ".join(f"{c.get('username')}={c['id']}" for c in contas)
            raise InstagramErro(f"o token tem mais de uma conta ({nomes}); defina IG_USER_ID")
        return contas[0]["id"]

    def _get(self, caminho: str, params: dict) -> dict:
        r = requests.get(f"{GRAPH}/{caminho}", params={**params, "access_token": self.token}, timeout=30)
        return self._checar(r)

    def _post(self, caminho: str, dados: dict) -> dict:
        r = requests.post(f"{GRAPH}/{caminho}", data={**dados, "access_token": self.token}, timeout=60)
        return self._checar(r)

    @staticmethod
    def _checar(r: requests.Response) -> dict:
        corpo = r.json() if r.content else {}
        if r.status_code >= 400 or "error" in corpo:
            raise InstagramErro(json.dumps(corpo.get("error", corpo), ensure_ascii=False))
        return corpo

    def container(self, **campos) -> str:
        # booleans viram "true"/"false", que é o que a Graph API espera
        dados = {k: (str(v).lower() if isinstance(v, bool) else v) for k, v in campos.items() if v is not None}
        return self._post(f"{self.user_id}/media", dados)["id"]

    def esperar(self, container_id: str, tentativas: int = 30, intervalo: int = 10) -> None:
        for _ in range(tentativas):
            status = self._get(container_id, {"fields": "status_code"}).get("status_code")
            if status == "FINISHED":
                return
            if status in ("ERROR", "EXPIRED"):
                raise InstagramErro(f"container {container_id} ficou {status}")
            time.sleep(intervalo)
        raise InstagramErro(f"container {container_id} não ficou pronto a tempo")

    def publicar(self, creation_id: str) -> tuple[str, str]:
        media_id = self._post(f"{self.user_id}/media_publish", {"creation_id": creation_id})["id"]
        link = self._get(media_id, {"fields": "permalink"}).get("permalink", "")
        return media_id, link


# ------------------------------------------------------------------ post ---

@dataclass
class Post:
    pasta: dict
    legenda: str
    imagens: list[str]
    alt_text: list[str] = field(default_factory=list)
    ia: bool = False
    publicar_em: datetime | None = None

    @classmethod
    def de_json(cls, pasta: dict, dados: dict) -> "Post":
        quando = dados.get("publicar_em")
        return cls(
            pasta=pasta,
            legenda=dados["legenda"],
            imagens=list(dados["imagens"]),
            alt_text=list(dados.get("alt_text") or []),
            ia=bool(dados.get("ia", False)),
            publicar_em=datetime.fromisoformat(quando) if quando else None,
        )

    def validar(self) -> None:
        if not self.imagens:
            raise ValueError("post.json sem imagens")
        if len(self.imagens) > CARROSSEL_MAX:
            raise ValueError(f"carrossel com {len(self.imagens)} imagens (máx. {CARROSSEL_MAX})")
        if len(self.legenda) > LEGENDA_MAX:
            raise ValueError(f"legenda com {len(self.legenda)} caracteres (máx. {LEGENDA_MAX})")
        if self.legenda.count("#") > 30:
            raise ValueError("mais de 30 hashtags")

    def esta_na_hora(self, agora: datetime) -> bool:
        return self.publicar_em is None or agora >= self.publicar_em


def para_jpeg(dados: bytes) -> tuple[bytes, float]:
    """Converte PNG/JPEG em JPEG RGB (a API só aceita JPEG). Devolve bytes e proporção."""
    img = Image.open(io.BytesIO(dados))
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        fundo = Image.new("RGB", img.size, (255, 255, 255))
        fundo.paste(img, mask=img.split()[-1])
        img = fundo
    else:
        img = img.convert("RGB")
    if img.width > 1440:
        img = img.resize((1440, round(img.height * 1440 / img.width)), Image.LANCZOS)
    proporcao = img.width / img.height
    if not 0.8 - 0.01 <= proporcao <= 1.91 + 0.01:
        raise ValueError(f"proporção {img.width}x{img.height} fora do intervalo 4:5 a 1.91:1")
    saida = io.BytesIO()
    img.save(saida, "JPEG", quality=92)
    return saida.getvalue(), proporcao


def deve_pular(pasta: dict) -> bool:
    # "publicando" = um run anterior caiu no meio; pular evita post duplicado.
    # Confira no Instagram e apague a appProperty (ou renomeie) para liberar.
    status = (pasta.get("appProperties") or {}).get("ig_status")
    return status in ("publicado", "publicando") or pasta["name"].startswith(PREFIXO_PUBLICADO)


def carregar_post(drive: Drive, pasta: dict) -> tuple[Post | None, dict[str, str]]:
    arquivos = {a["name"]: a["id"] for a in drive.listar(pasta["id"])}
    if "post.json" not in arquivos:
        return None, arquivos
    dados = json.loads(drive.baixar(arquivos["post.json"]).decode("utf-8"))
    return Post.de_json(pasta, dados), arquivos


def publicar_post(post: Post, arquivos: dict[str, str], drive: Drive, storage: Storage,
                  ig: Instagram) -> tuple[str, str]:
    slug = post.pasta["name"]
    enviados: list[str] = []
    try:
        urls, prop_primeira = [], None
        for i, nome in enumerate(post.imagens):
            if nome not in arquivos:
                raise ValueError(f"imagem {nome} listada no post.json não está na pasta")
            jpeg, prop = para_jpeg(drive.baixar(arquivos[nome]))
            if prop_primeira is None:
                prop_primeira = prop
            elif abs(prop - prop_primeira) > 0.02:
                print(f"  aviso: {nome} tem proporção diferente da 1a; o Instagram vai cortar")
            caminho = f"{slug}/{i + 1:02d}.jpg"
            urls.append(storage.subir(caminho, jpeg))
            enviados.append(caminho)

        alt = lambda i: post.alt_text[i] if i < len(post.alt_text) else None  # noqa: E731

        if len(urls) == 1:
            criacao = ig.container(image_url=urls[0], caption=post.legenda, alt_text=alt(0),
                                   is_ai_generated=post.ia or None)
        else:
            filhos = [ig.container(image_url=u, is_carousel_item=True, alt_text=alt(i))
                      for i, u in enumerate(urls)]
            for f in filhos:
                ig.esperar(f)
            criacao = ig.container(media_type="CAROUSEL", children=",".join(filhos),
                                   caption=post.legenda, is_ai_generated=post.ia or None)

        ig.esperar(criacao)
        return ig.publicar(criacao)
    finally:
        storage.apagar(enviados)


# ------------------------------------------------------------------ main ---

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    cfg = Config.do_ambiente()
    drive = Drive(cfg.sa_info)
    agora = datetime.now(timezone.utc)
    falhas = 0

    candidatos = []
    for raiz in cfg.aprovados_ids:
        for pasta in drive.listar(raiz, so_pastas=True):
            if deve_pular(pasta):
                continue
            post, arquivos = carregar_post(drive, pasta)
            if post is None:
                print(f"- {pasta['name']}: sem post.json, pulando")
                continue
            candidatos.append((post, arquivos))

    if not candidatos:
        print("Nada para publicar.")
        return 0

    storage = Storage(cfg.supabase_url, cfg.supabase_key, cfg.bucket)
    ig = None if args.dry_run else Instagram(cfg.ig_token, cfg.ig_user_id)

    for post, arquivos in candidatos:
        nome = post.pasta["name"]
        try:
            post.validar()
            if not post.esta_na_hora(agora):
                print(f"- {nome}: agendado para {post.publicar_em.isoformat()}, ainda não")
                continue
            if args.dry_run:
                print(f"- {nome}: publicaria {len(post.imagens)} imagem(ns)")
                continue

            # trava: marca antes de publicar para um 2o run não duplicar o post
            drive.marcar(post.pasta, {"ig_status": "publicando"})
            media_id, link = publicar_post(post, arquivos, drive, storage, ig)
            drive.marcar(post.pasta, {"ig_status": "publicado", "ig_media_id": media_id},
                         novo_nome=PREFIXO_PUBLICADO + nome)
            if cfg.publicados_id:
                try:
                    drive.mover(post.pasta, cfg.publicados_id)
                except Exception as e:  # mover é opcional; a marca já evita repost
                    print(f"  aviso: não consegui mover para Publicados ({e})")
            print(f"✔ {nome}: publicado {link}")
        except Exception as e:
            falhas += 1
            print(f"✘ {nome}: {e}")
            if not args.dry_run:
                try:
                    drive.marcar(post.pasta, {"ig_status": "erro", "ig_erro": str(e)[:90]})
                except Exception:
                    pass

    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
