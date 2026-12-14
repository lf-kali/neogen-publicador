-- Projetos novos do Supabase não dão acesso automático às tabelas novas do schema public.
-- insights.py grava com a service key (role service_role) por upsert: precisa de select, insert e update.
grant select, insert, update on public.ig_posts to service_role;
grant select, insert, update on public.ig_insights to service_role;
grant select on public.ig_desempenho to service_role;
