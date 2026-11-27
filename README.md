# Modelo de queda de debêntures — a partir de um Excel

Dois modelos, alimentados por um único Excel (uma aba por tabela):

- **Mensal** (`modelo_queda_debentures.py`): ranking de risco de cada debênture cair > 5% além das parecidas
  (mesmo indexador e faixa de duration) nos próximos 3 meses. Média dos rankings de uma regressão logística
  (com ação / sem ação) e de um LightGBM, retreinados todo ano só com o passado. Top 10% = VERMELHO, próximos 20% = AMARELO.
- **Diário** (`alerta_diario.py`): direção, não volatilidade — chance de a marca ANBIMA terminar os próximos 40 dias
  úteis ≥ 3% abaixo (relativa às parecidas), só para quem ainda não está caindo. ALERTA = P(cai) ≥ 0,4 e P(cai | anda) ≥ 0,6.

## Uso

```
pip install pandas numpy lightgbm openpyxl pyarrow
python roda_excel.py --modelo              # cria dados_modelo.xlsx (abas e colunas, linhas fictícias)
python roda_excel.py meus_dados.xlsx       # roda os dois modelos -> saida/
python roda_excel.py pasta_csv/            # o mesmo, um CSV por aba (para dados grandes)
python roda_excel.py meus_dados.xlsx --backtest
```

Saídas: `saida/lista_risco_AAAA-MM.csv`, `saida/termometro_AAAA-MM.txt`, `saida/alertas_AAAA-MM-DD.csv`.

## Abas

`dados_modelo.xlsx` traz todas as abas com 2-3 linhas **fictícias** e uma aba LEIA-ME.

| Aba | Usada por | Colunas |
|---|---|---|
| cadastro_debentures | ambos | codigo, cnpj_emissor, indexador (DI/IPCA), vencimento, emissor, data_emissao, volume_emissao |
| snd_caracteristicas | mensal | codigo, data_emissao_snd, spread_em, pct_cdi, prazo_em, log_vol, g_real, g_subord, oferta_476, incentivada, resgate_ant, amortiza, juros_cada, securitiz |
| fluxos_pagamento | mensal | codigo, data, amort_share, coupon |
| precos_debentures | mensal | data, codigo, pct_par, duration_anos, data_publicacao |
| marcas_diarias | diário | codigo, data, pct, pu |
| negocios | ambos | data, codigo, pct_par, volume_brl |
| mapa_emissor_acao | ambos | cnpj_raiz, ticker |
| ratings | mensal | cnpj_raiz, data, rating_num, outlook, watch |
| balancos | mensal | cnpj_raiz, data_entrega, divida, caixa, ativo_total |
| assembleias | mensal | cnpj_raiz, data_entrega |
| ipe_eventos | diário | cnpj_raiz, data, stress, agd |
| precos_acoes | ambos | data, ticker, fechamento |
| fatores | ambos | data, ibov, usdbrl, di5y, brent, soja, acucar, cobre, minerio |
| cdi | mensal | data, cdi |

Obrigatórias: `cadastro_debentures` e `precos_debentures`; as outras são opcionais (o modelo usa o que tiver).
Uma aba com mais de 1.048.576 linhas vai dividida em `nome`, `nome_2`, `nome_3`...

O modelo precisa de histórico (2019+, centenas de debêntures, **incluindo** as que deram default); as linhas de
exemplo só mostram o formato. Fontes públicas: ANBIMA, B3 (BDI), CVM (CDA, IPE, balanços), SND/debentures.com.br, BCB.

Resultados são backtests, não recomendação de investimento.
