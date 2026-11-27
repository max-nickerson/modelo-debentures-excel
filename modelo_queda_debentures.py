"""
MODELO DE RISCO DE QUEDA DE DEBÊNTURES

O que prevê: a chance de cada debênture cair mais de 5% além das debêntures parecidas (mesmo mês, indexador e faixa de
duration) nos próximos 3 meses. É um RANKING de risco: serve para dizer o que revisar / não aumentar.

Como: média dos rankings de dois modelos diferentes, retreinados todo ano só com o passado (walk-forward):
  C  regressão logística (com ação / sem ação): tendência própria da ação, retorno 3m e desconto vs parecidas, desconto vs a
     CURVA spline cúbica (preço e spread x duration); sem ação: + rating, alavancagem, assembleias, securitizadora, incentivada.
  G  LightGBM nas 28 variáveis do núcleo (preço, curva, emissão/SND, ação, rating/balanço, assembleias).
Faixas no mês: top 10% VERMELHO, próximos 20% AMARELO.

Uso:
  python atualiza_dados.py                       atualiza dados/ (rodar antes, 1x por mês)
  python modelo_queda_debentures.py              lista do último mês -> saida/lista_risco_AAAA-MM.csv (+ termômetro)
  python modelo_queda_debentures.py --backtest   qualidade ano a ano fora da amostra -> saida/backtest.txt
  python modelo_queda_debentures.py --modelos    cria dados/LEIA-ME.txt com o formato de cada arquivo

Precisa de pandas, numpy e lightgbm (sem lightgbm roda só o modelo C).
"""
import argparse
from pathlib import Path
import numpy as np
import pandas as pd
try:
    import lightgbm as lgb
except ImportError:
    lgb = None

AQUI = Path(__file__).resolve().parent
DADOS, SAIDA = AQUI / 'dados', AQUI / 'saida'

# nome: (obrigatório, colunas obrigatórias, colunas opcionais, descrição)
ARQUIVOS = {
    'precos_debentures': (True, ['data', 'codigo', 'pct_par'], ['duration_anos', 'data_publicacao'],
                          'Preço em % do PU par. Diário ou mensal, desde 2019, INCLUINDO defaults/resgatadas. '
                          'data_publicacao: quando o preço ficou público (marcas da CVM saem com atraso).'),
    'cadastro_debentures': (True, ['codigo', 'cnpj_emissor', 'indexador', 'vencimento'], ['emissor', 'data_emissao', 'volume_emissao'],
                            'Uma linha por debênture. indexador: DI ou IPCA (outros são ignorados).'),
    'snd_caracteristicas': (False, ['codigo'], ['spread_em', 'pct_cdi', 'prazo_em', 'data_emissao_snd', 'log_vol', 'g_real',
                                                'g_subord', 'oferta_476', 'incentivada', 'resgate_ant', 'amortiza', 'juros_cada', 'securitiz'],
                            'Características da emissão (SND/debentures.com.br), feito pelo atualiza_dados.py.'),
    'fluxos_pagamento': (False, ['codigo', 'data', 'amort_share'], ['coupon'],
                         'Agenda de pagamentos (amortização como fração do VN de emissão; coupon 1/0). Para calcular a '
                         'duration quando a ANBIMA não tem.'),
    'cdi': (False, ['data', 'cdi'], [], 'CDI anual em % (BCB SGS 4389).'),
    'mapa_emissor_acao': (False, ['cnpj_raiz', 'ticker'], [],
                          'Emissor (8 dígitos do CNPJ) -> ação do PRÓPRIO emissor ou do controlador.'),
    'precos_acoes': (False, ['data', 'ticker', 'fechamento'], [], 'Fechamento diário AJUSTADO.'),
    'fatores': (False, ['data', 'ibov'], ['usdbrl', 'di5y', 'brent', 'minerio', 'soja', 'acucar', 'cobre'],
                'Diário. Para tirar da ação a parte que veio do mercado.'),
    'ratings': (False, ['cnpj_raiz', 'data', 'rating_num'], ['outlook', 'watch'],
                'Uma linha por mudança de rating. rating_num: 1 = AAA, 2 = AA+, ... outlook -1/0/1, watch 1/0.'),
    'balancos': (False, ['cnpj_raiz', 'data_entrega', 'divida', 'caixa', 'ativo_total'], [],
                 'Trimestral; data_entrega = quando ficou público.'),
    'assembleias': (False, ['cnpj_raiz', 'data_entrega'], [], 'Uma linha por documento de assembleia de debenturistas (IPE).'),
    'negocios': (False, ['data', 'codigo', 'pct_par', 'volume_brl'], [], 'Negócios (B3/SND/mesa), para o gatilho de curto prazo.'),
    'posicoes': (False, ['fundo', 'codigo', 'valor_brl'], [], 'Posição atual dos fundos, só para mostrar na lista.'),
}
QUEDA = -0.05                     # queda forte = retorno 3m 5% abaixo da mediana das parecidas
FAIXAS_DURATION = [-np.inf, 2, 4, 6, np.inf]
INICIO_TESTE = 2021
GATILHO_NEGOCIO_PTS, GATILHO_VOLUME, GATILHO_MARCA_20D = 1.0, 1e6, -0.015
CRU_G = ['lag3', 'disc', 'curva_preco', 'curva_spread', 'spread_impl', 'dur', 'spread_em', 'pct_cdi', 'prazo_em', 'idade',
         'vida_rest', 'log_vol', 'g_real', 'g_subord', 'oferta_476', 'incentivada', 'resgate_ant', 'amortiza', 'juros_cada',
         'securitiz', 'ix_di', 'trend6', 'rating_num', 'outlook', 'watch', 'rebaixou_6m', 'alav', 'assembleias_180d']
LGB = dict(objective='binary', learning_rate=.03, num_leaves=8, min_data_in_leaf=300, feature_fraction=.7, bagging_fraction=.7,
           bagging_freq=1, lambda_l2=10, verbose=-1, seed=0)


# ------------------------------------------------------------------ leitura
def num(s):
    if s.dtype != object:
        return pd.to_numeric(s, errors='coerce')
    s = s.astype(str).str.strip()
    s = s.where(~s.str.contains(','), s.str.replace('.', '', regex=False).str.replace(',', '.', regex=False))
    return pd.to_numeric(s, errors='coerce')


def data(s):
    s = s.astype(str).str.strip()
    iso = s.str.match(r'^\d{4}-\d{2}-\d{2}')
    return pd.to_datetime(s.where(iso), errors='coerce').fillna(pd.to_datetime(s.where(~iso), dayfirst=True, errors='coerce'))


def raiz(s):
    d = s.astype(str).str.replace(r'\D', '', regex=True)
    return np.where(d.str.len() <= 8, d.str.zfill(8), d.str.zfill(14).str[:8])


def le(nome):
    obrig, cols, opc, _ = ARQUIVOS[nome]
    f = next((DADOS / f'{nome}.{e}' for e in ('csv', 'xlsx') if (DADOS / f'{nome}.{e}').exists()), None)
    if f is None:
        if obrig:
            raise SystemExit(f'Falta dados/{nome}.csv (rode atualiza_dados.py, ou --modelos para ver o formato).')
        return None
    x = pd.read_excel(f, dtype=str) if f.suffix == '.xlsx' else pd.read_csv(f, sep=None, engine='python', dtype=str)
    x.columns = x.columns.str.strip().str.lower()
    falta = [c for c in cols if c not in x]
    if falta:
        raise SystemExit(f'{f.name}: faltam as colunas {falta}')
    for c in x:
        if c.startswith('data') or c == 'vencimento':
            x[c] = data(x[c])
        elif c not in ('codigo', 'ticker', 'cnpj_emissor', 'cnpj_raiz', 'indexador', 'fundo', 'emissor'):
            x[c] = num(x[c])
    for c in ('codigo', 'ticker'):
        if c in x:
            x[c] = x[c].str.strip().str.upper()
    if 'cnpj_raiz' in x:
        x['cnpj_raiz'] = raiz(x.cnpj_raiz)
    print(f'  {f.name}: {len(x):,} linhas')
    return x if len(x) else None


# ------------------------------------------------------------------ duration (ANBIMA; onde falta, Macaulay da agenda)
def duration(D, P):
    F, C = D.get('fluxos_pagamento'), D.get('cdi')
    if F is None or C is None:
        return P.duration_anos
    fl = {k: (g.data.values, g.amort_share.values, g.get('coupon', pd.Series(1, g.index)).values.astype(bool))
          for k, g in F.sort_values(['codigo', 'data']).groupby('codigo')}
    cdi = C.set_index('data').cdi.sort_index() / 100
    s = P.spread_em.fillna(2).clip(-1, 15).values / 100 if 'spread_em' in P else np.full(len(P), .02)
    di = (P.ix == 'DI').values
    r = np.where(di, cdi.reindex(P.t, method='ffill').values + s, s + 0.04)
    c = np.where(di, r, s)

    def mac(cod, t, r, c):
        if cod not in fl: return np.nan
        d, a, cp = fl[cod]; t = np.datetime64(t); fut = d > t
        saldo = 1 - a[~fut].sum()
        if not fut.any() or saldo <= 1e-6: return np.nan
        d, a, cp = d[fut], a[fut], cp[fut]
        tau = (d - t).astype('timedelta64[D]').astype(float) / 365.25
        per = np.r_[max(tau[0], tau[1] - tau[0]) if len(tau) > 1 else tau[0], np.diff(tau)]
        juros = np.where(cp, (saldo - np.r_[0, np.cumsum(a)[:-1]]) * ((1 + c) ** per - 1), 0)
        pv = (a + juros) / (1 + r) ** tau
        return float((tau * pv).sum() / pv.sum()) if pv.sum() > 0 else np.nan
    calc = pd.Series([mac(*z) for z in zip(P.codigo, P.t, r, c)], index=P.index)
    dur = P.duration_anos.copy()
    for ix in ('DI', 'IPCA'):                 # calibra para a convenção da ANBIMA onde as duas existem
        ok = (P.ix == ix) & dur.notna() & calc.notna(); fal = (P.ix == ix) & dur.isna() & calc.notna()
        if ok.sum() > 100:
            dur[fal] = np.polyval(np.polyfit(calc[ok], dur[ok], 1), calc[fal]).clip(0.01)
        else:
            dur[fal] = calc[fal]
    return dur


# ------------------------------------------------------------------ curva spline cúbica (restrita/natural) por mês x indexador
def rcs(x, nos):
    t = np.asarray(nos, float); d = (t[-1] - t[0]) ** 2; p = lambda u: np.maximum(u, 0) ** 3
    return np.column_stack([x] + [(p(x - t[j]) - p(x - t[-2]) * (t[-1] - t[j]) / (t[-1] - t[-2])
                                   + p(x - t[-1]) * (t[-2] - t[j]) / (t[-1] - t[-2])) / d for j in range(len(t) - 2)])


def residuo_curva(df, y, x='dur'):
    res = pd.Series(np.nan, index=df.index)
    for _, g in df.dropna(subset=[x, y]).groupby(['m', 'ix']):
        if len(g) < 25: continue
        xv = g[x].clip(0, 15).values; nos = np.quantile(xv, [.05, .35, .65, .95])
        if len(np.unique(nos)) < 4: continue
        B = np.column_stack([np.ones(len(g)), rcs(xv, nos)]); yv = g[y].values; ok = np.ones(len(g), bool)
        for _ in range(2):                    # robusto: 2ª passada sem outliers
            e = yv - B @ np.linalg.lstsq(B[ok], yv[ok], rcond=None)[0]
            ok = np.abs(e) < 4 * 1.4826 * np.median(np.abs(e[ok] - np.median(e[ok]))) + 1e-9
        res[g.index] = e
    return res


# ------------------------------------------------------------------ painel mensal: alvo e variáveis da debênture
def painel(D):
    px = D['precos_debentures'].dropna(subset=['data', 'pct_par'])
    px = px[px.pct_par.between(5, 200)].copy()
    px['m'] = px.data.dt.to_period('M')
    diario = px.groupby(['codigo', 'm']).size().median() > 3
    px = px.sort_values('data').groupby(['codigo', 'm'], as_index=False).last()
    cad = D['cadastro_debentures'].drop_duplicates('codigo').copy()
    cad['root'] = raiz(cad.cnpj_emissor)
    ix = cad.indexador.str.upper().str.replace('%', '', regex=False)
    cad['ix'] = np.where(ix.str.contains('IPCA'), 'IPCA', np.where(ix.str.contains('DI'), 'DI', None))
    P = px.merge(cad[['codigo', 'root', 'ix', 'vencimento'] + (['emissor'] if 'emissor' in cad else [])], on='codigo')
    P = P[P.ix.notna()].copy()
    if 'duration_anos' not in P: P['duration_anos'] = np.nan
    if 'data_publicacao' not in P: P['data_publicacao'] = P.data
    P['data_publicacao'] = P.data_publicacao.fillna(P.data)
    P['t'] = P.m.dt.to_timestamp(how='end').dt.normalize()
    S = D.get('snd_caracteristicas')
    if S is not None:
        P = P.merge(S, on='codigo', how='left')
        P['idade'] = (P.t - P.data_emissao_snd).dt.days / 365.25
    P['vida_rest'] = (P.vencimento - P.t).dt.days / 365.25
    P['ix_di'] = (P.ix == 'DI').astype(float)
    P['dur'] = duration(D, P).fillna(0.75 * P.vida_rest)
    P['db'] = pd.cut(P.dur, FAIXAS_DURATION, labels=False)
    s = P.set_index(['codigo', 'm']).pct_par

    def rel(col):                         # menos a mediana das parecidas (mês, indexador, faixa de duration; >= 5)
        gm = P.groupby(['m', 'ix', 'db'])[col]
        return (P[col] - gm.transform('median')).where(gm.transform('count') >= 5)
    P['ret3'] = s.reindex(list(zip(P.codigo, P.m + 3))).values / P.pct_par - 1
    P['rx3'] = rel('ret3').clip(-0.95, 0.5)
    P['queda'] = (P.rx3 < QUEDA).astype(float).where(P.rx3.notna())
    P['past3'] = P.pct_par / s.reindex(list(zip(P.codigo, P.m - 3))).values - 1
    P['lag3'], P['disc'] = rel('past3'), rel('pct_par')
    P['spread_impl'] = (P.spread_em if 'spread_em' in P else 0) + (100 - P.pct_par) / P.dur.clip(0.25)
    P['curva_preco'], P['curva_spread'] = residuo_curva(P, 'pct_par'), residuo_curva(P, 'spread_impl')
    # variáveis de preço: só o que já estava publicado em t (marcas da CVM saem com atraso)
    V = ['lag3', 'disc', 'spread_impl', 'curva_preco', 'curva_spread']
    K = P[['codigo', 'data_publicacao'] + V].sort_values('data_publicacao')
    P = pd.merge_asof(P.drop(columns=V).sort_values('t'), K, left_on='t', right_on='data_publicacao', by='codigo',
                      direction='backward', tolerance=pd.Timedelta(days=120), suffixes=('', '_pub'))
    return P, diario


# ------------------------------------------------------------------ tendência própria da ação (sem mercado/fatores, sem saltos)
def tendencia(D, meses):
    A, mapa = D.get('precos_acoes'), D.get('mapa_emissor_acao')
    if A is None or mapa is None:
        return pd.DataFrame(columns=['root', 't', 'trend6'])
    A = A.dropna(subset=['data', 'fechamento']).drop_duplicates(['ticker', 'data']).sort_values('data')
    A['r'] = np.log(A.fechamento).groupby(A.ticker).diff().clip(-1.6, 0.7)
    A = A.merge(mapa.rename(columns={'cnpj_raiz': 'root'}).drop_duplicates(), on='ticker').groupby(['root', 'data']).r.mean()
    F = D.get('fatores'); X = None
    if F is not None:
        F = F.dropna(subset=['data']).sort_values('data').set_index('data')
        fc = [c for c in ['ibov', 'usdbrl', 'brent', 'minerio', 'soja', 'acucar', 'cobre'] if c in F]
        X = np.log(F[fc]).diff()
        if 'di5y' in F:
            X['di5y'] = F.di5y.diff() / 100
        X = X.clip(-0.25, 0.25)
    out = []
    for root, r in A.groupby(level=0):
        r = r.droplevel(0).dropna(); d = r.index.values
        x = X.reindex(r.index).fillna(0).values if X is not None else None
        for t in meses:
            n = d.searchsorted(np.datetime64(t), 'right')
            if n < 147 or (np.datetime64(t) - d[n - 1]) > np.timedelta64(10, 'D'):
                continue
            y = r.values[n - 126:n]
            if x is not None and n >= 378:     # betas no ano ANTES da janela
                A_ = np.column_stack([np.ones(252), x[n - 378:n - 126]])
                b = np.linalg.lstsq(A_, r.values[n - 378:n - 126], rcond=None)[0]
                sd = np.std(r.values[n - 378:n - 126] - A_ @ b)
                idio = y - x[n - 126:n] @ b[1:]; e = idio - b[0]
            else:
                idio = e = y
                sd = np.std(r.values[max(0, n - 378):n - 126]) if n >= 200 else np.std(y)
            out.append((root, t, idio.sum() - e[np.abs(e) > 3 * sd].sum()))
    return pd.DataFrame(out, columns=['root', 't', 'trend6'])


# ------------------------------------------------------------------ variáveis do emissor (rating, balanço, assembleias)
def emissor(D, P):
    P = P.sort_values('t')
    R = D.get('ratings')
    if R is not None:
        R = R.dropna(subset=['data', 'rating_num']).sort_values(['cnpj_raiz', 'data'])
        R['rebaixou'] = R.groupby('cnpj_raiz').rating_num.diff() > 0
        R['ult_rebaix'] = R.data.where(R.rebaixou).groupby(R.cnpj_raiz).ffill()
        cols = ['rating_num'] + [c for c in ('outlook', 'watch') if c in R] + ['ult_rebaix']
        P = pd.merge_asof(P, R.rename(columns={'cnpj_raiz': 'root', 'data': 'k_r'})[['root', 'k_r'] + cols].sort_values('k_r'),
                          left_on='t', right_on='k_r', by='root', direction='backward')
        P['rebaixou_6m'] = ((P.t - P.ult_rebaix).dt.days < 183).astype(float)
    B = D.get('balancos')
    if B is not None:
        B = B.dropna(subset=['data_entrega', 'ativo_total']).query('ativo_total > 0')
        B['alav'] = (B.divida.fillna(0) - B.caixa.fillna(0)) / B.ativo_total
        P = pd.merge_asof(P, B.rename(columns={'cnpj_raiz': 'root', 'data_entrega': 'k_b'})[['root', 'k_b', 'alav']].sort_values('k_b'),
                          left_on='t', right_on='k_b', by='root', direction='backward', tolerance=pd.Timedelta(days=200))
    G = D.get('assembleias')
    if G is not None:
        G = G.dropna(subset=['data_entrega']).sort_values('data_entrega')
        dd = {r_: g.data_entrega.values for r_, g in G.groupby('cnpj_raiz')}
        P['assembleias_180d'] = [dd[r_].searchsorted(np.datetime64(t), 'right')
                                 - dd[r_].searchsorted(np.datetime64(t - pd.Timedelta(days=180)), 'right') if r_ in dd else 0
                                 for r_, t in zip(P.root, P.t)]
    return P


# ------------------------------------------------------------------ variáveis dos dois modelos
def variaveis(P):
    for c in CRU_G:
        if c not in P: P[c] = np.nan
    rk = ['lag3', 'disc', 'trend6', 'curva_preco', 'curva_spread', 'rating_num', 'outlook', 'watch', 'alav', 'assembleias_180d',
          'securitiz', 'incentivada']
    for c in rk:
        P['r_' + c] = P.groupby('m')[c].rank(pct=True).fillna(0.5) - 0.5
    P['r_disc2'], P['r_curva_preco2'] = P.r_disc ** 2, P.r_curva_preco ** 2
    P['rebaixou_6m'] = P.rebaixou_6m.fillna(0)
    P['tem_rating_num'], P['tem_alav'] = P.rating_num.notna().astype(float), P.alav.notna().astype(float)
    P['com_acao'] = P.trend6.notna()
    curva = ['r_curva_preco', 'r_curva_preco2', 'r_curva_spread']
    C = {True: ['r_trend6', 'r_lag3', 'r_disc', 'r_disc2'] + curva,
         False: ['r_lag3', 'r_disc', 'r_disc2'] + curva + ['r_rating_num', 'r_outlook', 'r_watch', 'rebaixou_6m', 'tem_rating_num',
                                                           'r_alav', 'tem_alav', 'r_assembleias_180d', 'r_securitiz', 'r_incentivada']}
    return P, C


def prepara():
    print('Lendo dados/ ...')
    D = {k: le(k) for k in ARQUIVOS}
    P, diario = painel(D)
    P = P.merge(tendencia(D, sorted(P.t.unique())), on=['root', 't'], how='left')
    P = emissor(D, P)
    P = P[P.lag3.notna() & P.disc.notna()].copy()
    P['ano'] = P.m.dt.year
    P, C = variaveis(P)
    print(f'Painel: {len(P):,} debênture-meses, {P.codigo.nunique()} debêntures, {P.m.min()} a {P.m.max()}, '
          f'{P.com_acao.mean():.0%} com ação, quedas fortes {P.queda.mean():.1%}')
    return D, P, C, diario


# ------------------------------------------------------------------ modelos
def ajusta(X, y, lam=2.0, it=50):
    X = np.column_stack([np.ones(len(X)), X]); w = np.zeros(X.shape[1]); pen = np.r_[0, np.full(X.shape[1] - 1, lam)]
    for _ in range(it):
        p = 1 / (1 + np.exp(-X @ w))
        step = np.linalg.solve(X.T @ (X * (p * (1 - p))[:, None]) + np.diag(pen), X.T @ (p - y) + pen * w)
        w -= step
        if np.abs(step).max() < 1e-8:
            break
    return w


def prob(w, X):
    return 1 / (1 + np.exp(-np.column_stack([np.ones(len(X)), X]) @ w))


def auc(y, s):
    r = pd.Series(s).rank().values; y = np.asarray(y); n1 = y.sum(); n0 = len(y) - n1
    return (r[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0) if n1 and n0 else np.nan


def pontua(P, C, tr, te):
    """Treina C e G em tr e devolve, para te, as probabilidades e o score do ensemble (média dos rankings no mês)."""
    te = te.copy(); te['p_C'] = np.nan
    for lst, cols in C.items():
        a, b = tr[tr.com_acao == lst], te.com_acao == lst
        if b.any() and a.queda.sum() >= 20:
            te.loc[b, 'p_C'] = prob(ajusta(a[cols].values, a.queda.values), te.loc[b, cols].values)
    rk = [te.groupby('m').p_C.rank(pct=True)]
    if lgb is not None:
        x = CRU_G + ['com_acao']
        g = lgb.train(LGB, lgb.Dataset(tr[x].astype(float), tr.queda), num_boost_round=300)
        te['p_G'] = g.predict(te[x].astype(float)); rk.append(te.groupby('m').p_G.rank(pct=True))
    te['score'] = sum(rk) / len(rk)
    te['percentil'] = te.groupby('m').score.rank(pct=True)
    return te


def backtest(P, C):
    out = []
    for y in range(INICIO_TESTE, int(P.ano.max()) + 1):
        tr = P[(P.m <= pd.Period(f'{y}-01', 'M') - 4) & P.queda.notna()]; te = P[(P.ano == y) & P.queda.notna()]
        if tr.queda.sum() >= 20 and len(te):
            out.append(pontua(P, C, tr, te))
    R = pd.concat(out)
    lin = ['Backtest fora da amostra (treino até jan/ano - 4 meses; AUC: 0,5 = chute, 1 = perfeito)', '']
    for nome, g in (('todas', R), ('CDI', R[R.ix == 'DI']), ('IPCA', R[R.ix == 'IPCA'])):
        g = g.copy(); g['pc'] = g.groupby('m').score.rank(pct=True); v = g.pc >= .9; a = (g.pc >= .7) & ~v
        lin.append(f'{nome:6s} AUC {auc(g.queda.values, g.pc.values):.3f} | vermelho: queda {g.queda[v].mean():.1%}, '
                   f'pega {g.queda[v].sum() / g.queda.sum():.0%} das quedas, retorno 3m rel. {g.rx3[v].mean():+.2%} | '
                   f'amarelo {g.queda[a].mean():.1%} | normal {g.queda[g.pc < .7].mean():.1%} | geral {g.queda.mean():.1%}')
        for k in ('p_C', 'p_G'):
            if k in g:
                lin.append(f'        só {k[2]}: AUC {auc(g.queda.values, g.groupby("m")[k].rank(pct=True).values):.3f}')
    lin += ['', 'Por ano (todas): AUC | queda no vermelho | quedas']
    for y, g in R.groupby('ano'):
        lin.append(f'  {y}: {auc(g.queda.values, g.percentil.values):.3f} | {g.queda[g.percentil >= .9].mean():.1%} | {int(g.queda.sum())}')
    print('\n'.join(lin)); SAIDA.mkdir(exist_ok=True)
    (SAIDA / 'backtest.txt').write_text('\n'.join(lin), encoding='utf-8')


# ------------------------------------------------------------------ gatilho de curto prazo e termômetro
def gatilho(D, P, t, diario):
    g = pd.Series(False, index=P.index); motivo = pd.Series('', index=P.index)
    marcas = D['precos_debentures'].dropna(subset=['data', 'pct_par']).sort_values('data')
    N = D.get('negocios')
    if N is not None:
        N = N[(N.data <= t) & (N.data > t - pd.Timedelta(days=30)) & (N.volume_brl >= GATILHO_VOLUME)].sort_values('data')
        ref = marcas.rename(columns={'pct_par': 'marca', 'data': 'dm'})[['codigo', 'dm', 'marca']]
        N = pd.merge_asof(N, ref.assign(dm=ref.dm + pd.Timedelta(days=1)).sort_values('dm'), left_on='data', right_on='dm',
                          by='codigo', direction='backward')
        hit = P.codigo.isin(set(N.codigo[N.pct_par <= N.marca - GATILHO_NEGOCIO_PTS])); g |= hit
        motivo[hit] += 'negocio grande abaixo da marca; '
    if diario:
        agora = marcas[(marcas.data <= t) & (marcas.data > t - pd.Timedelta(days=10))].groupby('codigo').pct_par.last()
        antes = marcas[marcas.data <= t - pd.Timedelta(days=28)].groupby('codigo').pct_par.last()
        q = (agora / antes.reindex(agora.index) - 1).dropna()
        hit = P.codigo.isin(set(q.index[q <= GATILHO_MARCA_20D])); g |= hit; motivo[hit] += 'marca caiu em 20 dias; '
    return g, motivo.str.rstrip('; ')


def termometro(P):
    """Fase do mercado: a taxa de quedas fortes que acabou de acontecer é o melhor termômetro (correlação +0,49 com a dos
    3 meses seguintes). Ele diz QUANTAS vão cair, não QUAIS."""
    taxa = P.groupby('m').queda.mean().dropna()
    recente, normal = taxa.tail(3).mean(), taxa.iloc[:-3].mean()
    linhas = [f'Termômetro do mercado ({P.m.max()}):',
              f'  quedas fortes recentes: {recente:.1%} (meses {taxa.index[-3]} a {taxa.index[-1]}) vs normal {normal:.1%}'
              f'  -> {"FASE RUIM: agir sobre a lista vermelha" if recente > 1.25 * normal else "fase normal"}']
    print('\n'.join(linhas))
    return linhas


def lista(D, P, C, diario):
    ult = P.m.max(); t = P.t[P.m == ult].iloc[0]
    N = pontua(P, C, P[(P.m <= ult - 3) & P.queda.notna()], P[P.m == ult])
    N['faixa'] = np.select([N.percentil >= 0.9, N.percentil >= 0.7], ['VERMELHO', 'AMARELO'], 'normal')
    N['gatilho'], N['motivo_gatilho'] = gatilho(D, N, t, diario)
    if D.get('posicoes') is not None:
        pos = D['posicoes'].pivot_table(index='codigo', columns='fundo', values='valor_brl', aggfunc='sum')
        N = N.join(pos, on='codigo'); N['total_fundos_brl'] = pos.sum(axis=1).reindex(N.codigo).values
    N['acao_6m_%'] = (np.exp(N.trend6) - 1) * 100
    N['lag3_%'], N['desconto_pts'], N['vs_curva_pts'] = N.lag3 * 100, N.disc, N.curva_preco
    cols = [c for c in ['emissor', 'root', 'codigo', 'ix', 'pct_par', 'dur', 'faixa', 'percentil', 'p_C', 'p_G', 'gatilho',
                        'motivo_gatilho', 'com_acao', 'acao_6m_%', 'lag3_%', 'desconto_pts', 'vs_curva_pts', 'spread_em',
                        'securitiz', 'rating_num', 'outlook', 'rebaixou_6m', 'alav', 'assembleias_180d', 'total_fundos_brl'] if c in N]
    if D.get('posicoes') is not None:
        cols += [c for c in D['posicoes'].fundo.unique() if c in N]
    N = N.sort_values('percentil', ascending=False)[cols]
    SAIDA.mkdir(exist_ok=True)
    f = SAIDA / f'lista_risco_{ult}.csv'
    N.round(4).to_csv(f, sep=';', decimal=',', index=False, encoding='utf-8-sig')
    (SAIDA / f'termometro_{ult}.txt').write_text('\n'.join(termometro(P)), encoding='utf-8')
    print(f'\nLista de {ult} em {f}  ({(N.faixa == "VERMELHO").sum()} vermelhas, {(N.faixa == "AMARELO").sum()} amarelas, '
          f'{int(N.gatilho.sum())} com gatilho)')
    print(N.head(25).to_string(index=False, float_format=lambda v: f'{v:,.2f}'))


def modelos():
    DADOS.mkdir(exist_ok=True)
    txt = ['ARQUIVOS DE ENTRADA (dados/). Obrigatórios: precos_debentures, cadastro_debentures.\n']
    for k, (ob, cols, opc, desc) in ARQUIVOS.items():
        txt.append(f'{k}.csv  ({"OBRIGATÓRIO" if ob else "opcional"})\n  colunas: {"; ".join(cols)}'
                   + (f'\n  opcionais: {"; ".join(opc)}' if opc else '') + f'\n  {desc}\n')
    (DADOS / 'LEIA-ME.txt').write_text('\n'.join(txt), encoding='utf-8')
    print(f'Formato dos arquivos em {DADOS / "LEIA-ME.txt"}')


if __name__ == '__main__':
    a = argparse.ArgumentParser(); a.add_argument('--modelos', action='store_true'); a.add_argument('--backtest', action='store_true')
    a = a.parse_args()
    if a.modelos:
        modelos()
    else:
        D, P, C, diario = prepara()
        if lgb is None:
            print('aviso: lightgbm não instalado -> só o modelo C (pip install lightgbm)')
        if a.backtest:
            backtest(P, C)
        lista(D, P, C, diario)
