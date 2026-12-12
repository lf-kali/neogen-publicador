# neogen-publicador

Publica no Instagram da NeoGen (e, se ligado, na Página do Facebook e no Threads) os posts
aprovados no Google Drive. Roda via GitHub Actions (cron). Python 3.12, sem framework.

## Arquivos
- `publicar.py`: comandos (publicar, `--dry-run`, `--agenda`, `--validar ALVO`), Drive, Supabase, orquestração.
- `redes.py`: adapters Instagram (login unificado), Facebook (Página) e Threads.
- `midia.py`: conversão para JPEG, medidas (Pillow/ffprobe) e regras de validação.
- `fila.py`: fuso (America/Sao_Paulo), leitura de datas e fila por horários fixos.
- `relatorio.py`: resumo no job summary, agenda e aviso opcional por issue.
- `verificar_token.py`: confere tokens e renova o do Threads.
- `tools/diagnostico_meta.py`: diagnóstico local (lê o .env): escopos do token e se o token da Página sai, sem imprimir tokens.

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
- Threads: graph.threads.com/v1.0; token de 60 dias renovado pelo workflow "Verificar token".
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
- Nunca logar tokens. Segredos só por variável de ambiente.
- Testes com fakes (sem rede) em tests/.
