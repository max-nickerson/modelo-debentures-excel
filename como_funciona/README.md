# Como o modelo funciona e como refazer em SQL

Este texto explica os dados, as variáveis, os modelos, o que deu certo, o que não deu, e como montar tudo com SQL.

1. [Resumo: o que dá e o que não dá para prever](#1-resumo)
2. [Dados](#2-dados)
3. [O que o modelo tenta prever](#3-o-que-o-modelo-tenta-prever)
4. [Variáveis](#4-variáveis)
5. [Modelos e como são combinados](#5-modelos-e-como-são-combinados)
6. [Como testamos e resultados](#6-como-testamos-e-resultados)
7. [O caminho até aqui, com o que não funcionou](#7-o-caminho-até-aqui)
8. [Passo a passo em SQL](#8-passo-a-passo-em-sql)
9. [Limites](#9-limites)

## 1. Resumo

| Pergunta | Funciona? | Resultado fora da amostra |
|---|---|---|
| **Quais** debêntures têm mais risco de queda forte em 3 meses? (modelo mensal) | **Sim, como ranking** | Os 10% de maior risco têm queda forte em 13% dos casos, contra 3% no geral, e concentram 42% das quedas |
| A marca vai **terminar mais baixa** em 40 dias úteis? (alerta diário) | **Pouco, e ainda não provado** | Cerca de 36% dos alertas terminam ≥ 3% abaixo e 20% terminam ≥ 3% acima. São só ~110 alertas, quase todos de 2025 e 2026 |
| Quanto vale hoje um papel sem marca recente? (preço justo) | **Sim** | Erro de 19 bps contra negócios reais; usar a marca de 20 dias úteis antes erra 36 bps |
| Para onde vai o **spread** em 20 dias úteis? (previsão do piloto) | **Não** | Erra tanto quanto supor que nada muda: 34 bps. Acerta a direção em 54% das vezes |

O que funcionou foi trocar a pergunta. Prever o spread de cada papel não deu certo. Ordenar os papéis por risco de queda forte, comparando cada um com os parecidos, deu.

## 2. Dados

Todos públicos, baixados pelo [`coleta_dados.py`](../coleta_dados.py). As colunas de cada tabela estão no [README principal](../README.md).

| Tabela | Fonte | Para que serve |
|---|---|---|
| precos_debentures | ANBIMA; onde não há, mediana das marcas dos fundos na CVM (CDA) ÷ PU par | Preço mensal em % do PU par |
| marcas_diarias | ANBIMA | Preço diário, para o alerta |
| negocios | B3, só negócios de R$ 1 milhão ou mais, desde mar/2023 | Ver se o mercado negocia abaixo da marca |
| cadastro_debentures, snd_caracteristicas, fluxos_pagamento | SND | Emissor, indexador, garantias, agenda de pagamentos |
| precos_acoes, fatores, mapa_emissor_acao | Yahoo, Banco Central, CVM | Ação do emissor ou do controlador, Ibovespa, dólar, commodities |
| balancos, assembleias, ipe_eventos | CVM | Alavancagem, assembleias de debenturistas, fatos relevantes de estresse |
| ratings | Sem fonte pública | Opcional. Preencha se tiver |
| cdi | Banco Central | Calcular a duration quando falta |

**Tamanho do teste:** 96.574 linhas (debênture × mês), 3.376 debêntures DI e IPCA, de jul/2019 a nov/2026. Só 30% das linhas têm ação. O teste não tem ratings.

**Três cuidados que mudam o resultado:**

- **Data de publicação.** A marca dos fundos só fica pública cerca de 90 dias depois. Por isso toda linha de preço tem `data_publicacao`, e o modelo só usa o que já tinha saído. Balanços usam a data de entrega, não a do trimestre.
- **Papéis que sumiram.** Vencidas, resgatadas e em default ficam na base. Sem elas, o modelo pareceria melhor do que é.
- **% do PU par, não PU.** O PU cai quando paga juros ou amortização. O % do par não tem esse degrau.

## 3. O que o modelo tenta prever

**Parecidas** = mesmo mês, mesmo indexador (DI ou IPCA) e mesma faixa de duration (até 2, 2 a 4, 4 a 6, mais de 6 anos), com no mínimo 5 papéis.

| | Modelo mensal | Alerta diário |
|---|---|---|
| Horizonte | 3 meses | 40 dias úteis, a partir do dia seguinte |
| Conta | Retorno do % do par menos a mediana das parecidas | Igual, somando os dias. Usa prazo restante no lugar da duration |
| Resultado = 1 | Abaixo de −5% | Termina ≥ 3% abaixo |
| Frequência | 3,1% dos casos | 2,1% dos casos |
| Para quem | Todas | Só quem ainda não está caindo (até 2% abaixo do pico de 10 dias úteis) |

**Por que descontar as parecidas:** sem isso, o modelo aprende juros. Uma alta da NTN-B derruba todas as IPCA longas, e isso não é risco do emissor.

**Por que "terminar abaixo" no diário:** a primeira versão previa "encostar em −3%". Acertava 50%, mas os mesmos papéis subiam 3% com a mesma frequência. Ela previa volatilidade, não queda.

## 4. Variáveis

### Modelo mensal (28)

| Grupo | Variáveis | O que medem |
|---|---|---|
| Preço | `lag3`, `disc` | Retorno de 3 meses e % do par, os dois contra as parecidas |
| Curva | `curva_preco`, `curva_spread`, `spread_impl`, `dur` | Distância do papel até a curva do mês (spline cúbica de preço e de spread contra duration). `spread_impl` = spread de emissão + (100 − preço) ÷ duration |
| Ação | `trend6` | Tendência própria da ação em 6 meses: tira Ibovespa, dólar e commodities, e tira os saltos de um dia |
| Emissão | `spread_em`, `pct_cdi`, `prazo_em`, `idade`, `vida_rest`, `log_vol`, `g_real`, `g_subord`, `oferta_476`, `incentivada`, `resgate_ant`, `amortiza`, `juros_cada`, `securitiz`, `ix_di` | Termos da escritura |
| Emissor | `rating_num`, `outlook`, `watch`, `rebaixou_6m`, `alav`, `assembleias_180d` | Rating, (dívida − caixa) ÷ ativo, assembleias em 180 dias |

**`trend6` é de longe a mais forte.** Sozinha, separa quem cai de quem não cai com AUC de 0,82 (0,5 = sorteio, 1 = perfeito), mas só existe para 30% das linhas. Nenhuma outra variável passa de 0,63 sozinha: o ganho vem da combinação.

**Como `trend6` é calculada:**

1. Regressão diária da ação contra os fatores, no ano **anterior** à janela de 6 meses.
2. Na janela, retorno da ação menos a parte explicada pelos fatores.
3. Soma tudo, tirando os dias em que o resíduo passa de 3 desvios-padrão.

### Alerta diário (31)

| Grupo | Variáveis | O que medem |
|---|---|---|
| A própria marca | `rel5`, `rel20`, `rel60`, `pico`, `dd60`, `vol20`, `parado`, `pct`, `prazo` | Retorno contra as parecidas, distância do pico, volatilidade, fração de dias sem mudança |
| Irmãs | `irma_min5`, `irma_med5`, `irma_min20`, `irma_med20`, `n_irm` | Pior e média das outras debêntures do emissor |
| Negócios | `gap5`, `gap20`, `dias_abaixo20`, `ultimo_vs_marca`, `volume20`, `gap_emissor20` | Preço dos negócios grandes contra a marca do dia **anterior** |
| Ação | `acao5`, `acao20`, `acao60`, `acao_dd` | Retorno contra o Ibovespa e distância do topo de 1 ano |
| CVM | `stress10`, `stress60`, `agd10`, `agd60` | Fatos de estresse e assembleias nos últimos 10 e 60 dias úteis |
| Mercado e mensal | `amplitude`, `ix_di`, `percentil` | Fração de papéis caindo, indexador, nota do modelo mensal no mês anterior |

## 5. Modelos e como são combinados

### Mensal: dois modelos, média dos rankings

| | C: regressão logística | G: LightGBM |
|---|---|---|
| Como enxerga | Efeito suave de cada variável | Árvores: combina variáveis e aceita dado faltando |
| Entrada | Posição do papel no ranking do mês, de −0,5 a +0,5 | As 28 variáveis sem transformação, mais "tem ação" |
| Detalhe | **Dois modelos:** com ação (7 variáveis) e sem ação (16, com rating, balanço e assembleias) | Um só para todos |
| Contra excesso de ajuste | Penalidade L2 = 2 | 300 árvores pequenas (8 folhas, mínimo de 300 casos por folha), taxa 0,03, 70% das variáveis e das linhas por árvore, L2 = 10 |

```
nota = média( posição de p_C no mês , posição de p_G no mês )
10% maiores = VERMELHO | próximos 20% = AMARELO | resto = normal
```

A média é dos **rankings**, não das probabilidades, porque as duas escalas são diferentes.

### Diário: dois LightGBM, os dois precisam concordar

1. **P(cai):** chance de terminar ≥ 3% abaixo. Treina com todos os casos.
2. **P(cai | anda):** treina só com os papéis que andaram ≥ 3% para algum lado. É o filtro de direção.

| Nível | P(cai) | P(cai \| anda) |
|---|---|---|
| ALERTA | ≥ 0,4 | ≥ 0,6 |
| atenção | ≥ 0,3 | ≥ 0,6 |

### Preço justo: sem treino

Para cada irmã: spread da irmã hoje + distância normal até ela (mediana de 120 dias úteis). O preço justo é a mediana entre as irmãs. Papel marcado por % do par usa preço no lugar de spread. Detalhes no [README do piloto](../piloto/README.md).

## 6. Como testamos e resultados

- **Só o passado treina.** Para testar 2024, o modelo treina com o que terminou antes de 2024, e assim por diante, ano a ano.
- **O resultado também precisa estar publicado.** Uma queda medida com marca da CVM de dezembro só entra no treino depois que essa marca sai.
- **Alertas repetidos contam uma vez.** O mesmo papel só conta de novo depois de 21 dias úteis.

### Mensal, 2021 a 2026, só dados públicos

| | Casos | Quedas | AUC | Queda no vermelho | No amarelo | No normal | Quedas que o vermelho pega |
|---|---|---|---|---|---|---|---|
| **Todas** | 77.499 | 2.437 | **0,79** | 13,2% | 4,9% | 1,2% | 42% |
| DI | 40.726 | 1.194 | 0,83 | 14,6% | 4,4% | 0,8% | 50% |
| IPCA | 36.773 | 1.243 | 0,75 | 11,2% | 5,7% | 1,6% | 33% |
| Com ação | 23.608 | 428 | 0,86 | 10,8% | 2,3% | 0,4% | 61% |
| Sem ação | 53.891 | 2.009 | 0,76 | 14,1% | 5,8% | 1,6% | 38% |

Por ano, a AUC foi 0,79 (2021), 0,80, 0,77, 0,85, 0,75 e 0,81 (2026).

- **A combinação nem sempre ganha.** Com estes dados, o LightGBM sozinho (0,81) foi um pouco melhor que a média dos dois (0,79), e a logística sozinha ficou em 0,73. A média ganhou nos papéis com ação (0,86 contra 0,84). Na pesquisa, com mais ações e ratings, o LightGBM e a média empataram no total (0,85). Teste os dois com os seus dados.
- **O `--backtest` do `modelo_debentures.py` mostra 0,805.** Ele não espera a publicação do resultado para treinar, então é um pouco otimista. Use os números desta página.
- **Vermelho não é venda automática.** 87% dos vermelhos não têm queda forte, e o retorno mediano deles é perto de zero. A lista serve para escolher o que analisar primeiro.

### Alerta diário, 2022 a 2026

O LightGBM usa sorteio. Repeti o teste com 8 sorteios diferentes; a tabela mostra a média e, entre parênteses, o menor e o maior valor.

| | Alertas | Terminam ≥ 3% abaixo | Terminam ≥ 3% acima | Retorno médio | Mediano |
|---|---|---|---|---|---|
| Base (todos os papéis) | | 2,1% | 1,2% | | |
| ALERTA | 109 (101 a 114), ~26 emissores | 36% (33 a 39) | 20% (18 a 24) | −2,7% | −1,1% |
| atenção ou ALERTA | 170 (159 a 178), ~39 emissores | 31% (29 a 34) | 17% (16 a 20) | −2,2% | −0,7% |
| P(cai) ≥ 0,4, sem o filtro de direção | 207 (192 a 221), ~35 emissores | 36% (34 a 39) | 24% (22 a 29) | −2,5% | −0,8% |

- O filtro de direção ajuda pouco: corta alguns papéis que sobem, mas não aumenta o acerto nas quedas.
- Não houve nenhum ALERTA em 2022 e 2023, e só de 4 a 8 em 2024. É pouco para confiar sem acompanhar ao vivo.
- O histórico diário veio de um arquivo próprio, porque a ANBIMA só deixa cerca de 5 dias no ar.

## 7. O caminho até aqui

Testes da pesquisa, **só papéis DI**, 2021 a 2026. Essa base tinha também uma série de preços de terceiros que não pode ser publicada, mais ações e alguns ratings. Por isso os números são maiores que os da seção 6. Compare as linhas entre si.

| Passo | AUC | Pior ano |
|---|---|---|
| Logística: ação, retorno de 3 meses e desconto; rating, balanço e assembleias para quem não tem ação | 0,831 | 0,70 |
| + securitizadora e incentivada, para quem não tem ação | 0,847 | 0,65 |
| + distância até a curva spline | 0,861 | 0,72 |
| LightGBM com todas as variáveis candidatas | 0,868 | 0,78 |
| **Média dos rankings: logística + LightGBM** | **0,881** | **0,82** |

**O que não ajudou:**

| Ideia | O que aconteceu |
|---|---|
| PCA antes da logística | Pior: 0,781 |
| Dar mais peso ao passado recente, ou usar janela móvel | Sem ganho |
| Um modelo para cada regime de mercado | Pior: ajuste excessivo |
| Treinar DI só com DI | Pior: menos dados para treinar |
| Opções, aluguel de ações, fundos vendendo, muro de vencimentos, processos judiciais | Fracos ou sem ganho estável |
| Ação de empresas do mesmo setor, para quem não tem ação | Sem ganho |
| Parte da ação que vem de Ibovespa, dólar e commodities | Não prevê. Só a tendência própria prevê |
| Prever o spread em 20 dias úteis com ação, commodity e câmbio | Igual a supor que nada muda |

## 8. Passo a passo em SQL

O SQL faz quase toda a preparação dos dados. O Python faz o que SQL faz mal: curva spline, regressão da ação e treino dos modelos.

```
suas tabelas ─► 01_painel_mensal.sql ─► Python: curva e ação ─► 02_variaveis_mensais.sql ─► Python: treina ─► score_mensal, lista_risco
                                                                                                                   │
suas tabelas ────────────────────────────────────────────────► 03_variaveis_diarias.sql ◄──────────────────────────┘
                                                                         └─► Python: treina ─► alertas

papeis, marcas, mercado ─► 04_preco_justo.sql ─► preco_justo     (só SQL)
```

| Arquivo | Grava | Uma linha por |
|---|---|---|
| [`01_painel_mensal.sql`](01_painel_mensal.sql) | `painel` | debênture × mês |
| [`02_variaveis_mensais.sql`](02_variaveis_mensais.sql) | `variaveis_mensais` | debênture × mês, só com o que já era público |
| [`03_variaveis_diarias.sql`](03_variaveis_diarias.sql) | `variaveis_diarias` | debênture × dia útil |
| [`04_preco_justo.sql`](04_preco_justo.sql) | `preco_justo` | papel × dia |
| [`roda_sql.py`](roda_sql.py) | roda tudo na ordem certa e treina os modelos | |

Os arquivos são para **DuckDB**, um banco que roda dentro do Python, sem servidor. Comparei com o Python do repositório em 96.574 linhas mensais e 824.560 diárias: as variáveis são as mesmas. As exceções são empates de data (dois balanços entregues no mesmo dia) e a pior irmã nos dias em que o próprio papel não tem retorno.

### Passo 1: deixar suas tabelas com os nomes certos

Crie uma view para cada tabela, com os nomes de colunas do [README principal](../README.md). Os nomes `credito.…` abaixo são inventados; troque pelos seus.

```sql
create or replace view cadastro_debentures as
select cod_ativo as codigo, cnpj as cnpj_emissor, indexador, dt_vencimento as vencimento,
       nome_emissor as emissor, dt_emissao as data_emissao, vl_emissao as volume_emissao
from credito.cadastro;

-- Papel marcado por taxa OU por % do PU par: usa o % do par e, onde só há taxa, converte
create or replace view precos_debentures as
select m.dt_ref as data, m.cod_ativo as codigo,
       coalesce(m.percent_pu_par,
                100 * power((1 + m.taxa_indicativa / 100) / (1 + c.taxa_emissao / 100), -m.duration_du / 252.0)) as pct_par,
       m.duration_du / 252.0 as duration_anos,        -- dias úteis -> anos
       m.dt_ref as data_publicacao                    -- marca própria: conhecida no mesmo dia
from credito.marcacao m join credito.cadastro c on c.cod_ativo = m.cod_ativo;

create or replace view marcas_diarias as
select codigo, data, pct_par as pct, null as pu from precos_debentures;
```

- **Obrigatórias para o mensal:** `precos_debentures` e `cadastro_debentures`, com 2 anos ou mais de histórico. O ideal é desde 2019.
- **As outras** podem ficar vazias, mas precisam existir com as colunas certas. Só com as duas obrigatórias, a AUC caiu de 0,79 para 0,74.
- **Para o diário:** pelo menos 292 dias úteis em `marcas_diarias`.
- **A conversão de taxa é aproximada,** pior abaixo de 85% do par. Se a taxa estiver em CDI + spread, use só o spread nos dois lados.

### Passo 2: rodar

**Opção A, mais simples: exportar e rodar no seu computador.** Salve cada view como parquet, numa pasta **fora do repositório**:

```python
import pandas as pd
for t in ['cadastro_debentures', 'precos_debentures', 'marcas_diarias']:      # e as outras que tiver
    pd.read_sql(f'select * from {t}', conexao).to_parquet(f'C:/dados_debentures/{t}.parquet', index=False)
```

```
pip install duckdb pandas numpy lightgbm openpyxl xlsxwriter pyarrow
python roda_sql.py --dados C:/dados_debentures --banco C:/dados_debentures/debentures.duckdb
```

Tabelas que faltarem na pasta entram vazias. Com a base pública inteira, levou menos de 1 minuto.

Só o preço justo, a partir do Excel do piloto:

```
python roda_sql.py --piloto C:/caminho/piloto.xlsx --banco C:/dados_debentures/debentures.duckdb
```

**Opção B: rodar o SQL dentro do seu banco.** Siga a ordem do desenho acima. Entre o 01 e o 02, o Python precisa gravar `curva` e `tendencia`; copie esse trecho da função `mensal` do `roda_sql.py`. Só testei em DuckDB, então confira estes pontos:

| No DuckDB | SQL Server | PostgreSQL | Snowflake, Databricks |
|---|---|---|---|
| `create or replace table x as` | `drop table if exists x` e `select … into x` | `drop table if exists x` e `create table x as` | Igual (no Databricks, tabela Delta) |
| `median(x) over (partition by …)` | `percentile_cont(0.5) within group (order by x) over (partition by …)` | Não existe como janela: calcule com `group by` e junte | Igual |
| `median(x) over (… rows between 119 preceding …)` | Junte os 120 dias e use `percentile_cont` | Junte os 120 dias e use `percentile_cont` | Pode não aceitar `rows`: junte os 120 dias e agrupe |
| `qualify row_number() … = 1` | Subconsulta com `where rn = 1` | Subconsulta com `where rn = 1` | Igual |
| `max_by(x, data)` | `row_number()` e `where rn = 1` | `(array_agg(x order by data desc))[1]` | Igual |
| `select * exclude (…)` | Liste as colunas | Liste as colunas | Snowflake igual; Databricks usa `except` |
| `last_value(x ignore nulls)` | A partir do 2022 | Só em versões recentes; nas outras, subconsulta | Igual |
| `(condição)::int` | `case when … then 1 else 0 end` | Igual | Igual |

Atenção à divisão: no DuckDB, `1 / 2` é 0,5. No SQL Server e no PostgreSQL é 0. Multiplique por `1.0` quando os dois lados forem inteiros.

### Passo 3: entender as 4 ideias do SQL

**1. Comparar com as parecidas.** Janela por mês, indexador e faixa de duration:

```sql
select codigo, m, pct_par - median(pct_par) over (partition by m, ix, faixa) as desconto
from painel;
```

**2. Usar só o que já era público.** Junta tudo o que saiu até a data e fica com o mais recente. Este é o erro mais fácil de cometer e o que mais infla o resultado:

```sql
select p.codigo, p.t, b.data_entrega, b.divida
from painel p join balancos b on b.cnpj_raiz = p.cnpj_raiz and b.data_entrega <= p.t
qualify row_number() over (partition by p.codigo, p.t order by b.data_entrega desc) = 1;
```

**3. Olhar para a frente só no resultado.** O preço de 3 meses depois entra em `queda` e em nenhuma variável:

```sql
select p.codigo, p.m, f.pct_par / p.pct_par - 1 as retorno_futuro
from painel p left join painel f on f.codigo = p.codigo and f.m = p.m + interval 3 month;
```

**4. Grade completa no diário.** Antes das janelas, o 03 cria uma linha para cada papel em cada dia útil, mesmo sem marca. Sem isso, "20 linhas atrás" viraria 30 ou 40 dias num papel com buracos.

### Passo 4: conferir antes de confiar

```sql
-- Papel repetido no mesmo mês: tem de voltar vazio
select codigo, m, count(*) as n from variaveis_mensais group by 1, 2 having count(*) > 1;

-- Frequência de queda forte por ano: perto de 1% a 5%. Muito acima disso, procure erro de unidade
select year(m) as ano, count(*) as casos, round(100 * avg(queda), 1) as pct_queda
from variaveis_mensais where queda is not null group by 1 order by 1;

-- A nota separa? A taxa de queda tem de subir do grupo 1 ao 10
select least(floor(percentil * 10) + 1, 10) as grupo, count(*) as casos, round(100 * avg(queda), 1) as pct_queda
from score_mensal where queda is not null and m >= date '2021-01-01' and percentil is not null group by 1 order by 1;
```

Se a AUC passar de 0,95, desconfie: quase sempre é informação do futuro em alguma variável.

### Passo 5: usar

```sql
select * from lista_risco where faixa = 'VERMELHO' order by percentil desc;

select * from alertas where nivel <> '' order by p_cai desc;
```

Rode o mensal quando fechar o mês e o diário depois que sair a marca do dia. O `roda_sql.py` treina tudo de novo a cada vez.

## 9. Limites

- **Queda do nada não é prevista.** Fraude ou evento súbito em papel perto do par, sem ação listada, quase nunca aparece antes.
- **Os casos não são independentes.** As 2.437 quedas vêm de 323 emissores, e meses seguidos se sobrepõem.
- **Muitas ideias foram testadas nos mesmos anos.** O resultado ao vivo deve ser pior que o do teste.
- **Marca não é negócio.** O modelo prevê a marca. Vender pelo preço da marca pode não ser possível.
- **Ainda não rodou com dados internos.** Antes de usar, refaça o teste da seção 6 com os seus.

> **Dados internos:** não faça commit de parquets, Excel preenchido nem do arquivo `.duckdb`.

Resultados são backtests, não recomendação de investimento.
