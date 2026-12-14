# Depois do merge: grade, e-mails e analytics

Passos para ligar o que entrou na PR #4. Comandos para rodar no terminal, com o `gh` logado.

## 1. Gravar a grade de horários

```bash
gh variable set GRADE_HORARIOS --repo lf-kali/neogen-publicador \
  --body "seg 19:00, qua 12:00, sex 21:00, sab 20:00"
```

Trocar a grade refaz, na rodada seguinte, as vagas que já estavam reservadas.

## 2. Ligar os e-mails

1. Na conta Google que vai enviar, ligue a verificação em duas etapas e gere uma senha de app em
   https://myaccount.google.com/apppasswords.
2. Crie os secrets e a variable (o `gh secret set` pede o valor sem mostrar na tela):

```bash
gh secret set SMTP_USUARIO --repo lf-kali/neogen-publicador     # o Gmail que envia
gh secret set SMTP_SENHA   --repo lf-kali/neogen-publicador     # a senha de app
gh variable set AVISO_EMAIL_PARA --repo lf-kali/neogen-publicador --body "quem-recebe@exemplo.com"
```

Para testar a véspera sem esperar o dia seguinte, rode o workflow "Véspera das vagas" pelo
botão "Run workflow" na aba Actions.

## 3. Primeira coleta do analytics

```bash
gh workflow run insights.yml --repo lf-kali/neogen-publicador
```

Abra o log do run (aba Actions, "Coletar analytics do Instagram"):

- cada post aparece com tipo, dia, hora e métricas;
- se alguma métrica aparecer como "recusada", ela fica vazia na tabela e o resto é gravado.

Os dados ficam no Supabase "NeoGen Auto Post", nas tabelas `ig_posts` e `ig_insights`, e na
view `ig_desempenho`. A consulta para comparar os horários está no README.

## Conferir

- [ ] `GRADE_HORARIOS` gravada
- [ ] `SMTP_USUARIO`, `SMTP_SENHA` e `AVISO_EMAIL_PARA` criados
- [ ] "Véspera das vagas" rodou e o e-mail chegou (se havia vaga vazia amanhã)
- [ ] "Coletar analytics do Instagram" rodou e gravou os posts
