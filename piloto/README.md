# Piloto: 10 debêntures, 3 abas

Versão pequena e independente do modelo principal. Estima o spread justo de 10 debêntures a partir dos outros papéis do mesmo emissor.

```
pip install pandas numpy openpyxl
python piloto.py piloto.xlsx --backtest
```

| Aba | Preencher | Colunas |
|---|---|---|
| papeis | já preenchida (10 alvos + 45 pares) | codigo, emissor, indexador, acao, fator, alvo |
| marcas | colar | data, codigo, taxa (% a.a.), duration (anos) |
| mercado | colar | data, ntnb5, ntnb10; opcionais: ibov, usdbrl, commodities, ações |

Histórico: ~6 meses para o preço justo; 2 anos ou mais para o backtest.

**Saída** (`previsao.csv`): `justo_bps` = spread indicado pelos outros papéis do emissor; `desvio_bps` > 0 = papel barato;
`prev20_bps` = previsão de 20 dias úteis, **experimental**.

**Backtest** (`backtest.csv`, erros em bps): o preço justo ajuda se `justo_irmas` ficar bem abaixo de `justo_parado` e `justo_mercado`.

**Teste com dados públicos (2022 a out/2026):** contra negócios ≥ R$ 1 mi, o preço justo errou 28 bps em média, contra 57 da marca
do próprio papel de 20 dias úteis antes e 17 da marca ANBIMA do dia. Serve para papel sem marca recente. A previsão de 20 dias não bateu
"fica parado" (50 x 46 bps; direção 53,5%), e ação, commodity e câmbio quase não acrescentaram.

> Não faça commit do Excel preenchido com dados internos: trabalhe numa cópia fora do repositório.

Resultados são backtests, não recomendação de investimento.
