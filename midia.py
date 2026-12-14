"""
Mídia e validação dos posts da NeoGen.

- para_jpeg: converte PNG/JPEG em JPEG RGB (o Instagram só aceita JPEG).
- info_de_bytes / info_de_drive: medidas de cada arquivo (largura, altura, duração, tamanho).
- validar: confere o post.json e as mídias antes de publicar ou de aprovar.

Regras de vídeo (Instagram, doc IG User Media): Reels de 3 s a 15 min, MP4/MOV,
H.264/HEVC, até 300 MB, 9:16 recomendado. Reels no Facebook: 3 a 90 s, 9:16.
O bucket do Supabase no plano grátis aceita até 50 MB por arquivo (VIDEO_MAX_MB).
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

from PIL import Image

IMAGEM_EXT = (".png", ".jpg", ".jpeg")
VIDEO_EXT = (".mp4", ".mov")
LEGENDA_MAX = 2200
THREADS_MAX = 500
CARROSSEL_MAX = 10
ALT_MAX = 1000
PROP_MIN, PROP_MAX = 0.8, 1.91          # feed: de 4:5 a 1.91:1
REELS_MIN_S, REELS_MAX_S = 3, 15 * 60
FB_REELS_MAX_S = 90
CARROSSEL_VIDEO_MAX_S = 60
REDES_CONHECIDAS = ("instagram", "facebook", "threads")
TIPOS = ("imagem", "carrossel", "reels")

RE_HASHTAG = re.compile(r"(?<![\w&])#\w+", re.UNICODE)
RE_LINK = re.compile(r"(https?://|www\.|wa\.me/|\b[\w-]+\.(com|com\.br|net|org|br|me|app|link)\b)", re.I)


def hashtags_max() -> int:
    return int(os.environ.get("HASHTAGS_MAX", "5") or 5)


def video_max_mb() -> int:
    return int(os.environ.get("VIDEO_MAX_MB", "50") or 50)


def e_video(nome: str) -> bool:
    return nome.lower().endswith(VIDEO_EXT)


def e_imagem(nome: str) -> bool:
    return nome.lower().endswith(IMAGEM_EXT)


def tipo_conteudo(nome: str) -> str:
    n = nome.lower()
    if n.endswith(".mov"):
        return "video/quicktime"
    if n.endswith(".mp4"):
        return "video/mp4"
    return "image/jpeg"


# ------------------------------------------------------------ conversão ---

def para_jpeg(dados: bytes, checar_proporcao: bool = True) -> tuple[bytes, float]:
    """Converte PNG/JPEG em JPEG RGB. Devolve bytes e proporção (largura/altura)."""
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
    if checar_proporcao and not PROP_MIN - 0.01 <= proporcao <= PROP_MAX + 0.01:
        raise ValueError(f"proporção {img.width}x{img.height} fora do intervalo 4:5 a 1.91:1")
    saida = io.BytesIO()
    img.save(saida, "JPEG", quality=92)
    return saida.getvalue(), proporcao


# ---------------------------------------------------------------- medidas ---

@dataclass
class Midia:
    nome: str
    tipo: str                    # "imagem" ou "video"
    largura: int | None = None
    altura: int | None = None
    duracao: float | None = None  # segundos (vídeo)
    tamanho: int | None = None    # bytes
    codec: str | None = None

    @property
    def proporcao(self) -> float | None:
        if self.largura and self.altura:
            return self.largura / self.altura
        return None


def sondar_video(dados: bytes, nome: str) -> dict:
    """Lê largura, altura, duração e codec com ffprobe. {} se ffprobe não existir."""
    if not shutil.which("ffprobe"):
        return {}
    sufixo = os.path.splitext(nome)[1] or ".mp4"
    with tempfile.NamedTemporaryFile(suffix=sufixo) as tmp:
        tmp.write(dados)
        tmp.flush()
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,codec_name:format=duration",
             "-of", "json", tmp.name],
            capture_output=True, text=True, timeout=60,
        )
    if r.returncode != 0:
        raise ValueError(f"{nome}: não consegui ler o vídeo ({r.stderr.strip()[:120]})")
    info = json.loads(r.stdout or "{}")
    stream = (info.get("streams") or [{}])[0]
    duracao = (info.get("format") or {}).get("duration")
    return {"largura": stream.get("width"), "altura": stream.get("height"),
            "codec": stream.get("codec_name"),
            "duracao": float(duracao) if duracao else None}


def info_de_bytes(nome: str, dados: bytes) -> Midia:
    if e_video(nome):
        return Midia(nome, "video", tamanho=len(dados), **sondar_video(dados, nome))
    img = Image.open(io.BytesIO(dados))
    largura, altura = img.size
    if largura > 1440:  # mesma conta do para_jpeg
        largura, altura = 1440, round(altura * 1440 / largura)
    return Midia(nome, "imagem", largura, altura, tamanho=len(dados))


def info_de_drive(arquivo: dict) -> Midia | None:
    """Medidas a partir dos metadados do Drive, sem baixar. None se faltar algo."""
    nome = arquivo["name"]
    tamanho = int(arquivo["size"]) if arquivo.get("size") else None
    if e_video(nome):
        meta = arquivo.get("videoMediaMetadata") or {}
        if not meta.get("durationMillis"):
            return None
        return Midia(nome, "video", meta.get("width"), meta.get("height"),
                     int(meta["durationMillis"]) / 1000, tamanho)
    meta = arquivo.get("imageMediaMetadata") or {}
    if not meta.get("width"):
        return None
    return Midia(nome, "imagem", meta["width"], meta["height"], tamanho=tamanho)


# -------------------------------------------------------------- validação ---

@dataclass
class Resultado:
    erros: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.erros

    def texto(self) -> str:
        linhas = [f"ERRO: {e}" for e in self.erros] + [f"aviso: {a}" for a in self.avisos]
        return "\n".join(linhas) or "OK"


def contar_hashtags(texto: str) -> int:
    return len(RE_HASHTAG.findall(texto or ""))


def validar(post, midias: dict[str, Midia], redes: list[str], ativas: list[str],
            agora=None) -> Resultado:
    """Confere o post. `post` é publicar.Post; `midias` tem as medidas de cada arquivo
    da pasta que o post usa; `redes` são as redes onde ele vai sair."""
    from fila import no_ciclo  # evita import circular nos testes

    r = Resultado()
    E, A = r.erros.append, r.avisos.append

    if post.erro_leitura:
        E(post.erro_leitura)
        return r
    if not isinstance(post.legenda, str) or not post.legenda.strip():
        E("post.json sem legenda")
    if not post.midias:
        E("post.json sem imagens ou vídeo")
        return r
    for rede in post.redes_pedidas or []:
        if rede not in REDES_CONHECIDAS:
            E(f"rede desconhecida em redes: {rede!r} (use instagram, facebook, threads)")
        elif rede not in ativas:
            A(f"{rede} está desligada em REDES_ATIVAS: o post não vai sair lá")

    faltando = [n for n in post.midias + ([post.capa] if post.capa else []) if n not in midias]
    for n in faltando:
        E(f"{n} está no post.json mas não está na pasta")
    for n in post.midias:
        if not (e_imagem(n) or e_video(n)):
            E(f"{n}: formato não aceito (use PNG, JPG, MP4 ou MOV)")
    if r.erros:
        return r

    itens = [midias[n] for n in post.midias]
    videos = [m for m in itens if m.tipo == "video"]
    limite_mb = video_max_mb()

    for m in videos:
        if m.tamanho and m.tamanho > limite_mb * 1024 * 1024:
            E(f"{m.nome}: {m.tamanho / 1048576:.0f} MB (máx. {limite_mb} MB no bucket)")
        if m.duracao is None:
            A(f"{m.nome}: não consegui medir a duração")
        if m.codec and m.codec not in ("h264", "hevc"):
            A(f"{m.nome}: codec {m.codec}; o Instagram pede H.264 ou HEVC")

    if post.tipo == "reels":
        if len(itens) != 1 or not videos:
            E("Reels precisa de exatamente um vídeo em imagens/midias")
        else:
            v = videos[0]
            if v.duracao is not None and not REELS_MIN_S <= v.duracao <= REELS_MAX_S:
                E(f"{v.nome}: {v.duracao:.0f} s; Reels vai de 3 s a 15 min")
            if "facebook" in redes and v.duracao and v.duracao > FB_REELS_MAX_S:
                E(f"{v.nome}: {v.duracao:.0f} s; Reels no Facebook vai até 90 s "
                  "(tira facebook de redes ou encurta)")
            if v.proporcao and abs(v.proporcao - 9 / 16) > 0.02:
                A(f"{v.nome}: {v.largura}x{v.altura}; o recomendado para Reels é 9:16")
        if post.capa and not e_imagem(post.capa):
            E(f"capa {post.capa}: precisa ser PNG ou JPG")
    else:
        if post.capa:
            A("capa só vale para Reels; vai ser ignorada")
        if len(itens) > CARROSSEL_MAX:
            E(f"carrossel com {len(itens)} itens (máx. {CARROSSEL_MAX})")
        if post.tipo == "imagem" and videos:
            E("um vídeo sozinho sai como Reels: tira o campo tipo ou use tipo \"reels\"")
        for m in itens:
            p = m.proporcao
            if m.tipo == "imagem" and p and not PROP_MIN - 0.01 <= p <= PROP_MAX + 0.01:
                E(f"{m.nome}: {m.largura}x{m.altura} fora do feed (de 4:5 a 1.91:1); "
                  "o 9:16 do status não serve")
            if m.tipo == "video" and m.duracao is not None:
                if m.duracao < REELS_MIN_S:
                    E(f"{m.nome}: {m.duracao:.1f} s; vídeo precisa de pelo menos 3 s")
                elif m.duracao > CARROSSEL_VIDEO_MAX_S:
                    A(f"{m.nome}: {m.duracao:.0f} s; vídeo de carrossel acima de 60 s pode ser recusado")
        props = [m.proporcao for m in itens if m.proporcao]
        if len(props) > 1 and any(abs(p - props[0]) > 0.02 for p in props[1:]):
            A("os itens do carrossel têm proporções diferentes; o Instagram corta pela 1a")
        if "facebook" in redes and len(itens) > 1 and videos:
            E("carrossel com vídeo não sai no Facebook por aqui (tira facebook de redes)")

    legenda = post.legenda or ""
    if len(legenda) > LEGENDA_MAX:
        E(f"legenda com {len(legenda)} caracteres (máx. {LEGENDA_MAX})")
    n_tags, maximo = contar_hashtags(legenda), hashtags_max()
    if n_tags > maximo:
        E(f"legenda com {n_tags} hashtags (máx. {maximo})")
    if RE_LINK.search(legenda):
        A("a legenda tem link: no Instagram ele não fica clicável (use 'link na bio')")
    if "threads" in redes:
        texto_th = post.legenda_threads or legenda
        if post.ia and aviso_ia():
            texto_th = f"{texto_th}\n\n{aviso_ia()}"
        if len(texto_th) > THREADS_MAX:
            E(f"texto do Threads com {len(texto_th)} caracteres (máx. {THREADS_MAX}): "
              "escreva legenda_threads")

    if len(post.alt_text) > len([m for m in itens if m.tipo == "imagem"]):
        A("alt_text tem mais itens que imagens (vídeo não leva alt_text)")
    for i, alt in enumerate(post.alt_text):
        if alt and len(alt) > ALT_MAX:
            E(f"alt_text {i + 1} com {len(alt)} caracteres (máx. {ALT_MAX})")

    if post.publicar_em is not None:
        if not no_ciclo(post.publicar_em):
            A("publicar_em fora das 8h às 21h30: sai no primeiro ciclo depois disso")
        if agora is not None and post.publicar_em < agora:
            A("publicar_em já passou: sai no próximo ciclo")
    return r


def aviso_ia() -> str:
    """Linha que vai no Facebook e no Threads quando ia=true. AVISO_IA_TEXTO=nenhum desliga."""
    texto = os.environ.get("AVISO_IA_TEXTO", "").strip()
    if texto.lower() in ("nenhum", "nao", "não", "off"):
        return ""
    return texto or "Imagem criada com IA."
