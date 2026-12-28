# Publicador no Google Cloud

O Cloud Scheduler dispara e o Cloud Run Jobs executa. O GitHub guarda o código e fica de vigia.

| Job | Hora de Brasília | Faz |
|---|---|---|
| `publicador-publicar` | a cada 30 min, 8h às 21h30 | publica o que está na hora |
| `publicador-vespera` | todo dia 12h07 | avisa vaga vazia de amanhã |
| `publicador-token` | segunda 9h17 | confere os tokens e renova o do Threads |
| `publicador-insights` | segunda 10h23 | grava o analytics no Supabase |

## Virada (Ubuntu, na raiz do repo)

A ordem importa: a publicação do GitHub só para no merge, e a do Google só começa no `ligar`.

1. Confira o `.env`. Ele precisa ter tudo o que está nos secrets e variables do GitHub (o GitHub não
   deixa ler um secret de volta). O script diz os nomes que faltarem.
2. Entre na conta e escolha um projeto com faturamento ligado:

   ```bash
   gcloud auth login
   gcloud config set project ID_DO_PROJETO
   ```

3. Crie tudo. Os agendamentos nascem pausados:

   ```bash
   python3 deploy/gcp.py subir
   ```

4. Teste sem publicar nada, depois com o publicador de verdade:

   ```bash
   python3 deploy/gcp.py testar vespera
   python3 deploy/gcp.py testar token
   python3 deploy/gcp.py testar publicar    # publica se houver post na hora
   ```

5. Faça o merge da PR (o cron do GitHub para) e, em seguida:

   ```bash
   python3 deploy/gcp.py ligar
   python3 deploy/gcp.py estado
   ```

## Dia a dia

- Mudou código, grade ou token: edite o `.env` se for o caso e rode `python3 deploy/gcp.py subir`.
  Merge no GitHub não atualiza o Google Cloud.
- Publicar agora: `python3 deploy/gcp.py testar publicar`.
- Voltar atrás: `python3 deploy/gcp.py pausar` e reverta a PR.

## Quando algo dá errado

- Job que falha ou estoura o tempo manda e-mail (`rodar.py`).
- Se o Google nem disparar, quem avisa é o workflow "Vigia dos posts", que roda no GitHub, só lê o
  Drive e manda e-mail se um post passou 45 min da hora.
- O THREADS_TOKEN se renova dentro do Secret Manager. O `subir` não o troca pelo do `.env`; para forçar,
  use `--trocar-threads`.
- `AVISO_ISSUE` (comentário em issue) só funciona no GitHub. No Google Cloud, o aviso é o e-mail.
