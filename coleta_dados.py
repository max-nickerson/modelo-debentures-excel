"""
COLETA DE DADOS PÚBLICOS -> os dados que o modelo_debentures.py lê (Excel ou pasta de parquets, FONTE no modelo).

  python coleta_dados.py                 atualiza os dados (o modelo_debentures.py também chama isto antes de cada rodada)
  python coleta_dados.py --dados X       outro destino: X.xlsx ou uma pasta (um .parquet por tabela)

Fontes (todas públicas, sem senha):
  SND / debentures.com.br   cadastro, características da emissão, agenda de pagamentos, PU par diário
  ANBIMA                    marca diária (dbAAMMDD.txt; a ANBIMA só deixa ~5 dias no ar -> o histórico vai se formando em
                            cache/anbima/; se tiver arquivos antigos, copie-os para lá)
  B3 (BDI)                  negócios de balcão >= R$ 1 mi (2023-03-13 em diante)
  CVM                       CDA (marcas dos fundos -> preço mensal de quem não tem ANBIMA), IPE (fatos relevantes,
                            assembleias), FCA (ticker do emissor), ITR/DFP (balanços)
  BCB SGS                   CDI (4389), dólar PTAX (1)
  Yahoo Finance (gráfico)   ações e Ibovespa/commodities
Não tem fonte pública: ratings (a tabela fica como você preencher). Linhas que você pôs à mão em precos_debentures são mantidas.
Tudo fica em cache/ (a 1ª vez baixa o histórico desde INICIO: demora horas e ~3 GB; depois é incremental).
"""
import io, json, re, sys, time, zipfile
from pathlib import Path
import numpy as np, pandas as pd, requests
import modelo_debentures as MD

AQUI = Path(__file__).resolve().parent; CACHE = AQUI / 'cache'
INICIO = pd.Timestamp('2019-01-01')
LAG_CDA = 90                       # dias até a marca dos fundos (CDA) ficar pública
VOL_MIN = 1e6                      # negócio grande (R$)
SND = 'https://www.debentures.com.br/exploreosnd/consultaadados/'
CVM = 'https://dados.cvm.gov.br/dados/'
STRESS = (r'recupera|reestrutur|assessor financeiro|waiver|vencimento antecipado|standstill|inadimpl|renegocia|repactua|default|'
          r'covenant|morat|reperfil|anu[eê]ncia|pedido de|plano de recup')
# empresa que trocou de ticker / subsidiária sem ação própria -> ação usada (CNPJ raiz: ticker)
TICKER_EXTRA = {'09346601': 'B3SA3', '51218147': 'IGTI11', '09149503': 'SRNA3', '71673990': 'NTCO3', '10835932': 'NEOE3',
                '08324196': 'NEOE3', '92715812': 'CPFE3', '08439659': 'CPFE3', '06977745': 'ALOS3', '08926302': 'PRIO3'}
FATORES = {'ibov': '^BVSP', 'brent': 'BZ=F', 'soja': 'ZS=F', 'acucar': 'SB=F', 'cobre': 'HG=F', 'minerio': 'TIO=F'}
HOJE = pd.Timestamp.today().normalize()
S = requests.Session(); S.headers['User-Agent'] = 'Mozilla/5.0'


# ------------------------------------------------------------------ utilidades
def get(url, post=None, tent=3, **kw):
    for i in range(tent):
        try:
            r = S.post(url, json=post, timeout=600, **kw) if post else S.get(url, timeout=600, **kw)
            if r.status_code == 200:
                return r
            if r.status_code == 404:
                return None
        except requests.RequestException:
            pass
        time.sleep(3 * (i + 1))
    return None


def nbr(s):
    return pd.to_numeric(s.astype(str).str.strip().str.replace('.', '', regex=False).str.replace(',', '.'), errors='coerce')


def arquivo(url, nome, renova=False):
    """Baixa para cache/ (de novo se renova e o servidor tem versão mais nova)."""
    f = CACHE / nome; f.parent.mkdir(parents=True, exist_ok=True)
    if f.exists() and renova:
        h = S.head(url, timeout=60).headers.get('Last-Modified')
        renova = h is not None and pd.Timestamp(h).tz_localize(None) > pd.Timestamp(f.stat().st_mtime, unit='s')
    if not f.exists() or renova:
        r = get(url)
        if r is None:
            return None
        f.write_bytes(r.content)
    return f


def tabela_html(t, min_cols):
    linhas = [[re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', c)).strip() for c in re.findall(r'<td[^>]*>(.*?)</td>', r, re.S | re.I)]
              for r in re.findall(r'<tr[^>]*>(.*?)</tr>', t, re.S | re.I)]
    linhas = [l for l in linhas if len(l) >= min_cols and re.match(r'^\d{2}/\d{2}/\d{4}$', l[0])]
    return pd.DataFrame(linhas)


def csvs(z, padrao):
    """CSVs de um zip (abre zips dentro de zips) cujo nome casa com o padrão."""
    for n in z.namelist():
        if n.endswith('.zip'):
            yield from csvs(zipfile.ZipFile(io.BytesIO(z.read(n))), padrao)
        elif re.search(padrao, n):
            yield pd.read_csv(z.open(n), sep=';', encoding='latin1', dtype=str, quoting=3)


le_zip = lambda z, padrao: pd.concat(csvs(z, padrao), ignore_index=True)


# ------------------------------------------------------------------ SND: cadastro, características, agenda, PU par
def snd():
    a = []
    for exc in ('False', 'True'):
        t = get(SND + f'emissoesdedebentures/caracteristicas_e.asp?tip_deb=publicas&ativo=&op_exc={exc}').content.decode('latin1').splitlines()
        i = next(j for j, l in enumerate(t) if l.startswith('Codigo do Ativo'))
        a.append(pd.read_csv(io.StringIO('\n'.join(t[i:])), sep='\t', dtype=str, quoting=3))
    a = pd.concat(a); a.columns = a.columns.str.strip(); a = a.apply(lambda s: s.str.strip()).drop_duplicates('Codigo do Ativo')
    d = lambda c: pd.to_datetime(a[c], format='%d/%m/%Y', errors='coerce')
    n = lambda c: pd.to_numeric(a[c].str.replace(',', '.'), errors='coerce')
    taxa, pct = n('Juros Criterio Novo - Taxa'), n('Percentual Multiplicador/Rentabilidade')
    em, ve, g = d('Data de Emissao'), d('Data de Vencimento'), a['Garantia/Especie'].str.lower().fillna('')
    cod = a['Codigo do Ativo'].str.upper()
    cad = pd.DataFrame({'codigo': cod, 'cnpj_emissor': a.CNPJ.str.replace(r'\D', '', regex=True), 'indexador': a.indice,
                        'vencimento': ve, 'emissor': a.Empresa, 'data_emissao': em,
                        'volume_emissao': n('Quantidade Emitida') * n('Valor Nominal na Emissao')})
    car = pd.DataFrame({'codigo': cod, 'data_emissao_snd': em, 'spread_em': np.where(pct > 100, (pct - 100) / 10, taxa),
                        'pct_cdi': (pct > 100).astype(int), 'prazo_em': ((ve - em).dt.days / 365.25).round(3),
                        'log_vol': np.log1p(cad.volume_emissao).round(4), 'g_real': g.str.startswith('real').astype(int),
                        'g_subord': g.str.startswith('subord').astype(int),
                        'oferta_476': a['Registro CVM da Emissao'].str.contains('476', na=False).astype(int),
                        'incentivada': a['Deb. Incent. (Lei 12.431)'].eq('S').astype(int),
                        'resgate_ant': a['Resgate Antecipado'].eq('S').astype(int), 'amortiza': a['Amortizacao - Taxa'].ne('-').astype(int),
                        'juros_cada': n('Juros Criterio Novo - Cada'), 'securitiz': a.Empresa.str.contains('SECURITIZ', na=False).astype(int)})
    return cad, car, agenda(a.assign(codigo=cod, venc=ve, a1=d('Amortizacao - Carencia'), j1=d('Juros Criterio Novo - Carencia')))


def agenda(a):
    """Datas de amortização (partes iguais) e juros a cada k meses/anos a partir da 1ª data, até o vencimento."""
    def datas(ini, un, k, venc):
        k = int(k) if str(k).strip().isdigit() else 0; un = str(un).upper()[:3]
        passo = {'MES': pd.DateOffset(months=k), 'ANO': pd.DateOffset(years=k), 'DIA': pd.DateOffset(days=k)}.get(un)
        if pd.isna(ini) or not k or passo is None:
            return [venc]
        out = []
        while ini < venc - pd.Timedelta(days=5) and len(out) < 400:
            out.append(ini); ini = ini + passo
        return out + [venc]
    linhas = []
    a = a[a.venc.notna()]
    for cod, venc, a1, au, ak, j1, ju, jk in zip(a.codigo, a.venc, a.a1, a['Amortizacao - Unidade'], a['Amortizacao - Cada'],
                                                a.j1, a['Juros Criterio Novo - Unidade'], a['Juros Criterio Novo - Cada']):
        am, jd = datas(a1, au, ak, venc), datas(j1, ju, jk, venc)
        linhas += [(cod, x, 1 / len(am) if x in am else 0.0, int(x in jd)) for x in sorted(set(am) | set(jd))]
    return pd.DataFrame(linhas, columns=['codigo', 'data', 'amort_share', 'coupon'])


def pu_par(d):
    """PU par de todas as debêntures no dia d (SND), em cache/pu_par/."""
    f = CACHE / 'pu_par' / f'{d:%Y%m%d}.parquet'
    if not f.exists():
        x = []
        for exc in ('False', 'True'):
            r = get(SND + f'emissoesdedebentures/puhistorico_r.asp?op_exc={exc}&ativo=&dt_ini={d:%d/%m/%Y}&dt_fim={d:%d/%m/%Y}&Submit.x=1')
            if r is None:
                return pd.Series(dtype=float)                 # sem resposta: tenta de novo na próxima vez
            t = tabela_html(r.content.decode('latin1'), 6)
            if len(t):
                x.append(pd.DataFrame({'codigo': t[1].str.upper(), 'pu_par': nbr(t[5])}))
        f.parent.mkdir(parents=True, exist_ok=True)
        (pd.concat(x) if x else pd.DataFrame(columns=['codigo', 'pu_par'])).to_parquet(f)
    x = pd.read_parquet(f)
    return x[x.pu_par > 0].drop_duplicates('codigo').set_index('codigo').pu_par


def pu_par_mes(m):
    """PU par no último dia útil do mês com dados (pula feriados)."""
    for d in pd.bdate_range(m.start_time, m.end_time)[::-1][:5]:
        p = pu_par(d)
        if len(p):
            return p
    return pd.Series(dtype=float)


# ------------------------------------------------------------------ ANBIMA: marca diária (+ duration)
def anbima():
    pasta = CACHE / 'anbima'; pasta.mkdir(parents=True, exist_ok=True)
    for d in pd.bdate_range(end=HOJE, periods=10):
        f = pasta / f'db{d:%y%m%d}.txt'
        if not f.exists():
            r = get(f'https://www.anbima.com.br/informacoes/merc-sec-debentures/arqs/db{d:%y%m%d}.txt', tent=1)
            if r is not None and len(r.content) > 1000:
                f.write_bytes(r.content)
    out = []
    for f in sorted(pasta.glob('db*.txt')):
        t = f.read_text(encoding='latin1').splitlines()
        i = next((k for k, l in enumerate(t) if l.startswith('C') and '@' in l), None)
        if i is None: continue
        x = pd.read_csv(io.StringIO('\n'.join(t[i:])), sep='@', dtype=str)
        out.append(pd.DataFrame({'codigo': x.iloc[:, 0].str.strip().str.upper(), 'data': pd.to_datetime(f.stem[2:], format='%y%m%d'),
                                 'pct': nbr(x.iloc[:, 11]), 'pu': nbr(x.iloc[:, 10]), 'dur': nbr(x.iloc[:, 12]) / 252}))
    A = pd.concat(out) if out else pd.DataFrame(columns=['codigo', 'data', 'pct', 'pu', 'dur'])
    return A[A.pct.between(5, 200)]


# ------------------------------------------------------------------ B3: negócios >= R$ 1 mi (VWAP em % do PU par)
def negocios(desde):
    novos = []
    for d in pd.bdate_range(max(desde, pd.Timestamp('2023-03-13')), HOJE):
        f = CACHE / 'b3' / f'{d:%Y%m%d}.parquet'
        if f.exists():
            novos.append(pd.read_parquet(f)); continue
        r = get('https://arquivos.b3.com.br/bdi/table/export/csv?lang=pt-BR', tent=2,
                post={'Name': 'Trade', 'Date': f'{d:%Y-%m-%d}', 'FinalDate': f'{d:%Y-%m-%d}', 'ClientId': '', 'Filters': {}})
        t = r.content.decode('latin1').splitlines() if r is not None else []
        i = next((k for k, l in enumerate(t) if l.count(';') > 5), None)
        if i is None: continue
        x = pd.read_csv(io.StringIO('\n'.join(t[i:])), sep=';', dtype=str)
        x.columns = ['tipo', 'emissor', 'cod', 'qtd', 'pu', 'vol', 'taxa', 'origem', 'hora', 'data', 'id', 'isn', 'liq', 'situacao'][:x.shape[1]]
        x = x[x.tipo.eq('DEB') & ~x.situacao.fillna('').str.contains('Cancel')]
        x = pd.DataFrame({'codigo': x.cod.str.upper(), 'pu': nbr(x.pu), 'vol': nbr(x.vol)}).query('vol >= @VOL_MIN')
        if x.empty: continue
        x['par'] = x.codigo.map(pu_par(d))
        g = x.dropna().assign(pv=lambda y: y.pu * y.vol).groupby('codigo').agg(pv=('pv', 'sum'), v=('vol', 'sum'), par=('par', 'last')).reset_index()
        novos.append(pd.DataFrame({'data': d, 'codigo': g.codigo, 'pct_par': g.pv / g.v / g.par * 100, 'volume_brl': g.v}))
        if d.normalize() < HOJE.normalize():                                   # dia fechado: guarda
            f.parent.mkdir(parents=True, exist_ok=True); novos[-1].to_parquet(f, index=False)
        print(f'\r  B3 {d.date()}', end='', flush=True)
    print()
    return pd.concat(novos) if novos else None


# ------------------------------------------------------------------ CVM: marcas dos fundos (CDA) -> preço mensal
def cda(codigos):
    out = []
    meses = pd.period_range(INICIO, HOJE - pd.Timedelta(days=40), freq='M')
    for m in meses:
        ym = m.strftime('%Y%m'); f = CACHE / 'cda' / f'{ym}.parquet'
        recente = m >= (HOJE - pd.Timedelta(days=200)).to_period('M')           # a CVM republica quando abre as confidenciais
        if not f.exists() or recente:
            z = (arquivo(CVM + f'FI/DOC/CDA/DADOS/cda_fi_{ym}.zip', f'zip/cda_fi_{ym}.zip', renova=recente) if m.year >= 2023 else
                 arquivo(CVM + f'FI/DOC/CDA/DADOS/HIST/cda_fi_{m.year}.zip', f'zip/cda_fi_{m.year}.zip'))
            if z is None: continue
            x = le_zip(zipfile.ZipFile(z), rf'BLC_4_{ym if m.year >= 2023 else m.year}\.csv')   # antes de 2023: 1 arquivo por ano
            x = x[x.TP_APLIC.str.contains(r'deb.ntur', case=False, na=False) & x.CD_ATIVO.notna() & x.DT_COMPTC.str.startswith(str(m))]
            q, v = pd.to_numeric(x.QT_POS_FINAL, errors='coerce'), pd.to_numeric(x.VL_MERC_POS_FINAL, errors='coerce')
            u = pd.DataFrame({'codigo': x.CD_ATIVO.str.strip().str.upper(), 'pu': v / q})[(q > 0) & (v > 0)]
            par = pu_par_mes(m)
            u = u.assign(pct=u.pu / u.codigo.map(par) * 100).dropna()
            f.parent.mkdir(parents=True, exist_ok=True)
            u[u.pct.between(5, 200)].groupby('codigo').pct.median().rename('pct_par').reset_index().assign(m=str(m)).to_parquet(f)
            print(f'\r  CDA {m}', end='', flush=True)
        out.append(pd.read_parquet(f))
    print()
    C = pd.concat(out, ignore_index=True); C = C[C.codigo.isin(codigos)]
    C['data'] = pd.PeriodIndex(C.m, freq='M').to_timestamp(how='end').normalize()
    return C.assign(duration_anos=np.nan, data_publicacao=C.data + pd.Timedelta(days=LAG_CDA))[['data', 'codigo', 'pct_par', 'duration_anos', 'data_publicacao']]


# ------------------------------------------------------------------ CVM: IPE (stress, assembleias), FCA (tickers), ITR/DFP (balanços)
def ipe():
    E = []
    for ano in range(INICIO.year, HOJE.year + 1):
        z = arquivo(CVM + f'CIA_ABERTA/DOC/IPE/DADOS/ipe_cia_aberta_{ano}.zip', f'zip/ipe_{ano}.zip', renova=ano >= HOJE.year - 1)
        if z is None: continue
        d = le_zip(zipfile.ZipFile(z), r'\.csv$')
        txt = (d.Categoria.fillna('') + ' ' + d.Tipo.fillna('') + ' ' + d.Assunto.fillna('')).str.lower()
        E.append(pd.DataFrame({'cnpj_raiz': MD.raiz(d.CNPJ_Companhia), 'data': pd.to_datetime(d.Data_Entrega, errors='coerce').dt.normalize(),
                               'stress': txt.str.contains(STRESS).astype(int),
                               'agd': (txt.str.contains('debenturista') & d.Categoria.fillna('').str.contains('Assembleia')).astype(int)}))
    E = pd.concat(E, ignore_index=True); E = E[(E.stress + E.agd > 0) & E.data.notna()].drop_duplicates()
    return E, E[E.agd == 1].rename(columns={'data': 'data_entrega'})[['cnpj_raiz', 'data_entrega']]


def mapa_acoes(raizes):
    t = []
    for ano in range(INICIO.year, HOJE.year + 1):
        z = arquivo(CVM + f'CIA_ABERTA/DOC/FCA/DADOS/fca_cia_aberta_{ano}.zip', f'zip/fca_{ano}.zip', renova=ano == HOJE.year)
        for v in (csvs(zipfile.ZipFile(z), 'valor_mobiliario') if z else []):
            v = v[v.Mercado.eq('Bolsa') & v.Codigo_Negociacao.notna()]
            t.append(pd.DataFrame({'cnpj_raiz': MD.raiz(v.CNPJ_Companhia), 'ticker': v.Codigo_Negociacao.str.strip().str.upper()}))
    t = pd.concat(t + [pd.DataFrame({'cnpj_raiz': list(TICKER_EXTRA), 'ticker': list(TICKER_EXTRA.values())})])
    t = t[t.ticker.str.match(r'^[A-Z]{4}(3|4|11)$') & t.cnpj_raiz.isin(raizes)].drop_duplicates()
    return t.assign(o=t.ticker.str[4:].map({'3': 0, '11': 1, '4': 2})).sort_values(['cnpj_raiz', 'o']).groupby('cnpj_raiz').head(1)[['cnpj_raiz', 'ticker']]


def balancos(raizes):
    out = []
    for tipo in ('itr', 'dfp'):
        for ano in range(INICIO.year, HOJE.year + 1):
            z = arquivo(CVM + f'CIA_ABERTA/DOC/{tipo.upper()}/DADOS/{tipo}_cia_aberta_{ano}.zip', f'zip/{tipo}_{ano}.zip', renova=ano >= HOJE.year - 1)
            if z is None: continue
            z = zipfile.ZipFile(z)
            ent = next(csvs(z, rf'{tipo}_cia_aberta_{ano}\.csv'))[['CNPJ_CIA', 'DT_REFER', 'VERSAO', 'DT_RECEB']]
            b = pd.concat([x.assign(con=k == 'con') for k in ('con', 'ind') for x in csvs(z, rf'BP[AP]_{k}_{ano}')], ignore_index=True)
            b = b[~b.ORDEM_EXERC.fillna('').str.upper().str.startswith('PEN')]                    # só o exercício atual
            b['v'] = pd.to_numeric(b.VL_CONTA, errors='coerce') * np.where(b.ESCALA_MOEDA.eq('MIL'), 1e3, 1)
            conta = b.CD_CONTA.map({'1': 'ativo_total', '1.01.01': 'caixa', '1.01.02': 'caixa', '2.01.04': 'divida', '2.02.01': 'divida'})
            p = b[conta.notna()].assign(c=conta).pivot_table(index=['CNPJ_CIA', 'DT_REFER', 'VERSAO', 'con'], columns='c', values='v', aggfunc='sum')
            out.append(p.reset_index().merge(ent, on=['CNPJ_CIA', 'DT_REFER', 'VERSAO']))
    B = pd.concat(out).assign(cnpj_raiz=lambda x: MD.raiz(x.CNPJ_CIA), data_entrega=lambda x: pd.to_datetime(x.DT_RECEB, errors='coerce'))
    B = B[B.cnpj_raiz.isin(raizes)].sort_values(['con', 'VERSAO']).drop_duplicates(['cnpj_raiz', 'DT_REFER'], keep='last')
    return B[['cnpj_raiz', 'data_entrega', 'divida', 'caixa', 'ativo_total']].dropna(subset=['data_entrega', 'ativo_total'])


# ------------------------------------------------------------------ mercado: ações, fatores, CDI (Yahoo, BCB)
def yahoo(tk):
    r = get(f'https://query1.finance.yahoo.com/v8/finance/chart/{tk}', tent=2,
            params={'period1': int(INICIO.timestamp()) - 3 * 365 * 86400, 'period2': int(time.time()), 'interval': '1d'})
    try:
        j = r.json()['chart']['result'][0]; q = j['indicators']
        c = (q.get('adjclose') or [{}])[0].get('adjclose') or q['quote'][0]['close']
        return pd.Series(c, pd.to_datetime(j['timestamp'], unit='s').normalize()).dropna().groupby(level=0).last()
    except Exception:
        return None


def acoes(tickers):
    out = []
    for i, tk in enumerate(sorted(set(tickers))):
        s = yahoo(tk + '.SA')
        if s is not None:
            out.append(pd.DataFrame({'data': s.index, 'ticker': tk, 'fechamento': s.values}))
        print(f'\r  ações {i + 1}/{len(set(tickers))}', end='', flush=True)
    print()
    return pd.concat(out)


def sgs(cod):
    out = []
    for a in range(INICIO.year - 3, HOJE.year + 1):
        r = get(f'https://api.bcb.gov.br/dados/serie/bcdata.sgs.{cod}/dados?formato=json&dataInicial=01/01/{a}&dataFinal=31/12/{a}')
        out += r.json() if r is not None else []
    return pd.Series({pd.to_datetime(x['data'], dayfirst=True): float(x['valor']) for x in out})


def fatores():
    F = pd.DataFrame({k: yahoo(v) for k, v in FATORES.items()})
    F['usdbrl'], F['di5y'] = sgs(1).reindex(F.index), np.nan
    return F.sort_index().ffill().rename_axis('data').reset_index()[MD.ABAS['fatores'][1]]


# ------------------------------------------------------------------ junta o novo com o que já tem e grava (Excel ou parquets)
def junta(velho, novo, chave, manter_velho=False):
    """Novo substitui o velho na mesma chave (manter_velho: o que você já tinha fica, só entra o que falta)."""
    if novo is None or not len(novo):
        return velho
    if velho is None or not len(velho):
        return novo
    v, n = MD.normaliza(velho), MD.normaliza(novo)
    return pd.concat([v, n] if manter_velho else [n, v], ignore_index=True).drop_duplicates(chave, keep='first')


def atualiza(fonte=None):
    fonte = Path(fonte or MD.FONTE); CACHE.mkdir(exist_ok=True); fe = CACHE / 'estado.json'
    estado = json.loads(fe.read_text()) if fe.exists() else {}
    T = MD.le_tabelas(fonte)
    if 'EXMP11' in set(T.get('cadastro_debentures', pd.DataFrame(columns=['codigo'])).codigo):
        T = {}                                          # exemplo (linhas fictícias): começa do zero
    falhas = []

    def passo(nome, f):                                  # uma fonte que falha não derruba as outras
        print(f'{pd.Timestamp.now():%H:%M} {nome}', flush=True)
        try:
            f()
        except Exception as e:
            falhas.append(nome); print(f'  {nome} falhou ({type(e).__name__}: {e}); fica o que já tinha', flush=True)

    def anb():
        T['_A'] = anbima(); T['marcas_diarias'] = junta(T.get('marcas_diarias'), T['_A'][['codigo', 'data', 'pct', 'pu']], ['codigo', 'data'])

    def b3():
        neg = T.get('negocios'); desde = pd.to_datetime(neg.data).max() + pd.Timedelta(days=1) if neg is not None and len(neg) else INICIO
        T['negocios'] = junta(neg, negocios(desde), ['data', 'codigo'])

    def snd_():
        T['cadastro_debentures'], T['snd_caracteristicas'], T['fluxos_pagamento'] = snd()

    def precos():
        cad = T['cadastro_debentures']; C = cda(set(cad.codigo[cad.indexador.str.contains('DI|IPCA', na=False)]))
        A = T.get('_A', pd.DataFrame(columns=['codigo', 'data', 'pct', 'dur']))
        m = A.assign(m=A.data.dt.to_period('M')).sort_values('data').groupby(['codigo', 'm']).last().reset_index()
        P = pd.DataFrame({'data': m.data, 'codigo': m.codigo, 'pct_par': m.pct, 'duration_anos': m.dur, 'data_publicacao': m.data})
        tem = set(zip(P.codigo, P.data.dt.to_period('M')))
        C = C[[k not in tem for k in zip(C.codigo, C.data.dt.to_period('M'))]]        # ANBIMA no mês: usa a ANBIMA
        T['precos_debentures'] = junta(T.get('precos_debentures'), pd.concat([P, C]), ['codigo', 'data'], manter_velho=True)

    raizes = lambda: set(MD.raiz(T['cadastro_debentures'].cnpj_emissor))
    grava = lambda: MD.grava_tabelas(fonte, {k: v for k, v in T.items() if not k.startswith('_')})
    # toda rodada (barato): ANBIMA, B3 -- grava logo, para não perder o que já baixou
    passo('ANBIMA', anb); passo('B3', b3); grava()
    # 1x por dia (pesado): SND, CVM, Yahoo, BCB
    if estado.get('pesado') != str(HOJE.date()):
        passo('SND', snd_)
        passo('CVM CDA', precos); grava()
        passo('CVM IPE', lambda: T.update(zip(['ipe_eventos', 'assembleias'], ipe())))
        passo('CVM FCA', lambda: T.update(mapa_emissor_acao=mapa_acoes(raizes())))
        passo('CVM ITR/DFP', lambda: T.update(balancos=balancos(raizes())))
        passo('Yahoo', lambda: T.update(precos_acoes=acoes(T['mapa_emissor_acao'].ticker), fatores=fatores()))
        passo('BCB', lambda: T.update(cdi=(lambda c: pd.DataFrame({'data': c.index, 'cdi': c.values}))(sgs(4389))))
        if not falhas:
            estado['pesado'] = str(HOJE.date())          # com falha: tenta de novo na próxima rodada
    print(f'{pd.Timestamp.now():%H:%M} gravando {fonte}', flush=True); grava(); T.pop('_A', None)
    fe.write_text(json.dumps(estado))
    if falhas:
        print('  falharam: ' + ', '.join(falhas))
    print('  ' + ' | '.join(f'{k} {len(v):,}' for k, v in T.items() if v is not None))


if __name__ == '__main__':
    atualiza(sys.argv[sys.argv.index('--dados') + 1] if '--dados' in sys.argv else None)
