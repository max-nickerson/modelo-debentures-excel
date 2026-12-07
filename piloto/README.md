# Piloto: preço justo de 10 debêntures

Estima o spread que cada debênture deveria ter hoje, olhando os outros papéis do mesmo emissor. É mais útil para papel sem marca recente: ele recebe preço justo enquanto tiver 40 dias em comum com outro papel do emissor nos últimos 120.
É independente do modelo principal deste repositório: só precisa de `piloto.py` e `piloto.xlsx`.

## Passo a passo

1. Baixe `piloto.py` e `piloto.xlsx` para a mesma pasta, fora do repositório.
2. Aba **papeis**: já vem pronta. Só mexa se quiser trocar papéis.
3. Aba **marcas**: cole a taxa **ou** o % do PU par de cada papel, e a duration. Uma linha por papel por dia.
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
| taxa_emissao | Taxa da escritura, % ao ano. Converte % do par em taxa e vice-versa | IPCA + 7,41% → `7,41` | Já preenchida com dados públicos da ANBIMA. É fixa |
| acao | Ação do emissor (opcional) | PRIO3 | Mesmo nome da coluna em mercado |
| fator | `brent`, `minerio`, `acucar` ou `usdbrl` (opcional) | brent | Mesmo nome da coluna em mercado |
| alvo | 1 = papel que você quer avaliar; 0 = par, só para comparar | 1 | Cada alvo precisa de pelo menos 1 par do mesmo emissor |

`acao` e `fator` só entram na previsão de 20 dias, não no preço justo.

### marcas: uma linha por debênture por dia

| Coluna | O que colocar | Exemplo | Cuidado |
|---|---|---|---|
| data | Dia da marca | 05/11/2026 | |
| codigo | Código da debênture | PEJA11 | Tem de estar em papeis |
| taxa | Taxa indicativa naquele dia, em % ao ano. **Vazia** se o papel foi marcado por % do par | DI + 1,25% → `1,25`<br>IPCA + 7,80% → `7,80` | Não é a taxa de emissão. Não some o CDI nem subtraia a NTN-B |
| percent_pu_par | Preço como % do PU par (PU da marca ÷ PU par x 100) | 97,81 | Não use fração (0,9781) nem o PU em reais |
| duration | Duration naquele dia, em **anos** | 2,68 | Se vier em dias úteis, divida por 252 (675 → 2,68). Pode faltar nos dias de percent: o script usa a última conhecida (ou a primeira, se ainda não houver) |

**Taxa ou percent_pu_par?**

| Situação naquele dia | taxa | percent_pu_par | duration |
|---|---|---|---|
| Marcado por taxa indicativa | preencha | pode ficar vazia | preencha |
| Marcado por % do PU par | **vazia** | preencha | se houver |
| O sistema traz as duas | vale a taxa | pode colar também | preencha |

- **Papel que troca de um para o outro:** só mude a coluna que você preenche a partir daquele dia. Não precisa converter nem refazer o histórico.
- **Taxa velha ao lado de um percent oficial:** apague a taxa daquele dia, senão o script usa a taxa.

Exemplo com números fictícios, 3 papéis em 2 dias = 6 linhas. O PEJA22 trocou de taxa para percent no dia 05:

| data | codigo | taxa | percent_pu_par | duration |
|---|---|---|---|---|
| 04/11/2026 | PEJA11 | 8,35 |  | 2,69 |
| 04/11/2026 | PEJA22 | 8,52 |  | 4,72 |
| 04/11/2026 | PFOR15 | 1,15 |  | 2,14 |
| 05/11/2026 | PEJA11 | 8,41 |  | 2,68 |
| 05/11/2026 | PEJA22 |  | 91,15 |  |
| 05/11/2026 | PFOR15 | 1,17 |  | 2,14 |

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

O resultado sai na unidade da última marca do papel.

| Coluna | Papel marcado por | O que é |
|---|---|---|
| data / ultima_marca | os dois | Dia do cálculo / dia da última marca do papel. Se forem diferentes, o preço justo é de hoje e a marca é velha |
| marcado_por | os dois | `taxa` ou `percent`, na última marca |
| taxa / percent_pu_par | um ou outro | A última marca |
| dur | os dois | A última duration informada, em anos |
| **justo_taxa** | taxa | Taxa justa, % ao ano |
| **justo_percent** | percent | Preço justo, % do PU par |
| **desvio_preco_%** | os dois | +0,50 = barato, preço cerca de 0,50% abaixo do justo. Negativo = caro. Vazio = faltam pares com histórico |
| spread_bps | taxa | DI: a própria taxa. IPCA: taxa menos a NTN-B interpolada pela duration |
| justo_bps | taxa | Spread justo = spread_bps − desvio_bps |
| desvio_bps | taxa | Quanto o spread está acima do indicado pelos outros papéis do emissor. Positivo = barato |
| prev20_bps | taxa | **Experimental.** Mudança prevista do spread em 20 dias úteis. Não use para decidir |
| de_proprio, de_irmas, de_mercado, de_acao, de_fator | taxa | Quanto cada grupo contribuiu para prev20_bps |

O "normal" nos exemplos abaixo é a mediana dos últimos 120 dias úteis.

- **Marcado por taxa:** o papel costuma pagar 30 bps a mais que os outros do emissor. Hoje paga 45 a mais, com spread de 200. Então `desvio_bps` = +15 e `justo_bps` = 185: está barato.
- **Marcado por percent:** o papel costuma valer o mesmo que os outros do emissor, em % do par. Hoje ele está a 50 e os outros a 52. Então `justo_percent` = 52 e `desvio_preco_%` = +4: está barato.

### Como o script junta taxa e percent

- Cada dia usa o que você preencheu. O que falta é convertido: `percent = 100 x ((1 + taxa) / (1 + taxa_emissao)) ^ (−duration)`.
- Papel marcado por taxa é comparado em spread. Papel marcado por percent é comparado em preço, porque em papel estressado o spread em bps perde o sentido.
- A conversão é aproximada. Contra os arquivos da ANBIMA (set a dez/2026), a diferença típica foi de até 4 bps acima de 85% do par, 11 a 32 bps entre 70% e 85%, e 60 bps ou mais abaixo de 70%. Sem a duration do dia, o erro pode ser maior.
- Por isso, quando um papel marcado por taxa teve dias de percent há pouco tempo (ele ou as irmãs), o script avisa. Confira o desvio desses papéis antes de usar.
- O script avisa quando um papel trocou de marcação e quanto o preço mudou desde a marca anterior. Confira se o salto for grande.

### backtest.csv: erros médios, menor é melhor

Dias marcados por taxa e por percent ficam em linhas separadas, cada grupo com a sua linha TODOS. Papel que trocou aparece nos dois.

| Coluna | O que é |
|---|---|
| marcado_por | `taxa`: erros em **bps**. `percent`: erros em **% do preço**. Não compare uma com a outra |
| n | Número de casos (papel x dia). Dias seguidos se sobrepõem, então valem menos do que parece |
| justo_parado | Erro ao repetir a marca do papel de 20 dias úteis atrás |
| justo_mercado | Idem, somando o movimento dos papéis dos outros emissores |
| justo_irmas | Idem, somando o movimento dos outros papéis do mesmo emissor |
| prev_parado | Só linhas taxa. Erro de supor que o spread não muda nos próximos 20 dias úteis |
| prev_modelo | Erro da previsão. Só serve se for menor que prev_parado |
| acerto_direcao | Fração das vezes em que a previsão acertou o sentido (0,50 = cara ou coroa) |
| n_forte, acerto_forte | Quantidade e acerto só das previsões mais fortes |

**O que olhar primeiro:** o preço justo ajuda se `justo_irmas` for claramente menor que `justo_parado` e `justo_mercado`.

## Se aparecer um erro ou aviso

| Mensagem | O que fazer |
|---|---|
| não achei a aba / faltam as colunas | Volte aos nomes originais das abas e da linha 1 |
| duration parece estar em dias | Divida por 252 |
| taxa acima de 40% a.a. | Se for % do PU par, passe para percent_pu_par e deixe taxa vazia. Se for bps, divida por 100. Se for mesmo a taxa, aumente `TAXA_MAX` no início do script |
| taxa ou taxa_emissao parece estar em fração | Multiplique por 100 (0,078 → 7,80) |
| percent_pu_par fora de 2 a 200 | Use 97,81, não 0,9781 nem o PU em reais |
| sem taxa_emissao em papeis | Preencha taxa_emissao dos papéis listados |
| sem nenhuma duration | Preencha pelo menos uma duration de cada papel listado |
| taxa mudou mais de 10 pontos | Confira se não é % do par na coluna taxa |
| ntnb5/ntnb10 vão até... | Complete a aba mercado até a última data de marcas |
| alvos por taxa com dias de percent nos últimos 120 | Só um aviso. A conversão é aproximada: confira o desvio |
| alvos sem marca na última data | Só um aviso. O preço justo é de hoje, comparado com a última marca |
| taxa e percent_pu_par não combinam | Confira taxa, duration e taxa_emissao. Se a taxa estiver velha, apague-a nos dias em que a marca oficial é o percent |
| linhas com taxa e sem duration | Preencha a duration. Até lá, o script usa a última do papel |
| trocou de marcação | Só um aviso. Confira se o preço mudou muito naquele dia |
| taxas DI altas | Use só o spread sobre o CDI, não a taxa total |
| ntnb5 e ntnb10 são obrigatórias | Preencha as duas em mercado |
| códigos em marcas que não estão em papeis | Corrija o código ou inclua o papel em papeis. Até lá, ele é ignorado |
| alvos sem preço justo | Faltam 40 dias em comum com outro papel do emissor nos últimos 120, as irmãs estão sem marca, ou (papel IPCA) falta NTN-B recente |
| Nenhum resultado / Backtest não rodou | Cole mais dias em marcas |
| Permission denied | Feche o Excel e os arquivos csv e rode de novo |

## Os 10 alvos

| Exposição | Alvos |
|---|---|
| Petróleo (Brent) | PEJA11 (PRIO), RRRP13 (Brava), PETR27 (Petrobras), BRKMA6 (Braskem) |
| Minério de ferro | VALEA0 (Vale), CMIN12 (CSN Mineração), USIM29 (Usiminas) |
| Dólar | SUZB29 (Suzano) |
| Açúcar | SMTO14 (São Martinho), RESA27 (Raízen) |

Braskem e Raízen estão estressadas, e a ANBIMA só publica % do PU par para elas, sem taxa nem duration. Olhe as linhas por papel, não só TODOS.

**Para trocar ou incluir um papel:**

1. Em papeis, inclua o papel com alvo = 1 e os outros do mesmo emissor com alvo = 0, de preferência do mesmo indexador. Preencha taxa_emissao.
2. Em marcas, inclua o histórico de todos eles.
3. Para usar uma ação ou fator novo, crie a coluna em mercado com o mesmo nome escrito em papeis.

## O que o teste com dados públicos mostrou (2022 a out/2026)

Erro médio contra negócios de R$ 1 milhão ou mais, nos 10 alvos:

| Estimativa | Dias marcados por taxa (1.095 negócios) | Dias marcados por percent (79 negócios) |
|---|---|---|
| Marca do mesmo dia | 12 bps | 4,8% do preço |
| **Preço justo, sem usar as marcas do papel dos últimos 20 dias úteis** | **19 bps** | **6,0% do preço** |
| Marca do próprio papel de 20 dias úteis antes | 36 bps | 14,5% do preço |

- O preço justo ajuda quando não há marca recente. Se há marca do dia, ela costuma ser melhor.
- Os dias de percent são poucos e quase todos da Braskem (62 de 79).
- Até 13/09/2026 não tenho o registro de quando cada papel trocou de marcação. No teste, tratei como percent os dias abaixo de 75% do par. Daí em diante, usei a marcação real da ANBIMA.
- A previsão de 20 dias **não funcionou**: errou tanto quanto supor que nada muda (34 bps) e acertou a direção em 54% das vezes.
- Ação, commodity e câmbio quase não acrescentaram.

> **Dados internos:** não faça commit do Excel preenchido nem dos csv gerados. Trabalhe numa cópia fora do repositório.

Resultados são backtests, não recomendação de investimento.
