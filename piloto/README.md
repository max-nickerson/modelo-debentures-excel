# Piloto: preço justo de 10 debêntures

Estima o spread que cada debênture deveria ter hoje, olhando os outros papéis do mesmo emissor. É mais útil para papel sem marca recente.
É independente do modelo principal deste repositório: só precisa de `piloto.py` e `piloto.xlsx`.

## Passo a passo

1. Baixe `piloto.py` e `piloto.xlsx` para a mesma pasta, fora do repositório.
2. Aba **papeis**: já vem pronta. Só mexa se quiser trocar papéis.
3. Aba **marcas**: cole a taxa e a duration dos 55 papéis, uma linha por papel por dia.
4. Aba **mercado**: cole as taxas das NTN-B de 5 e 10 anos, uma linha por dia. O resto é opcional.
5. Salve e feche o Excel. Abra o terminal nessa pasta e rode:

```
pip install pandas numpy openpyxl
python piloto.py piloto.xlsx --backtest
```

6. Abra `previsao.csv` (resultado de hoje) e `backtest.csv` (teste com o passado).

O Excel traz estas mesmas instruções nas abas LEIA-ME, EXEMPLOS e RESULTADOS. O script não lê essas três.

## O que colocar em cada aba

Os nomes das colunas ficam na linha 1 e os dados começam na linha 2. Não mude os nomes das abas nem das colunas. A ordem das linhas e das colunas não importa.

### papeis: uma linha por debênture (já preenchida)

| Coluna | O que colocar | Exemplo | Cuidado |
|---|---|---|---|
| codigo | Código da debênture | PEJA11 | Sem repetir |
| emissor | Nome do emissor | PRIO | É o que junta os papéis. "PRIO" e "Prio SA" viram dois emissores |
| indexador | `DI` (CDI + spread) ou `IPCA` (IPCA + taxa) | IPCA | % do CDI e prefixado não servem |
| acao | Ação do emissor (opcional) | PRIO3 | Mesmo nome da coluna em mercado |
| fator | `brent`, `minerio`, `acucar` ou `usdbrl` (opcional) | brent | Mesmo nome da coluna em mercado |
| alvo | 1 = papel que você quer avaliar; 0 = par, só para comparar | 1 | Cada alvo precisa de pelo menos 1 par do mesmo emissor |

`acao` e `fator` só entram na previsão de 20 dias, não no preço justo.

### marcas: uma linha por debênture por dia

| Coluna | O que colocar | Exemplo | Cuidado |
|---|---|---|---|
| data | Dia da marca | 05/11/2026 | |
| codigo | Código da debênture | PEJA11 | Tem de estar em papeis |
| taxa | Taxa do papel naquele dia, em % ao ano | DI + 1,25% → `1,25`<br>IPCA + 7,80% → `7,80` | Não é a taxa de emissão. Não some o CDI nem subtraia a NTN-B |
| duration | Duration naquele dia, em **anos** | 2,68 | Se vier em dias úteis, divida por 252 (675 → 2,68) |

Exemplo com números fictícios, 3 papéis em 2 dias = 6 linhas:

| data | codigo | taxa | duration |
|---|---|---|---|
| 04/11/2026 | PEJA11 | 8,35 | 2,69 |
| 04/11/2026 | PEJA22 | 8,52 | 4,72 |
| 04/11/2026 | PFOR15 | 1,15 | 2,14 |
| 05/11/2026 | PEJA11 | 8,41 | 2,68 |
| 05/11/2026 | PEJA22 | 8,55 | 4,72 |
| 05/11/2026 | PFOR15 | 1,17 | 2,14 |

- **Histórico:** no mínimo ~80 dias úteis por papel. Para o backtest, o ideal são 2 anos ou mais.
- **Tamanho:** 55 papéis x 250 dias úteis = cerca de 13.750 linhas por ano.
- **Dia sem marca:** não crie a linha. Não ponha zero nem repita a marca antiga. O script cobre buracos de até 3 dias.
- **Papel novo ou vencido:** ponha só os dias que existem.

### mercado: uma linha por dia

| Coluna | Obrigatória? | O que colocar | Exemplo |
|---|---|---|---|
| data | sim | Dia útil, no mesmo período de marcas | 05/11/2026 |
| ntnb5 | sim | Taxa da NTN-B com ~5 anos até o vencimento, % ao ano | 7,93 |
| ntnb10 | sim | Taxa da NTN-B com ~10 anos até o vencimento, % ao ano | 7,81 |
| ibov | não | Fechamento do Ibovespa, em pontos | 167.922 |
| usdbrl | não | Dólar em reais | 5,42 |
| brent | não | Brent, US$ por barril | 114,88 |
| minerio | não | Minério de ferro 62%, US$ por tonelada | 90,71 |
| acucar | não | Açúcar nº 11, centavos de US$ por libra | 19,47 |
| PRIO3, VALE3... | não | Fechamento ajustado da ação, uma coluna por ação | 71,49 |

- **NTN-B:** mantenha o prazo sempre perto de 5 e 10 anos (interpolado, se puder). Não use um vencimento fixo, que vai encurtando.
- **Commodities:** use o fechamento do dia **anterior**, porque o mercado lá fora fecha depois do nosso. Elas só funcionam com `usdbrl` preenchido.
- **Ações:** só funcionam com `ibov` preenchido.
- **Para começar:** preencha só data, ntnb5 e ntnb10. O preço justo não usa as outras.

## Como ler os resultados

### previsao.csv: uma linha por alvo, na última data

| Coluna | O que é |
|---|---|
| spread_bps | Spread de hoje. DI: a própria taxa. IPCA: taxa menos a NTN-B interpolada pela duration |
| dur | Duration em anos |
| desvio_bps | Quanto o spread está acima do indicado pelos outros papéis do emissor. Positivo = barato; negativo = caro; vazio = faltam pares com histórico |
| justo_bps | Spread justo = spread_bps − desvio_bps |
| desvio_preco_% | Desvio convertido em preço (desvio x duration). +0,50 = preço cerca de 0,50% abaixo do justo |
| prev20_bps | **Experimental.** Mudança prevista do spread em 20 dias úteis. Não use para decidir |
| de_proprio, de_irmas, de_mercado, de_acao, de_fator | Quanto cada grupo contribuiu para prev20_bps |

**Exemplo:** o papel costuma pagar 30 bps a mais que os outros do emissor. Hoje paga 45 a mais, com spread de 200. Então `desvio_bps` = +15 e `justo_bps` = 185: está barato. O "normal" é a mediana dos últimos 120 dias úteis.

### backtest.csv: linha TODOS e uma linha por alvo

Os erros são médias em bps; menor é melhor.

| Coluna | O que é |
|---|---|
| n | Número de casos (papel x dia). Dias seguidos se sobrepõem, então valem menos do que parece |
| justo_parado | Erro ao repetir a marca do papel de 20 dias úteis atrás |
| justo_mercado | Idem, somando o movimento dos papéis dos outros emissores |
| justo_irmas | Idem, somando o movimento dos outros papéis do mesmo emissor |
| prev_parado | Erro de supor que o spread não muda nos próximos 20 dias úteis |
| prev_modelo | Erro da previsão. Só serve se for menor que prev_parado |
| acerto_direcao | Fração das vezes em que a previsão acertou o sentido (0,50 = cara ou coroa) |
| n_forte, acerto_forte | Quantidade e acerto só das previsões mais fortes |

**O que olhar primeiro:** o preço justo ajuda se `justo_irmas` for claramente menor que `justo_parado` e `justo_mercado`.

## Se aparecer um erro ou aviso

| Mensagem | O que fazer |
|---|---|
| não achei a aba / faltam as colunas | Volte aos nomes originais das abas e da linha 1 |
| duration parece estar em dias | Divida por 252 |
| taxa parece estar em bps | Divida por 100 (125 → 1,25) |
| taxa parece estar em fração | Multiplique por 100 (0,078 → 7,80) |
| taxas DI altas | Use só o spread sobre o CDI, não a taxa total |
| ntnb5 e ntnb10 são obrigatórias | Preencha as duas em mercado |
| códigos em marcas que não estão em papeis | Corrija o código ou inclua o papel em papeis. Até lá, ele é ignorado |
| alvos sem resultado na última data | O papel está sem marca recente ou tem menos de ~80 dias |
| Histórico insuficiente / Backtest não rodou | Cole mais dias em marcas |
| Permission denied | Feche o Excel e os arquivos csv e rode de novo |

## Os 10 alvos

| Exposição | Alvos |
|---|---|
| Petróleo (Brent) | PEJA11 (PRIO), RRRP13 (Brava), PETR27 (Petrobras), BRKMA6 (Braskem) |
| Minério de ferro | VALEA0 (Vale), CMIN12 (CSN Mineração), USIM29 (Usiminas) |
| Dólar | SUZB29 (Suzano) |
| Açúcar | SMTO14 (São Martinho), RESA27 (Raízen) |

Braskem e Raízen estão com spreads estressados, então os erros delas são bem maiores. Olhe as linhas por papel, não só TODOS.

**Para trocar ou incluir um papel:**

1. Em papeis, inclua o papel com alvo = 1 e os outros do mesmo emissor com alvo = 0, de preferência do mesmo indexador.
2. Em marcas, inclua o histórico de todos eles.
3. Para usar uma ação ou fator novo, crie a coluna em mercado com o mesmo nome escrito em papeis.

## O que o teste com dados públicos mostrou (2022 a out/2026)

Erro médio contra negócios de R$ 1 milhão ou mais:

| Estimativa | 10 alvos | Sem Braskem e Raízen |
|---|---|---|
| Marca ANBIMA do mesmo dia | 17 bps | 11 bps |
| **Preço justo (sem marca recente do papel)** | **28 bps** | **15 bps** |
| Marca do próprio papel de 20 dias úteis antes | 57 bps | 26 bps |

- O preço justo ajuda quando não há marca recente. Se há marca do dia, ela é melhor.
- A previsão de 20 dias **não funcionou**: errou 50 bps, contra 46 de supor que nada muda, e acertou a direção em 53,5% das vezes.
- Ação, commodity e câmbio quase não acrescentaram.

> **Dados internos:** não faça commit do Excel preenchido nem dos csv gerados. Trabalhe numa cópia fora do repositório.

Resultados são backtests, não recomendação de investimento.
