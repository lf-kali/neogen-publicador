"""
Aviso de resultado e agenda.

- Sempre: escreve o resumo no "job summary" do GitHub Actions (aba do run).
- Falha: o script sai com código 1 e o GitHub manda o e-mail de falha do workflow.
- Opcional (AVISO_ISSUE=sim): comenta numa issue "Avisos do publicador" do próprio
  repositório. O GitHub manda e-mail de cada comentário para quem acompanha o repo.
  Usa o GITHUB_TOKEN do próprio Actions: nenhuma conta nova.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import requests

from fila import formatar

ROTULO_REDE = {"instagram": "Instagram", "facebook": "Facebook", "threads": "Threads"}


@dataclass
class Evento:
    pasta: str
    rede: str
    ok: bool
    detalhe: str   # link ou mensagem de erro
    quando: object = None   # datetime (aware) em que publicou ou falhou


@dataclass
class LinhaAgenda:
    pasta: str
    tipo: str
    redes: list[str]
    quando: object          # datetime | None
    origem_horario: str     # "agendado", "fila", "fila (prevista)", "próximo ciclo"
    situacao: str


def _celula(texto: str) -> str:
    return str(texto).replace("|", "/").replace("\n", " ")


def markdown_resultado(eventos: list[Evento]) -> str:
    if not eventos:
        return "## Resultado\n\nNada publicado nesta rodada.\n"
    ok = sum(e.ok for e in eventos)
    linhas = [f"## Resultado: {ok} publicado(s), {len(eventos) - ok} falha(s)", "",
              "| Pasta | Rede | Resultado |", "|---|---|---|"]
    for e in eventos:
        res = (f"[publicado]({e.detalhe})" if e.detalhe.startswith("http") else "publicado") \
            if e.ok else f"falhou: {_celula(e.detalhe)[:200]}"
        linhas.append(f"| {_celula(e.pasta)} | {ROTULO_REDE.get(e.rede, e.rede)} | {res} |")
    return "\n".join(linhas) + "\n"


def markdown_agenda(linhas: list[LinhaAgenda]) -> str:
    if not linhas:
        return "## Agenda\n\nNenhum post em 2 - Aprovados.\n"
    def ordem(l):
        return (l.quando is not None, l.quando.timestamp() if l.quando else 0)
    saida = ["## Agenda", "", "| Quando | Pasta | Tipo | Redes | Situação |", "|---|---|---|---|---|"]
    for l in sorted(linhas, key=ordem):
        quando = formatar(l.quando) if l.quando else "próximo ciclo"
        if l.origem_horario not in ("agendado", "próximo ciclo"):
            quando += f" ({l.origem_horario})"
        redes = ", ".join(ROTULO_REDE.get(r, r) for r in l.redes)
        saida.append(f"| {quando} | {_celula(l.pasta)} | {l.tipo} | {redes} | {_celula(l.situacao)} |")
    return "\n".join(saida) + "\n"


def escrever_summary(texto: str) -> None:
    caminho = os.environ.get("GITHUB_STEP_SUMMARY")
    if caminho:
        with open(caminho, "a", encoding="utf-8") as f:
            f.write(texto + "\n")


def avisar_por_issue(texto: str) -> str | None:
    """Comenta na issue de avisos. Devolve o motivo se não comentou."""
    if os.environ.get("AVISO_ISSUE", "").strip().lower() not in ("1", "sim", "true", "yes"):
        return "desligado"
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if not (repo and token):
        return "sem GITHUB_REPOSITORY/GITHUB_TOKEN"
    titulo = os.environ.get("AVISO_ISSUE_TITULO", "Avisos do publicador")
    api = f"https://api.github.com/repos/{repo}"
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    r = requests.get(f"{api}/issues", headers=h, params={"state": "open", "per_page": 100}, timeout=30)
    r.raise_for_status()
    numero = next((i["number"] for i in r.json() if i.get("title") == titulo and "pull_request" not in i),
                  None)
    if numero is None:
        r = requests.post(f"{api}/issues", headers=h, timeout=30, json={
            "title": titulo,
            "body": "O publicador comenta aqui o que saiu e o que falhou. Para parar, apague a variable AVISO_ISSUE.",
        })
        r.raise_for_status()
        numero = r.json()["number"]
    requests.post(f"{api}/issues/{numero}/comments", headers=h, json={"body": texto},
                  timeout=30).raise_for_status()
    return None
