-- 04 | Preço justo pelas outras debêntures do emissor (o mesmo cálculo do piloto/piloto.py). É SQL do começo ao fim.
-- Lê:    papeis  (codigo, emissor, indexador, taxa_emissao, alvo)
--        marcas  (data, codigo, taxa, percent_pu_par, duration)   taxa OU percent_pu_par em cada dia; se houver as duas, vale a taxa
--        mercado (data, ntnb5, ntnb10)
-- Grava: preco_justo (1 linha por papel x dia)

create or replace table preco_justo as
with m as (                                 -- zero = não preenchido; taxas em fração
    select data, codigo, nullif(taxa, 0) / 100 as taxa, nullif(percent_pu_par, 0) / 100 as pct, nullif(duration, 0) as dur from marcas
),
grade as (
    select d.data, p.codigo, p.emissor, p.indexador, p.alvo, p.taxa_emissao / 100 as em, m.taxa, m.pct,
           greatest(coalesce(                                                  -- sem duration no dia: a última; se ainda não há, a primeira
               last_value(m.dur ignore nulls) over (partition by p.codigo order by d.data rows between unbounded preceding and current row),
               first_value(m.dur ignore nulls) over (partition by p.codigo order by d.data rows between current row and unbounded following)), 0.1) as dur
    from papeis p cross join (select distinct data from m) d left join m on m.codigo = p.codigo and m.data = d.data
),
conv as (                                   -- taxa <-> % do par: pct = ((1 + taxa) / (1 + taxa_emissao)) ^ (-duration)
    select *, coalesce(taxa, case when pct is not null and em is not null and dur is not null then least((1 + em) * power(pct, -1 / dur) - 1, 1) end) * 10000 as bps0,
           ln(pct) as lp_pct, -dur * ln((1 + taxa) / (1 + em)) as lp_taxa,
           case when taxa is not null then 'taxa' when pct is not null then 'percent' end as modo0
    from grade
),
ntnb as (                                   -- repete a NTN-B por até 5 dias
    select data, last_value(ntnb5 ignore nulls) over w as n5, last_value(ntnb10 ignore nulls) over w as n10
    from (select c.data, k.ntnb5, k.ntnb10 from (select data from mercado union select data from m) c left join mercado k on k.data = c.data)
    window w as (order by data rows between 5 preceding and current row)
),
base as (
    select c.*, case when lp_pct is null or abs(lp_pct - lp_taxa) > 0.05 then lp_taxa else lp_pct end as lp0,    -- as duas não combinam: vale a taxa
           case when c.indexador = 'IPCA' then 100 * (n.n5 + (n.n10 - n.n5) * (least(greatest(c.dur, 2), 10) - 5) / 5) else 0 end as ntnb_bps
    from conv c left join ntnb n on n.data = c.data
),
s as (                                      -- s = spread em bps (DI: a taxa; IPCA: taxa menos NTN-B); l = log do preço. Repete a marca por até 3 dias
    select *, last_value(bps0 ignore nulls) over w3 - ntnb_bps as s, last_value(lp0 ignore nulls) over w3 as l,
           last_value(modo0 ignore nulls) over w as marcado_por, last_value(taxa ignore nulls) over w as taxa_ult,
           last_value(lp0 ignore nulls) over w as l_ult, max(case when modo0 is not null then data end) over w as ultima_marca
    from base
    window w  as (partition by codigo order by data rows between unbounded preceding and current row),
           w3 as (partition by codigo order by data rows between 3 preceding and current row)
),
pares as (                                  -- irmãs: mesmo emissor e indexador; se não houver, qualquer papel do emissor
    select a.codigo, b.codigo as irma
    from papeis a join papeis b on b.emissor = a.emissor and b.codigo <> a.codigo
    qualify b.indexador = a.indexador or max((b.indexador = a.indexador)::int) over (partition by a.codigo) = 0
),
dist as (                                   -- irmã hoje + distância normal até ela (mediana de 120 dias úteis, mínimo 40 em comum)
    select a.codigo, a.data,
           i.s + case when count(a.s - i.s) over w >= 40 then median(a.s - i.s) over w end as justo_s,
           i.l + case when count(a.l - i.l) over w >= 40 then median(a.l - i.l) over w end as justo_l
    from pares p join s a on a.codigo = p.codigo join s i on i.codigo = p.irma and i.data = a.data
    window w as (partition by p.codigo, p.irma order by a.data rows between 119 preceding and current row)
),
justo as (select codigo, data, median(justo_s) as justo_s, median(justo_l) as justo_l from dist group by 1, 2)
select s.data, s.codigo, s.emissor, s.alvo, s.ultima_marca, s.marcado_por, s.dur,
       case when marcado_por = 'taxa' then 100 * taxa_ult end as taxa,
       case when marcado_por = 'percent' then 100 * exp(l_ult) end as percent_pu_par,
       case when marcado_por = 'taxa' then (justo_s + ntnb_bps) / 100 end as justo_taxa,
       case when marcado_por = 'percent' then 100 * exp(justo_l) end as justo_percent,
       case when marcado_por = 'taxa' then 10000 * taxa_ult - ntnb_bps - justo_s end as desvio_bps,
       100 * (exp(case when marcado_por = 'taxa' then s.dur * ln((1 + taxa_ult) / (1 + (justo_s + ntnb_bps) / 10000))
                       else justo_l - l_ult end) - 1) as desvio_preco_pct        -- positivo = barato
from s left join justo j on j.codigo = s.codigo and j.data = s.data
where marcado_por is not null;
