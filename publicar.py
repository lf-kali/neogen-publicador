"""
Publicador NeoGen: Drive "2 - Aprovados" -> Instagram (e, se ligado, Facebook e Threads).

Roda no Cloud Run (disparado pelo Cloud Scheduler). Para cada subpasta aprovada com post.json:
  1. decide quando sai: publicar_em do post.json, vaga da fila (GRADE_HORARIOS) ou próximo ciclo
  2. baixa as mídias do Drive e valida (proporção, duração, legenda, hashtags...)
  3. sobe no Supabase Storage (URL pública temporária); imagens viram JPEG
  4. publica em cada rede pedida, com trava por rede contra post duplicado
  5. marca a pasta (appProperties + "✅ " no nome) e move para Publicados
  6. apaga os arquivos temporários e escreve o resumo da rodada

Uso:
  python publicar.py                 # publica de verdade
  python publicar.py --dry-run       # mostra o que faria, sem publicar nem marcar
  python publicar.py --agenda        # lista o que está aprovado e quando sai
  python publicar.py --validar ALVO  # valida uma pasta local ou o ID de uma pasta do Drive
  python publicar.py --vespera       # e-mail se alguma vaga da grade de amanhã está sem post
  python publicar.py --vigia         # e-mail se algum post passou da hora sem sair (roda no GitHub)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import requests
from google.oauth2 import service_account
from googleapiclient.discovery import build

import aviso_email
import fila
import midia
import relatorio
from midia import (CARROSSEL_MAX, IMAGEM_EXT, LEGENDA_MAX, REDES_CONHECIDAS, TIPOS,  # noqa: F401
                   Midia, e_video, para_jpeg)
from redes import GRAPH, GRAPH_VERSION, Facebook, Instagram, InstagramErro, RedeErro, Threads  # noqa: F401

FOLDER_MIME = "application/vnd.google-apps.folder"
PREFIXO_PUBLICADO = "✅ "   # vai no nome da pasta depois de publicar em todas as redes
PREFIXO = {"instagram": "ig", "facebook": "fb", "threads": "th"}
CHAVE_ID = {"instagram": "ig_media_id", "facebook": "fb_post_id", "threads": "th_media_id"}


def agora_utc() -> datetime:
    return datetime.now(timezone.utc)


def env(nome: str) -> str:
    valor = os.environ.get(nome, "").strip()
    if not valor:
        sys.exit(f"Variável de ambiente ausente: {nome}")
    return valor


def opcional(nome: str, padrao: str | None = None) -> str | None:
    return os.environ.get(nome, "").strip() or padrao


def meta_token() -> tuple[str, str]:
    """Token da Meta (Instagram e Página do Facebook) e o nome da variável de onde veio.
    IG_TOKEN é o nome antigo, aceito como reserva."""
    for nome in ("META_ACCESS_TOKEN", "IG_TOKEN"):
        valor = opcional(nome)
        if valor:
            if nome == "IG_TOKEN":
                print("aviso: META_ACCESS_TOKEN vazio; usando IG_TOKEN (nome antigo, pode não ter permissão de Página)")
            return valor, nome
    sys.exit("Variável de ambiente ausente: META_ACCESS_TOKEN")


def ler_redes_ativas(texto: str | None) -> list[str]:
    pedidas = [r.strip().lower() for r in (texto or "instagram").split(",") if r.strip()]
    desconhecidas = [r for r in pedidas if r not in REDES_CONHECIDAS]
    if desconhecidas:
        sys.exit(f"REDES_ATIVAS com rede desconhecida: {', '.join(desconhecidas)}")
    return [r for r in REDES_CONHECIDAS if r in pedidas]


@dataclass
class Config:
    aprovados_ids: list[str]
    publicados_id: str | None
    sa_info: dict
    ig_token: str | None = None          # META_ACCESS_TOKEN (Instagram e Página)
    meta_token_origem: str = ""          # nome da variável lida (META_ACCESS_TOKEN ou IG_TOKEN)
    ig_user_id: str | None = None
    supabase_url: str | None = None
    supabase_key: str | None = None
    bucket: str = "instagram-tmp"
    redes_ativas: list[str] = field(default_factory=lambda: ["instagram"])
    grade: fila.Grade | None = None
    fb_page_id: str | None = None
    fb_page_token: str | None = None
    threads_token: str | None = None
    threads_user_id: str | None = None
    max_tentativas: int = 3

    @classmethod
    def do_ambiente(cls, publicar: bool = True) -> "Config":
        redes = ler_redes_ativas(opcional("REDES_ATIVAS"))
        try:
            grade = fila.ler_grade(opcional("GRADE_HORARIOS"))
        except ValueError as e:
            sys.exit(str(e))
        cfg = cls(
            aprovados_ids=[i.strip() for i in env("DRIVE_APROVADOS_IDS").split(",") if i.strip()],
            publicados_id=opcional("DRIVE_PUBLICADOS_ID"),
            sa_info=json.loads(env("GDRIVE_SA_JSON")),
            ig_user_id=opcional("IG_USER_ID"),
            bucket=opcional("SUPABASE_BUCKET", "instagram-tmp"),
            redes_ativas=redes,
            grade=grade,
            fb_page_id=opcional("FB_PAGE_ID"),
            fb_page_token=opcional("FB_PAGE_TOKEN"),
            threads_token=opcional("THREADS_TOKEN"),
            threads_user_id=opcional("THREADS_USER_ID"),
            max_tentativas=int(opcional("MAX_TENTATIVAS", "3")),
        )
        if publicar:
            cfg.supabase_url = env("SUPABASE_URL").rstrip("/")
            cfg.supabase_key = env("SUPABASE_SERVICE_KEY")
            if "instagram" in redes or ("facebook" in redes and not cfg.fb_page_token):
                cfg.ig_token, cfg.meta_token_origem = meta_token()
            if "facebook" in redes and not cfg.fb_page_id:
                sys.exit("REDES_ATIVAS tem facebook, mas falta FB_PAGE_ID")
            if "threads" in redes and not cfg.threads_token:
                sys.exit("REDES_ATIVAS tem threads, mas falta THREADS_TOKEN")
        return cfg


# ----------------------------------------------------------------- drive ---

CAMPOS_ARQUIVO = ("id, name, mimeType, appProperties, parents, size, modifiedTime, "
                  "imageMediaMetadata(width,height), videoMediaMetadata(width,height,durationMillis)")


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
                fields=f"nextPageToken, files({CAMPOS_ARQUIVO})",
                pageToken=pagina,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            ).execute()
            itens += resp.get("files", [])
            pagina = resp.get("nextPageToken")
            if not pagina:
                return itens

    def pasta(self, pasta_id: str) -> dict:
        return self.svc.files().get(fileId=pasta_id, fields=CAMPOS_ARQUIVO,
                                    supportsAllDrives=True).execute()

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


def marcar(drive, pasta: dict, props: dict, novo_nome: str | None = None) -> None:
    """Marca no Drive e mantém a cópia local da pasta em dia."""
    drive.marcar(pasta, props, novo_nome)
    pasta.setdefault("appProperties", {}).update({k: v for k, v in props.items() if v is not None})
    if novo_nome:
        pasta["name"] = novo_nome


# -------------------------------------------------------------- supabase ---

class Storage:
    def __init__(self, url: str, key: str, bucket: str):
        self.url, self.bucket = url, bucket
        self.headers = {"Authorization": f"Bearer {key}", "apikey": key}

    def subir(self, caminho: str, dados: bytes, tipo: str = "image/jpeg") -> str:
        r = requests.post(
            f"{self.url}/storage/v1/object/{self.bucket}/{caminho}",
            headers={**self.headers, "Content-Type": tipo, "x-upsert": "true"},
            data=dados,
            timeout=300,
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


# ------------------------------------------------------------------ post ---

@dataclass
class Post:
    pasta: dict
    legenda: str = ""
    midias: list[str] = field(default_factory=list)
    alt_text: list[str] = field(default_factory=list)
    ia: bool = False
    publicar_em: datetime | None = None
    tipo: str = "imagem"
    redes_pedidas: list[str] | None = None
    capa: str | None = None
    legenda_threads: str | None = None
    legenda_facebook: str | None = None
    origem: str | None = None
    erro_leitura: str | None = None

    @property
    def imagens(self) -> list[str]:  # nome antigo
        return self.midias

    @classmethod
    def de_json(cls, pasta: dict, dados) -> "Post":
        try:
            if not isinstance(dados, dict):
                raise ValueError("post.json não é um objeto JSON")
            lista = dados.get("midias") or dados.get("imagens")
            if not isinstance(lista, list) or not all(isinstance(n, str) for n in lista):
                raise ValueError("post.json precisa de imagens (ou midias) como lista de nomes")
            if "legenda" not in dados:
                raise ValueError("post.json sem legenda")
            ia = dados.get("ia", False)
            if not isinstance(ia, bool):
                raise ValueError("ia precisa ser true ou false")
            tipo = dados.get("tipo")
            if tipo is None:
                tipo = "reels" if len(lista) == 1 and e_video(lista[0]) else \
                    ("carrossel" if len(lista) > 1 else "imagem")
            elif tipo not in TIPOS:
                raise ValueError(f"tipo {tipo!r} desconhecido (use imagem, carrossel ou reels)")
            redes = dados.get("redes")
            if redes is not None:
                if isinstance(redes, str):
                    redes = [redes]
                if not isinstance(redes, list):
                    raise ValueError("redes precisa ser uma lista, ex. [\"instagram\", \"facebook\"]")
                redes = [str(r).strip().lower() for r in redes]
            return cls(
                pasta=pasta,
                legenda=dados["legenda"],
                midias=list(lista),
                alt_text=list(dados.get("alt_text") or []),
                ia=ia,
                publicar_em=fila.ler_data(dados.get("publicar_em")),
                tipo=tipo,
                redes_pedidas=redes,
                capa=dados.get("capa") or None,
                legenda_threads=dados.get("legenda_threads") or None,
                legenda_facebook=dados.get("legenda_facebook") or None,
                origem=dados.get("origem"),
            )
        except (ValueError, TypeError, KeyError) as e:
            return cls(pasta=pasta, erro_leitura=str(e))

    def esta_na_hora(self, agora: datetime, quando: datetime | None = None) -> bool:
        alvo = quando if quando is not None else self.publicar_em
        return alvo is None or agora >= alvo


def texto_para_rede(post: Post, rede: str) -> str:
    """Legenda de cada rede. Facebook (fotos) e Threads não têm campo de rótulo de IA
    na API, então ganham uma linha de aviso quando ia=true (AVISO_IA_TEXTO)."""
    if rede == "threads":
        texto = post.legenda_threads or post.legenda
    elif rede == "facebook":
        texto = post.legenda_facebook or post.legenda
    else:
        return post.legenda
    aviso = midia.aviso_ia()
    precisa_aviso = post.ia and aviso and not (rede == "facebook" and post.tipo == "reels")
    return f"{texto}\n\n{aviso}" if precisa_aviso else texto


def deve_pular(pasta: dict) -> bool:
    props = pasta.get("appProperties") or {}
    if pasta["name"].startswith(PREFIXO_PUBLICADO) or props.get("pub_status") == "publicado":
        return True
    # pasta da versão antiga (só Instagram) já publicada: não reaproveitar em outras redes
    return props.get("ig_status") == "publicado" and "pub_redes" not in props


def status(pasta: dict, rede: str) -> str | None:
    return (pasta.get("appProperties") or {}).get(f"{PREFIXO[rede]}_status")


def tentativas(pasta: dict, rede: str) -> int:
    try:
        return int((pasta.get("appProperties") or {}).get(f"{PREFIXO[rede]}_tentativas") or 0)
    except ValueError:
        return 0


def rede_pendente(pasta: dict, rede: str, max_tentativas: int) -> bool:
    s = status(pasta, rede)
    # "publicando" = um run anterior caiu no meio; pular evita post duplicado.
    # Confira na rede e apague a appProperty (ou renomeie a pasta) para liberar.
    if s in ("publicado", "publicando"):
        return False
    return not (s == "erro" and tentativas(pasta, rede) >= max_tentativas)


@dataclass
class Item:
    post: Post
    arquivos: dict[str, dict]
    hash_json: str
    redes: list[str] = field(default_factory=list)
    quando: datetime | None = None
    origem_horario: str = "próximo ciclo"
    reservar: bool = False

    @property
    def pasta(self) -> dict:
        return self.post.pasta

    @property
    def props(self) -> dict:
        return self.pasta.get("appProperties") or {}

    @property
    def invalido(self) -> bool:
        """Mesmo post.json que já falhou na validação: não tenta de novo até ser editado."""
        return self.props.get("pub_invalido") == self.hash_json


def redes_do_post(post: Post, ativas: list[str], pasta: dict | None = None) -> list[str]:
    guardadas = ((pasta or {}).get("appProperties") or {}).get("pub_redes")
    if guardadas:
        pedidas = guardadas.split(",")
    else:
        pedidas = post.redes_pedidas or ativas
    return [r for r in REDES_CONHECIDAS if r in pedidas and r in ativas]


def carregar_item(drive, pasta: dict, ativas: list[str]) -> Item | None:
    arquivos = {a["name"]: a for a in drive.listar(pasta["id"])}
    if "post.json" not in arquivos:
        return None
    bruto = drive.baixar(arquivos["post.json"]["id"])
    hash_json = hashlib.sha1(bruto).hexdigest()[:12]
    try:
        dados = json.loads(bruto.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        dados = None
        post = Post(pasta=pasta, erro_leitura=f"post.json não é JSON válido ({e})")
    if dados is not None:
        post = Post.de_json(pasta, dados)
    item = Item(post, arquivos, hash_json)
    item.redes = redes_do_post(post, ativas, pasta)
    return item


def coletar(drive, cfg: Config) -> list[Item]:
    itens = []
    for raiz in cfg.aprovados_ids:
        for pasta in drive.listar(raiz, so_pastas=True):
            if deve_pular(pasta):
                continue
            item = carregar_item(drive, pasta, cfg.redes_ativas)
            if item is None:
                print(f"- {pasta['name']}: sem post.json, pulando")
                continue
            itens.append(item)
    return itens


def planejar(itens: list[Item], grade: fila.Grade | None, agora: datetime) -> None:
    """Define quando cada item sai. Vagas da fila nunca se repetem."""
    sem_horario = []
    for it in itens:
        if it.post.erro_leitura or it.invalido:
            continue
        if it.post.publicar_em is not None:
            it.quando, it.origem_horario = it.post.publicar_em, "agendado"
        else:
            sem_horario.append(it)
    if grade is None:
        return
    ocupadas = [it.quando for it in itens if it.quando is not None]
    novos = []
    for it in sem_horario:
        vaga = it.props.get("fila_vaga")
        if vaga and it.props.get("fila_grade") == grade.assinatura:
            it.quando, it.origem_horario = fila.ler_data(vaga), "fila"
            ocupadas.append(it.quando)
        elif not any(status(it.pasta, r) for r in it.redes):
            novos.append(it)   # já começou a sair em alguma rede: não toma vaga nova
    novos.sort(key=lambda it: it.pasta["name"])   # AAAA-MM-DD-slug: o mais antigo primeiro
    distribuidas = fila.distribuir([it.pasta["id"] for it in novos], ocupadas, grade, agora)
    for it in novos:
        it.quando, it.origem_horario, it.reservar = distribuidas[it.pasta["id"]], "fila", True


def medidas_sem_baixar(item: Item) -> dict[str, Midia]:
    infos = {}
    for nome in item.post.midias + ([item.post.capa] if item.post.capa else []):
        arq = item.arquivos.get(nome)
        if arq is None:
            continue
        infos[nome] = midia.info_de_drive(arq) or Midia(nome, "video" if e_video(nome) else "imagem")
    return infos


def situacao(item: Item, cfg: Config, agora: datetime) -> str:
    if item.post.erro_leitura:
        return f"inválido: {item.post.erro_leitura}"
    if item.invalido:
        return f"inválido: {item.props.get('pub_erro', 'veja o último run')}"
    feitas = [r for r in item.redes if status(item.pasta, r) == "publicado"]
    paradas = [r for r in item.redes if status(item.pasta, r) == "erro"]
    partes = []
    if paradas:
        partes.append("erro em " + ", ".join(
            f"{relatorio.ROTULO_REDE[r]} ({tentativas(item.pasta, r)}/{cfg.max_tentativas})"
            for r in paradas))
    if feitas:
        partes.append("já saiu em " + ", ".join(relatorio.ROTULO_REDE[r] for r in feitas))
    res = midia.validar(item.post, medidas_sem_baixar(item), item.redes, cfg.redes_ativas)
    if not res.ok:
        partes.append(f"vai falhar: {res.erros[0]}")
    if not partes:
        partes.append("sai agora" if item.post.esta_na_hora(agora, item.quando) else "aguardando")
    return "; ".join(partes)


def linhas_agenda(itens: list[Item], cfg: Config, agora: datetime) -> list[relatorio.LinhaAgenda]:
    linhas = []
    for it in itens:
        origem = it.origem_horario
        if origem == "fila" and it.reservar:
            origem = "fila, prevista"
        linhas.append(relatorio.LinhaAgenda(it.pasta["name"], it.post.tipo, it.redes, it.quando,
                                            origem, situacao(it, cfg, agora)))
    return linhas


# ------------------------------------------------------------ publicação ---

class Clientes:
    """Cria o cliente de cada rede só quando precisa (e uma vez por rodada)."""

    def __init__(self, cfg: Config):
        self.cfg, self.cache = cfg, {}

    def __call__(self, rede: str):
        if rede not in self.cache:
            c = self.cfg
            if rede == "instagram":
                print(f"instagram: usando {c.meta_token_origem or 'META_ACCESS_TOKEN'}")
                self.cache[rede] = Instagram(c.ig_token, c.ig_user_id)
            elif rede == "facebook":
                fb = Facebook(c.fb_page_id, c.fb_page_token, c.ig_token)
                if fb.origem_token == "FB_PAGE_TOKEN":
                    print("facebook: usando FB_PAGE_TOKEN (tem prioridade sobre META_ACCESS_TOKEN)")
                else:
                    print(f"facebook: usando {fb.origem_token} com {c.meta_token_origem or 'META_ACCESS_TOKEN'}")
                self.cache[rede] = fb
            else:
                self.cache[rede] = Threads(c.threads_token, c.threads_user_id)
        return self.cache[rede]


def baixar_midias(item: Item, drive) -> tuple[dict[str, Midia], dict[str, bytes]]:
    """Baixa e mede. Não sobe nada (isso só depois da validação)."""
    dados, infos = {}, {}
    for nome in item.post.midias + ([item.post.capa] if item.post.capa else []):
        if nome in item.arquivos and nome not in dados:
            dados[nome] = drive.baixar(item.arquivos[nome]["id"])
            infos[nome] = midia.info_de_bytes(nome, dados[nome])
    return infos, dados


def subir_midias(item: Item, dados: dict[str, bytes], storage, enviados: list[str]):
    post, slug = item.post, item.pasta["name"]
    itens = []
    for i, nome in enumerate(post.midias):
        if e_video(nome):
            ext = os.path.splitext(nome)[1].lower()
            caminho = f"{slug}/{i + 1:02d}{ext}"
            url = storage.subir(caminho, dados[nome], midia.tipo_conteudo(nome))
            itens.append({"url": url, "video": True, "alt": None})
        else:
            jpeg, _ = para_jpeg(dados[nome], checar_proporcao=post.tipo != "reels")
            caminho = f"{slug}/{i + 1:02d}.jpg"
            url = storage.subir(caminho, jpeg)
            alt = post.alt_text[i] if i < len(post.alt_text) else None
            itens.append({"url": url, "video": False, "alt": alt})
        enviados.append(caminho)
    capa_url = None
    if post.tipo == "reels" and post.capa:
        jpeg, _ = para_jpeg(dados[post.capa], checar_proporcao=False)
        caminho = f"{slug}/capa.jpg"
        capa_url = storage.subir(caminho, jpeg)
        enviados.append(caminho)
    return itens, capa_url


def finalizar(drive, item: Item, cfg: Config) -> None:
    nome = item.pasta["name"]
    marcar(drive, item.pasta, {"pub_status": "publicado"},
           novo_nome=nome if nome.startswith(PREFIXO_PUBLICADO) else PREFIXO_PUBLICADO + nome)
    if cfg.publicados_id:
        try:
            drive.mover(item.pasta, cfg.publicados_id)
        except Exception as e:  # mover é opcional; a marca já evita repost
            print(f"  aviso: não consegui mover para Publicados ({e})")


def publicar_item(item: Item, drive, storage, clientes, cfg: Config, agora: datetime,
                  eventos: list[relatorio.Evento]) -> int:
    """Publica um item nas redes pendentes. Devolve o número de falhas."""
    post, nome = item.post, item.pasta["name"]
    pendentes = [r for r in item.redes if rede_pendente(item.pasta, r, cfg.max_tentativas)]

    def falha_validacao(msg: str) -> int:
        print(f"✘ {nome}: {msg}")
        marcar(drive, item.pasta, {"pub_status": "invalido", "pub_invalido": item.hash_json,
                                   "pub_erro": msg[:90]})
        eventos.append(relatorio.Evento(nome, "validação", False, msg, quando=agora_utc()))
        return 1

    if post.erro_leitura:
        return falha_validacao(post.erro_leitura)

    infos, dados = baixar_midias(item, drive)
    res = midia.validar(post, infos, item.redes, cfg.redes_ativas, agora)
    for aviso in res.avisos:
        print(f"  aviso: {aviso}")
    if not res.ok:
        return falha_validacao("; ".join(res.erros))

    falhas, enviados = 0, []
    try:
        try:
            itens, capa_url = subir_midias(item, dados, storage, enviados)
        except Exception as e:
            print(f"✘ {nome}: não consegui preparar as mídias ({e})")
            eventos.append(relatorio.Evento(nome, "mídias", False, str(e), quando=agora_utc()))
            return 1
        for rede in pendentes:
            pref = PREFIXO[rede]
            # outra rodada (Cloud Run e botão do GitHub, por exemplo) pode ter começado este post
            # depois que a lista foi lida: relê a marca no Drive antes de travar
            if not rede_pendente(drive.pasta(item.pasta["id"]), rede, cfg.max_tentativas):
                print(f"- {nome}: {rede} já está com outra rodada, pulando")
                continue
            # trava: marca antes de publicar para um 2o run não duplicar o post
            marcar(drive, item.pasta, {f"{pref}_status": "publicando", "pub_redes": ",".join(item.redes)})
            try:
                media_id, link = clientes(rede).publicar_post(post.tipo, itens, texto_para_rede(post, rede),
                                                              post.ia, capa_url)
                marcar(drive, item.pasta, {f"{pref}_status": "publicado", CHAVE_ID[rede]: media_id,
                                           f"{pref}_erro": None})
                eventos.append(relatorio.Evento(nome, rede, True, link, quando=agora_utc()))
                print(f"✔ {nome}: {rede} {link}")
            except Exception as e:
                falhas += 1
                n = tentativas(item.pasta, rede) + 1
                print(f"✘ {nome}: {rede} falhou (tentativa {n}/{cfg.max_tentativas}): {e}")
                eventos.append(relatorio.Evento(nome, rede, False, str(e), quando=agora_utc()))
                try:
                    marcar(drive, item.pasta, {f"{pref}_status": "erro", f"{pref}_tentativas": str(n),
                                               f"{pref}_erro": str(e)[:80]})
                except Exception:
                    pass
    finally:
        storage.apagar(enviados)

    if item.redes and all(status(item.pasta, r) == "publicado" for r in item.redes):
        finalizar(drive, item, cfg)
    return falhas


# --------------------------------------------------------------- avisos ---

def avisar_publicacoes(eventos: list[relatorio.Evento]) -> None:
    """Um e-mail por post (pasta) que publicou ou falhou nesta rodada."""
    if not aviso_email.configurado():
        print(f"  aviso: {aviso_email.nao_configurado()}")   # uma vez por rodada, só nomes
        return
    por_pasta: dict[str, list[relatorio.Evento]] = {}
    for e in eventos:
        por_pasta.setdefault(e.pasta, []).append(e)
    for pasta, evs in por_pasta.items():
        aviso_email.avisar(*aviso_email.email_publicacao(pasta, evs))


def vagas_vazias(itens: list[Item], grade: fila.Grade, agora: datetime) -> list[datetime]:
    """Vagas da grade de amanhã (dia seguinte em Brasília) sem post previsto.

    Rode depois de planejar(): conta o que tem a vaga reservada, o que vai ganhar a
    vaga na fila e o publicar_em marcado no mesmo minuto.
    """
    amanha = agora.astimezone(fila.TZ).date() + timedelta(days=1)
    vagas = [datetime.combine(amanha, hora, tzinfo=fila.TZ)
             for dia, hora in grade.vagas if dia == amanha.weekday()]
    tomadas = {fila._chave(it.quando) for it in itens
               if it.quando is not None and not it.invalido and not it.post.erro_leitura}
    return [v for v in vagas if fila._chave(v) not in tomadas]


def cmd_vespera(cfg: Config, itens: list[Item], agora: datetime) -> int:
    if cfg.grade is None:
        print("GRADE_HORARIOS vazia: não há vagas para conferir.")
        return 0
    vazias = vagas_vazias(itens, cfg.grade, agora)
    if not vazias:
        texto = "## Véspera\n\nTodas as vagas de amanhã têm post (ou não há vaga amanhã).\n"
    else:
        assunto, corpo = aviso_email.email_vagas_vazias(vazias)
        texto = "## Véspera\n\n" + corpo
        if aviso_email.configurado():
            aviso_email.avisar(assunto, corpo)
        else:
            print(f"  aviso: {aviso_email.nao_configurado()}")
    print(texto)
    relatorio.escrever_summary(texto)
    return 0


ATRASO_TOLERADO = timedelta(minutes=45)      # um ciclo de 30 min + o tempo de um vídeo
SEM_RESERVA_TOLERADO = timedelta(hours=12)   # maior que a pausa da noite (21h30 às 8h)


def atrasados(itens: list[Item], cfg: Config, agora: datetime) -> list[str]:
    """Posts que já deviam ter saído, ou que nenhuma rodada pôs na fila. Rode depois de planejar()."""
    linhas = []
    for it in itens:
        if it.post.erro_leitura or it.invalido:
            continue   # o publicador já avisou por e-mail
        if it.reservar:
            # sem reserva, planejar() sempre dá uma vaga futura: o atraso só aparece pela idade
            mudou = fila.ler_data(it.arquivos.get("post.json", {}).get("modifiedTime"))
            if mudou and agora - mudou > SEM_RESERVA_TOLERADO:
                linhas.append(f"{it.pasta['name']}: aprovado e sem vaga reservada há mais de 12 h")
            continue
        if it.quando is None or agora - it.quando <= ATRASO_TOLERADO:
            continue
        faltam = [r for r in it.redes if status(it.pasta, r) == "publicando"
                  or rede_pendente(it.pasta, r, cfg.max_tentativas)]
        if faltam:
            linhas.append(f"{it.pasta['name']}: devia ter saído {fila.formatar(it.quando)}, falta "
                          + ", ".join(relatorio.ROTULO_REDE[r] for r in faltam))
    return linhas


def cmd_vigia(cfg: Config, itens: list[Item], agora: datetime) -> int:
    linhas = atrasados(itens, cfg, agora)
    if not linhas:
        texto = "## Vigia\n\nNenhum post atrasado.\n"
    else:
        corpo = ("Estes posts passaram da hora:\n\n" + "\n".join(f"- {l}" for l in linhas)
                 + "\n\nConfira o Google Cloud: python3 deploy/gcp.py estado\n"
                 "Para publicar já: python3 deploy/gcp.py testar publicar\n")
        texto = "## Vigia\n\n" + corpo
        aviso_email.avisar(f"⚠ Post atrasado: {len(linhas)}", corpo)
    print(texto)
    relatorio.escrever_summary(texto)
    return 0


# ------------------------------------------------------------- comandos ---

def cmd_validar(alvo: str) -> int:
    ativas = ler_redes_ativas(opcional("REDES_ATIVAS"))
    if os.path.isdir(alvo):
        pasta = {"id": "local", "name": os.path.basename(os.path.abspath(alvo))}
        nomes = os.listdir(alvo)
        if "post.json" not in nomes:
            print("ERRO: a pasta não tem post.json")
            return 1
        with open(os.path.join(alvo, "post.json"), "rb") as f:
            bruto = f.read()
        ler = lambda n: open(os.path.join(alvo, n), "rb").read()  # noqa: E731
    else:
        drive = Drive(json.loads(env("GDRIVE_SA_JSON")))
        pasta = drive.pasta(alvo)
        arquivos = {a["name"]: a for a in drive.listar(alvo)}
        nomes = list(arquivos)
        if "post.json" not in arquivos:
            print("ERRO: a pasta não tem post.json")
            return 1
        bruto = drive.baixar(arquivos["post.json"]["id"])
        ler = lambda n: drive.baixar(arquivos[n]["id"])  # noqa: E731
    try:
        post = Post.de_json(pasta, json.loads(bruto.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        post = Post(pasta=pasta, erro_leitura=f"post.json não é JSON válido ({e})")
    infos = {}
    for n in post.midias + ([post.capa] if post.capa else []):
        if n in nomes and n not in infos:
            infos[n] = midia.info_de_bytes(n, ler(n))
    redes = redes_do_post(post, ativas)
    res = midia.validar(post, infos, redes, ativas, datetime.now(timezone.utc))
    print(f"{pasta['name']} ({post.tipo}; redes: {', '.join(redes) or 'nenhuma'})")
    print(res.texto())
    relatorio.escrever_summary(f"## Validação de {pasta['name']}\n\n```\n{res.texto()}\n```\n")
    return 0 if res.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    grupo = parser.add_mutually_exclusive_group()
    grupo.add_argument("--dry-run", action="store_true")
    grupo.add_argument("--agenda", action="store_true")
    grupo.add_argument("--validar", metavar="ALVO")
    grupo.add_argument("--vespera", action="store_true")
    grupo.add_argument("--vigia", action="store_true")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    if args.validar:
        return cmd_validar(args.validar)

    publicar_de_verdade = not (args.dry_run or args.agenda or args.vespera or args.vigia)
    cfg = Config.do_ambiente(publicar=publicar_de_verdade)
    drive = Drive(cfg.sa_info)
    agora = datetime.now(timezone.utc)
    itens = coletar(drive, cfg)
    planejar(itens, cfg.grade, agora)

    if args.vespera:
        return cmd_vespera(cfg, itens, agora)
    if args.vigia:
        return cmd_vigia(cfg, itens, agora)

    if args.agenda:
        texto = relatorio.markdown_agenda(linhas_agenda(itens, cfg, agora))
        print(texto)
        relatorio.escrever_summary(texto)
        return 0

    eventos: list[relatorio.Evento] = []
    falhas = 0
    storage = Storage(cfg.supabase_url, cfg.supabase_key, cfg.bucket) if publicar_de_verdade else None
    clientes = Clientes(cfg)

    for item in sorted(itens, key=lambda it: (it.quando is not None,
                                              it.quando.timestamp() if it.quando else 0)):
        nome = item.pasta["name"]
        if item.invalido:
            continue   # já avisado; volta a ser tentado quando o post.json mudar
        if publicar_de_verdade and item.reservar:
            marcar(drive, item.pasta, {"fila_vaga": item.quando.isoformat(),
                                       "fila_grade": cfg.grade.assinatura})
            print(f"- {nome}: entrou na fila para {fila.formatar(item.quando)}")
        pendentes = [r for r in item.redes if rede_pendente(item.pasta, r, cfg.max_tentativas)]
        if not item.post.erro_leitura and not pendentes:
            if item.redes and all(status(item.pasta, r) == "publicado" for r in item.redes):
                if publicar_de_verdade:
                    finalizar(drive, item, cfg)
            else:
                print(f"- {nome}: parado ({situacao(item, cfg, agora)})")
            continue
        if not item.post.esta_na_hora(agora, item.quando):
            print(f"- {nome}: sai {fila.formatar(item.quando)} ({item.origem_horario})")
            continue
        if not publicar_de_verdade:
            res = midia.validar(item.post, medidas_sem_baixar(item), item.redes, cfg.redes_ativas, agora)
            alvo = ", ".join(pendentes)
            print(f"- {nome}: publicaria {item.post.tipo} com {len(item.post.midias)} item(ns) em {alvo}")
            if res.erros or res.avisos:
                print("  " + res.texto().replace("\n", "\n  "))
            continue
        try:
            falhas += publicar_item(item, drive, storage, clientes, cfg, agora, eventos)
        except Exception as e:  # rede caiu, Drive falhou...: não derruba os outros posts
            falhas += 1
            print(f"✘ {nome}: {e}")
            eventos.append(relatorio.Evento(nome, "geral", False, str(e), quando=agora_utc()))

    if not eventos and not args.dry_run:
        print("Nada para publicar.")
    if publicar_de_verdade:
        resumo = relatorio.markdown_resultado(eventos)
        agenda = relatorio.markdown_agenda(linhas_agenda(
            [it for it in itens if not deve_pular(it.pasta)], cfg, agora))
        relatorio.escrever_summary(resumo + "\n" + agenda)
        if eventos:
            try:
                motivo = relatorio.avisar_por_issue(resumo)
                if motivo and motivo != "desligado":
                    print(f"  aviso: não comentei na issue ({motivo})")
            except Exception as e:
                print(f"  aviso: não consegui comentar na issue ({e})")
            avisar_publicacoes(eventos)
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
