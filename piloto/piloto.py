"""Piloto: preço justo de 10 debêntures a partir dos outros papéis do mesmo emissor. Lê um Excel com 3 abas.

COMO RODAR (na pasta onde estão piloto.py e o Excel; salve e feche o Excel antes)
    pip install pandas numpy openpyxl
    python piloto.py piloto.xlsx              resultado de hoje                  -> previsao.csv
    python piloto.py piloto.xlsx --backtest   idem + teste com o passado         -> backtest.csv

O QUE PREENCHER (a aba LEIA-ME do Excel explica coluna por coluna; a aba EXEMPLOS mostra linhas prontas)
    papeis    1 linha por debênture. Já vem pronta.
              codigo | emissor | indexador (DI ou IPCA) | taxa_emissao (% a.a.) | acao | fator | alvo (1 = um dos 10, 0 = par)
    marcas    1 linha por debênture POR DIA.
              data | codigo | taxa (% a.a.; DI + 1,25% = 1,25; IPCA + 7,80% = 7,80) | percent_pu_par (97,81) | duration (ANOS = dias úteis / 252)
              Papel marcado por taxa naquele dia: preencha taxa e duration. Marcado por % do PU par: deixe taxa VAZIA e preencha
              percent_pu_par (duration se houver). O papel pode trocar de um dia para o outro. Se as duas vierem cheias, vale a taxa.
    mercado   1 linha por DIA.
              data | ntnb5 | ntnb10 (taxas das NTN-B de ~5 e ~10 anos de prazo, % a.a.)
              opcionais: ibov | usdbrl | brent | minerio | acucar | uma coluna por ação

O QUE O SCRIPT FAZ
    1. Lê as 3 abas e confere erros comuns (unidade errada, código repetido, coluna faltando).
    2. Taxa <-> percent: converte um no outro pela taxa de emissão e pela duration, para o histórico não quebrar quando o papel troca:
       percent = 100 x ((1 + taxa) / (1 + taxa_emissao)) ^ (-duration)
    3. Spread: papel DI usa a própria taxa; papel IPCA usa a taxa menos a NTN-B interpolada.
    4. Preço justo: mede a distância do papel para cada outro papel do emissor e compara com o normal dos últimos 120 dias.
       Papel marcado hoje por taxa: compara spreads. Se a distância normal é 30 bps e hoje é 45, está 15 bps barato: desvio_bps = +15.
       Papel sem marca recente também recebe preço justo, pelas irmãs de hoje (precisa de 40 dias em comum nos últimos 120).
       Papel marcado hoje por percent: compara preços (% do par), porque em papel estressado o spread em bps perde o sentido.
    5. Previsão de 20 dias úteis (EXPERIMENTAL: no teste público não foi melhor que supor "fica parado").
    6. Com --backtest, repete tudo no passado usando só o que já se sabia em cada data.
"""
import sys
import warnings
import numpy as np
import pandas as pd

warnings.filterwarnings('ignore', 'Mean of empty slice')     # papel sem nenhum dado numa das unidades: normal

H = 20               # horizonte da previsão, em dias úteis
LAM = 50.0           # freio da regressão (ridge): maior = previsões mais perto de zero
TAXA_MAX = 40.0      # % a.a.; acima disso o script para, porque costuma ser bps ou percent na coluna errada
MIN_TREINO = 1500    # mínimo de linhas (papel x dia) com resultado conhecido para treinar a previsão
# Variáveis da previsão. Números = janela em dias úteis (d5 = mudança do spread do papel em 5 dias).
BLOCOS = {'proprio': ['d5', 'd20'],              # movimento recente do próprio papel
          'irmas': ['gap', 'irm5', 'irm20'],     # desvio do preço justo e movimento dos outros papéis do emissor
          'mercado': ['mkt20'],                  # movimento dos papéis dos outros emissores
          'acao': ['ac20', 'ac60'],              # ação do emissor menos Ibovespa
          'fator': ['ft20', 'usd20']}            # commodity em reais e dólar
X = sum(BLOCOS.values(), [])
COLUNAS = {'papeis': ['codigo', 'emissor', 'indexador', 'acao', 'fator', 'alvo'],
           'marcas': ['data', 'codigo'], 'mercado': ['data']}
OPCIONAIS = {'papeis': ['taxa_emissao'], 'marcas': ['taxa', 'percent_pu_par', 'duration'], 'mercado': ['ntnb5', 'ntnb10']}


def numero(s):
    """Aceita número do Excel ou texto brasileiro ('1.234,56')."""
    if pd.api.types.is_numeric_dtype(s): return s
    t = s.map(lambda v: v.strip().replace('.', '').replace(',', '.') if isinstance(v, str) and ',' in v else v)
    return pd.to_numeric(t, errors='coerce')


def dia(s):
    """Aceita data do Excel ou texto (31/12/2025 ou 2025-12-31)."""
    return s.map(lambda v: pd.to_datetime(v, dayfirst=isinstance(v, str) and not v.strip()[:4].isdigit(), errors='coerce')).astype('datetime64[ns]').dt.normalize()


def carrega(arq):
    """Lê as 3 abas, padroniza e para com uma mensagem clara se algo estiver preenchido errado."""
    T = {}
    for aba, cols in COLUNAS.items():
        try: t = pd.read_excel(arq, sheet_name=aba).dropna(how='all')
        except ValueError: sys.exit(f'ERRO: não achei a aba "{aba}" no Excel.')
        t.columns = [str(c).strip() if str(c).strip().lower() not in cols + OPCIONAIS[aba] else str(c).strip().lower() for c in t]
        falta = [c for c in cols if c not in t]
        if falta: sys.exit(f'ERRO na aba {aba}: faltam as colunas {falta}. Os nomes ficam na linha 1.')
        T[aba] = t.reindex(columns=[*t, *[c for c in OPCIONAIS[aba] if c not in t]])
    P, M, K = T['papeis'], T['marcas'], T['mercado']
    if M.empty: sys.exit('A aba marcas está vazia. Preencha data, codigo, taxa ou percent_pu_par, e duration (veja a aba EXEMPLOS).')
    for t in (P, M): t['codigo'] = t.codigo.astype(str).str.strip().str.upper()
    P['indexador'] = P.indexador.astype(str).str.strip().str.upper()
    M['data'], K['data'] = dia(M.data), dia(K.data)
    for t, cs in ((P, ['taxa_emissao']), (M, OPCIONAIS['marcas']), (K, [c for c in K if c != 'data'])):
        for c in cs: t[c] = numero(t[c])

    if P.codigo.duplicated().any(): sys.exit(f'ERRO na aba papeis: código repetido {sorted(P.codigo[P.codigo.duplicated()])}')
    ruim = P.codigo[~P.indexador.isin(['DI', 'IPCA'])]
    if len(ruim): sys.exit(f'ERRO na aba papeis: indexador tem de ser DI ou IPCA em {sorted(ruim)}')
    extra, vazio = sorted(set(M.codigo) - set(P.codigo)), sorted(set(P.codigo) - set(M.codigo))
    if extra: print('AVISO: códigos em marcas que não estão em papeis (ignorados):', extra)
    if vazio: print('AVISO: códigos em papeis sem nenhuma linha em marcas:', vazio)
    M = M[M.codigo.isin(P.codigo)].copy()
    M[OPCIONAIS['marcas']] = M[OPCIONAIS['marcas']].replace(0, np.nan)            # zero = não preenchido
    inc = M.data.isna() | (M.taxa.isna() & M.percent_pu_par.isna())
    if inc.any(): print(f'AVISO: {inc.sum()} linhas de marcas sem data ou sem taxa e percent_pu_par (ignoradas)')
    M = M[~inc]
    if M.empty: sys.exit('ERRO: nenhuma linha válida na aba marcas.')
    if M.duplicated(['data', 'codigo']).any(): print('AVISO: há mais de uma linha para o mesmo papel e dia em marcas; fica a última')
    M = M.drop_duplicates(['data', 'codigo'], keep='last').sort_values(['codigo', 'data'])
    sd = (M.taxa.notna() & M.duration.isna()).sum()
    if sd: print(f'AVISO: {sd} linhas com taxa e sem duration; usa a última duration conhecida do papel')
    quem = lambda m: sorted(M.codigo[m].unique())
    if (M.duration > 25).any(): sys.exit(f'ERRO: duration parece estar em dias em {quem(M.duration > 25)}. Ponha em ANOS (dias úteis / 252).')
    if (M.taxa > TAXA_MAX).any():
        sys.exit(f'ERRO: taxa acima de {TAXA_MAX:.0f}% a.a. em {quem(M.taxa > TAXA_MAX)}. Se for % do PU par, ponha em percent_pu_par e deixe '
                 'taxa vazia. Se for bps, divida por 100. Se for mesmo a taxa, aumente TAXA_MAX no início do script.')
    v = M[M.taxa.notna()]
    pulo = sorted(v.codigo[v.groupby('codigo').taxa.diff().abs() > 10].unique())
    if pulo: print('AVISO: taxa mudou mais de 10 pontos entre duas marcas; confira se não é percent_pu_par na coluna errada:', pulo)
    med = M.groupby(M.codigo.map(P.set_index('codigo').indexador)).taxa.median()
    if med.get('IPCA', 9) < .5 or P.taxa_emissao[P.indexador == 'IPCA'].median() < .5:
        sys.exit('ERRO: taxa ou taxa_emissao parece estar em fração. Ponha em % a.a. (0,078 = 7,80).')
    if P.taxa_emissao.max() > TAXA_MAX: sys.exit('ERRO na aba papeis: taxa_emissao vai em % a.a. (IPCA + 7,41% = 7,41).')
    if med.get('DI', 0) > 8: print('AVISO: taxas DI altas. Use só o spread sobre o CDI (DI + 1,25% = 1,25), não a taxa total.')
    ruim = ~M.percent_pu_par.fillna(100).between(2, 200)
    if ruim.any(): sys.exit(f'ERRO: percent_pu_par fora de 2 a 200 em {quem(ruim)}. 97,81% do par = 97,81 (não 0,9781 nem o PU em reais).')
    em = M.codigo.map(P.set_index('codigo').taxa_emissao)
    sem = quem(em.isna()) if M.taxa.isna().any() else []
    if sem: print('AVISO: sem taxa_emissao em papeis (não dá para converter entre taxa e percent):', sem)
    emis = M.codigo.map(P.set_index('codigo').emissor)
    sem = quem(M.groupby('codigo').duration.transform('count').eq(0) & emis.isin(emis[M.taxa.notna()]))
    if sem: print('AVISO: sem nenhuma duration (não dá para converter entre taxa e percent); preencha pelo menos uma:', sem)
    dif = np.log(M.percent_pu_par / 100) + M.groupby('codigo').duration.ffill() * np.log((1 + M.taxa / 100) / (1 + em / 100))
    dif = dif.abs().dropna().groupby(M.codigo).agg(lambda x: max(x.median(), x.tail(5).max()))   # histórico todo e últimos dias
    if (dif > .05).any(): print('AVISO: taxa e percent_pu_par não combinam; confira taxa, duration e taxa_emissao de', sorted(dif.index[dif > .05]),
                               '\n  Se a taxa estiver velha e a marca oficial for o percent, apague a taxa desses dias')
    K = K.dropna(subset=['data']).drop_duplicates('data', keep='last').set_index('data').sort_index()
    if pd.notna(med.get('IPCA')):                          # há papel IPCA marcado por taxa
        if K[['ntnb5', 'ntnb10']].dropna().empty:
            sys.exit('ERRO na aba mercado: há papéis IPCA marcados por taxa, então ntnb5 e ntnb10 são obrigatórias.')
        if not .5 < K.ntnb5.median() < 40: sys.exit('ERRO na aba mercado: ntnb5 e ntnb10 vão em % a.a. (7,85).')
        fim = K[['ntnb5', 'ntnb10']].dropna().index.max()
        if fim < M.data.max(): print(f'AVISO: ntnb5/ntnb10 vão até {fim:%d/%m/%Y} e marcas até {M.data.max():%d/%m/%Y}; complete a aba mercado')
    return P.set_index('codigo'), M, K


def variaveis(P, M, K):
    """Uma linha por papel e dia: spread (bps), preço (log do % do par), desvios do preço justo e variáveis da previsão.
    Tudo olha só para trás; a única coluna do futuro é y (o resultado que a previsão tenta acertar)."""
    T, Q, D = (M.pivot(index='data', columns='codigo', values=v).sort_index() for v in OPCIONAIS['marcas'])
    T, Q, D, em = T / 100, Q / 100, D.ffill().bfill().clip(lower=.1), P.taxa_emissao.reindex(T.columns) / 100
    # sem duration no dia: usa a última conhecida (antes da primeira, usa a primeira)
    ult = pd.DataFrame({c: T.index.to_series().where(T[c].notna() | Q[c].notna()) for c in T}).ffill()     # data da última marca
    por_taxa = T.notna().astype(float).where(T.notna() | Q.notna())        # 1 = marcado por taxa, 0 = por percent
    # cada dia usa o que foi preenchido; só o que falta é convertido (taxa convertida limitada a 100% a.a.)
    S = T.fillna(((1 + em) * Q ** (-1 / D) - 1).clip(upper=1)) * 1e4                      # bps
    C, L = -D * np.log((1 + T) / (1 + em)), np.log(Q)                                     # log do preço em fração do par
    L = L.where(L.notna() & ~((L - C).abs() > .05), C)                                    # as duas cheias e não combinam: vale a taxa
    modo, Tu, Lu, por_taxa = por_taxa.ffill(), T.ffill() * 100, L.ffill(), por_taxa.ffill(limit=3)        # modo, Tu, Lu: a última marca, mesmo velha
    # buracos curtos: repete o último valor por até 3 dias (marcas) ou 5 dias (mercado)
    S, L, K = S.ffill(limit=3), L.ffill(limit=3), K.reindex(S.index.union(K.index)).ffill(limit=5).reindex(S.index)
    # IPCA: tira a NTN-B interpolada pela duration
    B = pd.DataFrame({c: 100 * (K.ntnb5 + (K.ntnb10 - K.ntnb5) * ((D[c].clip(2, 10) - 5) / 5)) if P.indexador[c] == 'IPCA' else 0. for c in S}, index=S.index)
    S = S - B
    esc = S.diff(H).rolling(120, min_periods=60).std().clip(lower=5)   # tamanho típico do movimento de cada papel
    G = np.log(K.where(K > 0))
    nada = pd.Series(np.nan, S.index)                              # coluna de mercado não preenchida = variável zerada
    out = []
    for c in S:
        p = P.loc[c]
        # irmãs: mesmo emissor e indexador; se não houver, qualquer papel do emissor
        irm = [k for k in S if k != c and P.emissor[k] == p.emissor and P.indexador[k] == p.indexador] \
            or [k for k in S if k != c and P.emissor[k] == p.emissor]
        fora = [k for k in S if P.emissor[k] != p.emissor]
        def justo(Z):                                                 # cada irmã hoje + a distância normal até ela; mediana das irmãs
            return (Z[irm] + Z[irm].rsub(Z[c], axis=0).rolling(120, min_periods=40).median()).median(axis=1)
        js, jl = justo(S), justo(L)
        ac = G[p.acao] - G.ibov if {p.acao, 'ibov'} <= set(G) else nada
        usd = G.get('usdbrl', nada)
        ft = usd if p.fator == 'usdbrl' else G.get(p.fator, nada) + usd    # fator em reais
        f = pd.DataFrame({'s': S[c], 'dur': D[c], 'esc': esc[c], 'y': S[c].shift(-H) - S[c],
                          'd5': S[c].diff(5), 'd20': S[c].diff(20), 'gap': S[c] - js,
                          'irm5': S[irm].diff(5).median(axis=1), 'irm20': S[irm].diff(20).median(axis=1),
                          'mkt20': S[fora].diff(20).median(axis=1),
                          'por_taxa': por_taxa[c], 'l': L[c], 'justo_s': js, 'justo_l': jl, 'ntnb': B[c],
                          'modo': modo[c], 'taxa_ult': Tu[c], 'l_ult': Lu[c], 'ultima_marca': ult[c],
                          'l20': L[c].diff(20), 'lirm20': L[irm].diff(20).median(axis=1), 'lmkt20': L[fora].diff(20).median(axis=1)})
        f['y'] = f.y.where(f.por_taxa == 1)                           # a previsão é só para papel marcado por taxa
        f['b20'], f['birm20'], f['bmkt20'] = f.d20, f.irm20, f.mkt20   # em bps, sem corte, para o backtest do preço justo
        for k in ('y', 'd5', 'd20', 'gap', 'irm5', 'irm20', 'mkt20'): f[k] = (f[k] / f.esc).clip(-4, 4) if k != 'y' else f[k] / f.esc
        for k, v, n in (('ac20', ac, 20), ('ac60', ac, 60), ('ft20', ft, 20), ('usd20', usd, 20)):
            r = v.diff(n); f[k] = (r / r.rolling(250, min_periods=60).std()).clip(-4, 4)
        out.append(f.assign(codigo=c, alvo=p.alvo, i=range(len(f))).reset_index())
    U = pd.concat(out)
    F = U[(U.por_taxa == 1) & U.s.notna() & U.esc.notna() | (U.por_taxa == 0) & U.l.notna()].copy()
    F[X] = F[X].fillna(0)
    return F, U                                                    # F: linhas completas, para treinar e testar; U: todas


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


def trocas(F):
    """Avisa quando um papel trocou de taxa para percent (ou o contrário) e o salto de preço naquele dia."""
    for c, g in F.groupby('codigo'):
        g = g.assign(salto=g.l.diff())
        t = g[(g.por_taxa != g.por_taxa.shift()) & g.por_taxa.shift().notna()]
        if len(t):
            u = t.iloc[-1]
            print(f'AVISO: {c} trocou de marcação {len(t)}x; a última em {u.data:%d/%m/%Y}, para {"taxa" if u.por_taxa else "percent"}'
                  + (f' (preço mudou {100 * np.expm1(u.salto):+.1f}% desde a marca anterior; se for muito, confira)' if u.salto == u.salto else ''))


def resumo_percent(R):
    """O mesmo teste do preço justo para os dias marcados por percent. Erros em % do preço, não em bps."""
    R = R.dropna(subset=['l20', 'lirm20'])
    e = lambda x: 100 * x.abs().mean()
    return {'marcado_por': 'percent', 'n': len(R), 'justo_parado': e(R.l20), 'justo_mercado': e(R.l20 - R.lmkt20), 'justo_irmas': e(R.l20 - R.lirm20)}


def resumo(R):
    """Dias marcados por taxa. Erros médios em bps. Justo: estima o spread de hoje sem usar a marca do papel dos últimos 20 dias."""
    d20, forte = R.b20.where(R.birm20.notna()), R[R.prev.abs() >= .3]          # preço justo: só dias em que há irmã
    return {'marcado_por': 'taxa', 'n': len(R), 'justo_parado': d20.abs().mean(), 'justo_mercado': (d20 - R.bmkt20).abs().mean(),
            'justo_irmas': (d20 - R.birm20).abs().mean(), 'prev_parado': (R.y * R.esc).abs().mean(),
            'prev_modelo': ((R.y - R.prev) * R.esc).abs().mean(), 'acerto_direcao': (np.sign(R.prev) == np.sign(R.y)).mean(),
            'n_forte': len(forte), 'acerto_forte': (np.sign(forte.prev) == np.sign(forte.y)).mean()}


if __name__ == '__main__':
    if len(sys.argv) < 2: sys.exit('Uso: python piloto.py piloto.xlsx [--backtest]')
    P, M, K = carrega(sys.argv[1])
    F, U = variaveis(P, M, K)
    trocas(U[U.por_taxa.notna()])
    # última data de cada alvo. Papel sem marca recente também sai: o preço justo vem das irmãs de hoje
    h = U[(U.data == U.data.max()) & (U.alvo == 1) & U.modo.notna()].copy()
    tx = h.modo == 1                                               # taxa: resultado em bps; percent: resultado em % do par
    h['marcado_por'] = np.where(tx, 'taxa', 'percent')
    h['percent_pu_par'] = (100 * np.exp(h.l_ult)).where(~tx)
    h['taxa'] = h.taxa_ult.where(tx)
    h['justo_bps'] = h.justo_s.where(tx)
    h['justo_taxa'] = (h.justo_s + h.ntnb) / 100
    h['justo_taxa'] = h.justo_taxa.where(tx)
    h['justo_percent'] = (100 * np.exp(h.justo_l)).where(~tx)
    h['spread_bps'] = h.taxa * 100 - h.ntnb
    h['desvio_bps'] = h.spread_bps - h.justo_bps
    h['desvio_preco_%'] = 100 * np.expm1((h.dur * np.log((1 + h.taxa / 100) / (1 + h.justo_taxa / 100))).where(tx, h.justo_l - h.l_ult))
    sem = sorted(set(P.index[P.alvo == 1]) - set(h.codigo[h['desvio_preco_%'].notna() | h.justo_bps.notna()]))
    if sem: print('AVISO, alvos sem preço justo:', sem, '\n  Causas: menos de 40 dias em comum com outro papel do emissor nos últimos 120, irmãs sem marca hoje, '
                  'ou (papel IPCA) ntnb5/ntnb10 que não chegam até hoje')
    if len(sem) == (P.alvo == 1).sum(): sys.exit('Nenhum resultado. Confira o histórico em marcas (~80 dias úteis por papel) e as causas acima.')
    rec = U[U.data.isin(sorted(U.data.unique())[-120:]) & (U.por_taxa == 0)].codigo.map(P.emissor)
    conv = sorted(h.codigo[tx & h.codigo.map(P.emissor).isin(rec)])
    if conv: print('AVISO, alvos por taxa com dias de percent nos últimos 120 (deles ou das irmãs); a conversão é aproximada, confira o desvio:', conv)
    velha = h[h.ultima_marca < h.data]
    if len(velha): print('AVISO, alvos sem marca na última data (comparados com a última marca que têm):', sorted(velha.codigo))
    tr = F[F.y.notna()]
    if len(tr) >= MIN_TREINO:
        w = ajusta(tr, X)
        h[X], ok = h[X].fillna(0), (h.por_taxa == 1) & h.s.notna()
        h['prev20_bps'] = (h[X].to_numpy() @ w * h.esc).where(ok)
        for b, cs in BLOCOS.items(): h['de_' + b] = (h[cs].to_numpy() @ w[[X.index(c) for c in cs]] * h.esc).where(ok)
    else: print(f'Só o preço justo: previsão precisa de {MIN_TREINO} linhas, há {len(tr)}')
    h = h.set_index('codigo')
    h = h[[c for c in ['data', 'ultima_marca', 'marcado_por', 'taxa', 'percent_pu_par', 'dur', 'justo_taxa', 'justo_percent', 'desvio_preco_%', 'spread_bps', 'justo_bps',
                       'desvio_bps', 'prev20_bps', *['de_' + b for b in BLOCOS]] if c in h]].round(2)
    h.to_csv('previsao.csv', sep=';', decimal=','); print(h.to_string())
    print('\nGravado em previsao.csv. desvio_preco_% > 0: papel barato contra os outros do emissor. Marcado por taxa: veja justo_taxa. '
          'Marcado por percent: veja justo_percent. prev20_bps: experimental.')
    if '--backtest' in sys.argv:
        R, Q = backtest(F), F[(F.por_taxa == 0) & (F.alvo == 1) & F.l20.notna()]
        R = R[R.alvo == 1] if len(R) else R
        if R.empty and Q.empty: sys.exit('Backtest não rodou: histórico curto. O ideal são 2 anos ou mais.')
        if R.empty: print('AVISO: histórico curto para o backtest dos papéis marcados por taxa.')
        T = pd.DataFrame([{'codigo': c, **f(g)} for Z, f in ((R, resumo), (Q, resumo_percent)) if len(Z)
                          for c, g in [('TODOS', Z), *Z.groupby('codigo')]]).set_index('codigo').round(3)
        T.to_csv('backtest.csv', sep=';', decimal=','); print(T.to_string())
        print('\nGravado em backtest.csv. Linhas taxa: erros em bps. Linhas percent: erros em % do preço. O preço justo ajuda se justo_irmas < justo_parado e < justo_mercado.')
