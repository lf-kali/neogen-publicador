"""
Avisos por e-mail (SMTP; pensado para o Gmail com senha de app).

Variáveis:
  SMTP_USUARIO       conta que envia (secret), ex. o Gmail da NeoGen
  SMTP_SENHA         senha de app do Gmail (secret; nunca a senha normal)
  AVISO_EMAIL_PARA   quem recebe (variable); vários separados por vírgula
  SMTP_HOST / SMTP_PORTA  opcionais (padrão smtp.gmail.com, 465 com SSL)

Sem as três primeiras, nada é enviado e o script segue (o aviso só vai para o log).
Um e-mail que falha nunca derruba a publicação. Nunca loga a senha.
"""

from __future__ import annotations

import os
import smtplib
from datetime import datetime
from email.message import EmailMessage

from fila import TZ, formatar
from relatorio import ROTULO_REDE, Evento


def _var(nome: str, padrao: str = "") -> str:
    return os.environ.get(nome, "").strip() or padrao


def configurado() -> bool:
    return all(_var(n) for n in ("SMTP_USUARIO", "SMTP_SENHA", "AVISO_EMAIL_PARA"))


def enviar(assunto: str, corpo: str) -> str | None:
    """Envia o e-mail. Devolve o motivo se não enviou (None = enviado)."""
    if not configurado():
        return "e-mail não configurado (SMTP_USUARIO, SMTP_SENHA, AVISO_EMAIL_PARA)"
    usuario, para = _var("SMTP_USUARIO"), [p.strip() for p in _var("AVISO_EMAIL_PARA").split(",") if p.strip()]
    msg = EmailMessage()
    msg["From"] = f"Publicador NeoGen <{usuario}>"
    msg["To"] = ", ".join(para)
    msg["Subject"] = assunto
    msg.set_content(corpo)
    host, porta = _var("SMTP_HOST", "smtp.gmail.com"), int(_var("SMTP_PORTA", "465"))
    try:
        if porta == 465:
            conexao = smtplib.SMTP_SSL(host, porta, timeout=30)
        else:
            conexao = smtplib.SMTP(host, porta, timeout=30)
            conexao.starttls()
        with conexao:
            conexao.login(usuario, _var("SMTP_SENHA"))
            conexao.send_message(msg)
    except (smtplib.SMTPException, OSError) as e:
        return f"falha no envio: {type(e).__name__}: {e}"
    return None


def avisar(assunto: str, corpo: str) -> None:
    """Envia e registra no log o que aconteceu, sem nunca levantar erro."""
    try:
        motivo = enviar(assunto, corpo)
    except Exception as e:  # noqa: BLE001 - aviso nunca derruba o publicador
        motivo = f"falha no envio: {e}"
    if motivo:
        print(f"  aviso: e-mail não enviado ({motivo}): {assunto}")
    else:
        print(f"  e-mail enviado: {assunto}")


def _hora(dt: datetime | None) -> str:
    return dt.astimezone(TZ).strftime("%d/%m/%Y %H:%M") if dt else "?"


def email_publicacao(pasta: str, eventos: list[Evento]) -> tuple[str, str]:
    """Um e-mail por post: uma linha por rede, com link e hora (ou o erro)."""
    ok = [e for e in eventos if e.ok]
    falhas = [e for e in eventos if not e.ok]
    if falhas and ok:
        assunto = f"⚠ Publicado em parte: {pasta}"
    elif falhas:
        assunto = f"✘ Falhou: {pasta}"
    else:
        redes = ", ".join(ROTULO_REDE.get(e.rede, e.rede) for e in ok)
        assunto = f"✔ Publicado: {pasta} ({redes})"
    linhas = [f"Post: {pasta}", ""]
    for e in eventos:
        rede = ROTULO_REDE.get(e.rede, e.rede)
        if e.ok:
            linhas += [f"✔ {rede}: publicado às {_hora(e.quando)} (Brasília)", f"   {e.detalhe or 'sem link'}"]
        else:
            linhas += [f"✘ {rede}: falhou às {_hora(e.quando)} (Brasília)", f"   {e.detalhe}"]
    if falhas:
        linhas += ["", "O publicador tenta de novo nos próximos ciclos (até MAX_TENTATIVAS).",
                   "Erro de validação só é tentado de novo quando o post.json mudar."]
    return assunto, "\n".join(linhas) + "\n"


def email_vagas_vazias(vagas: list[datetime]) -> tuple[str, str]:
    nomes = ", ".join(formatar(v) for v in vagas)
    assunto = f"Vaga vazia amanhã: {nomes}"
    corpo = (f"Amanhã {'tem uma vaga' if len(vagas) == 1 else 'tem vagas'} da grade sem post aprovado:\n\n"
             + "\n".join(f"- {formatar(v)} (Brasília)" for v in vagas)
             + "\n\nPara preencher, aprove um post (pasta em 2 - Aprovados) até o horário da vaga.\n")
    return assunto, corpo
