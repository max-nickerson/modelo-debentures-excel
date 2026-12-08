"""Roda os modelos com as variáveis feitas em SQL (DuckDB, sem servidor). Explicação no README.md desta pasta.

    pip install duckdb pandas numpy lightgbm openpyxl xlsxwriter pyarrow
    python roda_sql.py --dados C:/caminho/dados_debentures      pasta de parquets ou .xlsx, no formato do modelo_debentures.py
    python roda_sql.py --piloto C:/caminho/piloto.xlsx          só o preço justo (04_preco_justo.sql)

Grava tudo em debentures.duckdb (--banco muda o lugar): variaveis_mensais, score_mensal, lista_risco, variaveis_diarias,
alertas, preco_justo.
"""
import argparse, sys
from pathlib import Path
import duckdb, numpy as np, pandas as pd

AQUI = Path(__file__).resolve().parent
sys.path[:0] = [str(AQUI.parent), str(AQUI.parent / 'piloto')]


def sql(con, arq): con.execute((AQUI / arq).read_text(encoding='utf-8'))


def le(con, q):
    x = con.execute(q).df()
    return x.astype({c: 'float64' for c in x if pd.api.types.is_numeric_dtype(x[c]) or pd.api.types.is_bool_dtype(x[c])})


def grava(con, nome, df):
    con.register('_df', df); con.execute(f'create or replace table {nome} as select * from _df'); con.unregister('_df')


def carrega(con, fonte):
    """Tabelas de entrada. No seu banco, troque por views com estes nomes de tabelas e colunas (README, passo 1)."""
    T = MD.le_tabelas(fonte)
    if not T: sys.exit(f'Não achei nenhuma tabela em {fonte}')
    for k, (_, cols, _) in MD.ABAS.items():
        x = MD.normaliza(T.get(k, pd.DataFrame(columns=cols))).reindex(columns=cols)
        data = [c for c in x if c.startswith('data') or c == 'vencimento']
        grava(con, k, x.astype({c: 'datetime64[us]' if c in data else 'string' if c in MD.IDS else 'float64' for c in x}))
        for c in data: con.execute(f'alter table {k} alter {c} type date')


def mensal(con):
    sql(con, '01_painel_mensal.sql')
    # o que não compensa fazer em SQL: a curva spline por mês x indexador e a regressão móvel da ação contra o mercado
    P = le(con, 'select codigo, m, t, ix, dur, pct_par, spread_impl from painel')
    P['curva_preco'], P['curva_spread'] = MD.residuo_curva(P, 'pct_par'), MD.residuo_curva(P, 'spread_impl')
    grava(con, 'curva', P[['codigo', 'm', 'curva_preco', 'curva_spread']])
    D = {k: le(con, f'select * from {k}') for k in ('precos_acoes', 'mapa_emissor_acao', 'fatores')}
    tr = MD.tendencia(D, sorted(P.t.unique())).rename(columns={'root': 'cnpj_raiz'})
    grava(con, 'tendencia', tr.astype({'cnpj_raiz': 'string', 't': 'datetime64[us]', 'trend6': float}))
    sql(con, '02_variaveis_mensais.sql')

    P = le(con, 'select * from variaveis_mensais order by codigo, m')
    if P.m.nunique() < 24: sys.exit('Histórico curto: o modelo mensal precisa de pelo menos 2 anos de preços.')
    P['m'] = P.m.dt.to_period('M')
    P, C = MD.variaveis(P)                                          # rankings dentro do mês
    out, ult = [], P.m.max()
    for a in range(2020, ult.year + 1):                             # treina só com resultado já PUBLICADO antes do ano testado
        tr = P[(P.resultado_publicado < f'{a}-01-01') & P.queda.notna()]
        if tr.queda.sum() >= 20: out.append(MD.pontua(P, C, tr, P[P.m.dt.year == a]))
    R = pd.concat(out)
    grava(con, 'score_mensal', R.assign(m=R.m.dt.to_timestamp())[['codigo', 'm', 'ix', 'queda', 'rx3', 'p_C', 'p_G', 'percentil']])
    T = R[R.queda.notna() & (R.m.dt.year >= 2021)]
    if len(T):
        v = T.percentil >= .9
        print(f'Mensal, fora da amostra 2021+: AUC {MD.auc(T.queda.values, T.percentil.values):.3f} | queda forte no vermelho '
              f'{T.queda[v].mean():.1%} vs {T.queda.mean():.1%} no geral | vermelho pega {T.queda[v].sum() / T.queda.sum():.0%} das quedas')
    L = MD.pontua(P, C, P[P.queda.notna()], P[P.m == ult])
    L['faixa'] = np.select([L.percentil >= .9, L.percentil >= .7], ['VERMELHO', 'AMARELO'], 'normal')
    L = L.sort_values('percentil', ascending=False)[['emissor', 'codigo', 'ix', 'pct_par', 'dur', 'faixa', 'percentil', 'p_C', 'p_G']]
    grava(con, 'lista_risco', L); print(f'\nlista_risco de {ult}:\n{L.head(15).round(3).to_string(index=False)}')


def diario(con):
    n = con.execute('select count(distinct data) from marcas_diarias').fetchone()[0]
    if n < 252 + MD.H: print(f'\nAlerta diário pulado: precisa de {252 + MD.H} dias em marcas_diarias, há {n}'); return
    sql(con, '03_variaveis_diarias.sql')
    X = le(con, 'select * from variaveis_diarias order by data, codigo')
    m1, m2 = MD.treina(X)
    h = X[(X.data == X.data.max()) & (X.pico >= np.log(1 + MD.PICO))].copy()      # só quem ainda não está caindo
    h['p_cai'], h['p_dir'] = m1.predict(h[MD.F]), m2.predict(h[MD.F])
    h['nivel'] = np.select([(h.p_cai >= c) & (h.p_dir >= MD.DIRECAO) for c in (MD.ALERTA, MD.ATENCAO)], ['ALERTA', 'atenção'], '')
    h = h.sort_values('p_cai', ascending=False)[['data', 'emissor', 'codigo', 'nivel', 'p_cai', 'p_dir', 'pct', 'rel20', 'gap5', 'acao_dd', 'percentil']]
    grava(con, 'alertas', h); print(f'\nalertas de {h.data.max():%d/%m/%Y}:\n{h.head(15).round(3).to_string(index=False)}')


def piloto(con, arq):
    import piloto as PL
    P, M, K = PL.carrega(arq)                                       # as mesmas conferências de preenchimento do piloto
    num = lambda x, cs: x.astype({c: float for c in cs})
    grava(con, 'papeis', num(P.reset_index()[['codigo', 'emissor', 'indexador', 'taxa_emissao', 'alvo']], ['taxa_emissao']))
    grava(con, 'marcas', num(M[['data', 'codigo', 'taxa', 'percent_pu_par', 'duration']], ['taxa', 'percent_pu_par', 'duration']))
    grava(con, 'mercado', num(K.reset_index()[['data', 'ntnb5', 'ntnb10']], ['ntnb5', 'ntnb10']))
    sql(con, '04_preco_justo.sql')
    print(le(con, 'select * from preco_justo where alvo = 1 and data = (select max(data) from preco_justo) order by codigo').round(2).to_string(index=False))


if __name__ == '__main__':
    a = argparse.ArgumentParser(); a.add_argument('--dados'); a.add_argument('--piloto'); a.add_argument('--banco', default='debentures.duckdb')
    a = a.parse_args()
    if not (a.dados or a.piloto): sys.exit(__doc__)
    con = duckdb.connect(a.banco)
    if a.dados:
        import modelo_debentures as MD
        carrega(con, a.dados); mensal(con); diario(con)
    if a.piloto: piloto(con, a.piloto)
