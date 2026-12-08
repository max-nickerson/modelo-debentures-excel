# Modelo de queda de debêntures

Uma pasta com quatro arquivos. Deixe rodando e, 3 vezes por dia (08:00, 13:00, 19:00, e uma vez ao abrir), ele baixa os
dados públicos, atualiza os dados e roda os dois modelos — sem você mexer em nada.

| Arquivo | O que é |
|---|---|
| `modelo_debentures.py` | os dois modelos + o agendamento (lê os dados, grava `saida/`) |
| `coleta_dados.py` | baixa os dados públicos e atualiza os dados (o modelo chama antes de cada rodada) |
| `dados_debentures.xlsx` | os dados: uma aba por tabela. O do repositório tem 2-3 linhas **fictícias** de exemplo |
| `README.md` | este arquivo |

**Excel ou parquet.** Os dados podem ser o Excel (`dados_debentures.xlsx`) ou uma pasta com um `.parquet` por tabela
(`dados_debentures/cadastro_debentures.parquet`, ...). Parquet é mais rápido e não tem o limite de 1.048.576 linhas do
Excel — use para o histórico completo. Escolha em `FONTE`, no topo do `modelo_debentures.py`, ou com `--dados`.

**Como o modelo foi feito** (dados, variáveis, modelos, resultados) e **como refazer em SQL**: pasta [`como_funciona`](como_funciona/).

## O que sai (`saida/`)

- `lista_risco_AAAA-MM.csv` — **mensal**: ranking de risco de cada debênture cair > 5% além das parecidas (mesmo indexador
  e faixa de duration) nos próximos 3 meses. Média dos rankings de uma regressão logística (com ação / sem ação) e de um
  LightGBM, retreinados só com o passado. Top 10% VERMELHO, próximos 20% AMARELO. `termometro_AAAA-MM.txt` = fase do mercado.
- `alertas_AAAA-MM-DD.csv` — **diário**: direção, não volatilidade — chance de a marca ANBIMA terminar os próximos 40 dias
  úteis ≥ 3% abaixo (relativa às parecidas), só para quem ainda não está caindo. ALERTA = P(cai) ≥ 0,4 e P(cai | anda) ≥ 0,6.
- `log.txt` — o que aconteceu em cada rodada. Um erro (sem internet, Excel aberto) fica no log e ele tenta de novo na próxima.

## Instalar e deixar rodando

```
pip install pandas numpy lightgbm openpyxl xlsxwriter pyarrow requests
python modelo_debentures.py --instalar     # passa a começar sozinho (sem janela) toda vez que o Windows ligar
python modelo_debentures.py                # começa agora e fica rodando (Ctrl+C para parar)
```

| Comando | Faz |
|---|---|
| `python modelo_debentures.py --agora` | coleta + modelos uma vez |
| `python modelo_debentures.py --agora --sem-coleta` | só os modelos, com os dados como estão |
| `python modelo_debentures.py --backtest` | uma vez + qualidade fora da amostra (`saida/backtest*.txt`) |
| `python modelo_debentures.py --dados C:\caminho\dados_debentures` | usa outra fonte (pasta de parquets ou .xlsx) |
| `python modelo_debentures.py --modelo` | recria o exemplo (linhas fictícias) |
| `python modelo_debentures.py --desinstalar` | para de começar sozinho |
| `python coleta_dados.py [--dados X]` | só a coleta |

## De onde vêm os dados (todos públicos, sem senha)

| Tabela | Fonte | Colunas |
|---|---|---|
| cadastro_debentures | SND (debentures.com.br) | codigo, cnpj_emissor, indexador, vencimento, emissor, data_emissao, volume_emissao |
| snd_caracteristicas | SND | codigo, data_emissao_snd, spread_em, pct_cdi, prazo_em, log_vol, g_real, g_subord, oferta_476, incentivada, resgate_ant, amortiza, juros_cada, securitiz |
| fluxos_pagamento | SND (periodicidade de juros e amortização) | codigo, data, amort_share, coupon |
| precos_debentures | ANBIMA (fim do mês) + CVM CDA (marca mediana dos fundos ÷ PU par do SND) | data, codigo, pct_par, duration_anos, data_publicacao |
| marcas_diarias | ANBIMA (arquivo diário) | codigo, data, pct, pu |
| negocios | B3 BDI (negócios ≥ R$ 1 mi, 2023-03 em diante) ÷ PU par do SND | data, codigo, pct_par, volume_brl |
| mapa_emissor_acao | CVM FCA | cnpj_raiz, ticker |
| ratings | **sem fonte pública** — preencha à mão se tiver | cnpj_raiz, data, rating_num, outlook, watch |
| balancos | CVM ITR/DFP | cnpj_raiz, data_entrega, divida, caixa, ativo_total |
| assembleias | CVM IPE | cnpj_raiz, data_entrega |
| ipe_eventos | CVM IPE (fato relevante de stress, assembleia de debenturistas) | cnpj_raiz, data, stress, agd |
| precos_acoes | Yahoo Finance | data, ticker, fechamento |
| fatores | Yahoo Finance (Ibovespa, commodities), BCB (PTAX) | data, ibov, usdbrl, di5y, brent, soja, acucar, cobre, minerio |
| cdi | BCB SGS 4389 | data, cdi |

- **1ª coleta**: baixa o histórico desde 2019 (CVM ~3 GB, ~1.000 dias da B3) — demora algumas horas; fica tudo em `cache/`.
  Depois é incremental: ANBIMA e B3 a cada rodada, o resto 1x por dia.
- **ANBIMA só deixa ~5 dias úteis no ar**: o histórico diário vai se formando em `cache/anbima/` a partir do dia em que você
  começa. Se tiver arquivos `dbAAMMDD.txt` antigos, copie-os para lá. Enquanto não houver histórico ANBIMA, o preço mensal
  vem das marcas dos fundos (CVM). O alerta diário só roda com ~1 ano e 2 meses (292 dias úteis) de marcas ANBIMA; até lá
  ele é pulado (aviso no log) e o modelo mensal roda normalmente.
- Linhas que você puser à mão em `precos_debentures` e `ratings` são mantidas pela coleta.

> Se seus dados tiverem informação de uso restrito, não faça commit: aponte `FONTE` / `--dados` para fora da pasta do repositório
> (`cache/`, `dados/`, `saida/` e qualquer outro `.xlsx`/`.parquet` já estão no `.gitignore`).

Resultados são backtests, não recomendação de investimento.

## Piloto com 10 debêntures

Versão pequena, com 3 abas e preço justo pelos papéis do mesmo emissor: pasta [`piloto`](piloto/).
