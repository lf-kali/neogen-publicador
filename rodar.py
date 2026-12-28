"""
Entrada do contêiner no Cloud Run: roda um script e manda e-mail se ele falhar.

No GitHub Actions, o e-mail de "workflow failed" era esse aviso. No Cloud Run ninguém
avisa, então quem avisa é este arquivo. O e-mail não leva o log (um erro de rede pode
trazer uma URL com token): leva só o nome do job, o código e onde ver o log.

Uso: python rodar.py publicar.py --vespera
"""

from __future__ import annotations

import os
import subprocess
import sys

import aviso_email

# menor que o --task-timeout do job (29 min), para sobrar tempo de mandar o e-mail,
# e menor que os 30 min entre dois ciclos, para uma rodada nunca encostar na outra
LIMITE_S = 27 * 60


def main(argv: list[str]) -> int:
    if not argv:
        print("Uso: python rodar.py SCRIPT [argumentos]")
        return 2
    try:
        codigo = subprocess.run([sys.executable, *argv], timeout=LIMITE_S).returncode
        motivo = f"saiu com código {codigo}"
    except subprocess.TimeoutExpired:
        codigo, motivo = 124, f"passou de {LIMITE_S // 60} minutos e foi interrompido"
    if codigo:
        job = os.environ.get("CLOUD_RUN_JOB", argv[0])
        execucao = os.environ.get("CLOUD_RUN_EXECUTION", "?")
        print(f"✘ {job}: {motivo}")
        aviso_email.avisar(
            f"✘ Falhou no Google Cloud: {job}",
            f"O job {job} {motivo}.\nComando: {' '.join(argv)}\nExecução: {execucao}\n\n"
            "Log: https://console.cloud.google.com/run/jobs (abra o job e a execução)\n")
    return codigo


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
