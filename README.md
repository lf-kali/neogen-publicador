# neogen-publicador

Publica no Instagram da NeoGen (e, se ligado, na Página do Facebook e no Threads) os posts
aprovados no Google Drive. Roda no Google Cloud (Cloud Run Jobs, disparado pelo Cloud Scheduler).
Python 3.12, sem framework. Deploy e virada: [docs/google-cloud.md](docs/google-cloud.md).

## Como funciona

1. Cada post é uma pasta em **2 - Aprovados** com as mídias e um `post.json`
   (`imagens` ou `midias`, `legenda` e opcionais; o contrato está no `CLAUDE.md`).
2. O job **publicar** roda a cada 30 min, das 8h às 21h30 de Brasília, e decide quando
   cada post sai: `publicar_em` do `post.json`, a próxima vaga livre da grade ou o próximo ciclo.
3. Na hora, valida as mídias, sobe numa pasta temporária do Supabase Storage, publica em cada
   rede, marca a pasta com "✅ " e move para Publicados.
4. A cada post que sai (ou falha) chega um e-mail com a rede, o link e a hora.

## Grade de horários

A grade da NeoGen (hora de Brasília):

| Dia | Hora |
|---|---|
| segunda | 19:00 |
| quarta | 12:00 |
| sexta | 21:00 |
| sábado | 20:00 |

Para gravar ou trocar:

```bash
# 1. troque GRADE_HORARIOS no .env e atualize os jobs
python3 deploy/gcp.py subir
# 2. a mesma grade no GitHub, para o vigia
gh variable set GRADE_HORARIOS --repo lf-kali/neogen-publicador \
  --body "seg 19:00, qua 12:00, sex 21:00, sab 20:00"
```

Trocar a grade refaz as vagas já reservadas na rodada seguinte. O agendamento
(`0,30 8-21 * * *`, hora de Brasília) cobre de 8h a 21h30; vaga fora dessa janela só sai
no ciclo seguinte.

## O que roda onde

| O quê | Onde e quando | O que faz |
|---|---|---|
| publicar | Google Cloud, a cada 30 min, 8h–21h30 | publica o que está na hora e manda e-mail |
| véspera | Google Cloud, todo dia 12h07 | e-mail se alguma vaga de amanhã está sem post |
| token | Google Cloud, segundas 9h17 | confere os tokens e renova o do Threads |
| insights | Google Cloud, segundas 10h23 | grava as métricas dos posts no Supabase |
| Vigia dos posts (`vigia.yml`) | GitHub, 3 vezes por dia | e-mail se um post passou da hora sem sair |
| Agenda de posts (`agenda.yml`) | GitHub, manual | lista o que está aprovado e quando sai |
| Validar post (`validar.yml`) | GitHub, manual | valida uma pasta sem publicar |

Os workflows `publicar.yml`, `vespera.yml`, `verificar-token.yml` e `insights.yml` continuam no
GitHub só com o botão "Run workflow", como reserva.

## E-mails

Enviados pelo SMTP do Gmail com uma **senha de app** (a conta precisa ter a verificação em
duas etapas ligada; a senha se cria em https://myaccount.google.com/apppasswords).

```bash
gh secret set SMTP_USUARIO --repo lf-kali/neogen-publicador     # o Gmail que envia
gh secret set SMTP_SENHA   --repo lf-kali/neogen-publicador     # a senha de app (o gh pede sem mostrar)
gh secret set AVISO_EMAIL_PARA --repo lf-kali/neogen-publicador    # quem recebe (secret: o repo é público)
```

- **Publicação:** um e-mail por post a cada rodada em que ele saiu ou falhou: rede, link e hora
  de Brasília, ou o erro. Uma falha de rede é tentada de novo (até `MAX_TENTATIVAS`), e cada
  tentativa que falha manda e-mail.
- **Véspera:** às 12h07, se alguma vaga da grade de amanhã não tem post aprovado.

Sem esses três secrets nada é enviado e o publicador segue normalmente: o log avisa uma vez
por execução qual nome falta. O log nunca mostra endereços de e-mail nem a senha.

## Analytics do Instagram

Toda segunda, `insights.py` lê cada post dos últimos 90 dias (`INSIGHTS_DIAS`) e grava no
Supabase (projeto "NeoGen Auto Post"):

- `ig_posts`: um por post, com tipo (reels, carrossel, foto, video), data, dia da semana e hora
  de Brasília e o link;
- `ig_insights`: uma linha por post e por semana, com alcance, visualizações, salvamentos,
  compartilhamentos, curtidas, comentários e a idade do post em dias. Rodar de novo na mesma
  semana atualiza a linha; semana nova acumula;
- view `ig_desempenho`: a leitura mais recente de cada post, junto com tipo, dia e hora.

Só coleta: a grade não muda sozinha. Depois de 4 a 6 semanas, uma consulta para comparar os
horários (no SQL Editor do Supabase), olhando posts com pelo menos 7 dias:

```sql
select dia_semana_nome, to_char(hora_local, 'HH24:MI') as hora, tipo, count(*) as posts,
       round(avg(alcance)) as alcance_medio, round(avg(visualizacoes)) as views_medias,
       round(avg(salvamentos + compartilhamentos)) as salv_comp_medios
from ig_desempenho
where idade_dias >= 7
group by dia_semana, dia_semana_nome, hora_local, tipo
order by dia_semana, hora_local;
```

As tabelas estão em `supabase/migrations/`. Só a service key lê e grava (RLS sem política).

## Secrets e variables

| Nome | Tipo | Para quê |
|---|---|---|
| `META_ACCESS_TOKEN` | secret | token da Meta (Instagram e Página). `IG_TOKEN` é o nome antigo, aceito como reserva |
| `GDRIVE_SA_JSON` | secret | service account do Google Drive |
| `SUPABASE_SERVICE_KEY` | secret | Storage temporário e tabelas do analytics |
| `FB_PAGE_TOKEN` | secret | opcional; se existir, vence o token da Página pedido com o `META_ACCESS_TOKEN` |
| `THREADS_TOKEN` | secret | só com Threads ligado |
| `SMTP_USUARIO`, `SMTP_SENHA` | secret | conta e senha de app que enviam os e-mails |
| `DRIVE_APROVADOS_IDS`, `DRIVE_PUBLICADOS_ID` | variable | pastas do Drive |
| `SUPABASE_URL` | variable | projeto do Supabase |
| `GRADE_HORARIOS` | variable | grade de horários |
| `REDES_ATIVAS` | variable | ex. `instagram,facebook` |
| `AVISO_EMAIL_PARA` | secret | quem recebe os e-mails (secret porque o repositório é público: variable aparece no log) |
| `INSIGHTS_DIAS` | variable | opcional; dias de posts relidos pelo analytics (padrão 90) |
| `FB_PAGE_ID`, `IG_USER_ID` | variable | Página do Facebook; conta do Instagram (opcional) |

Modelo para rodar local: `.env.example` (copie para `.env`, que está no `.gitignore`).

## Rodar local (Ubuntu)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q                                   # testes, sem rede
python3 tools/diagnostico_meta.py           # escopos do token, Página e insights (lê o .env, nunca mostra token)
python3 publicar.py --agenda                # o que está aprovado e quando sai (precisa do .env)
python3 insights.py --dry-run               # mostra as métricas sem gravar (precisa do .env)
```
