"""
Coloca o publicador no Google Cloud: Cloud Run Jobs (executa) + Cloud Scheduler (dispara).

Lê o .env da raiz: segredos vão para o Secret Manager, o resto vira variável do job.
Pode rodar de novo quando quiser: atualiza o que mudou. Usa só o gcloud já logado.

  python3 deploy/gcp.py subir            # cria/atualiza tudo; agendamento novo nasce PAUSADO
  python3 deploy/gcp.py testar vespera   # roda um job agora e espera (publicar, vespera, token, insights)
  python3 deploy/gcp.py ligar            # liga os agendamentos
  python3 deploy/gcp.py pausar           # pausa os agendamentos
  python3 deploy/gcp.py estado           # mostra os agendamentos

Opções: --projeto ID (padrão: o do gcloud), --regiao (padrão: us-central1).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
FUSO = "America/Sao_Paulo"
REPO = "neogen-publicador"
SA_JOB, SA_AGENDA = "publicador-job", "publicador-agenda"
APIS = ("run", "cloudscheduler", "secretmanager", "artifactregistry", "cloudbuild", "iam")

EMAIL = ("SMTP_USUARIO", "SMTP_SENHA", "AVISO_EMAIL_PARA")
SEGREDOS = {"META_ACCESS_TOKEN", "GDRIVE_SA_JSON", "SUPABASE_SERVICE_KEY", "FB_PAGE_TOKEN",
            "THREADS_TOKEN", "META_APP_SECRET", *EMAIL}


@dataclass(frozen=True)
class Job:
    args: str                 # o que o rodar.py executa
    cron: str                 # hora de Brasília
    obrigatorias: tuple
    opcionais: tuple = ()
    memoria: str = "512Mi"

    @property
    def variaveis(self) -> tuple:
        return self.obrigatorias + self.opcionais


JOBS = {
    # minuto 0 e 30: o post sai no minuto da vaga (não há fila de hora cheia como no GitHub)
    "publicar": Job("publicar.py", "0,30 8-21 * * *",
                    ("META_ACCESS_TOKEN", "GDRIVE_SA_JSON", "SUPABASE_SERVICE_KEY", "SUPABASE_URL",
                     "DRIVE_APROVADOS_IDS", "DRIVE_PUBLICADOS_ID", "REDES_ATIVAS", "GRADE_HORARIOS", *EMAIL),
                    ("IG_USER_ID", "FB_PAGE_ID", "FB_PAGE_TOKEN", "THREADS_TOKEN", "HASHTAGS_MAX",
                     "VIDEO_MAX_MB", "MAX_TENTATIVAS", "AVISO_IA_TEXTO", "GRAPH_VERSION"), "1Gi"),
    "vespera": Job("publicar.py,--vespera", "7 12 * * *",
                   ("GDRIVE_SA_JSON", "DRIVE_APROVADOS_IDS", "REDES_ATIVAS", "GRADE_HORARIOS", *EMAIL)),
    "token": Job("verificar_token.py", "17 9 * * 1", ("META_ACCESS_TOKEN", *EMAIL),
                 ("META_APP_ID", "META_APP_SECRET", "FB_PAGE_ID", "FB_PAGE_TOKEN", "THREADS_TOKEN",
                  "GRAPH_VERSION")),
    "insights": Job("insights.py", "23 10 * * 1",
                    ("META_ACCESS_TOKEN", "SUPABASE_URL", "SUPABASE_SERVICE_KEY", *EMAIL),
                    ("IG_USER_ID", "INSIGHTS_DIAS", "GRAPH_VERSION")),
}


def nome_job(chave: str) -> str:
    return f"publicador-{chave}"


def ler_env(texto: str) -> dict[str, str]:
    """KEY=valor por linha. Aceita aspas em volta e GDRIVE_SA_JSON em várias linhas entre aspas simples."""
    saida, linhas = {}, iter(texto.splitlines())
    for linha in linhas:
        if not linha.strip() or linha.lstrip().startswith("#") or "=" not in linha:
            continue
        nome, valor = linha.split("=", 1)
        nome, valor = nome.strip().removeprefix("export ").strip(), valor.strip()
        if valor.startswith("'") and (len(valor) == 1 or not valor.endswith("'")):
            partes = [valor]
            for extra in linhas:
                partes.append(extra)
                if extra.rstrip().endswith("'"):
                    break
            valor = "\n".join(partes).rstrip()
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in "'\"":
            valor = valor[1:-1]
        if valor:
            saida[nome] = valor
    return saida


def conferir(env: dict[str, str]) -> list[str]:
    """Nomes (nunca valores) do que falta no .env."""
    falta = {n for j in JOBS.values() for n in j.obrigatorias if not env.get(n)}
    redes = env.get("REDES_ATIVAS", "")
    if "facebook" in redes and not env.get("FB_PAGE_ID"):
        falta.add("FB_PAGE_ID")
    if "threads" in redes and not env.get("THREADS_TOKEN"):
        falta.add("THREADS_TOKEN")
    return sorted(falta)


class Erro(Exception):
    pass


@dataclass
class Nuvem:
    projeto: str
    regiao: str
    executar: object = field(default=subprocess.run)
    espera: float = 5

    def g(self, *args: str, entrada: str | None = None, pode_falhar: bool = False,
          mostrar: bool = False) -> str | None:
        """Roda o gcloud. None = falhou (só com pode_falhar). Segredo só entra por `entrada`."""
        r = self.executar(["gcloud", *args, f"--project={self.projeto}", "--quiet"],
                          input=entrada, text=True, stdout=None if mostrar else subprocess.PIPE,
                          stderr=None if mostrar else subprocess.PIPE)
        if r.returncode:
            if pode_falhar:
                return None
            raise Erro(f"gcloud {' '.join(args[:4])} falhou:\n{(r.stderr or '').strip()}")
        return r.stdout or ""

    def existe(self, *args: str) -> bool:
        return self.g(*args, pode_falhar=True) is not None

    def permitir(self, *args: str) -> None:
        """Conta de serviço nova demora alguns segundos para aparecer no IAM."""
        for tentativa in range(6):
            if self.g(*args, pode_falhar=tentativa < 5) is not None:
                return
            time.sleep(self.espera)

    def sa(self, nome: str) -> str:
        return f"{nome}@{self.projeto}.iam.gserviceaccount.com"

    @property
    def imagem(self) -> str:
        return f"{self.regiao}-docker.pkg.dev/{self.projeto}/{REPO}/publicador:latest"

    # ------------------------------------------------------------ passos ---

    def base(self) -> None:
        print("1/5 APIs, contas de serviço e repositório de imagens")
        self.g("services", "enable", *(f"{a}.googleapis.com" for a in APIS))
        for nome in (SA_JOB, SA_AGENDA):
            if not self.existe("iam", "service-accounts", "describe", self.sa(nome)):
                self.g("iam", "service-accounts", "create", nome)
        if not self.existe("artifacts", "repositories", "describe", REPO, f"--location={self.regiao}"):
            self.g("artifacts", "repositories", "create", REPO, "--repository-format=docker",
                   f"--location={self.regiao}")

    def segredos(self, env: dict[str, str], trocar_threads: bool) -> None:
        print("2/5 Segredos")
        for nome in sorted(SEGREDOS & env.keys()):
            if not self.existe("secrets", "describe", nome):
                self.g("secrets", "create", nome, "--replication-policy=automatic")
            atual = self.g("secrets", "versions", "access", "latest", f"--secret={nome}", pode_falhar=True)
            if atual is not None and nome == "THREADS_TOKEN" and not trocar_threads:
                print("  THREADS_TOKEN: mantido (o da nuvem se renova sozinho; --trocar-threads força)")
            elif atual != env[nome]:
                self.g("secrets", "versions", "add", nome, "--data-file=-", entrada=env[nome])
                print(f"  {nome}: gravado")
            else:
                print(f"  {nome}: igual")
            self.permitir("secrets", "add-iam-policy-binding", nome, "--role=roles/secretmanager.secretAccessor",
                          f"--member=serviceAccount:{self.sa(SA_JOB)}")
        if "THREADS_TOKEN" in env:   # o verificar_token.py grava o token renovado
            self.permitir("secrets", "add-iam-policy-binding", "THREADS_TOKEN",
                          "--role=roles/secretmanager.secretVersionManager",
                          f"--member=serviceAccount:{self.sa(SA_JOB)}")

    def construir(self) -> None:
        print("3/5 Imagem (Cloud Build)")
        self.g("builds", "submit", str(RAIZ), f"--tag={self.imagem}", mostrar=True)

    def jobs(self, env: dict[str, str]) -> None:
        print("4/5 Jobs do Cloud Run")
        for chave, job in JOBS.items():
            tem = [n for n in job.variaveis if env.get(n)]
            comuns = [f"{n}={env[n]}" for n in tem if n not in SEGREDOS]
            if chave == "token" and "THREADS_TOKEN" in env:
                comuns.append(f"THREADS_TOKEN_SECRET=projects/{self.projeto}/secrets/THREADS_TOKEN")
            args = ["run", "jobs", "deploy", nome_job(chave), f"--image={self.imagem}", f"--region={self.regiao}",
                    f"--service-account={self.sa(SA_JOB)}", f"--args={job.args}", f"--memory={job.memoria}",
                    "--tasks=1", "--max-retries=0", "--task-timeout=29m",
                    "--set-secrets=" + ",".join(f"{n}={n}:latest" for n in tem if n in SEGREDOS)]
            # a grade e a lista de pastas têm vírgula: "^##^" troca o separador do gcloud
            args.append("--set-env-vars=^##^" + "##".join(comuns) if comuns else "--clear-env-vars")
            self.g(*args)
            self.permitir("run", "jobs", "add-iam-policy-binding", nome_job(chave), f"--region={self.regiao}",
                          "--role=roles/run.invoker", f"--member=serviceAccount:{self.sa(SA_AGENDA)}")
            print(f"  {nome_job(chave)}")

    def agendar(self) -> None:
        print("5/5 Agendamentos")
        for chave, job in JOBS.items():
            nome = nome_job(chave)
            novo = not self.existe("scheduler", "jobs", "describe", nome, f"--location={self.regiao}")
            self.g("scheduler", "jobs", "create" if novo else "update", "http", nome, f"--location={self.regiao}",
                   f"--schedule={job.cron}", f"--time-zone={FUSO}", "--http-method=POST",
                   f"--uri=https://run.googleapis.com/v2/projects/{self.projeto}/locations/{self.regiao}/jobs/{nome}:run",
                   f"--oauth-service-account-email={self.sa(SA_AGENDA)}",
                   "--max-retry-attempts=0")   # disparo repetido poderia sobrepor duas rodadas
            if novo:
                self.g("scheduler", "jobs", "pause", nome, f"--location={self.regiao}")
            print(f"  {nome}: {job.cron} ({FUSO}){' PAUSADO' if novo else ''}")

    def mudar(self, acao: str) -> None:
        for chave in JOBS:
            self.g("scheduler", "jobs", acao, nome_job(chave), f"--location={self.regiao}")
            print(f"  {nome_job(chave)}: {'ligado' if acao == 'resume' else 'pausado'}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Publicador no Google Cloud")
    ap.add_argument("comando", choices=["subir", "testar", "ligar", "pausar", "estado"])
    ap.add_argument("job", nargs="?", choices=list(JOBS))
    ap.add_argument("--projeto")
    ap.add_argument("--regiao", default="us-central1")
    ap.add_argument("--trocar-threads", action="store_true")
    a = ap.parse_args(argv)
    projeto = a.projeto or subprocess.run(["gcloud", "config", "get-value", "project"], text=True,
                                          capture_output=True).stdout.strip()
    if not projeto or projeto == "(unset)":
        print("Sem projeto: use --projeto ID")
        return 2
    print(f"Projeto: {projeto} | região: {a.regiao}")
    n = Nuvem(projeto, a.regiao)
    try:
        if a.comando == "subir":
            arquivo = RAIZ / ".env"
            env = ler_env(arquivo.read_text(encoding="utf-8")) if arquivo.exists() else {}
            falta = conferir(env)
            if falta:
                print("Falta preencher no .env: " + ", ".join(falta))
                return 2
            n.base()
            n.segredos(env, a.trocar_threads)
            n.construir()
            n.jobs(env)
            n.agendar()
            print("\nPronto. Teste com: python3 deploy/gcp.py testar vespera")
        elif a.comando == "testar":
            if not a.job:
                print("Diga qual job: " + ", ".join(JOBS))
                return 2
            n.g("run", "jobs", "execute", nome_job(a.job), f"--region={a.regiao}", "--wait", mostrar=True)
        elif a.comando == "estado":
            n.g("scheduler", "jobs", "list", f"--location={a.regiao}", mostrar=True)
        else:
            n.mudar("resume" if a.comando == "ligar" else "pause")
    except Erro as e:
        print(f"ERRO: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
