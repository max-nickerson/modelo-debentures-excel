# Modelo de queda de debêntures

Um arquivo Python, um Excel. Deixe rodando e ele lê o Excel e roda os dois modelos **3 vezes por dia** (08:00, 13:00, 19:00
e uma vez ao abrir), sem você mexer em nada. É só manter o Excel atualizado.

- **Mensal** → `saida/lista_risco_AAAA-MM.csv`: ranking de risco de cada debênture cair > 5% além das parecidas
  (mesmo indexador e faixa de duration) nos próximos 3 meses. Média dos rankings de uma regressão logística
  (com ação / sem ação) e de um LightGBM, retreinados só com o passado. Top 10% VERMELHO, próximos 20% AMARELO.
- **Diário** → `saida/alertas_AAAA-MM-DD.csv`: direção, não volatilidade — chance de a marca ANBIMA terminar os próximos
  40 dias úteis ≥ 3% abaixo (relativa às parecidas), só para quem ainda não está caindo.
  ALERTA = P(cai) ≥ 0,4 e P(cai | anda) ≥ 0,6.
- `saida/log.txt`: o que aconteceu em cada rodada (inclusive erros — o programa não para por causa de um erro).

## Instalar e deixar rodando

```
pip install pandas numpy lightgbm openpyxl pyarrow
python modelo_debentures.py --instalar     # passa a começar sozinho (sem janela) toda vez que o Windows ligar
python modelo_debentures.py                # começa agora e fica rodando (Ctrl+C para parar)
```

Outros comandos: `--agora` (roda uma vez), `--backtest` (uma vez + qualidade fora da amostra), `--desinstalar`,
`--excel C:\caminho\outro.xlsx` (outro Excel), `--modelo` (recria o Excel de exemplo). Horários e caminho do Excel
ficam no topo do arquivo (`HORARIOS`, `EXCEL`).

## O Excel (`dados_debentures.xlsx`)

O arquivo do repositório tem todas as abas com 2-3 linhas **fictícias** e uma aba LEIA-ME. Substitua pelas suas.
Obrigatórias: `cadastro_debentures` e `precos_debentures`; as outras são opcionais.
Aba com mais de 1.048.576 linhas (limite do Excel): divida em `nome`, `nome_2`, `nome_3`...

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

O modelo precisa de histórico (2019+, centenas de debêntures, **incluindo** as que deram default); as linhas de
exemplo só mostram o formato. Fontes públicas: ANBIMA, B3 (BDI), CVM (CDA, IPE, balanços), SND/debentures.com.br, BCB.

> Se o seu Excel tiver dados de uso restrito, não faça commit dele: aponte `EXCEL` (ou `--excel`) para um arquivo fora da pasta do repositório.

Resultados são backtests, não recomendação de investimento.
