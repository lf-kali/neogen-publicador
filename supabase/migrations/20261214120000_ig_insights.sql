-- Analytics do Instagram, coletado toda semana por insights.py (workflow insights.yml).
-- Só a service key grava/lê: RLS ligado e nenhuma política para anon/authenticated.

create table if not exists public.ig_posts (
  media_id        text primary key,
  tipo            text not null check (tipo in ('reels', 'carrossel', 'foto', 'video')),
  publicado_em    timestamptz not null,
  dia_semana      smallint not null check (dia_semana between 0 and 6),  -- 0 = segunda (Brasília)
  dia_semana_nome text not null,                                          -- seg ter qua qui sex sáb dom
  hora_local      time not null,                                          -- hora de Brasília
  permalink       text,
  legenda_inicio  text,
  atualizado_em   timestamptz not null default now()
);

create table if not exists public.ig_insights (
  media_id          text not null references public.ig_posts (media_id) on delete cascade,
  semana            date not null,          -- segunda-feira da semana da coleta (Brasília)
  coletado_em       timestamptz not null default now(),
  idade_dias        integer not null,       -- dias entre a publicação e a coleta
  alcance           integer,                -- reach
  visualizacoes     integer,                -- views
  salvamentos       integer,                -- saved
  compartilhamentos integer,                -- shares
  curtidas          integer,                -- like_count
  comentarios       integer,                -- comments_count
  primary key (media_id, semana)
);

create index if not exists ig_insights_semana_idx on public.ig_insights (semana);

alter table public.ig_posts enable row level security;
alter table public.ig_insights enable row level security;

-- Última leitura de cada post, já com tipo, dia e hora: base para ajustar a grade.
create or replace view public.ig_desempenho with (security_invoker = true) as
select distinct on (i.media_id)
  p.media_id, p.tipo, p.publicado_em, p.dia_semana, p.dia_semana_nome, p.hora_local, p.permalink,
  i.semana, i.coletado_em, i.idade_dias, i.alcance, i.visualizacoes, i.salvamentos,
  i.compartilhamentos, i.curtidas, i.comentarios
from public.ig_insights i
join public.ig_posts p using (media_id)
order by i.media_id, i.semana desc;
