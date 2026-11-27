"""Roda o modelo de queda de debêntures a partir de UM Excel (uma aba por tabela).

  python roda_excel.py --modelo                 cria dados_modelo.xlsx (abas, colunas e 2-3 linhas FICTÍCIAS de exemplo)
  python roda_excel.py dados_modelo.xlsx        roda o mensal (lista de risco) e o alerta diário
  python roda_excel.py pasta_csv/               o mesmo, com um CSV por aba (nome da aba.csv) - para dados grandes
  ... --backtest                                também mede a qualidade fora da amostra ano a ano

Saídas em saida/: lista_risco_AAAA-MM.csv, termometro_AAAA-MM.txt, alertas_AAAA-MM-DD.csv (e backtest*.txt).
Aba com mais de 1.048.576 linhas (limite do Excel): divida em abas nome, nome_2, nome_3... (são juntadas).
O modelo precisa de histórico (2019+, centenas de debêntures, incluindo as que deram default); as linhas de exemplo
só mostram o formato.
"""
import argparse, sys
from pathlib import Path
import numpy as np, pandas as pd

AQUI = Path(__file__).resolve().parent; DADOS = AQUI / 'dados'
sys.path.insert(0, str(AQUI))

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


def modelo(f):
    with pd.ExcelWriter(f) as w:
        pd.DataFrame([(k, u, ', '.join(c), d) for k, (u, c, d) in ABAS.items()],
                     columns=['aba', 'usada_por', 'colunas', 'descricao']).to_excel(w, sheet_name='LEIA-ME', index=False)
        for k, (_, c, _) in ABAS.items():
            x = pd.DataFrame(EXEMPLO[k], columns=c)
            for col in c:
                if col.startswith('data') or col == 'vencimento':
                    x[col] = pd.to_datetime(x[col])
            x.to_excel(w, sheet_name=k, index=False)
    print(f'modelo em {f} (linhas fictícias)')


def carrega(fonte):
    """Lê o Excel (ou a pasta de CSVs) e grava dados/ no formato que os dois modelos leem."""
    fonte = Path(fonte); DADOS.mkdir(exist_ok=True)
    xl = None if fonte.is_dir() else pd.read_excel(fonte, sheet_name=None, dtype={c: str for c in IDS})
    import modelo_queda_debentures as M
    for k, (_, cols, _) in ABAS.items():
        if xl is None:
            f = fonte / f'{k}.csv'
            partes = [pd.read_csv(f, sep=None, engine='python', dtype={c: str for c in IDS})] if f.exists() else []
        else:
            partes = [v for n, v in xl.items() if n == k or n.startswith(k + '_') and n[len(k) + 1:].isdigit()]
        if not partes:
            if k in ('cadastro_debentures', 'precos_debentures'):
                raise SystemExit(f'falta a aba {k}')
            print(f'  {k}: não veio (opcional)'); (DADOS / f'{k}.csv').unlink(missing_ok=True); continue
        x = pd.concat(partes, ignore_index=True); x.columns = x.columns.str.strip().str.lower()
        falta = [c for c in cols if c not in x]
        if falta:
            raise SystemExit(f'{k}: faltam as colunas {falta}')
        for c in x:
            if c.startswith('data') or c == 'vencimento':
                x[c] = M.data(x[c].astype(str))
            elif c in IDS:
                x[c] = x[c].astype(str).str.strip()
            else:
                x[c] = M.num(x[c].astype(object))
        if 'cnpj_raiz' in x:
            x['cnpj_raiz'] = M.raiz(x.cnpj_raiz)
        if k == 'marcas_diarias':
            x.to_parquet(DADOS / 'marcas_diarias.parquet', index=False)
        else:
            x = x.rename(columns={'cnpj_raiz': 'root'}) if k == 'ipe_eventos' else x
            x.to_csv(DADOS / f'{k}.csv', sep=';', decimal=',', index=False)
        print(f'  {k}: {len(x):,} linhas')
    (DADOS / 'score_mensal.csv').unlink(missing_ok=True)          # recalcula o score mensal com os dados novos
    p = pd.read_csv(DADOS / 'precos_debentures.csv', sep=';', usecols=['data'], parse_dates=['data'])
    if p.data.dt.to_period('M').nunique() < 24:
        raise SystemExit('\nFormato OK, mas o modelo precisa de pelo menos 2 anos de preços (de preferência desde 2019). '
                         'As linhas de exemplo só mostram o formato.')


if __name__ == '__main__':
    a = argparse.ArgumentParser(); a.add_argument('fonte', nargs='?'); a.add_argument('--modelo', action='store_true')
    a.add_argument('--backtest', action='store_true'); a = a.parse_args()
    if a.modelo or not a.fonte:
        modelo(AQUI / 'dados_modelo.xlsx'); sys.exit()
    print('Lendo', a.fonte); carrega(a.fonte)
    import modelo_queda_debentures as M, alerta_diario as AD
    print('\n=== MODELO MENSAL ===')
    D, P, C, diario = M.prepara()
    if a.backtest:
        M.backtest(P, C)
    M.lista(D, P, C, diario)
    if (DADOS / 'marcas_diarias.parquet').exists():
        print('\n=== ALERTA DIÁRIO ===')
        A = pd.read_parquet(DADOS / 'marcas_diarias.parquet')
        N = pd.read_csv(DADOS / 'negocios.csv', sep=';', decimal=',', parse_dates=['data'])
        E = pd.read_csv(DADOS / 'ipe_eventos.csv', sep=';', dtype={'root': str}, parse_dates=['data'])
        X = AD.painel(A, N, E, AD.score_mensal())
        if a.backtest:
            AD.backtest(X)
        AD.alertas(X)
