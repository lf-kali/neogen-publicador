"""
Horários da NeoGen: fuso, leitura de datas e a fila por horários fixos.

Tudo que é horário passa por aqui para nunca comparar data com fuso e sem fuso.
Horário sem fuso (ex. "2026-12-15T18:00") é lido como hora de Brasília.

Grade de horários (variável GRADE_HORARIOS), exemplo:
    "ter 18:00, qui 18:00, sab 10:00"
    "ter/qui 18:00; sab 10:30"
Dias: seg ter qua qui sex sab dom (com ou sem acento).
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Sao_Paulo")
DIAS = {"seg": 0, "ter": 1, "qua": 2, "qui": 3, "sex": 4, "sab": 5, "dom": 6}
NOMES_DIA = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
# o Cloud Scheduler (deploy/gcp.py, "0,30 8-21 * * *") roda das 8h às 21h30 de Brasília
CICLO_INICIO, CICLO_FIM = time(8, 0), time(21, 30)


def ler_data(valor) -> datetime | None:
    """ISO 8601 com ou sem fuso. Sem fuso = America/Sao_Paulo. Devolve sempre aware."""
    if valor in (None, ""):
        return None
    if isinstance(valor, datetime):
        dt = valor
    else:
        texto = str(valor).strip()
        if texto.endswith("Z"):
            texto = texto[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(texto)
        except ValueError:
            raise ValueError(f"publicar_em inválido: {valor!r} (use 2026-12-15T18:00:00-03:00)") from None
        if isinstance(dt, date) and not isinstance(dt, datetime):  # pragma: no cover
            raise ValueError(f"publicar_em sem hora: {valor!r}")
    if dt.tzinfo is None or dt.utcoffset() is None:
        dt = dt.replace(tzinfo=TZ)
    return dt


def no_ciclo(dt: datetime) -> bool:
    """True se o horário cai dentro da janela do cron (8h às 21h30 de Brasília)."""
    hora = dt.astimezone(TZ).time()
    return CICLO_INICIO <= hora <= CICLO_FIM


def formatar(dt: datetime | None) -> str:
    if dt is None:
        return "próximo ciclo"
    local = dt.astimezone(TZ)
    return f"{NOMES_DIA[local.weekday()]} {local:%d/%m %H:%M}"


def _sem_acento(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn")


@dataclass(frozen=True)
class Grade:
    vagas: tuple[tuple[int, time], ...]   # (dia da semana, hora), ordenado
    texto: str

    @property
    def assinatura(self) -> str:
        """Muda quando a grade muda: vagas reservadas numa grade antiga são refeitas."""
        base = ",".join(f"{d}@{h:%H:%M}" for d, h in self.vagas)
        return hashlib.sha1(base.encode()).hexdigest()[:8]

    def proximas(self, depois_de: datetime):
        """Gera as vagas (aware, em Brasília) estritamente depois de `depois_de`, em ordem."""
        inicio = depois_de.astimezone(TZ)
        dia = inicio.date()
        while True:
            for semana_dia, hora in self.vagas:
                if semana_dia != dia.weekday():
                    continue
                vaga = datetime.combine(dia, hora, tzinfo=TZ)
                if vaga > inicio:
                    yield vaga
            dia += timedelta(days=1)


def ler_grade(texto: str | None) -> Grade | None:
    if not texto or not texto.strip():
        return None
    vagas = set()
    for item in re.split(r"[,;\n]", texto):
        item = item.strip()
        if not item:
            continue
        m = re.fullmatch(r"([^\d\s]+)\s+(\d{1,2})[:h](\d{2})", _sem_acento(item.lower()))
        if not m:
            raise ValueError(f"GRADE_HORARIOS: não entendi {item!r} (use 'ter 18:00')")
        dias, hh, mm = m.group(1).split("/"), int(m.group(2)), int(m.group(3))
        for d in dias:
            d = d.strip()[:3]
            if d not in DIAS:
                raise ValueError(f"GRADE_HORARIOS: dia {d!r} desconhecido em {item!r}")
            vagas.add((DIAS[d], time(hh, mm)))
    if not vagas:
        return None
    return Grade(tuple(sorted(vagas)), texto)


def _chave(dt: datetime) -> int:
    """Compara vagas pelo minuto, independente do fuso em que foram escritas."""
    return int(dt.timestamp()) // 60


def distribuir(pendentes: list[str], ocupadas: list[datetime], grade: Grade,
               agora: datetime) -> dict[str, datetime]:
    """Dá a cada post pendente (na ordem recebida) a próxima vaga livre depois de agora.

    `ocupadas` são horários já tomados (publicar_em explícito ou vagas já reservadas):
    nenhuma vaga é dada duas vezes.
    """
    tomadas = {_chave(o) for o in ocupadas}
    resultado: dict[str, datetime] = {}
    gerador = grade.proximas(agora)
    for chave_post in pendentes:
        for vaga in gerador:
            if _chave(vaga) not in tomadas:
                tomadas.add(_chave(vaga))
                resultado[chave_post] = vaga
                break
    return resultado
