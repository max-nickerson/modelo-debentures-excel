"""
MODELO DE QUEDA DE DEBÊNTURES - lê os dados (Excel ou parquets) e roda sozinho 3x por dia.

  python modelo_debentures.py              fica rodando: nos HORARIOS (e uma vez ao abrir) atualiza os dados públicos
                                           (coleta_dados.py), lê os dados e roda os dois modelos
  python modelo_debentures.py --agora      roda uma vez e sai
  python modelo_debentures.py --backtest   roda uma vez com a qualidade fora da amostra (saida/backtest*.txt)
  python modelo_debentures.py --instalar   começa sozinho sempre que o Windows ligar (atalho na pasta Inicializar)
  python modelo_debentures.py --desinstalar  tira o atalho
  python modelo_debentures.py --modelo     recria o exemplo com as tabelas, colunas e 2-3 linhas FICTÍCIAS
  ... --dados C:/caminho/dados.xlsx  ou  --dados C:/caminho/pasta_parquet   usa outros dados
  ... --sem-coleta                         não atualiza os dados públicos antes (só lê o que já tem)

Entrada: FONTE (abaixo). Excel: uma aba por tabela (aba LEIA-ME descreve cada uma; aba com mais de 1.048.576 linhas
vai em nome, nome_2...). Pasta: um arquivo tabela.parquet por tabela (mais rápido para muitos dados).
Saídas em saida/ (log.txt guarda o histórico das rodadas):
  lista_risco_AAAA-MM.csv   MENSAL: chance de cair > 5% além das parecidas (indexador x duration) em 3 meses.
                            Média dos rankings de uma logística (com ação / sem ação) e um LightGBM, retreinados só com o
                            passado. Top 10% VERMELHO, próximos 20% AMARELO. termometro_AAAA-MM.txt = fase do mercado.
  alertas_AAAA-MM-DD.csv    DIÁRIO: DIREÇÃO, não volatilidade - chance de a marca ANBIMA TERMINAR os próximos 40 dias
                            úteis >= 3% abaixo (relativa às parecidas), só para quem ainda não está caindo.
                            ALERTA = P(cai) >= 0,4 e P(cai | anda) >= 0,6; atenção = P(cai) >= 0,3 e P(cai | anda) >= 0,6.
Precisa de: pip install pandas numpy lightgbm openpyxl xlsxwriter pyarrow requests. Resultados são backtests, não recomendação.
"""
import argparse, contextlib, io, os, re, sys, time, traceback
from datetime import datetime, timedelta
from pathlib import Path
import numpy as np
import pandas as pd
import lightgbm as lgb

AQUI = Path(__file__).resolve().parent
FONTE = AQUI / 'dados_debentures.xlsx'               # os dados: um Excel, ou uma pasta de parquets (ex.: AQUI / 'dados_debentures')
HORARIOS = ['08:00', '13:00', '19:00']               # quando roda sozinho
COLETAR = True                                       # antes de cada rodada, atualiza os dados com coleta_dados.py (se existir)
DADOS, SAIDA = AQUI / 'dados', AQUI / 'saida'         # dados/ = cópia de trabalho (gerada sozinha)


# ================================================================== MODELO MENSAL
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
            raise SystemExit(f'falta a aba {nome} no Excel')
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



# ================================================================== ALERTA DIÁRIO
H, K, PICO = 40, 0.03, -0.02
ALERTA, ATENCAO, DIRECAO = 0.4, 0.3, 0.6
PRM = dict(objective='binary', learning_rate=.03, verbose=-1, seed=0, feature_fraction=.7, bagging_fraction=.7, bagging_freq=1, lambda_l2=10)
P_CAI, P_DIR = dict(PRM, num_leaves=15, min_data_in_leaf=500), dict(PRM, num_leaves=7, min_data_in_leaf=300)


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
    with contextlib.redirect_stdout(io.StringIO()):
        D, P, C, _ = prepara()
    out = []
    for y in range(2020, int(P.ano.max()) + 1):
        tr = P[(P.m <= pd.Period(f'{y}-01', 'M') - 4) & P.queda.notna()]
        if tr.queda.sum() >= 20:
            out.append(pontua(P, C, tr, P[P.ano == y])[['codigo', 'm', 'percentil']])
    S = pd.concat(out); S.assign(m=S.m.astype(str)).to_csv(f, sep=';', decimal=',', index=False)
    return S


# ------------------------------------------------------------------ painel diário (pivots data x debênture)
def painel_diario(A, N, E, S):
    cad = pd.read_csv(DADOS / 'cadastro_debentures.csv', sep=';', dtype=str).drop_duplicates('codigo')
    cad['root'] = raiz(cad.cnpj_emissor)
    cad['ix'] = np.where(cad.indexador.str.contains('IPCA', na=False), 'IPCA', np.where(cad.indexador.str.contains('DI', na=False), 'DI', None))
    cad['venc'] = data(cad.vencimento)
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
    mapa = pd.read_csv(DADOS / 'mapa_emissor_acao.csv', sep=';', dtype=str); mapa['root'] = raiz(mapa.cnpj_raiz)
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


def backtest_diario(X):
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



# ================================================================== EXCEL
# aba: (usada por, colunas, descrição)
ABAS = {
    'cadastro_debentures': ('mensal + diário', ['codigo', 'cnpj_emissor', 'indexador', 'vencimento', 'emissor', 'data_emissao', 'volume_emissao'],
                            'Uma linha por debênture (inclua as vencidas e as que deram default). indexador: DI ou IPCA.'),
    'snd_caracteristicas': ('mensal', ['codigo', 'data_emissao_snd', 'spread_em', 'pct_cdi', 'prazo_em', 'log_vol', 'g_real', 'g_subord',
                                       'oferta_476', 'incentivada', 'resgate_ant', 'amortiza', 'juros_cada', 'securitiz'],
                            'Termos da emissão (SND). spread_em em % a.a.; flags 0/1; prazo_em em anos; log_vol = ln(1 + volume em R$).'),
    'fluxos_pagamento': ('mensal', ['codigo', 'data', 'amort_share', 'coupon'],
                         'Agenda de pagamentos: amortização como fração do VN de emissão; coupon 1/0. Usada para a duration.'),
    'precos_debentures': ('mensal', ['data', 'codigo', 'pct_par', 'duration_anos', 'data_publicacao'],
                          'Preço em % do PU par (diário ou mensal). data_publicacao = quando o preço ficou público.'),
    'marcas_diarias': ('diário', ['codigo', 'data', 'pct', 'pu'], 'Marca ANBIMA diária: pct = % do PU par, pu = PU indicativo.'),
    'negocios': ('mensal + diário', ['data', 'codigo', 'pct_par', 'volume_brl'], 'Negócios B3 >= R$ 1 mi por debênture e dia (VWAP em % do par).'),
    'mapa_emissor_acao': ('mensal + diário', ['cnpj_raiz', 'ticker'], 'Emissor (8 primeiros dígitos do CNPJ) -> ação própria ou do controlador.'),
    'ratings': ('mensal', ['cnpj_raiz', 'data', 'rating_num', 'outlook', 'watch'],
                'Uma linha por ação de rating. rating_num 1 = AAA, 2 = AA+...; outlook -1/0/1; watch 1/0.'),
    'balancos': ('mensal', ['cnpj_raiz', 'data_entrega', 'divida', 'caixa', 'ativo_total'], 'Trimestral; data_entrega = quando ficou público.'),
    'assembleias': ('mensal', ['cnpj_raiz', 'data_entrega'], 'Uma linha por documento de assembleia de debenturistas (CVM IPE).'),
    'ipe_eventos': ('diário', ['cnpj_raiz', 'data', 'stress', 'agd'],
                    'Documentos CVM IPE: stress = fato relevante de reestruturação/waiver/default (1/0); agd = assembleia de debenturistas.'),
    'precos_acoes': ('mensal + diário', ['data', 'ticker', 'fechamento'], 'Fechamento diário AJUSTADO.'),
    'fatores': ('mensal + diário', ['data', 'ibov', 'usdbrl', 'di5y', 'brent', 'soja', 'acucar', 'cobre', 'minerio'],
                'Diário. O diário só usa ibov.'),
    'cdi': ('mensal', ['data', 'cdi'], 'CDI em % a.a. (BCB SGS 4389).'),
}
IDS = {'codigo', 'ticker', 'cnpj_emissor', 'cnpj_raiz', 'indexador', 'emissor'}

# linhas FICTÍCIAS (emissor, códigos e números inventados)
EXEMPLO = {
    'cadastro_debentures': [['EXMP11', '12345678000199', 'DI', '2030-06-15', 'EXEMPLO ENERGIA S.A.', '2024-06-15', 500e6],
                            ['EXMP21', '12345678000199', 'IPCA', '2034-06-15', 'EXEMPLO ENERGIA S.A.', '2024-06-15', 300e6],
                            ['FICT12', '98765432000110', 'DI', '2029-03-10', 'FICTICIA SECURITIZADORA S.A.', '2023-03-10', 80e6]],
    'snd_caracteristicas': [['EXMP11', '2024-06-15', 1.25, 0, 6.0, 20.03, 0, 0, 1, 0, 1, 1, 6, 0],
                            ['EXMP21', '2024-06-15', 7.10, 0, 10.0, 19.52, 0, 0, 0, 1, 0, 1, 12, 0],
                            ['FICT12', '2023-03-10', 3.50, 0, 6.0, 18.20, 1, 0, 1, 0, 1, 1, 1, 1]],
    'fluxos_pagamento': [['EXMP11', '2028-06-15', 0.3333, 1], ['EXMP11', '2029-06-15', 0.3333, 1], ['EXMP11', '2030-06-15', 0.3334, 1]],
    'precos_debentures': [['2026-08-31', 'EXMP11', 100.42, 2.61, '2026-08-31'], ['2026-09-30', 'EXMP11', 100.38, 2.55, '2026-09-30'],
                          ['2026-09-30', 'FICT12', 96.80, 1.70, '2026-12-28']],
    'marcas_diarias': [['EXMP11', '2026-11-24', 100.35, 1012.47], ['EXMP11', '2026-11-25', 100.31, 1012.95],
                       ['EXMP21', '2026-11-25', 98.12, 1095.30]],
    'negocios': [['2026-11-24', 'EXMP11', 100.20, 5.2e6], ['2026-11-25', 'EXMP21', 97.60, 1.8e6]],
    'mapa_emissor_acao': [['12345678', 'EXMP3']],
    'ratings': [['12345678', '2025-03-20', 1, 0, 0], ['98765432', '2026-05-12', 4, -1, 1]],
    'balancos': [['12345678', '2026-08-12', 8.5e9, 1.9e9, 31.0e9], ['12345678', '2026-11-11', 8.9e9, 1.6e9, 31.8e9]],
    'assembleias': [['98765432', '2026-06-02']],
    'ipe_eventos': [['98765432', '2026-05-29', 1, 0], ['98765432', '2026-06-02', 0, 1]],
    'precos_acoes': [['2026-11-24', 'EXMP3', 41.18], ['2026-11-25', 'EXMP3', 40.77], ['2026-11-26', 'EXMP3', 41.02]],
    'fatores': [['2026-11-24', 128450, 5.62, 13.1, 71.2, 1045, 18.3, 4.42, 98.5],
                ['2026-11-25', 127980, 5.65, 13.2, 70.8, 1038, 18.1, 4.40, 97.9]],
    'cdi': [['2026-11-24', 13.65], ['2026-11-25', 13.65]],
}


def normaliza(x):
    """Tipos certos por coluna: datas, códigos (texto), números (aceita vírgula decimal)."""
    x = x.copy(); x.columns = x.columns.astype(str).str.strip().str.lower()
    for c in x:
        if c.startswith('data') or c == 'vencimento':
            x[c] = data(x[c].astype(str))
        elif c in IDS:
            x[c] = x[c].astype(str).str.strip().where(x[c].notna())
        else:
            x[c] = num(x[c].astype(object))
    if 'cnpj_raiz' in x:
        x['cnpj_raiz'] = raiz(x.cnpj_raiz)
    return x


def le_tabelas(fonte):
    """Excel (.xlsx, uma aba por tabela; aba grande dividida em nome, nome_2...) ou pasta com um .parquet por tabela."""
    fonte = Path(fonte)
    if fonte.suffix.lower() != '.xlsx':
        return {k: pd.read_parquet(fonte / f'{k}.parquet') for k in ABAS if (fonte / f'{k}.parquet').exists()}
    if not fonte.exists():
        return {}
    xl = pd.read_excel(fonte, sheet_name=None, dtype={c: str for c in IDS})
    return {k: pd.concat([v for n, v in xl.items() if n == k or re.fullmatch(rf'{k}_\d+', n)], ignore_index=True)
            for k in ABAS if k in xl}


def grava_tabelas(fonte, T):
    """Grava no mesmo formato (Excel ou pasta de parquets); troca o arquivo só no fim, nunca fica pela metade."""
    fonte = Path(fonte)
    T = {k: normaliza(pd.DataFrame(columns=c) if T.get(k) is None else T[k]).reindex(columns=c) for k, (_, c, _) in ABAS.items()}
    if fonte.suffix.lower() != '.xlsx':
        fonte.mkdir(parents=True, exist_ok=True)
        for k, x in T.items():
            x.to_parquet(fonte / f'{k}.tmp', index=False); (fonte / f'{k}.tmp').replace(fonte / f'{k}.parquet')
        return
    tmp = fonte.with_name(fonte.stem + '.tmp.xlsx')
    with pd.ExcelWriter(tmp, engine='xlsxwriter') as w:
        pd.DataFrame([(k, u, ', '.join(c), d) for k, (u, c, d) in ABAS.items()],
                     columns=['aba', 'usada_por', 'colunas', 'descricao']).to_excel(w, sheet_name='LEIA-ME', index=False)
        for k, x in T.items():
            for i in range(0, max(len(x), 1), 1_000_000):
                x.iloc[i:i + 1_000_000].to_excel(w, sheet_name=k if i == 0 else f'{k}_{i // 1_000_000 + 1}', index=False)
    tmp.replace(fonte)


def modelo(fonte):
    grava_tabelas(fonte, {k: pd.DataFrame(v, columns=ABAS[k][1]) for k, v in EXEMPLO.items()})
    print(f'exemplo em {fonte} (linhas fictícias)')


def carrega(fonte):
    """Lê o Excel/parquets e grava dados/ (cópia de trabalho) no formato que os dois modelos leem."""
    DADOS.mkdir(exist_ok=True)
    T = le_tabelas(fonte)
    for k, (_, cols, _) in ABAS.items():
        if k not in T or not len(T[k]):
            if k in ('cadastro_debentures', 'precos_debentures'):
                raise ValueError(f'falta a tabela {k} em {fonte}')
            print(f'  {k}: vazio (opcional)'); (DADOS / f'{k}.csv').unlink(missing_ok=True); continue
        x = normaliza(T[k])
        falta = [c for c in cols if c not in x]
        if falta:
            raise ValueError(f'{k}: faltam as colunas {falta}')
        if k == 'marcas_diarias':
            x.to_parquet(DADOS / 'marcas_diarias.parquet', index=False)
        else:
            x = x.rename(columns={'cnpj_raiz': 'root'}) if k == 'ipe_eventos' else x
            x.to_csv(DADOS / f'{k}.csv', sep=';', decimal=',', index=False)
        print(f'  {k}: {len(x):,} linhas')
    (DADOS / 'score_mensal.csv').unlink(missing_ok=True)          # recalcula o score mensal com os dados novos
    p = pd.read_csv(DADOS / 'precos_debentures.csv', sep=';', usecols=['data'], parse_dates=['data'])
    if p.data.dt.to_period('M').nunique() < 24:
        raise ValueError('formato OK, mas o modelo precisa de pelo menos 2 anos de preços (de preferência desde 2019); '
                         'as linhas de exemplo só mostram o formato')


# ================================================================== RODAR (uma vez / sempre)
class Tee(io.TextIOBase):
    """Escreve no log e, se houver, na tela."""
    def __init__(self, *fs): self.fs = [f for f in fs if f is not None]
    def write(self, s):
        for f in self.fs: f.write(s); f.flush()
        return len(s)


def roda(backtest_tambem=False):
    SAIDA.mkdir(exist_ok=True)
    with open(SAIDA / 'log.txt', 'a', encoding='utf-8') as log, contextlib.redirect_stdout(Tee(sys.__stdout__, log)):
        print(f'\n===== {datetime.now():%d/%m/%Y %H:%M} | lendo {FONTE}')
        try:
            if COLETAR and (AQUI / 'coleta_dados.py').exists():
                try:
                    import coleta_dados
                    coleta_dados.atualiza(FONTE)
                except Exception as e:                          # sem internet / Excel aberto: segue com o que já tem
                    print(f'coleta falhou ({type(e).__name__}: {e}); usando os dados como estão')
            carrega(FONTE)
            print('\n--- MODELO MENSAL')
            D, P, C, diario = prepara()
            if backtest_tambem:
                backtest(P, C)
            lista(D, P, C, diario)
            A = pd.read_parquet(DADOS / 'marcas_diarias.parquet') if (DADOS / 'marcas_diarias.parquet').exists() else None
            dias = 0 if A is None else A.data.nunique()
            print('\n--- ALERTA DIÁRIO')
            if dias < 252 + H:
                print(f'  pulado: precisa de ~{252 + H} dias de marcas ANBIMA (tem {dias}). O histórico vai se formando a cada '
                      'rodada; para ter já, copie arquivos dbAAMMDD.txt antigos para cache/anbima/')
            else:
                N = pd.read_csv(DADOS / 'negocios.csv', sep=';', decimal=',', parse_dates=['data'])
                E = pd.read_csv(DADOS / 'ipe_eventos.csv', sep=';', dtype={'root': str}, parse_dates=['data'])
                X = painel_diario(A, N, E, score_mensal())
                if backtest_tambem:
                    backtest_diario(X)
                alertas(X)
            print(f'ok ({datetime.now():%H:%M})')
        except (Exception, SystemExit) as e:                      # nunca derruba o loop: registra e espera a próxima
            print(f'ERRO: {e}')
            if not isinstance(e, (ValueError, SystemExit)):
                traceback.print_exc(file=sys.stdout)


def proxima(agora):
    hs = [datetime.combine(agora.date() + timedelta(days=d), datetime.strptime(h, '%H:%M').time()) for d in (0, 1) for h in HORARIOS]
    return min(h for h in hs if h > agora)


def sempre():
    roda()
    while True:
        t = proxima(datetime.now())
        print(f'próxima rodada {t:%d/%m %H:%M} (Ctrl+C para parar)')
        while datetime.now() < t:                                 # dorme em pedaços: aguenta o PC hibernar
            time.sleep(min(300, max(1, (t - datetime.now()).total_seconds())))
        roda()


ATALHO = Path(os.environ.get('APPDATA', '')) / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' / 'Startup' / 'modelo_debentures.cmd'


def instalar():
    pyw = Path(sys.executable).with_name('pythonw.exe')
    ATALHO.write_text(f'@start "" "{pyw if pyw.exists() else sys.executable}" "{Path(__file__).resolve()}" --dados "{FONTE}"\n', encoding='utf-8')
    print(f'instalado: {ATALHO}\nvai começar sozinho (sem janela) quando o Windows ligar; para começar já, rode sem argumentos.')


if __name__ == '__main__':
    a = argparse.ArgumentParser(description='Modelo de queda de debêntures (dados -> saida/)')
    for o in ('agora', 'backtest', 'instalar', 'desinstalar', 'modelo', 'sem_coleta'):
        a.add_argument(f'--{o.replace("_", "-")}', dest=o, action='store_true')
    a.add_argument('--dados', help='Excel .xlsx ou pasta de parquets (padrão: FONTE no topo do arquivo)')
    a = a.parse_args()
    if a.dados:
        FONTE = Path(a.dados).resolve()
    if a.sem_coleta:
        COLETAR = False
    if a.modelo:
        modelo(FONTE)
    elif a.instalar:
        instalar()
    elif a.desinstalar:
        ATALHO.unlink(missing_ok=True); print('atalho removido')
    elif a.agora or a.backtest:
        roda(a.backtest)
    else:
        sempre()
