-- 03 | Alerta diário: 1 linha por debênture x dia útil, com as 31 variáveis e o resultado (cai / sobe em 40 dias úteis).
-- Lê:    marcas_diarias, negocios, cadastro_debentures, mapa_emissor_acao, precos_acoes, fatores, ipe_eventos,
--        score_mensal (codigo, m, percentil)   saída do modelo mensal, fora da amostra
-- Grava: variaveis_diarias
-- A grade tem TODOS os dias para todos os papéis: assim "19 preceding" são sempre dias úteis, mesmo com buracos.

create or replace temp table cad as
select codigo, emissor, vencimento, left(lpad(cnpj_emissor, 14, '0'), 8) as cnpj_raiz,
       case when indexador like '%IPCA%' then 'IPCA' when indexador like '%DI%' then 'DI' end as ix
from cadastro_debentures where indexador like '%IPCA%' or indexador like '%DI%';

create or replace temp table marca as
select codigo, data, avg(pct) as pct from marcas_diarias join cad using (codigo) where pct is not null group by 1, 2;

create or replace temp table dias as
select data, row_number() over (order by data) as i from (select distinct data from marca);

-- ---------- retorno do dia menos a mediana das parecidas (indexador x prazo restante); rel = acumulado
create or replace temp table grade as
with g as (
    select c.*, d.data, d.i, m.pct, date_diff('day', d.data, c.vencimento) / 365.25 as prazo,
           ln(m.pct) - lag(ln(m.pct)) over (partition by c.codigo order by d.i) as dl
    from (select * from cad where codigo in (select codigo from marca)) c cross join dias d
    left join marca m on m.codigo = c.codigo and m.data = d.data
),
r as (
    select *, dl - median(dl) over (partition by data, ix, case when prazo < 2 then 0 when prazo < 4 then 1 when prazo < 6 then 2 else 3 end) as dr
    from g
)
select *, case when dr is not null then sum(dr) over (partition by codigo order by i) end as rel from r;

-- ---------- a própria debênture
create or replace temp table propria as
select *, rel - lag(rel, 5) over p as rel5, rel - lag(rel, 20) over p as rel20, rel - lag(rel, 60) over p as rel60,
       case when count(rel) over w10 >= 3  then rel - max(rel) over w10 end as pico,
       case when count(rel) over w60 >= 10 then rel - max(rel) over w60 end as dd60,
       case when count(dr)  over w20 >= 10 then stddev_samp(dr) over w20 end as vol20,
       avg(coalesce((abs(dl) < 1e-6)::int, 0)) over w20 as parado,
       lead(rel, 41) over p - lead(rel, 1) over p as fut                    -- RESULTADO: de amanhã até 40 dias úteis depois
from grade
window p as (partition by codigo order by i),
       w10 as (partition by codigo order by i rows between 9 preceding and current row),
       w20 as (partition by codigo order by i rows between 19 preceding and current row),
       w60 as (partition by codigo order by i rows between 59 preceding and current row);

-- ---------- outras debêntures do mesmo emissor ("irmãs")
create or replace temp table irmas as
with o as (
    select codigo, cnpj_raiz, i, rel5, rel20, count(rel) over e - (rel is not null)::int as n_irm,
           sum(rel5) over e - coalesce(rel5, 0) as s5, sum(rel20) over e - coalesce(rel20, 0) as s20,
           row_number() over (partition by cnpj_raiz, i order by rel5 nulls last, codigo) as k5,
           row_number() over (partition by cnpj_raiz, i order by rel20 nulls last, codigo) as k20
    from propria window e as (partition by cnpj_raiz, i)
)
select codigo, i, n_irm,                                                   -- a pior irmã: se a pior sou eu, usa a segunda pior
       case when n_irm > 0 then case when k5  = 1 then max(case when k5  = 2 then rel5  end) over e else min(rel5)  over e end end as irma_min5,
       case when n_irm > 0 then case when k20 = 1 then max(case when k20 = 2 then rel20 end) over e else min(rel20) over e end end as irma_min20,
       coalesce(s5, 0) / nullif(n_irm, 0) as irma_med5, coalesce(s20, 0) / nullif(n_irm, 0) as irma_med20
from o window e as (partition by cnpj_raiz, i);

-- ---------- negócios >= R$ 1 milhão contra a marca do dia ANTERIOR
create or replace temp table fluxo as
with n as (select codigo, data, avg(pct_par) as preco, avg(volume_brl) as vol from negocios group by 1, 2),
g as (
    select g.codigo, g.cnpj_raiz, g.i, g.pct, n.preco, coalesce(n.vol, 0) as vol,
           n.preco - lag(g.pct) over (partition by g.codigo order by g.i) as gap
    from grade g left join n on n.codigo = g.codigo and n.data = g.data
),
s as (
    select *, sum(coalesce(gap * vol, 0)) over w5 as gv5, sum(case when gap is not null then vol else 0 end) over w5 as v5,
           sum(coalesce(gap * vol, 0)) over w20 as gv20, sum(case when gap is not null then vol else 0 end) over w20 as v20,
           sum((gap < -0.25)::int) over w20 as abaixo, count(gap) over w20 as ndias,
           last_value(preco ignore nulls) over (partition by codigo order by i rows between 20 preceding and current row) as ultimo,
           ln(1 + sum(vol) over w20) - ln(1 + sum(vol) over w120 / 6) as volume20
    from g window w5 as (partition by codigo order by i rows between 4 preceding and current row),
                  w20 as (partition by codigo order by i rows between 19 preceding and current row),
                  w120 as (partition by codigo order by i rows between 119 preceding and current row)
)
select codigo, i, gv5 / nullif(v5, 0) as gap5, gv20 / nullif(v20, 0) as gap20, abaixo / nullif(ndias, 0) as dias_abaixo20,
       ultimo - pct as ultimo_vs_marca, volume20,
       sum(gv20) over (partition by cnpj_raiz, i) / nullif(sum(v20) over (partition by cnpj_raiz, i), 0) as gap_emissor20
from s;

-- ---------- ação do emissor contra o Ibovespa (repete o último preço por até 5 dias)
create or replace temp table acao as
with px as (
    select m.cnpj_raiz, a.data, ln(avg(a.fechamento)) as lp
    from precos_acoes a join (select distinct cnpj_raiz, ticker from mapa_emissor_acao) m using (ticker) group by 1, 2
),
cal as (select data from dias union select data from px),
ib as (
    select data, last_value(ibov ignore nulls) over (order by data rows between unbounded preceding and current row) as ibov
    from (select cal.data, f.ibov from cal left join fatores f on f.data = cal.data)
),
g as (
    select e.cnpj_raiz, ib.data, last_value(px.lp - ln(ib.ibov) ignore nulls)
               over (partition by e.cnpj_raiz order by ib.data rows between 5 preceding and current row) as x
    from (select distinct cnpj_raiz from px where cnpj_raiz in (select cnpj_raiz from cad)) e cross join ib
    left join px on px.cnpj_raiz = e.cnpj_raiz and px.data = ib.data
)
select g.cnpj_raiz, d.i, x - lag(x, 5) over p as acao5, x - lag(x, 20) over p as acao20, x - lag(x, 60) over p as acao60,
       case when count(x) over w >= 60 then x - max(x) over w end as acao_dd
from g join dias d on d.data = g.data
window p as (partition by g.cnpj_raiz order by d.i), w as (partition by g.cnpj_raiz order by d.i rows between 249 preceding and current row);

-- ---------- documentos na CVM nos últimos 10 e 60 dias úteis (evento em dia sem marca conta no dia seguinte com marca)
create or replace temp table cvm as
with e as (
    select v.cnpj_raiz, v.data, v.stress, v.agd, coalesce(min(d.i), (select max(i) from dias)) as i
    from (select *, row_number() over () as id from ipe_eventos) v left join dias d on d.data >= v.data
    group by v.id, v.cnpj_raiz, v.data, v.stress, v.agd
)
select e.cnpj_raiz, d.i,
       sum(case when d.i - e.i < 10 then e.stress else 0 end) as stress10, sum(e.stress) as stress60,
       sum(case when d.i - e.i < 10 then e.agd else 0 end) as agd10, sum(e.agd) as agd60
from e join dias d on d.i between e.i and e.i + 59
group by 1, 2;

-- ---------- tudo junto
create or replace table variaveis_diarias as
select p.data, p.codigo, p.emissor, p.cnpj_raiz, p.rel5, p.rel20, p.rel60, p.pico, p.dd60, p.vol20, p.parado, p.pct, p.prazo,
       r.irma_min5, r.irma_med5, r.irma_min20, r.irma_med20, r.n_irm,
       f.gap5, f.gap20, f.dias_abaixo20, f.ultimo_vs_marca, f.volume20, f.gap_emissor20,
       a.acao5, a.acao20, a.acao60, a.acao_dd,
       coalesce(c.stress10, 0) as stress10, coalesce(c.stress60, 0) as stress60, coalesce(c.agd10, 0) as agd10, coalesce(c.agd60, 0) as agd60,
       amp.amplitude, (p.ix = 'DI')::int as ix_di, s.percentil, p.fut,
       case when p.fut is not null then (p.fut <= ln(0.97))::int end as cai,
       case when p.fut is not null then (p.fut >= ln(1.03))::int end as sobe
from propria p
join irmas r on r.codigo = p.codigo and r.i = p.i
join fluxo f on f.codigo = p.codigo and f.i = p.i
left join acao a on a.cnpj_raiz = p.cnpj_raiz and a.i = p.i
left join cvm c on c.cnpj_raiz = p.cnpj_raiz and c.i = p.i
left join (select i, sum((rel20 < ln(0.97))::int) / nullif(count(rel20), 0) as amplitude from propria group by i) amp on amp.i = p.i
left join score_mensal s on s.codigo = p.codigo and s.m = date_trunc('month', p.data) - interval 1 month    -- score do mês ANTERIOR
where p.pct is not null and p.data >= date '2020-07-01';
