# neogen-publicador

Publica no Instagram da NeoGen (e, se ligado, na Página do Facebook e no Threads) os posts
aprovados no Google Drive. Roda no Cloud Run Jobs, disparado pelo Cloud Scheduler. Python 3.12, sem framework.

## Arquivos
- `publicar.py`: comandos (publicar, `--dry-run`, `--agenda`, `--validar ALVO`, `--vespera`, `--vigia`), Drive, Supabase, orquestração.
- `redes.py`: adapters Instagram (login unificado), Facebook (Página) e Threads.
- `midia.py`: conversão para JPEG, medidas (Pillow/ffprobe) e regras de validação.
- `fila.py`: fuso (America/Sao_Paulo), leitura de datas e fila por horários fixos.
- `relatorio.py`: resumo no job summary, agenda e aviso opcional por issue.
- `aviso_email.py`: e-mail por SMTP (Gmail com senha de app): cada publicação e véspera de vaga vazia.
- `rodar.py`: entrada do contêiner: roda o script e manda e-mail se ele falhar ou passar de 27 min.
- `deploy/gcp.py`: deploy no Google Cloud (Secret Manager, Cloud Run, Scheduler) e horários (JOBS).
- `verificar_token.py`: confere tokens e renova o do Threads.
- `insights.py`: coleta semanal do analytics do Instagram para o Supabase.
- `tools/diagnostico_meta.py`: diagnóstico local (lê o .env): escopos do token, insights do último post e se o token da Página sai, sem imprimir tokens.

## Contrato do post.json
- Obrigatórios: `imagens` (ou `midias`: PNG/JPG/MP4/MOV), `legenda`.
- Opcionais: `alt_text[]`, `ia` (bool), `publicar_em`, `tipo` (imagem|carrossel|reels; um vídeo sozinho = reels),
  `capa` (imagem de capa do Reels), `redes` (instagram|facebook|threads), `legenda_threads` (até 500), `legenda_facebook`.
- `publicar_em` sem fuso é hora de Brasília. Sem `publicar_em`: vaga da fila (GRADE_HORARIOS) ou próximo ciclo.

## Regras
- Instagram API com login unificado: host graph.facebook.com, versão em GRAPH_VERSION (padrão v27.0).
- Token da Meta (Instagram e Página): META_ACCESS_TOKEN; IG_TOKEN (nome antigo) só como reserva.
- Facebook: FB_PAGE_TOKEN tem prioridade; senão o token da Página vem de GET /{FB_PAGE_ID}?fields=access_token
  e, se falhar, de GET /me/accounts. O log diz qual token foi usado, nunca o valor.
- ID da conta: IG_USER_ID ou GET /me/assigned_instagram_accounts (o /me não devolve a conta).
- Threads: graph.threads.com/v1.0; token de 60 dias renovado pelo job "token" (grava no Secret Manager).
- Imagens viram JPEG; feed de 4:5 a 1.91:1; carrossel máx. 10; no máximo HASHTAGS_MAX (5) hashtags.
- Vídeo: Reels 3 s a 15 min no Instagram, até 90 s no Facebook; tamanho máx. VIDEO_MAX_MB (50, limite do bucket).
- Mídia temporária no Supabase Storage (bucket público instagram-tmp), apagada no finally.
- Travas por rede em appProperties (`ig_status`, `fb_status`, `th_status` = publicando|publicado|erro,
  `*_tentativas` até MAX_TENTATIVAS). Pasta só ganha "✅ " e vai para Publicados quando todas as redes saíram.
- `pub_invalido` guarda o hash do post.json que falhou na validação: não repete o erro até o arquivo mudar.
- Fila: vaga reservada em `fila_vaga` + `fila_grade` (assinatura da grade); nenhuma vaga se repete.
- `is_ai_generated` vai no Instagram (imagem, carrossel, reels) e no reel do Facebook. Foto no Facebook e
  Threads não têm o campo: ganham a linha AVISO_IA_TEXTO quando ia=true.
- Nunca cria arquivo no Drive (service account não tem cota). Só lê e altera metadados.
- Agendamento: deploy/gcp.py (JOBS), hora de Brasília; publicar "0,30 8-21 * * *"; fila.CICLO_FIM (21:30)
  acompanha. Toda vaga da grade precisa cair no minuto de um disparo (teste em tests/test_fila.py).
- Só uma agenda publica: nenhum workflow do GitHub tem schedule, exceto vigia.yml (só lê). Teste garante.
- Rodadas não se sobrepõem: 29 min de limite, sem retry; antes de travar, publicar_item relê a marca no Drive.
- `--vigia` roda no GitHub de propósito, para avisar quando o Google Cloud parar.
- Merge não faz deploy: rode `python3 deploy/gcp.py subir`. Segredo vai ao gcloud só por stdin.
- Grade da NeoGen: seg 19:00, qua 12:00, sex 21:00, sab 20:00 (variable GRADE_HORARIOS).
- E-mail: um por post a cada rodada que publicou ou falhou (rede, link, hora de Brasília ou erro).
  `--vespera` (12h07 diário) avisa vaga de amanhã sem post. SMTP_USUARIO, SMTP_SENHA e
  AVISO_EMAIL_PARA são secrets (repo público: variable aparece no log; teste garante). Sem eles não envia
  e avisa uma vez por rodada só com o nome do que falta; falha de e-mail nunca derruba a publicação.
  Log nunca mostra endereço de e-mail nem senha (aviso_email.sem_enderecos). Testes nunca abrem SMTP real.
- Analytics: insights.py (segundas 10h23) lê os posts dos últimos INSIGHTS_DIAS (90) dias: reach, views, saved,
  shares (/insights) + like_count, comments_count. Supabase "NeoGen Auto Post": `ig_posts` (tipo reels|carrossel|
  foto|video, dia/hora de Brasília), `ig_insights` (PK media_id + semana = segunda da coleta; não duplica a semana),
  view `ig_desempenho` (última leitura). RLS sem política: só a service key. Migração em supabase/migrations/.
  Tabela nova no Supabase precisa de GRANT explícito para service_role (sem ele: 403, código 42501).
  Métrica recusada pela Meta vira null. Só coleta: nunca muda a grade sozinho.
- Nunca logar tokens. Segredos só por variável de ambiente.
- Testes com fakes (sem rede) em tests/.
