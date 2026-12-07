"""Piloto: preço justo e previsão de 20 dias úteis de 10 debêntures, com 3 abas de Excel.

    python piloto.py piloto.xlsx              hoje -> previsao.csv
    python piloto.py piloto.xlsx --backtest   + teste fora da amostra -> backtest.csv

justo_bps  = spread que as outras debêntures do mesmo emissor indicam (distância normal de 120 dias). desvio > 0 = papel barato.
prev20_bps = previsão da mudança do spread em 20 dias úteis (EXPERIMENTAL: no teste público não bateu "fica parado").

papeis : codigo, emissor, indexador (DI/IPCA), acao, fator, alvo (1 = um dos 10, 0 = par do mesmo emissor)
marcas : data, codigo, taxa (% a.a.: DI+ ou IPCA+), duration (anos)
mercado: data, ntnb5, ntnb10 (obrigatórias se houver IPCA); ibov, usdbrl, uma coluna por fator e por ação (opcionais)
"""
import sys
import numpy as np
import pandas as pd

H, LAM, MIN_TREINO = 20, 50.0, 1500          # horizonte (dias úteis), ridge, linhas mínimas de treino
BLOCOS = {'proprio': ['d5', 'd20'], 'irmas': ['gap', 'irm5', 'irm20'], 'mercado': ['mkt20'],
          'acao': ['ac20', 'ac60'], 'fator': ['ft20', 'usd20']}
X = sum(BLOCOS.values(), [])


def carrega(arq):
    P, M, K = (pd.read_excel(arq, sheet_name=a) for a in ('papeis', 'marcas', 'mercado'))
    M['data'], K['data'] = pd.to_datetime(M.data), pd.to_datetime(K.data)
    falta = set(M.codigo) ^ set(P.codigo)
    if falta: print('AVISO, códigos só em uma das abas (papeis/marcas):', sorted(falta))
    return P.set_index('codigo'), M[M.codigo.isin(P.codigo)], K.set_index('data').sort_index()


def variaveis(P, M, K):
    S = M.pivot_table(index='data', columns='codigo', values='taxa').sort_index() * 100   # bps
    D = M.pivot_table(index='data', columns='codigo', values='duration').reindex(S.index).ffill()
    S, K = S.ffill(limit=3), K.reindex(S.index.union(K.index)).ffill(limit=5).reindex(S.index)
    for c in S:                                                    # IPCA: tira a NTN-B da mesma duration
        if P.indexador[c] == 'IPCA':
            S[c] -= 100 * (K.ntnb5 + (K.ntnb10 - K.ntnb5) * ((D[c].clip(2, 10) - 5) / 5))
    esc = S.diff(H).rolling(120, min_periods=60).std().clip(lower=5)   # tamanho típico do movimento de cada papel
    L = np.log(K.where(K > 0))
    nada = pd.Series(np.nan, S.index)                              # coluna de mercado não preenchida = variável zerada
    out = []
    for c in S:
        p = P.loc[c]
        irm = [k for k in S if k != c and P.emissor[k] == p.emissor and P.indexador[k] == p.indexador] \
            or [k for k in S if k != c and P.emissor[k] == p.emissor]
        fora = [k for k in S if P.emissor[k] != p.emissor]
        dif = S[irm].rsub(S[c], axis=0)
        dif = dif - dif.rolling(120, min_periods=40).median()         # distância de cada irmã vs o normal dela
        ac = L[p.acao] - L.ibov if {p.acao, 'ibov'} <= set(L) else nada
        usd = L.get('usdbrl', nada)
        ft = usd if p.fator == 'usdbrl' else L.get(p.fator, nada) + usd    # fator em reais
        f = pd.DataFrame({'s': S[c], 'dur': D[c], 'esc': esc[c], 'y': S[c].shift(-H) - S[c],
                          'd5': S[c].diff(5), 'd20': S[c].diff(20), 'gap': dif.median(axis=1),
                          'irm5': S[irm].diff(5).median(axis=1), 'irm20': S[irm].diff(20).median(axis=1),
                          'mkt20': S[fora].diff(20).median(axis=1)})
        for k in ('y', 'd5', 'd20', 'gap', 'irm5', 'irm20', 'mkt20'): f[k] = (f[k] / f.esc).clip(-4, 4) if k != 'y' else f[k] / f.esc
        for k, v, n in (('ac20', ac, 20), ('ac60', ac, 60), ('ft20', ft, 20), ('usd20', usd, 20)):
            r = v.diff(n); f[k] = (r / r.rolling(250, min_periods=60).std()).clip(-4, 4)
        out.append(f.assign(codigo=c, alvo=p.alvo, i=range(len(f))).reset_index())
    F = pd.concat(out).dropna(subset=['s', 'esc'])
    F[X] = F[X].fillna(0)
    return F


def ajusta(tr, cols):
    A, y = tr[cols].to_numpy(), tr.y.clip(-4, 4).to_numpy()
    return np.linalg.solve(A.T @ A + LAM * np.eye(len(cols)), A.T @ y)        # sem intercepto: sem aposta de direção fixa


def backtest(F, cols=X, passo=20):
    """Re-treina a cada 20 dias úteis só com resultados já conhecidos; prevê os 20 dias seguintes."""
    R = []
    for i in range(0, F.i.max() + 1, passo):
        tr, te = F[(F.i + H <= i) & F.y.notna()], F[F.i.between(i + 1, i + passo) & F.y.notna()]
        if len(tr) >= MIN_TREINO and len(te):
            R.append(te.assign(prev=te[cols].to_numpy() @ ajusta(tr, cols)))
    return pd.concat(R)


def resumo(R):
    """Erros médios em bps. Justo: estima o spread de hoje sem usar a marca do papel dos últimos 20 dias."""
    d20, forte = R.d20 * R.esc, R[R.prev.abs() >= .3]
    return {'n': len(R), 'justo_parado': d20.abs().mean(), 'justo_mercado': (d20 - R.mkt20 * R.esc).abs().mean(),
            'justo_irmas': (d20 - R.irm20 * R.esc).abs().mean(), 'prev_parado': (R.y * R.esc).abs().mean(),
            'prev_modelo': ((R.y - R.prev) * R.esc).abs().mean(), 'acerto_direcao': (np.sign(R.prev) == np.sign(R.y)).mean(),
            'n_forte': len(forte), 'acerto_forte': (np.sign(forte.prev) == np.sign(forte.y)).mean()}


if __name__ == '__main__':
    P, M, K = carrega(sys.argv[1])
    if M.empty: sys.exit('Aba marcas vazia: cole data, codigo, taxa, duration.')
    F = variaveis(P, M, K)
    h = F[(F.data == F.data.max()) & (F.alvo == 1)].copy() if len(F) else F
    sem = sorted(set(P.index[P.alvo == 1]) - set(h.codigo)) if len(F) else list(P.index[P.alvo == 1])
    if sem: print('AVISO, alvos sem resultado na última data (sem marca recente ou com menos de ~80 dias):', sem)
    if h.empty: sys.exit('Histórico insuficiente.')
    h['desvio_bps'] = h.gap * h.esc
    h['justo_bps'] = h.s - h.desvio_bps
    h['desvio_preco_%'] = h.desvio_bps * h.dur / 100
    tr = F[F.y.notna()]
    if len(tr) >= MIN_TREINO:
        w = ajusta(tr, X)
        h['prev20_bps'] = h[X].to_numpy() @ w * h.esc
        for b, cs in BLOCOS.items(): h['de_' + b] = h[cs].to_numpy() @ w[[X.index(c) for c in cs]] * h.esc
    else: print(f'Só o preço justo: previsão precisa de {MIN_TREINO} linhas, há {len(tr)}')
    h = h.rename(columns={'s': 'spread_bps'}).set_index('codigo')
    h = h[[c for c in h if c in ('data', 'spread_bps', 'dur', 'prev20_bps') or c.startswith(('justo', 'desvio', 'de_'))]].round(2)
    h.to_csv('previsao.csv', sep=';', decimal=','); print(h.to_string())
    if '--backtest' in sys.argv and len(tr) >= MIN_TREINO:
        R = backtest(F); R = R[R.alvo == 1]
        T = pd.DataFrame({'TODOS': resumo(R), **{c: resumo(g) for c, g in R.groupby('codigo')}}).T.round(3)
        T.to_csv('backtest.csv', sep=';', decimal=','); print(T.to_string())
