-- 02 | Junta tudo o que já era PÚBLICO no fim de cada mês (t). É a tabela que o modelo mensal lê.
-- Lê:    painel, ratings, balancos, assembleias
--        curva     (codigo, m, curva_preco, curva_spread)   feita em Python: distância até a curva spline
--        tendencia (cnpj_raiz, t, trend6)                   feita em Python: tendência própria da ação
-- Grava: variaveis_mensais

create or replace table variaveis_mensais as
with
-- preço: a última linha JÁ PUBLICADA até t (marca de fundo na CVM sai ~90 dias depois), com no máximo 120 dias
pub as (
    select p.codigo, p.m, k.lag3, k.disc, k.spread_impl, c.curva_preco, c.curva_spread
    from painel p
    join painel k on k.codigo = p.codigo and k.data_publicacao <= p.t and k.data_publicacao >= p.t - interval 120 day
    left join curva c on c.codigo = k.codigo and c.m = k.m
    qualify row_number() over (partition by p.codigo, p.m order by k.data_publicacao desc, k.data desc) = 1
),
em as (select distinct cnpj_raiz, t from painel),
-- rating vigente em t e data do último rebaixamento (rating_num maior = pior)
rat0 as (
    select *, case when rating_num > lag(rating_num) over (partition by cnpj_raiz order by data) then data end as rebaixou
    from ratings where rating_num is not null
),
rat as (
    select e.cnpj_raiz, e.t, r.rating_num, r.outlook, r.watch, max(r.rebaixou) over (partition by e.cnpj_raiz, e.t) as ult_rebaix
    from em e join rat0 r on r.cnpj_raiz = e.cnpj_raiz and r.data <= e.t
    qualify row_number() over (partition by e.cnpj_raiz, e.t order by r.data desc) = 1
),
-- último balanço ENTREGUE até t, com no máximo 200 dias
bal as (
    select e.cnpj_raiz, e.t, (coalesce(b.divida, 0) - coalesce(b.caixa, 0)) / b.ativo_total as alav
    from em e join balancos b on b.cnpj_raiz = e.cnpj_raiz and b.ativo_total > 0
                             and b.data_entrega <= e.t and b.data_entrega >= e.t - interval 200 day
    qualify row_number() over (partition by e.cnpj_raiz, e.t order by b.data_entrega desc, b.ativo_total desc) = 1
),
agd as (
    select e.cnpj_raiz, e.t, count(*) as n
    from em e join assembleias a on a.cnpj_raiz = e.cnpj_raiz and a.data_entrega <= e.t and a.data_entrega > e.t - interval 180 day
    group by 1, 2
)
select p.* exclude (lag3, disc, spread_impl), pub.lag3, pub.disc, pub.spread_impl, pub.curva_preco, pub.curva_spread,
       (p.ix = 'DI')::int as ix_di, tr.trend6, rat.rating_num, rat.outlook, rat.watch,
       coalesce((date_diff('day', rat.ult_rebaix, p.t) < 183)::int, 0) as rebaixou_6m,
       bal.alav, coalesce(agd.n, 0) as assembleias_180d
from painel p
join pub using (codigo, m)
left join tendencia tr on tr.cnpj_raiz = p.cnpj_raiz and tr.t = p.t
left join rat on rat.cnpj_raiz = p.cnpj_raiz and rat.t = p.t
left join bal on bal.cnpj_raiz = p.cnpj_raiz and bal.t = p.t
left join agd on agd.cnpj_raiz = p.cnpj_raiz and agd.t = p.t
where pub.lag3 is not null and pub.disc is not null;
