-- 01 | Painel mensal: 1 linha por debênture x mês, com preço, duration, resultado (queda) e variáveis de preço.
-- Lê:    precos_debentures, cadastro_debentures, snd_caracteristicas, fluxos_pagamento, cdi
-- Grava: painel

create or replace table painel as
with mes as (                               -- último preço de cada mês
    select codigo, date_trunc('month', data)::date as m,
           max(data) as data, max_by(pct_par, data) as pct_par,
           max_by(duration_anos, case when duration_anos is not null then data end) as duration_anos,
           max_by(coalesce(data_publicacao, data), data) as data_publicacao
    from precos_debentures
    where pct_par between 5 and 200
    group by 1, 2
),
cad as (                                    -- emissor = 8 primeiros dígitos do CNPJ; só DI e IPCA
    select codigo, emissor, vencimento, left(lpad(cnpj_emissor, 14, '0'), 8) as cnpj_raiz,
           case when upper(indexador) like '%IPCA%' then 'IPCA' when upper(indexador) like '%DI%' then 'DI' end as ix
    from cadastro_debentures
),
base as (
    select p.*, last_day(p.m) as t, c.emissor, c.cnpj_raiz, c.ix, c.vencimento,
           s.* exclude (codigo, data_emissao_snd),
           date_diff('day', s.data_emissao_snd, last_day(p.m)) / 365.25 as idade,
           date_diff('day', last_day(p.m), c.vencimento) / 365.25 as vida_rest
    from mes p join cad c using (codigo) left join snd_caracteristicas s using (codigo)
    where c.ix is not null
),
-- ---------- duration: usa a informada; onde falta, calcula (Macaulay) pela agenda de pagamentos
taxas as (                                  -- CDI vigente em cada fim de mês
    select d.t, max_by(k.cdi, k.data) / 100 as cdi from (select distinct t from base) d join cdi k on k.data <= d.t group by d.t
),
juro as (
    select b.codigo, b.m, b.t, b.ix, least(greatest(coalesce(b.spread_em, 2), -1), 15) / 100 as s, x.cdi
    from base b left join taxas x using (t)
),
agenda as (                                 -- saldo = fração do valor nominal ainda não amortizada antes de cada parcela
    select *, 1 - coalesce(sum(amort_share) over (partition by codigo order by data rows between unbounded preceding and 1 preceding), 0) as saldo
    from fluxos_pagamento
),
fluxo as (                                  -- parcelas futuras de cada debênture x mês
    select j.codigo, j.m, f.amort_share as a, f.coupon, f.saldo, date_diff('day', j.t, f.data) / 365.25 as tau,
           case when j.ix = 'DI' then j.cdi + j.s else j.s + 0.04 end as r,        -- taxa de desconto
           case when j.ix = 'DI' then j.cdi + j.s else j.s end as c                -- cupom
    from juro j join agenda f on f.codigo = j.codigo and f.data > j.t
),
periodo as (                                -- per = anos de juros em cada parcela
    select *, coalesce(tau - lag(tau) over w, greatest(tau, coalesce(lead(tau) over w - tau, tau))) as per,
           first_value(saldo) over w as saldo_hoje
    from fluxo window w as (partition by codigo, m order by tau)
),
macaulay as (
    select codigo, m, sum(tau * pv) / nullif(sum(pv), 0) as dur_calc
    from (select codigo, m, tau, (a + coupon * saldo * (power(1 + c, per) - 1)) / power(1 + r, tau) as pv
          from periodo where saldo_hoje > 1e-6)
    group by 1, 2
),
calibra as (                                -- ajusta a calculada à convenção da informada, por indexador
    select ix, case when count(*) > 100 then regr_slope(duration_anos, dur_calc) else 1 end as b,
               case when count(*) > 100 then regr_intercept(duration_anos, dur_calc) else 0 end as a
    from base join macaulay using (codigo, m) where duration_anos is not null and dur_calc is not null group by ix
),
com_dur as (
    select b.*, coalesce(b.duration_anos,
                         case when d.dur_calc is not null then greatest(coalesce(k.a, 0) + coalesce(k.b, 1) * d.dur_calc, 0.01) end,
                         0.75 * b.vida_rest) as dur
    from base b left join macaulay d using (codigo, m) left join calibra k using (ix)
),
-- ---------- retornos de 3 meses: passado (variável) e futuro (resultado)
ret as (
    select p.*, case when p.dur <= 2 then 0 when p.dur <= 4 then 1 when p.dur <= 6 then 2 when p.dur > 6 then 3 end as faixa,
           f.pct_par / p.pct_par - 1 as ret3, f.data_publicacao as resultado_publicado,
           p.pct_par / a.pct_par - 1 as past3,
           p.spread_em + (100 - p.pct_par) / greatest(p.dur, 0.25) as spread_impl
    from com_dur p
    left join mes f on f.codigo = p.codigo and f.m = p.m + interval 3 month
    left join mes a on a.codigo = p.codigo and a.m = p.m - interval 3 month
),
-- ---------- "parecidas": mesmo mês, indexador e faixa de duration (mínimo 5 papéis)
rel as (
    select *, case when count(ret3)    over g >= 5 then ret3    - median(ret3)    over g end as rx3_cru,
              case when count(past3)   over g >= 5 then past3   - median(past3)   over g end as lag3,
              case when count(pct_par) over g >= 5 then pct_par - median(pct_par) over g end as disc
    from ret where faixa is not null
    window g as (partition by m, ix, faixa)
)
select * exclude (rx3_cru),
       case when rx3_cru is not null then least(greatest(rx3_cru, -0.95), 0.5) end as rx3,
       case when rx3_cru is not null then (rx3_cru < -0.05)::int end as queda        -- RESULTADO: caiu > 5% além das parecidas
from rel;
