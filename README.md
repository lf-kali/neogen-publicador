# neogen-publicador

Publica no Instagram da NeoGen (e, se ligado, na Página do Facebook e no Threads) os posts
aprovados no Google Drive. Roda no GitHub Actions. Python 3.12, sem framework.

## Como funciona

1. Cada post é uma pasta em **2 - Aprovados** com as mídias e um `post.json`
   (`imagens` ou `midias`, `legenda` e opcionais; o contrato está no `CLAUDE.md`).
2. O workflow **Publicar** roda a cada 30 min, das 8h03 às 21h33 de Brasília, e decide quando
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
gh variable set GRADE_HORARIOS --repo lf-kali/neogen-publicador \
  --body "seg 19:00, qua 12:00, sex 21:00, sab 20:00"
```

Trocar a grade refaz as vagas já reservadas na rodada seguinte. O cron
(`3,33 0,11-23 * * *` UTC) cobre de 8h03 a 21h33 de Brasília; vaga fora dessa janela só sai
no ciclo seguinte. O GitHub pode atrasar o agendamento alguns minutos.

## Workflows

| Workflow | Quando | O que faz |
|---|---|---|
| Publicar no Instagram (`publicar.yml`) | a cada 30 min, 8h03–21h33 | publica o que está na hora e manda e-mail |
| Véspera das vagas (`vespera.yml`) | todo dia 12h07 | e-mail se alguma vaga de amanhã está sem post |
| Agenda de posts (`agenda.yml`) | manual | lista o que está aprovado e quando sai |
| Validar post (`validar.yml`) | manual | valida uma pasta sem publicar |
| Verificar token (`verificar-token.yml`) | segundas 9h17 | confere os tokens e renova o do Threads |

## E-mails

Enviados pelo SMTP do Gmail com uma **senha de app** (a conta precisa ter a verificação em
duas etapas ligada; a senha se cria em https://myaccount.google.com/apppasswords).

```bash
gh secret set SMTP_USUARIO --repo lf-kali/neogen-publicador     # o Gmail que envia
gh secret set SMTP_SENHA   --repo lf-kali/neogen-publicador     # a senha de app (o gh pede sem mostrar)
gh variable set AVISO_EMAIL_PARA --repo lf-kali/neogen-publicador --body "quem-recebe@exemplo.com"
```

- **Publicação:** um e-mail por post a cada rodada em que ele saiu ou falhou: rede, link e hora
  de Brasília, ou o erro. Uma falha de rede é tentada de novo (até `MAX_TENTATIVAS`), e cada
  tentativa que falha manda e-mail.
- **Véspera:** às 12h07, se alguma vaga da grade de amanhã não tem post aprovado.

Sem essas três configurações nada é enviado e o publicador segue normalmente.

## Secrets e variables

| Nome | Tipo | Para quê |
|---|---|---|
| `META_ACCESS_TOKEN` | secret | token da Meta (Instagram e Página). `IG_TOKEN` é o nome antigo, aceito como reserva |
| `GDRIVE_SA_JSON` | secret | service account do Google Drive |
| `SUPABASE_SERVICE_KEY` | secret | Storage temporário |
| `FB_PAGE_TOKEN` | secret | opcional; se existir, vence o token da Página pedido com o `META_ACCESS_TOKEN` |
| `THREADS_TOKEN` | secret | só com Threads ligado |
| `SMTP_USUARIO`, `SMTP_SENHA` | secret | e-mails |
| `DRIVE_APROVADOS_IDS`, `DRIVE_PUBLICADOS_ID` | variable | pastas do Drive |
| `SUPABASE_URL` | variable | projeto do Supabase |
| `GRADE_HORARIOS` | variable | grade de horários |
| `REDES_ATIVAS` | variable | ex. `instagram,facebook` |
| `AVISO_EMAIL_PARA` | variable | quem recebe os e-mails |
| `FB_PAGE_ID`, `IG_USER_ID` | variable | Página do Facebook; conta do Instagram (opcional) |

Modelo para rodar local: `.env.example` (copie para `.env`, que está no `.gitignore`).

## Rodar local (Ubuntu)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q                                   # testes, sem rede
python3 tools/diagnostico_meta.py           # escopos do token, Página e insights (lê o .env, nunca mostra token)
python3 publicar.py --agenda                # o que está aprovado e quando sai (precisa do .env)
```
