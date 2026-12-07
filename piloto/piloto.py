"""Piloto: preço justo de 10 debêntures a partir dos outros papéis do mesmo emissor. Lê um Excel com 3 abas.

COMO RODAR (na pasta onde estão piloto.py e o Excel; salve e feche o Excel antes)
    pip install pandas numpy openpyxl
    python piloto.py piloto.xlsx              resultado de hoje                  -> previsao.csv
    python piloto.py piloto.xlsx --backtest   idem + teste com o passado         -> backtest.csv

O QUE PREENCHER (a aba LEIA-ME do Excel explica coluna por coluna; a aba EXEMPLOS mostra linhas prontas)
    papeis    1 linha por debênture. Já vem pronta.
              codigo | emissor | indexador (DI ou IPCA) | acao | fator | alvo (1 = um dos 10, 0 = par)
    marcas    1 linha por debênture POR DIA.
              data | codigo | taxa (% a.a.; DI + 1,25% = 1,25; IPCA + 7,80% = 7,80) | duration (em ANOS = dias úteis / 252)
    mercado   1 linha por DIA.
              data | ntnb5 | ntnb10 (taxas das NTN-B de ~5 e ~10 anos de prazo, % a.a.)
              opcionais: ibov | usdbrl | brent | minerio | acucar | uma coluna por ação

O QUE O SCRIPT FAZ
    1. Lê as 3 abas e confere erros comuns (unidade errada, código repetido, coluna faltando).
    2. Spread: papel DI usa a própria taxa; papel IPCA usa a taxa menos a NTN-B interpolada.
    3. Preço justo: mede a distância do papel para cada outro papel do emissor e compara com o normal dos últimos 120 dias.
       Se a distância normal é 30 bps e hoje é 45, o papel está 15 bps barato: desvio_bps = +15.
    4. Previsão de 20 dias úteis (EXPERIMENTAL: no teste público não foi melhor que supor "fica parado").
    5. Com --backtest, repete tudo no passado usando só o que já se sabia em cada data.
"""
import sys
import numpy as np
import pandas as pd

H = 20               # horizonte da previsão, em dias úteis
LAM = 50.0           # freio da regressão (ridge): maior = previsões mais perto de zero
MIN_TREINO = 1500    # mínimo de linhas (papel x dia) com resultado conhecido para treinar a previsão
# Variáveis da previsão. Números = janela em dias úteis (d5 = mudança do spread do papel em 5 dias).
BLOCOS = {'proprio': ['d5', 'd20'],              # movimento recente do próprio papel
          'irmas': ['gap', 'irm5', 'irm20'],     # desvio do preço justo e movimento dos outros papéis do emissor
          'mercado': ['mkt20'],                  # movimento dos papéis dos outros emissores
          'acao': ['ac20', 'ac60'],              # ação do emissor menos Ibovespa
          'fator': ['ft20', 'usd20']}            # commodity em reais e dólar
X = sum(BLOCOS.values(), [])
COLUNAS = {'papeis': ['codigo', 'emissor', 'indexador', 'acao', 'fator', 'alvo'],
           'marcas': ['data', 'codigo', 'taxa', 'duration'], 'mercado': ['data']}


def numero(s):
    """Aceita número do Excel ou texto brasileiro ('1.234,56')."""
    if pd.api.types.is_numeric_dtype(s): return s
    t = s.map(lambda v: v.strip().replace('.', '').replace(',', '.') if isinstance(v, str) and ',' in v else v)
    return pd.to_numeric(t, errors='coerce')


def dia(s):
    """Aceita data do Excel ou texto (31/12/2025 ou 2025-12-31)."""
    return s.map(lambda v: pd.to_datetime(v, dayfirst=isinstance(v, str) and '/' in v, errors='coerce')).astype('datetime64[ns]').dt.normalize()


def carrega(arq):
    """Lê as 3 abas, padroniza e para com uma mensagem clara se algo estiver preenchido errado."""
    T = {}
    for aba, cols in COLUNAS.items():
        try: t = pd.read_excel(arq, sheet_name=aba).dropna(how='all')
        except ValueError: sys.exit(f'ERRO: não achei a aba "{aba}" no Excel.')
        t.columns = [str(c).strip() if str(c).strip().lower() not in cols + ['ntnb5', 'ntnb10'] else str(c).strip().lower() for c in t]
        falta = [c for c in cols if c not in t]
        if falta: sys.exit(f'ERRO na aba {aba}: faltam as colunas {falta}. Os nomes ficam na linha 1.')
        T[aba] = t
    P, M, K = T['papeis'], T['marcas'], T['mercado']
    if M.empty: sys.exit('A aba marcas está vazia. Preencha data, codigo, taxa e duration (veja a aba EXEMPLOS).')
    for t in (P, M): t['codigo'] = t.codigo.astype(str).str.strip().str.upper()
    P['indexador'] = P.indexador.astype(str).str.strip().str.upper()
    M['data'], K['data'] = dia(M.data), dia(K.data)
    for t, cs in ((M, ['taxa', 'duration']), (K, [c for c in K if c != 'data'])):
        for c in cs: t[c] = numero(t[c])

    if P.codigo.duplicated().any(): sys.exit(f'ERRO na aba papeis: código repetido {sorted(P.codigo[P.codigo.duplicated()])}')
    ruim = P.codigo[~P.indexador.isin(['DI', 'IPCA'])]
    if len(ruim): sys.exit(f'ERRO na aba papeis: indexador tem de ser DI ou IPCA em {sorted(ruim)}')
    extra, vazio = sorted(set(M.codigo) - set(P.codigo)), sorted(set(P.codigo) - set(M.codigo))
    if extra: print('AVISO: códigos em marcas que não estão em papeis (ignorados):', extra)
    if vazio: print('AVISO: códigos em papeis sem nenhuma linha em marcas:', vazio)
    M = M[M.codigo.isin(P.codigo)]
    inc = M[['data', 'taxa', 'duration']].isna().any(axis=1)
    if inc.any(): print(f'AVISO: {inc.sum()} linhas de marcas com data, taxa ou duration vazia ou ilegível (ignoradas)')
    M = M[~inc]
    if M.empty: sys.exit('ERRO: nenhuma linha válida na aba marcas.')
    if M.duplicated(['data', 'codigo']).any(): print('AVISO: há mais de uma linha para o mesmo papel e dia em marcas; fica a última')
    M = M.drop_duplicates(['data', 'codigo'], keep='last')
    if M.duration.median() > 25: sys.exit('ERRO: duration parece estar em dias. Ponha em ANOS (dias úteis / 252).')
    med = M.groupby(M.codigo.map(P.set_index('codigo').indexador)).taxa.median()
    if med.max() > 40: sys.exit('ERRO: taxa parece estar em bps. Ponha em % a.a. (125 bps = 1,25).')
    if med.get('IPCA', 9) < .5: sys.exit('ERRO: taxa parece estar em fração. Ponha em % a.a. (0,078 = 7,80).')
    if med.get('DI', 0) > 8: print('AVISO: taxas DI altas. Use só o spread sobre o CDI (DI + 1,25% = 1,25), não a taxa total.')
    K = K.dropna(subset=['data']).drop_duplicates('data', keep='last').set_index('data').sort_index()
    if 'IPCA' in med.index:
        if not {'ntnb5', 'ntnb10'} <= set(K) or K[['ntnb5', 'ntnb10']].dropna().empty:
            sys.exit('ERRO na aba mercado: há papéis IPCA, então ntnb5 e ntnb10 são obrigatórias.')
        if not .5 < K.ntnb5.median() < 40: sys.exit('ERRO na aba mercado: ntnb5 e ntnb10 vão em % a.a. (7,85).')
    return P.set_index('codigo'), M, K


def variaveis(P, M, K):
    """Uma linha por papel e dia, com o spread (bps), o desvio do preço justo e as variáveis da previsão.
    Tudo olha só para trás; a única coluna do futuro é y (o resultado que a previsão tenta acertar)."""
    S = M.pivot_table(index='data', columns='codigo', values='taxa').sort_index() * 100   # bps
    D = M.pivot_table(index='data', columns='codigo', values='duration').reindex(S.index).ffill()
    # buracos curtos: repete o último valor por até 3 dias (marcas) ou 5 dias (mercado)
    S, K = S.ffill(limit=3), K.reindex(S.index.union(K.index)).ffill(limit=5).reindex(S.index)
    for c in S:                                                    # IPCA: tira a NTN-B interpolada pela duration
        if P.indexador[c] == 'IPCA':
            S[c] -= 100 * (K.ntnb5 + (K.ntnb10 - K.ntnb5) * ((D[c].clip(2, 10) - 5) / 5))
    esc = S.diff(H).rolling(120, min_periods=60).std().clip(lower=5)   # tamanho típico do movimento de cada papel
    L = np.log(K.where(K > 0))
    nada = pd.Series(np.nan, S.index)                              # coluna de mercado não preenchida = variável zerada
    out = []
    for c in S:
        p = P.loc[c]
        # irmãs: mesmo emissor e indexador; se não houver, qualquer papel do emissor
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
        f['tem_justo'] = f.gap.notna()                                # sem irmã com ~40 dias em comum não há preço justo
        for k in ('y', 'd5', 'd20', 'gap', 'irm5', 'irm20', 'mkt20'): f[k] = (f[k] / f.esc).clip(-4, 4) if k != 'y' else f[k] / f.esc
        for k, v, n in (('ac20', ac, 20), ('ac60', ac, 60), ('ft20', ft, 20), ('usd20', usd, 20)):
            r = v.diff(n); f[k] = (r / r.rolling(250, min_periods=60).std()).clip(-4, 4)
        out.append(f.assign(codigo=c, alvo=p.alvo, i=range(len(f))).reset_index())
    F = pd.concat(out).dropna(subset=['s', 'esc'])
    F[X] = F[X].fillna(0)
    return F


def ajusta(tr, cols):
    """Pesos da regressão ridge, um conjunto só para todos os papéis."""
    A, y = tr[cols].to_numpy(), tr.y.clip(-4, 4).to_numpy()
    return np.linalg.solve(A.T @ A + LAM * np.eye(len(cols)), A.T @ y)        # sem intercepto: sem aposta de direção fixa


def backtest(F, cols=X, passo=20):
    """Re-treina a cada 20 dias úteis só com resultados já conhecidos; prevê os 20 dias seguintes."""
    R = []
    for i in range(0, F.i.max() + 1, passo):
        tr, te = F[(F.i + H <= i) & F.y.notna()], F[F.i.between(i + 1, i + passo) & F.y.notna()]
        if len(tr) >= MIN_TREINO and len(te):
            R.append(te.assign(prev=te[cols].to_numpy() @ ajusta(tr, cols)))
    return pd.concat(R) if R else pd.DataFrame()


def resumo(R):
    """Erros médios em bps. Justo: estima o spread de hoje sem usar a marca do papel dos últimos 20 dias."""
    d20, forte = R.d20 * R.esc, R[R.prev.abs() >= .3]
    return {'n': len(R), 'justo_parado': d20.abs().mean(), 'justo_mercado': (d20 - R.mkt20 * R.esc).abs().mean(),
            'justo_irmas': (d20 - R.irm20 * R.esc).abs().mean(), 'prev_parado': (R.y * R.esc).abs().mean(),
            'prev_modelo': ((R.y - R.prev) * R.esc).abs().mean(), 'acerto_direcao': (np.sign(R.prev) == np.sign(R.y)).mean(),
            'n_forte': len(forte), 'acerto_forte': (np.sign(forte.prev) == np.sign(forte.y)).mean()}


if __name__ == '__main__':
    if len(sys.argv) < 2: sys.exit('Uso: python piloto.py piloto.xlsx [--backtest]')
    P, M, K = carrega(sys.argv[1])
    F = variaveis(P, M, K)
    h = F[(F.data == F.data.max()) & (F.alvo == 1)].copy() if len(F) else F
    sem = sorted(set(P.index[P.alvo == 1]) - set(h.codigo)) if len(F) else list(P.index[P.alvo == 1])
    if sem: print('AVISO, alvos sem resultado na última data (sem marca recente ou com menos de ~80 dias):', sem)
    if h.empty: sys.exit('Histórico insuficiente: são necessários pelo menos ~80 dias úteis de marcas por papel.')
    h['desvio_bps'] = (h.gap * h.esc).where(h.tem_justo)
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
    print('\nGravado em previsao.csv. desvio_bps > 0: papel barato contra os outros do emissor. prev20_bps: experimental.')
    if '--backtest' in sys.argv:
        R = backtest(F)
        if R.empty: sys.exit('Backtest não rodou: histórico curto. O ideal são 2 anos ou mais.')
        R = R[R.alvo == 1]
        T = pd.DataFrame({'TODOS': resumo(R), **{c: resumo(g) for c, g in R.groupby('codigo')}}).T.round(3)
        T.to_csv('backtest.csv', sep=';', decimal=','); print(T.to_string())
        print('\nGravado em backtest.csv. Erros em bps: o preço justo ajuda se justo_irmas < justo_parado e < justo_mercado.')
