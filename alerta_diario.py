"""
ALERTA DIÁRIO DE QUEDA DE DEBÊNTURES (rodar todo dia útil à noite, depois do arquivo da ANBIMA)

Prevê DIREÇÃO, não volatilidade: se a marca ANBIMA vai TERMINAR os próximos 40 dias úteis >= 3% abaixo de onde está
amanhã (relativa à mediana do mesmo indexador e faixa de prazo; medida a partir do fechamento de AMANHÃ, sempre sobra
1 dia para agir). Só alerta quem ainda não está caindo (>= -2% do pico de 10 dias).

Dois modelos LightGBM, retreinados a cada execução com o que já tem resultado conhecido:
  P(cai)          chance de terminar >= 3% abaixo
  P(cai | anda)   entre as que andam >= 3% para algum lado, chance de ser para baixo  (o filtro de DIREÇÃO)
ALERTA = P(cai) >= 0,4 e P(cai|anda) >= 0,6 ; atenção = P(cai) >= 0,3 e P(cai|anda) >= 0,6.
Sem o filtro de direção o alerta pegava volatilidade (papéis que andam muito para os dois lados).

Variáveis (até o fechamento de hoje): negócios >= R$1 mi abaixo da marca (5/20 dias, último negócio, % de dias abaixo,
do emissor), nível de preço, momentum e drawdown da marca (5/20/60 dias), volatilidade, marca parada, prazo, irmãs (outras
debêntures do emissor), ação vs Ibovespa (5/20/60 dias e drawdown de 1 ano), CVM (fato relevante de stress, assembleia de
debenturistas; 10 e 60 dias), amplitude do mercado e o risco mensal (modelo_queda_debentures).

Qualidade fora da amostra: ver saida/backtest_alerta.txt (rodar com --backtest).
60%+ de acerto com alguns dias de antecedência NÃO foi alcançado com dados públicos (testado).

Uso:
  python alerta_diario.py              atualiza marcas, negócios, CVM e ações; gera saida/alertas_AAAA-MM-DD.csv
  python alerta_diario.py --backtest   qualidade ano a ano (walk-forward) -> saida/backtest_alerta.txt
  python alerta_diario.py --sem-baixar só recalcula com o que já está em dados/
"""
import argparse, io, sys, zipfile
from pathlib import Path
import numpy as np, pandas as pd, requests, lightgbm as lgb
import modelo_queda_debentures as M

AQUI = Path(__file__).resolve().parent; DADOS, SAIDA = AQUI / 'dados', AQUI / 'saida'
IT = AQUI.parent
ARQ_ANBIMA = IT / 'debenture-timing' / 'data' / 'anbima_daily_archive'       # tarefa agendada "ANBIMA debenture daily archive"
CB = IT / 'credit-backtest' / 'data' / 'clean'                               # histórico (só para semear na 1ª vez)
H, K, PICO = 40, 0.03, -0.02
ALERTA, ATENCAO, DIRECAO = 0.4, 0.3, 0.6
VOL_MIN = 1e6
STRESS = (r'recupera|reestrutur|assessor financeiro|waiver|vencimento antecipado|standstill|inadimpl|renegocia|repactua|default|'
          r'covenant|morat|reperfil|anu[eê]ncia|pedido de|plano de recup')
PRM = dict(objective='binary', learning_rate=.03, verbose=-1, seed=0, feature_fraction=.7, bagging_fraction=.7, bagging_freq=1, lambda_l2=10)
P_CAI, P_DIR = dict(PRM, num_leaves=15, min_data_in_leaf=500), dict(PRM, num_leaves=7, min_data_in_leaf=300)
nbr = lambda s: pd.to_numeric(s.astype(str).str.strip().str.replace('.', '', regex=False).str.replace(',', '.'), errors='coerce')


# ------------------------------------------------------------------ atualização dos dados diários
def le_arquivo_anbima(f):
    t = open(f, encoding='latin1').read().splitlines()
    i = next(k for k, l in enumerate(t) if l.startswith('C') and '@' in l)
    x = pd.read_csv(io.StringIO('\n'.join(t[i:])), sep='@', dtype=str)
    d = pd.to_datetime(f.stem[2:], format='%y%m%d')
    return pd.DataFrame({'codigo': x.iloc[:, 0].str.strip(), 'data': d, 'pct': nbr(x.iloc[:, 11]), 'pu': nbr(x.iloc[:, 10])})


def atualiza_marcas():
    f = DADOS / 'marcas_diarias.parquet'
    if f.exists():
        A = pd.read_parquet(f)
    else:                                                    # semente: histórico ANBIMA do credit-backtest
        A = pd.read_parquet(CB / 'anbima_hist.parquet', columns=['code', 'date', 'pu_par', 'pu_ind'])
        A = pd.DataFrame({'codigo': A.code, 'data': A.date, 'pct': A.pu_ind / A.pu_par * 100, 'pu': A.pu_ind})
        A = A[(A.data >= '2019-06-01')]
    ult = A.data.max()
    novos = [le_arquivo_anbima(g) for g in sorted(ARQ_ANBIMA.glob('db*.txt')) if pd.to_datetime(g.stem[2:], format='%y%m%d') > ult]
    if novos:
        A = pd.concat([A] + novos)
    A = A[np.isfinite(A.pct) & A.pct.between(5, 200)].drop_duplicates(['codigo', 'data'], keep='last')
    A.to_parquet(f, index=False)
    print(f'  marcas ANBIMA: até {A.data.max().date()} ({len(novos)} dias novos)')
    return A


def atualiza_negocios(A):
    """Negócios B3 (balcão) do dia: VWAP dos negócios >= R$ 1 mi, em % do PU par da ANBIMA do dia."""
    f = DADOS / 'negocios.csv'
    N = pd.read_csv(f, sep=';', decimal=',', parse_dates=['data'])
    par = A.assign(pu_par=A.pu / A.pct * 100)[['codigo', 'data', 'pu_par']].dropna().sort_values('data')
    novos = []
    for d in pd.bdate_range(N.data.max() + pd.Timedelta(days=1), A.data.max()):
        try:
            r = requests.post('https://arquivos.b3.com.br/bdi/table/export/csv?lang=pt-BR', timeout=300, headers={'User-Agent': 'Mozilla/5.0'},
                              json={'Name': 'Trade', 'Date': f'{d:%Y-%m-%d}', 'FinalDate': f'{d:%Y-%m-%d}', 'ClientId': '', 'Filters': {}})
            t = r.content.decode('latin1').splitlines()
            i = next((k for k, l in enumerate(t) if l.count(';') > 5), None)
            if i is None: continue
            x = pd.read_csv(io.StringIO('\n'.join(t[i:])), sep=';', dtype=str)
            x.columns = ['tipo', 'emissor', 'cod', 'qtd', 'pu', 'vol', 'taxa', 'origem', 'hora', 'data', 'id', 'isn', 'liq', 'situacao'][:x.shape[1]]
            x = x[x.tipo.eq('DEB') & ~x.situacao.fillna('').str.contains('Cancel')]
            x = pd.DataFrame({'data': d, 'codigo': x.cod.str.upper(), 'pu': nbr(x.pu), 'vol': nbr(x.vol)}).query('vol >= @VOL_MIN')
            if x.empty: continue
            x = pd.merge_asof(x.sort_values('data'), par, on='data', by='codigo', direction='backward', tolerance=pd.Timedelta(days=7)).dropna()
            g = x.assign(pv=x.pu * x.vol).groupby(['data', 'codigo']).agg(pv=('pv', 'sum'), volume_brl=('vol', 'sum'), pu_par=('pu_par', 'last'))
            novos.append(pd.DataFrame({'pct_par': g.pv / g.volume_brl / g.pu_par * 100, 'volume_brl': g.volume_brl}).reset_index())
        except Exception as e:
            print('  B3 falhou em', d.date(), type(e).__name__)
    if novos:
        N = pd.concat([N] + novos).drop_duplicates(['data', 'codigo'], keep='last')
        N.to_csv(f, sep=';', decimal=',', index=False)
    print(f'  negócios B3: até {N.data.max().date()} ({len(novos)} dias novos)')
    return N


def atualiza_ipe():
    """Documentos da CVM (IPE): só os de stress (fato relevante/comunicado com palavras de reestruturação) e assembleias de debenturistas."""
    f = DADOS / 'ipe_eventos.csv'
    def marca(cat, tipo, assunto, root, data):
        txt = (cat.fillna('') + ' ' + tipo.fillna('') + ' ' + assunto.fillna('')).str.lower()
        e = pd.DataFrame({'root': root, 'data': pd.to_datetime(data, errors='coerce').dt.normalize(),
                          'stress': txt.str.contains(STRESS).astype(int),
                          'agd': (txt.str.contains('debenturista') & cat.fillna('').str.contains('Assembleia')).astype(int)})
        return e[(e.stress + e.agd > 0) & e.data.notna()]
    if f.exists():
        E = pd.read_csv(f, sep=';', dtype={'root': str}, parse_dates=['data'])
    else:
        I = pd.read_parquet(CB / 'ipe.parquet', columns=['root', 'delivered', 'category', 'type', 'subject'])
        E = marca(I.category, I.type, I.subject, I.root, I.delivered)
    hoje = pd.Timestamp.today()
    for ano in sorted({hoje.year, (hoje - pd.Timedelta(days=20)).year}):
        try:
            z = zipfile.ZipFile(io.BytesIO(requests.get(f'https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/IPE/DADOS/ipe_cia_aberta_{ano}.zip',
                                                        timeout=300).content))
            d = pd.read_csv(z.open(z.namelist()[0]), sep=';', encoding='latin1', dtype=str)
            E = pd.concat([E, marca(d.Categoria, d.Tipo, d.Assunto, M.raiz(d.CNPJ_Companhia), d.Data_Entrega)])
        except Exception as e:
            print('  CVM IPE falhou', ano, type(e).__name__)
    E = E.drop_duplicates(); E.to_csv(f, sep=';', index=False)
    print(f'  CVM (IPE): até {E.data.max().date()}')
    return E


def score_mensal():
    """Percentil do modelo mensal, fora da amostra (walk-forward); recalcula quando entra um mês novo."""
    f = DADOS / 'score_mensal.csv'
    precos = pd.read_csv(DADOS / 'precos_debentures.csv', sep=';', usecols=['data'], parse_dates=['data'])
    ult = precos.data.max().to_period('M')
    if f.exists():
        S = pd.read_csv(f, sep=';', decimal=',')
        S['m'] = pd.PeriodIndex(S.m, freq='M')
        if S.m.max() >= ult:
            return S
    print('  recalculando o score mensal (walk-forward)...')
    import contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        D, P, C, _ = M.prepara()
    out = []
    for y in range(2020, int(P.ano.max()) + 1):
        tr = P[(P.m <= pd.Period(f'{y}-01', 'M') - 4) & P.queda.notna()]
        if tr.queda.sum() >= 20:
            out.append(M.pontua(P, C, tr, P[P.ano == y])[['codigo', 'm', 'percentil']])
    S = pd.concat(out); S.assign(m=S.m.astype(str)).to_csv(f, sep=';', decimal=',', index=False)
    return S


# ------------------------------------------------------------------ painel diário (pivots data x debênture)
def painel(A, N, E, S):
    cad = pd.read_csv(DADOS / 'cadastro_debentures.csv', sep=';', dtype=str).drop_duplicates('codigo')
    cad['root'] = M.raiz(cad.cnpj_emissor)
    cad['ix'] = np.where(cad.indexador.str.contains('IPCA', na=False), 'IPCA', np.where(cad.indexador.str.contains('DI', na=False), 'DI', None))
    cad['venc'] = M.data(cad.vencimento)
    cad = cad[cad.ix.notna()].set_index('codigo')
    W = A[A.codigo.isin(cad.index)].pivot_table(index='data', columns='codigo', values='pct').sort_index()
    dias, cols = W.index, W.columns
    ix, root = cad.ix.reindex(cols), cad.root.reindex(cols)
    L = np.log(W); dl = L.diff()
    # pares: mesmo indexador e faixa de prazo restante (<2, 2-4, 4-6, >6 anos), mediana do dia
    prazo = pd.DataFrame((cad.venc.reindex(cols).values[None, :] - dias.values[:, None]).astype('timedelta64[D]').astype(float) / 365.25,
                         index=dias, columns=cols)
    grp = ix.values[None, :].astype(str) + np.digitize(prazo.values, [2, 4, 6]).astype(str)
    med = np.full(dl.shape, np.nan); dv = dl.values
    for i in range(1, len(dias)):
        ok = np.isfinite(dv[i])
        if ok.any():
            med[i] = pd.Series(grp[i]).map(pd.Series(dv[i][ok]).groupby(grp[i][ok]).median()).values
    dr = dl - np.nan_to_num(med)
    rel = dr.cumsum().where(W.notna())
    f = {'fut': rel.shift(-(H + 1)) - rel.shift(-1)}                 # retorno relativo de amanhã até d+H+1 (só para treino)
    f['rel5'], f['rel20'], f['rel60'] = rel - rel.shift(5), rel - rel.shift(20), rel - rel.shift(60)
    f['pico'] = rel - rel.rolling(10, min_periods=3).max()
    f['dd60'] = rel - rel.rolling(60, min_periods=10).max()
    f['vol20'] = dr.rolling(20, min_periods=10).std()
    f['parado'] = (dl.abs() < 1e-6).astype(float).rolling(20, min_periods=5).mean()
    f['pct'], f['prazo'] = W, prazo
    # irmãs (outras debêntures do mesmo emissor)
    n_irm = rel.notna().T.groupby(root.values).transform('sum').T - rel.notna()
    for k in (5, 20):
        r = f[f'rel{k}']
        mn1 = r.T.groupby(root.values).transform('min').T
        mn2 = r.T.groupby(root.values).transform(lambda s: s.nsmallest(2).iloc[-1] if s.notna().sum() > 1 else np.nan).T
        f[f'irma_min{k}'] = mn1.where(r > mn1, mn2).where(n_irm > 0)
        f[f'irma_med{k}'] = (r.fillna(0).T.groupby(root.values).transform('sum').T - r.fillna(0)) / n_irm.replace(0, np.nan)
    f['n_irm'] = n_irm
    # negócios >= R$ 1 mi vs a marca do dia anterior (a marca ANBIMA anda atrás dos negócios)
    Nn = N[N.codigo.isin(cols)]
    Tp = Nn.pivot_table(index='data', columns='codigo', values='pct_par').reindex(index=dias, columns=cols)
    Tv = Nn.pivot_table(index='data', columns='codigo', values='volume_brl').reindex(index=dias, columns=cols)
    gap = Tp - W.shift(1); gv, vv = (gap * Tv).fillna(0), Tv.where(gap.notna()).fillna(0)
    f['gap5'] = gv.rolling(5).sum() / vv.rolling(5).sum().replace(0, np.nan)
    f['gap20'] = gv.rolling(20).sum() / vv.rolling(20).sum().replace(0, np.nan)
    f['dias_abaixo20'] = (gap < -.25).astype(float).rolling(20, min_periods=1).sum() / gap.notna().astype(float).rolling(20, min_periods=1).sum().replace(0, np.nan)
    f['ultimo_vs_marca'] = Tp.ffill(limit=20) - W
    f['volume20'] = np.log1p(Tv.fillna(0).rolling(20).sum()) - np.log1p(Tv.fillna(0).rolling(120, min_periods=20).sum() / 6)
    f['gap_emissor20'] = (gv.rolling(20).sum().T.groupby(root.values).transform('sum').T /
                          vv.rolling(20).sum().T.groupby(root.values).transform('sum').T.replace(0, np.nan))
    # ação do emissor (ou controlador) vs Ibovespa
    pa = pd.read_csv(DADOS / 'precos_acoes.csv', sep=';', decimal=',', parse_dates=['data'])
    mapa = pd.read_csv(DADOS / 'mapa_emissor_acao.csv', sep=';', dtype=str); mapa['root'] = M.raiz(mapa.cnpj_raiz)
    ib = pd.read_csv(DADOS / 'fatores.csv', sep=';', decimal=',', parse_dates=['data']).set_index('data').ibov
    lp = pa.merge(mapa[['ticker', 'root']].drop_duplicates(), on='ticker').pivot_table(index='data', columns='root', values='fechamento')
    lp = np.log(lp).sub(np.log(ib.reindex(lp.index).ffill()), axis=0)
    lp = lp.reindex(lp.index.union(dias)).ffill(limit=5).reindex(dias)
    pr = lambda df: df.reindex(columns=root.values).set_axis(cols, axis=1)
    for k in (5, 20, 60):
        f[f'acao{k}'] = pr(lp - lp.shift(k))
    f['acao_dd'] = pr(lp - lp.rolling(250, min_periods=60).max())
    # CVM
    for col, jan in (('stress', 10), ('stress', 60), ('agd', 10), ('agd', 60)):
        e = E[E[col] == 1].copy(); e['i'] = np.minimum(dias.searchsorted(e.data), len(dias) - 1)
        e = e.assign(d=dias[e.i], v=1).pivot_table(index='d', columns='root', values='v', aggfunc='sum').reindex(dias).fillna(0)
        f[f'{col}{jan}'] = pr(e.rolling(jan, min_periods=1).sum()).fillna(0)
    amp = (f['rel20'] < np.log(.97)).sum(axis=1) / f['rel20'].notna().sum(axis=1)
    X = pd.concat({k: v.stack(future_stack=True) for k, v in f.items()}, axis=1).reset_index()
    X.columns = ['data', 'codigo'] + list(f)
    X = X[X.pct.notna()]
    X['amplitude'] = X.data.map(amp)
    X['ix_di'] = (X.codigo.map(cad.ix) == 'DI').astype(float)
    X['root'], X['emissor'] = X.codigo.map(cad.root), X.codigo.map(cad.emissor)
    X['m'] = X.data.dt.to_period('M') - 1                        # score do fim do mês anterior
    X = X.merge(S, on=['codigo', 'm'], how='left').drop(columns='m')
    X['cai'] = (X.fut <= np.log(1 - K)).astype(float).where(X.fut.notna())
    X['sobe'] = (X.fut >= np.log(1 + K)).astype(float).where(X.fut.notna())
    return X[X.data >= '2020-07-01'].reset_index(drop=True)


F = ['rel5', 'rel20', 'rel60', 'pico', 'dd60', 'vol20', 'parado', 'pct', 'prazo', 'irma_min5', 'irma_med5', 'irma_min20', 'irma_med20',
     'n_irm', 'gap5', 'gap20', 'dias_abaixo20', 'ultimo_vs_marca', 'volume20', 'gap_emissor20', 'acao5', 'acao20', 'acao60', 'acao_dd',
     'stress10', 'stress60', 'agd10', 'agd60', 'amplitude', 'ix_di', 'percentil']


def treina(tr):
    """P(cai) em todas as linhas com resultado; P(cai|anda) só nas que andaram >= K para algum lado."""
    tr = tr[tr.fut.notna()]
    m1 = lgb.train(P_CAI, lgb.Dataset(tr[F], tr.cai), 300)
    b = tr[(tr.cai + tr.sobe) > 0]
    m2 = lgb.train(P_DIR, lgb.Dataset(b[F], b.cai), 300)
    return m1, m2


def independentes(df, dias):
    a = df.sort_values(['codigo', 'data']).copy(); a['i'] = dias.get_indexer(a.data); keep, ult = [], {}
    for c, i in zip(a.codigo, a.i):
        ok = c not in ult or i - ult[c] >= 21; keep.append(ok)
        if ok: ult[c] = i
    return a[np.array(keep, bool)]


def backtest(X):
    dias = pd.Index(sorted(X.data.unique())); X = X.copy(); X['ano'] = X.data.dt.year
    X['p_cai'] = np.nan; X['p_dir'] = np.nan
    for a in range(2022, int(X.ano.max()) + 1):
        m1, m2 = treina(X[X.data < pd.Timestamp(f'{a}-01-01') - pd.Timedelta(days=int(H * 1.5) + 10)])
        te = X.ano == a; X.loc[te, 'p_cai'] = m1.predict(X.loc[te, F]); X.loc[te, 'p_dir'] = m2.predict(X.loc[te, F])
    T = X[X.p_cai.notna() & X.fut.notna() & (X.pico >= np.log(1 + PICO))]; meses = T.data.dt.to_period('M').nunique()
    lin = [f'Alerta diário (direção): termina >= {K:.0%} abaixo em {H} dias úteis a partir de amanhã | fora da amostra 2022+ | '
           f'base: {T.cai.mean():.1%} terminam abaixo, {T.sobe.mean():.1%} acima', '']

    def linha(n, g):
        g = independentes(g, dias)
        if not len(g): return f'{n}: sem alertas'
        return (f'{n:36s} {len(g) / meses:4.1f}/mês | termina abaixo {g.cai.mean():5.1%} | acima {g.sobe.mean():5.1%} | '
                f'retorno médio {np.expm1(g.fut).mean():+6.2%} mediano {np.expm1(g.fut).median():+6.2%} | n {len(g)} | emissores {g.root.nunique()}')
    lin.append(linha(f'ALERTA  P(cai)>={ALERTA} P(cai|anda)>={DIRECAO}', T[(T.p_cai >= ALERTA) & (T.p_dir >= DIRECAO)]))
    lin.append(linha(f'atenção P(cai)>={ATENCAO} P(cai|anda)>={DIRECAO}', T[(T.p_cai >= ATENCAO) & (T.p_dir >= DIRECAO)]))
    lin.append(linha(f'sem filtro de direção P(cai)>={ALERTA}', T[T.p_cai >= ALERTA]))
    lin += ['', 'ALERTA por ano:']
    for a, g in T.groupby('ano'):
        lin.append(linha(f'  {a}', g[(g.p_cai >= ALERTA) & (g.p_dir >= DIRECAO)]))
    print('\n'.join(lin)); SAIDA.mkdir(exist_ok=True)
    (SAIDA / 'backtest_alerta.txt').write_text('\n'.join(lin), encoding='utf-8')


def alertas(X):
    dias = pd.Index(sorted(X.data.unique())); hoje = dias[-1]
    m1, m2 = treina(X)
    R = X[(X.data >= dias[-21]) & (X.pico >= np.log(1 + PICO))].copy()
    R['p_cai'], R['p_dir'] = m1.predict(R[F]), m2.predict(R[F])
    R['nivel'] = np.select([(R.p_cai >= ALERTA) & (R.p_dir >= DIRECAO), (R.p_cai >= ATENCAO) & (R.p_dir >= DIRECAO)], ['ALERTA', 'atenção'], '')
    ja = set(R[(R.data < hoje) & (R.nivel != '')].codigo)          # já alertada nos últimos 20 dias úteis
    Hj = R[R.data == hoje].copy(); Hj['novo'] = ~Hj.codigo.isin(ja)
    mot = []
    for r in Hj.itertuples():
        m = []
        if r.gap5 <= -.5: m.append(f'negócios 5d {r.gap5:.1f} pts abaixo da marca')
        elif r.ultimo_vs_marca <= -1: m.append(f'último negócio {r.ultimo_vs_marca:.1f} pts abaixo da marca')
        if r.gap_emissor20 <= -1: m.append(f'negócios do emissor 20d {r.gap_emissor20:.1f} pts abaixo')
        if r.irma_min5 <= np.log(.97): m.append(f'outra debênture do emissor {np.expm1(r.irma_min5):.0%} em 5d')
        if r.acao_dd <= np.log(.7): m.append(f'ação {np.expm1(r.acao_dd):.0%} do topo de 1 ano (vs Ibov)')
        elif r.acao20 <= np.log(.85): m.append(f'ação {np.expm1(r.acao20):.0%} vs Ibov em 20d')
        if r.stress10: m.append('fato relevante/comunicado de stress na CVM')
        if r.agd10: m.append('assembleia de debenturistas')
        if r.percentil >= .9: m.append('vermelho no mensal')
        mot.append('; '.join(m))
    Hj['motivos'] = mot
    Hj['marca_%par'], Hj['marca_20d_%'] = Hj.pct, np.expm1(Hj.rel20) * 100
    cols = ['nivel', 'novo', 'p_cai', 'p_dir', 'emissor', 'codigo', 'marca_%par', 'marca_20d_%', 'percentil', 'motivos']
    ordem = {'ALERTA': 0, 'atenção': 1, '': 2}
    Hj = Hj.assign(o=Hj.nivel.map(ordem)).sort_values(['o', 'p_cai'], ascending=[True, False])[cols]
    SAIDA.mkdir(exist_ok=True)
    fo = SAIDA / f'alertas_{hoje:%Y-%m-%d}.csv'
    Hj.round(3).to_csv(fo, sep=';', decimal=',', index=False, encoding='utf-8-sig')
    al = Hj[Hj.nivel != '']
    print(f'\nAlertas de {hoje:%d/%m/%Y}: {(al.nivel == "ALERTA").sum()} ALERTA ({(al.novo & (al.nivel == "ALERTA")).sum()} novos), '
          f'{(al.nivel == "atenção").sum()} atenção -> {fo}')
    if len(al):
        print(al.head(25).to_string(index=False, float_format=lambda v: f'{v:,.2f}'))


if __name__ == '__main__':
    a = argparse.ArgumentParser(); a.add_argument('--backtest', action='store_true'); a.add_argument('--sem-baixar', action='store_true')
    a = a.parse_args()
    print('Atualizando dados diários...')
    if a.sem_baixar:
        A = pd.read_parquet(DADOS / 'marcas_diarias.parquet'); N = pd.read_csv(DADOS / 'negocios.csv', sep=';', decimal=',', parse_dates=['data'])
        E = pd.read_csv(DADOS / 'ipe_eventos.csv', sep=';', dtype={'root': str}, parse_dates=['data'])
    else:
        A = atualiza_marcas(); N = atualiza_negocios(A); E = atualiza_ipe()
        sys.path.insert(0, str(AQUI)); import atualiza_dados as U
        try:
            U.acoes_e_fatores()
        except Exception as e:
            print('  ações (Brapi) falhou:', type(e).__name__)
    S = score_mensal()
    X = painel(A, N, E, S)
    if a.backtest:
        backtest(X)
    alertas(X)
