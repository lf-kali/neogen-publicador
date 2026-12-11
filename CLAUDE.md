# neogen-publicador

Publica no Instagram da NeoGen os posts aprovados no Google Drive.
Roda via GitHub Actions (cron). Python 3.12, sem framework.

## Contrato
- Lê subpastas das pastas "2 - Aprovados" (IDs em DRIVE_APROVADOS_IDS, separados por vírgula).
- Só publica pasta que tem post.json (campos: imagens[], legenda, alt_text[], ia, publicar_em).
- Marca a pasta com appProperties ig_status=publicando|publicado|erro e prefixo "✅ " no nome.
- Nunca cria arquivo no Drive (service account não tem cota). Só lê e altera metadados.

## Regras
- Instagram API com login unificado: host graph.facebook.com, versão em GRAPH_VERSION (padrão v27.0).
- ID da conta: IG_USER_ID ou GET /me/assigned_instagram_accounts (o /me não devolve a conta).
- Imagens: converter para JPEG; proporção entre 4:5 e 1.91:1; carrossel máx. 10.
- Imagens temporárias no Supabase Storage (bucket público instagram-tmp), apagadas no finally.
- Nunca logar tokens. Segredos só por variável de ambiente.
- Testes com fakes (sem rede) em tests/.
