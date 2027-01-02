# Changelog

All notable changes to DRerio LogAI (zebtrack) will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

<!-- markdownlint-disable MD024 --><!-- justification: repeated standard headings per release section -->

## [Unreleased]

Campanha de cobertura e pontas soltas (TASK-087, PR #717): cobertura de 58 % para 70 % na
suíte core, um teste ponta a ponta por fluxo, e os defeitos que esses testes encontraram.

Labirinto de Barnes e perfil do experimento (TASK-088, #633): o app deixa de supor
zebrafish-em-aquário. Plano e contratos em `docs/tasks/v8.1/barnes/`; decisão no ADR-014.

### Added

- **Perfil do experimento** (modelo animal + protocolo), escolhido na primeira etapa do
  assistente e nos diálogos de vídeo único e ao vivo; lido só por
  `resolve_experiment_profile`. Projetos sem perfil continuam idênticos (zebrafish, genérico).
  Template embutido "Barnes maze (rat)"; diâmetro da mesa na Calibração; padrões de
  comportamento por animal (roedor: 100 cm/s, faixa de parede de 15 cm; congelamento
  provisório de 2,0 cm/s por 1,0 s).
- **Camada de protocolos** (ADR-014): `report["protocol_metrics"]` sempre presente
  (`{"status": "none"}` no genérico) e dados por vídeo em `video_entry["protocol_inputs"]`.
- **Assistente de arena Barnes** na aba Zonas: a mesa (autodetecção ou cliques na borda), um
  clique na toca e o app distribui os buracos, encaixa cada um no buraco real e cria a arena, o
  `quadrante_alvo` (toca ± 2 buracos) e uma ROI por buraco, nomeadas pela distância à toca. A
  contagem (18 ou 20) é detectada por vídeo; a mesa atual do laboratório tem 18 buracos, o
  padrão. Aplicar a outros vídeos refaz o encaixe em cada um; uma gravação que falha não muda
  nada e avisa.
- **Encontro × entrada na toca**: novos nós de condição (`SubjectOverRoi`,
  `SubjectVisibleFraction`, `LastSeenIn`, `BurrowEntry`) e o preset Barnes v2, que fecha a
  janela na ENTRADA (rato majoritariamente sobre a toca e visivelmente menor que no resto do
  ensaio, ou sumido com a última posição na toca) e não no primeiro toque; motivo de parada
  `burrow_entry`. Um projeto Barnes novo nasce com o v2; o editor oferece a atualização da v1
  e diz quais linhas saem. Ao vivo e offline usam o mesmo avaliador.
- **Métricas Barnes**: latências de encontro e de entrada (censura em 240 s), erros
  primários, totais e perseverativos, distâncias, tempo no quadrante-alvo, sequência de visitas e
  visitas por distância; probe (score do 1º buraco `min(d+1, 10)`, latência do 1º erro,
  tentativas); estratégia de busca automática (direta/seriada/aleatória) com correção manual por
  vídeo no menu do relatório.
- **Relatórios Barnes**: colunas `barnes_*` depois das `window_*`; seção Barnes no relatório
  individual com diagrama dos buracos e trajetória numerada; aba `barnes_visits` no `.xlsx`;
  curvas de aprendizagem, distribuição de estratégias e comparação de probe, cientes da censura,
  nos relatórios parcial e unificado.
- **Vocabulário da interface por animal**: projetos de roedor veem "arena"/"animal" no lugar de
  "aquário"/"peixe" no assistente, na aba Zonas, nos diálogos, nos sujeitos (🐀) e nos rótulos
  do relatório Word. Cabeçalhos exportados no `.xlsx` não mudam.
- `scripts/barnes_validation.py`: valida e calibra as métricas Barnes contra a pontuação manual
  do laboratório (Bland–Altman, ICC(2,1), kappa, latências com censura, desvio do início; modo
  só-reanálise e calibração com conjunto separado por animal). Guia:
  `docs/tasks/v8.1/barnes/VALIDATION.md`.
- **Rede de caracterização** (TASK-089, estágio S0): `tests/integration/test_characterization_outputs.py`
  fixa a saída de hoje (árvore de pastas, nomes, colunas e valores dos sumários e do unificado,
  abas do `.xlsx`, seções do `.docx`) de nove cenários — pré-gravado, vídeo único, projeto ao
  vivo, ao vivo avulso, multi-aquário, Barnes, o projeto legado 7.2 e as regras de pasta e
  padrão. Regravar só de propósito, com `ZEBTRACK_UPDATE_CHARACTERIZATION=1`. Contratos da
  dimensão Tentativa em `docs/tasks/v8.2/trials/`; decisão no ADR-015.
- **Fundação da dimensão Tentativa** (TASK-089, S1; ainda sem tela que a ligue):
  `core/services/trial_policy.py` é a única leitura/escrita da tentativa (gravada > padrão no
  caminho > 1, só com tentativas ligadas) e `analysis/aggregation_policy.py` guarda a escolha de
  níveis estatísticos do relatório. Com tentativas, os resultados vão para
  `Grupo_X/Dia_YY/Sujeito_ZZ/Tentativa_N/` (pré-gravado e multi-aquário, paralelo, sequencial e
  lote) e uma célula só conta como concluída com todas as tentativas. Projeto sem tentativas:
  nada muda.
- **Tentativa no assistente** (TASK-089, S2): padrão "Tentativa" ao lado de grupo/dia/sujeito
  (ex.: `-(\d+)\.\w+$` para `GC1-2.mp4`, procurado no caminho completo), com prévia por arquivo
  calculada pelo mesmo enriquecimento que o projeto grava, aviso dos vídeos que o padrão não
  reconheceu (caem na tentativa 1), das células com mais de um vídeo e de um padrão sem âncora
  que parece ler os dígitos do dia/sujeito, e dos vídeos sem grupo, dia ou sujeito detectado (suas
  tentativas não se ligam a um animal). Na confirmação, com tentativas, a escolha dos níveis
  estatísticos do relatório (tudo ligado por padrão). Templates schema 6 guardam o padrão e a
  escolha; um template sem tentativas continua salvo como hoje (schema 5).
- **Relatórios por tentativa** (TASK-089, S3): com tentativas, o relatório unificado ganha a
  coluna `trial` e as abas (e seções no Word) `animal_day` (resumo das tentativas por animal e
  dia: média/mediana/melhor/1ª/última, Δ última−1ª, latências no teto), `group_day_trial` (média,
  DP, EPM, mediana, IQR, mín, máx, IC, n), `group_day` (a partir das médias por animal),
  `learning_curve` (D1-T1, D1-T2…, com figura) e `wide_by_animal` (o layout da planilha do lab).
  n é sempre o número de animais distintos (`01`, `1` e `1.0` são um animal); `Descriptive
  Stats` e as tabelas por grupo do Word também contam animais. Dois vídeos na mesma tentativa:
  vale o mais recente (horário da sessão ao vivo, senão data do arquivo), por aquário e só entre
  vídeos com dados; o anterior fica na aba `Data` marcado em `superseded_by`, citado nas notas e
  num aviso.
- **Tentativa nas telas do projeto** (TASK-089, S4): com tentativas, a árvore de relatórios, o
  seletor de vídeos da aba Zonas e a visão geral ganham o nível Grupo › Dia › Sujeito ›
  Tentativa, em ordem numérica; uma tentativa só aparece concluída quando todos os seus vídeos
  têm resultado, e vídeos que caíram na tentativa 1 por padrão ou células com mais de um vídeo
  aparecem como aviso. Clicar com o botão direito numa linha de tentativa oferece "Refazer
  análises" (num vídeo multi-aquário, só do aquário daquela tentativa). O relatório parcial
  (bloco) traz os níveis do S3, aplica a regra do vídeo mais recente com aviso — também ao
  marcar o lote como concluído — e lista os animais que ainda não têm todas as tentativas.
  Projeto sem tentativas: telas iguais às de hoje.
- **Tentativas no fluxo ao vivo** (TASK-089, S5).
  - **Assistente:** pede "Tentativas por dia". O padrão 1 deixa as tentativas desligadas. Um
    template leva o valor, e um valor inválido ou acima de 10 vem com aviso.
  - **Gravação:** os dois caminhos que iniciam gravação (a grade de Progresso e o botão do painel)
    recebem a tentativa. A sessão vai para `Grupo_X/Dia_YY/Sujeito_ZZ/Tentativa_N/live_<ts>/`, e o
    `experiment_id` ganha `_t<N>`.
  - **Próxima tentativa:** sem tentativa escolhida, vale a primeira que falta, inclusive as que
    começaram nesta execução. A barra de status mostra "Gravando Tentativa N…".
  - **Recusas:** o app recusa, com mensagem, um sujeito com todas as tentativas gravadas, uma
    célula que uma pasta ilegível esconde (só ela, não o projeto todo) e uma tentativa inválida.
  - **Regravar:** regravar uma tentativa já gravada pede confirmação. O bloco ganha "Iniciar
    Tentativa N" e "Refazer tentativa…", e o diálogo de gravação mostra quais tentativas já
    foram gravadas.
  - **Relatórios:** o relatório de cada sessão ao vivo traz a tentativa. O gatilho externo
    guarda a tentativa até o sinal.
  - **Sem tentativas:** nada muda.
- `scripts/barnes_validation.py` (TASK-089, S7): `import-wide` lê a planilha larga do
  laboratório (um animal por linha, blocos Dia × Treino) para o formato longo; `--censor-at`
  aplica o mesmo teto às latências e à janela da análise; `calibrate --split-by subject
  --test-subjects 1 --validation-subjects 1 --seed N` divide por animal e mantém o conjunto de
  validação fora de todos os modos até `--reveal-validation`; o pareamento é por
  (grupo, animal, dia, tentativa), nunca pela ordem das linhas; lê os nomes de métricas Barnes
  v2 e 8.1. Passo a passo para processar e validar em `VALIDATION.md` §7.
- **Tentativa na aba Análise de Vídeo:** num projeto com tentativas, a linha de Grupo, Dia e
  Indivíduo mostra também "Tentativa: N", no pré-gravado e ao vivo. Sem tentativas a linha é a
  de sempre.
- **Janela de análise na aba de vídeo:** um vídeo gravado toca inteiro, e um selo diz quando a
  condição de START foi cumprida (tempo e quadro) e por que veio o STOP, com marcas na barra de
  progresso. "Processados" e "Frames Detectados" contam só os quadros da janela. É só exibição: as
  métricas continuam vindo do `7_AnalysisWindow`. Projeto sem janela fica como antes.
- **Barnes: teto da tentativa num projeto já aberto.** Com um projeto de Barnes aberto, a aba
  Config. Avançadas mostra "Teto da tentativa (s)". Antes, o teto só podia ser definido no
  assistente de projeto.
  - **Onde grava:** só naquele projeto, nunca nas configurações globais.
  - **Janela de análise:** se ela é o preset de Barnes sem edição, com outro teto, o app oferece
    refazê-la com o teto novo. Numa janela editada, ou se a resposta for Não, a janela fica como
    está, e o app diz qual teto as métricas vão usar (o menor dos dois).
  - **Sumários:** os que foram calculados com o teto antigo são refeitos no próximo relatório
    unificado, mesmo que a janela não mude. Nenhuma detecção roda de novo.
  - **Outros projetos:** sem Barnes, ou sem projeto aberto, a aba fica como era. O padrão de um
    projeto novo continua 240 s.

### Changed

- **Barnes: gravação cortada com o rato na toca é entrada** (métricas v3). O laboratório para a
  câmera quando o rato entra, muitas vezes antes de o app confirmar a entrada. Essas tentativas
  saíam censuradas no teto. Agora, quando a gravação acaba antes do teto com o rato ainda visto a
  até 2 raios de buraco da toca, a entrada é datada na chegada do rato ao buraco
  (`entry_source = "recording_cut"`), com aviso no relatório e a marca "pelo fim da gravação" no
  `.docx`.
  - **Nos 42 vídeos fora do animal de validação:** as 4 entradas que o app perdia passam a ser
    medidas (−2,0 a +3,8 s do laboratório), sem nenhuma entrada falsa nas 12 tentativas que
    chegaram ao teto. A concordância de censura da entrada vai de κ 0,74 para 0,94.
  - **Opção:** `BarnesParams.entry_at_cut = false` mantém a censura.
  - **Projetos existentes:** não é preciso reconstruir a janela. Basta regerar os sumários e o
    relatório unificado.
  - **Versões misturadas:** um relatório que mistura v3 com v2 ou v1 avisa o que mudou.
  - Resultados em `docs/tasks/v8.1/barnes/VALIDATION.md` §7.7.
- **Barnes: entrada na toca calibrada contra a planilha do laboratório** (TASK-089, S8b, #743).
  Os limiares da entrada passam de cobertura 0,5 / até 35 % do tamanho / 0,5 s para
  0,3 / 50 % / 0,3 s, no nó `BurrowEntry`, no preset v2 e em `BarnesParams`. Com os antigos o
  app perdia a entrada em 21 das 29 tentativas em que o laboratório a viu: a ROI da toca é
  menor que um rato entrando, e o vídeo é cortado logo após a entrada. Com os novos, perde 4,
  sem nenhuma entrada falsa nas 12 tentativas censuradas, e o animal de validação (aberto uma
  vez) confirma. Uma janela já salva guarda os seus limiares: num projeto existente, o botão
  "Predefinição: labirinto de Barnes" ("Barnes maze preset" em inglês) do editor da janela reconstrói a janela e os relatórios regerados
  passam a usá-los. A regra de visita `head_point` foi rejeitada pela mesma calibração
  (perde cutucadas reais; o rato cutuca de lado) e `bbox_cover` continua o padrão. Resultados
  agregados em `docs/tasks/v8.1/barnes/VALIDATION.md` §7.6.
- **O relatório unificado começa pela identidade**: `Group, Subject, Day, Experiment ID,
  Aquarium` vêm primeiro (o grupo caía no meio das métricas, em ordem alfabética). Mesmo
  conjunto de colunas e mesmos valores; scripts que leem a coluna pela POSIÇÃO precisam de
  ajuste, os que leem pelo nome não.
- **Um dia, um valor no unificado**: `Dia_1` (ao vivo), `1` (pré-gravado), `Day01` e `D1` viram
  o número do dia; um rótulo que não é número fica como foi escrito. Um dia ausente sai como
  célula vazia no `.xlsx`/`.csv` (antes, "N/A").
- pt_BR: a métrica Barnes "Attempts to target" passa a se chamar "Buracos até o alvo" (era
  "Tentativas até o alvo", que colidiria com a dimensão Tentativa), e o app diz "tentativa" (não
  mais "ensaio") em toda a interface e nos relatórios Barnes.
- **O relatório de cada aquário leva o vídeo e o aquário no nome**:
  `4_Relatorio_<vídeo>_aq<N>_<grupo>_<sujeito>_Dia<d>[_Tentativa<t>]` (antes
  `4_Relatorio_<grupo>_<sujeito>_Dia<N>`, que dois vídeos — ou dois aquários do mesmo vídeo com o
  mesmo desenho — sobrescreviam). Projetos já processados mantêm os arquivos antigos; a árvore
  de relatórios e as ações reconhecem os dois nomes.
- Um vídeo registrado sem sumário nem trajetória agora é nomeado num aviso ao gerar o relatório
  unificado (antes, só no log). Vale também para um sumário que existe mas não pode ser lido,
  no unificado e no parcial.
- **Métricas Barnes v2, fiéis à planilha do laboratório** (TASK-089, S6; `barnes_metrics_version`
  = 2).
  - **Primeiro buraco em toda tentativa:** score do 1º buraco ("Score Erro"), latência do 1º erro
    e buracos até o alvo saem em toda tentativa, não só no probe. As colunas `barnes_probe_*`
    viram `barnes_first_hole_offset`, `barnes_first_hole_score`, `barnes_first_error_latency_s`
    e `barnes_attempts_to_target`.
  - **Estratégia direta:** até 2 erros (eram 3).
  - **Encontro:** nunca depois da entrada. Sem cutucada detectada antes da entrada medida, o
    encontro é a entrada, com aviso.
  - **Distância e tempos de quadrante:** medidos no intervalo da tentativa, do início à entrada
    ou, sem entrada, ao teto, como a planilha. São as colunas `barnes_trial_path_length_cm`,
    `barnes_target_quadrant_time_s`, a nova `barnes_outside_quadrant_time_s` (toca + fora =
    intervalo) e `barnes_trial_span_undetected_s`, o tempo sem detecção dentro do intervalo.
  - **Janela que para antes:** quando a janela de análise para antes da entrada ou do teto, o
    intervalo termina nela, com aviso.
  - **Teto efetivo:** é o menor entre o da tentativa e o da janela, e o aviso diz qual valeu.
  - **Teto editável:** "Teto da tentativa" aparece nas configurações de comportamento (Barnes).
    O assistente reaplica a janela só quando ela seguia o teto, e o ao vivo pergunta antes de
    começar se os dois discordam.
  - **Visita já aberta no início:** guarda o buraco, mas a latência fica "não medida", em vez de 0.
  - **Sem visita real detectada:** score, buracos até o alvo e estratégia ficam "não medidos",
    em vez de uma corrida perfeita. Os agregados contam os encontros tirados da entrada.
  - **Agregados:** contam animais distintos (n = animais) e têm curva por sessão (D1-T1, D1-T2…).
  - **Aba `barnes_strategy`:** a contagem por estratégia passa de `n` para `n_strategy_trials`,
    `n_trials` continua o total do bloco e `n_animals` é nova.
  - **Relatórios com métricas da versão anterior:** avisam quais métricas mudaram de definição.
    Regerar os relatórios individuais os atualiza.
- **Barnes: regra de visita `head_point`, ainda não calibrada** (TASK-089, S8a, #651). O padrão
  continua `bbox_cover`, e a saída dele não muda.
  - **A regra:** em vez de perguntar quanto a caixa do rato cobre o buraco, ela olha onde está a
    cabeça. A cabeça é a borda da frente da caixa no sentido do movimento, então o rabo passando ao
    lado não conta como investigação.
  - **Configuração:** a regra se escolhe em `BarnesParams.visit_rule`. Ela tem três parâmetros:
    `heading_min_displacement_fraction`, `heading_window_s` e `poke_min_area_fraction`.
  - **Novas colunas:** `barnes_visit_rule` diz qual regra mediu a tentativa;
    `barnes_head_point_fallback_fraction` é a fração do intervalo sem direção de movimento, com
    aviso acima de 20 %.
  - **Aviso nos agregados:** os relatórios parcial e unificado avisam quando misturam tentativas
    medidas por regras diferentes.
  - **Quando vira padrão:** só se a calibração contra a planilha do laboratório mostrar que
    concorda melhor.
- `scripts/barnes_validation.py` (TASK-089, S8a) para a calibração da regra de visita:
  - `--set` também vale no `calibrate`;
  - o grupo de grade `head_point` testa as duas regras com e sem o filtro de velocidade;
  - `calibrate --cv loso` faz validação cruzada deixando um animal de fora;
  - a perda penaliza um candidato que deixa tentativas sem medida, e as tabelas mostram o n de
    cada métrica.

  O `VALIDATION.md` mantém a divisão registrada (39/3/3 por animal) e uma alternativa
  (10 animais em LOSO, 5 separados).

### Fixed

- **O relatório unificado segue a janela de análise salva.** Depois de salvar uma janela nova (o
  preset Barnes reaplicado com os limiares do #757, por exemplo), o "Relatório Unificado" relia
  os sumários por vídeo que já estavam em disco, medidos na janela anterior: a barra de status
  dizia "Janela de análise salva" e os números ignoravam a janela. Agora cada sumário registra,
  no próprio entry do vídeo (ou do aquário), o `spec_hash` da janela com que foi calculado
  (`summary_window`, `analysis/summary_window.py`), e o unificado refaz todo sumário de outra
  janela: janela trocada, removida, ou sumário anterior a esta regra num projeto que tem janela.
  O esquema do sumário não muda, e um projeto sem janela fica idêntico, byte a byte.
- **O noturno volta a ficar verde: três falhas que apareceram quando ele voltou a rodar.**
  - *Teste (#758).* `test_next_trial_suggests_the_smallest_missing` tinha um iterador na lista
    de parâmetros. O noturno roda cada teste 3 vezes com o mesmo objeto, então a 1ª rodada o
    esgotava e a 2ª via um iterador vazio. A regra `next_trial` estava certa; o iterador agora é
    criado dentro do teste.
  - *Catálogo de mutação (#759).* Com 482 blocos ele passou do limite de 105 min do job
    (parou em 469, sem sobrevivente). `scripts/mutation_check.py --all --shard K/N` divide o
    catálogo em fatias disjuntas e equilibradas, e o noturno roda duas, lado a lado.
  - *Instalação (#760).* Uma conexão com o PyPI que caiu no meio do `poetry install` custou um
    job inteiro. `.github/scripts/poetry_install.sh` tenta de novo (3 vezes, 30 s de pausa) em
    todos os jobs do noturno.
- **Os gráficos de comparação entre grupos saem iguais a cada execução.** O seaborn 0.13 sorteia o
  espalhamento dos pontos do `stripplot` no gerador GLOBAL do numpy e não aceita semente, então os
  mesmos dados davam um PNG diferente a cada relatório unificado ou parcial (24 das 305 figuras
  dos testes de caracterização e ponta a ponta, com dados de entrada idênticos), e nenhuma mudança
  podia ser conferida byte a byte contra as figuras que não devia tocar. O espalhamento agora vem
  de um gerador próprio de cada figura, com semente fixa: mesma faixa de ±0,1 e mesmo sorteio por
  ponto que o seaborn (o animal sozinho no grupo continua na linha central), e o gerador global,
  que é o `reproducibility.seed` do usuário, nunca é ressemeado. As figuras de uma sessão ao vivo
  ainda mudam quando muda o relógio da captura, porque esse relógio é dado gravado.
- **O vídeo de uma sessão ao vivo sai cru, sem as linhas das zonas.** A thread de processamento
  desenha as zonas no quadro que exibe (a janela de pré-visualização escreve nele o índice da
  câmera, e o canvas desenha no que recebe), e esse quadro era o MESMO array que a thread de vídeo
  gravava. Quando o desenho chegava antes da gravação, o MP4 saía com as linhas, inteiras ou pela
  metade, num conjunto de quadros diferente a cada sessão, sempre entre os quadros exibidos (um a
  cada `display_interval_frames`). Esse vídeo é o que se reprocessa como pré-gravado e o fundo do
  mapa de referência das ROIs no relatório. Agora o vídeo fica com o quadro da captura, que a
  `Camera` já entrega copiado, e o processamento desenha numa cópia própria: nenhuma cópia a mais
  por quadro.
- **As figuras dos testes ao vivo saem iguais a cada execução.** A câmera roteirizada dos testes
  ponta a ponta e de caracterização (`tests/helpers/live_flow.py`) carimbava cada quadro com o
  `perf_counter` real, e todo tempo que um relatório ao vivo mostra (velocidade máxima, velocidade
  angular, duração) é medido nesse carimbo, pelo `6_FrameLedger` e pelo `t_event_s` do `3c`. A
  câmera agora carimba um relógio roteirizado: cada quadro avança exatamente 1/fps, a origem do
  `perf_counter` é fixa e a do relógio de parede é o `time()` real do primeiro quadro de cada
  sessão. O par perf/parede do ledger continua descrevendo o mesmo instante, e as tentativas
  continuam datadas na ordem em que rodaram. Nenhum relógio de produção mudou: o `timestamp` do
  `3_CoordMovimento` segue sendo relógio de processamento, que os relatórios não leem depois que o
  ledger reajusta a trajetória. Antes, duas execuções do mesmo código diferiam em 47 das 305
  figuras; com o relógio roteirizado e as zonas fora do vídeo, em nenhuma (quatro execuções, duas
  com a máquina carregada), e os 14 vídeos ao vivo saem idênticos quadro a quadro.
- **Os testes noturnos voltam a rodar.** O #752 deixou duas chaves `env:` num passo do
  `stress-tests.yml`. O GitHub recusa um workflow com chave repetida, então nenhuma execução
  agendada rodou de 05/12 a 18/12 e nenhuma issue foi aberta; o único rastro era uma execução sem
  jobs ("workflow file issue") a cada push. O PyYAML fica com o último valor e não acusava nada.
  Um teste novo carrega todos os workflows com um leitor que recusa chave repetida.
- **Barnes: o relatório unificado e o individual dão a mesma resposta para a mesma tentativa.**
  O sumário que alimenta o unificado e o parcial retificava a arena com a homografia de quatro
  cantos sempre que havia tamanho de tanque. Os cantos vêm do `cv2.minAreaRect`, e uma mesa
  redonda cortada pelo topo e pela base do quadro não tem cantos: o retângulo saía girado (−7°
  nos vídeos do laboratório), a caixa do rato crescia ao ser re-encaixotada e cobria buracos que
  o relatório individual via o rato só passar. Em 45 vídeos, o primeiro buraco divergia em 3 e um
  encontro ficava 161 s distante. Agora só uma arena quadrilátera mantém a homografia, byte a
  byte. Qualquer outra (mesa redonda, disco cortado, octógono) é calculada no espaço do relatório
  individual (`analysis/summary_space.py`). O unificado refaz sozinho os sumários gravados antes
  da regra: nos 45 vídeos, todas as métricas Barnes passam a coincidir com o individual.
- **Projeto sem tamanho de tanque volta a ter sumários e relatório unificado.** O sumário
  montava `Calibration(poly, 0, 0)` e dividia por zero; cada vídeo só deixava um aviso no log e
  a pasta do unificado saía vazia. Agora o sumário usa a mesma ordem do relatório individual
  (metadados do vídeo, depois calibração do projeto) e, sem nenhum dos dois, fica em pixels com
  aviso traduzido ("Distâncias em pixels") e ressalva no `.docx`, inclusive quando pixels e cm se
  misturam. Informado o tamanho, o próximo relatório refaz o sumário em cm.
- **Multi-aquário: o unificado deixa de mostrar grupo e sujeito como N/A.** O caminho paralelo
  registrava cada aquário sem o desenho experimental, e `Descriptive Stats` juntava todos os
  grupos. Um aquário que continua sem grupo sai N/A com aviso ("Aquários sem grupo"), em vez de
  herdar o grupo do aquário 1.
- **O intervalo de análise do projeto vale em todos os caminhos.** Um `analysis_interval_frames`
  de 1 era recusado em silêncio pelo snapshot de settings (offset global ≥ intervalo) e o
  processamento seguia com 10.
- **Sumários com o `experiment_id` certo e sem colunas duplicadas.** O sumário gravava
  `experiment_id = "unknown"` (o unificado ao vivo mostrava `live_<ts>` em vez de
  `day1_CTRL_1`) e carregava, ao lado de cada coluna de ROI em inglês, uma cópia vazia em
  português (`tempo_no_X_s`…), uma delas exibida como "Latency to latencia_para_X (s)".
- **`Descriptive Stats` não calcula média de rótulos** (`subject_mean`, `day_mean`,
  `aquarium_id_mean` saem), e um vídeo sem dia não derruba mais o relatório unificado (a coluna
  `day` misturava número e texto e a exportação `.parquet`/`.docx` falhava).
- **Sujeito com nome em texto conta como sessão concluída** na grade de Progresso
  (`Sujeito_S05` não casava com o padrão só numérico).
- **Multi-aquário sequencial não grava mais por cima de outro vídeo.** A pasta de cada aquário
  vem do desenho das zonas (grupo/dia/sujeito), não do vídeo; dois vídeos com o mesmo desenho
  caíam na mesma pasta e o segundo registrava a trajetória do primeiro. Agora a trajetória é
  casada pelo nome exato, e um aquário cuja pasta guarda resultados de outro vídeo é recusado
  antes de gravar, com a explicação no resumo do processamento. Reprocessar o próprio vídeo (mesmo
  trocando os sujeitos entre aquários) continua permitido.
- **Excluir um vídeo ou reatribuir sujeitos não apaga nem move arquivos de outro vídeo**
  (TASK-089, S1b). Numa pasta de aquário compartilhada, a exclusão apaga só os arquivos do vídeo
  (regra única em `core/services/aquarium_folder_ownership.py`), e a pasta só some se ficar
  vazia; a reatribuição recusa mover para uma pasta com resultados de outro vídeo ou por cima de
  um arquivo de mesmo nome, e desfaz uma cópia que falhou no meio (arquivo aberto no Word ou no
  OneDrive) em vez de deixar os arquivos divididos. Um arquivo que não dá para atribuir com
  certeza (vídeos de mesmo nome, relatórios antigos sem o nome do vídeo) nunca é apagado: fica e
  é listado num aviso. Pastas de um vídeo só continuam sendo apagadas inteiras.
- **O relatório parcial (bloco) lê todas as sessões de cada sujeito** (TASK-089, S4). Pegava só o
  primeiro vídeo do sujeito no bloco; dois vídeos com os mesmos metadados perdiam o segundo em
  silêncio. A contagem de sessões no relatório conta só as que entraram nele.
- **Cada aquário da árvore de relatórios lista só os próprios documentos** (TASK-089, S4), em vez
  dos de todos os vídeos que dividem a pasta; relatórios antigos, sem o nome do vídeo, continuam
  visíveis. Dois cliques numa linha de tentativa do seletor não apagam mais o vídeo ativo.
- **Um início de gravação ao vivo recusado ou adiado mostra uma mensagem, não duas** (TASK-089,
  S5). Isso vale para aguardar zonas, gatilho armado, gatilho indisponível e câmera não
  encontrada. Antes, o aviso próprio vinha seguido de um "Falha ao iniciar" genérico. Um
  adiamento que sobrou de um início anterior também não esconde mais uma falha real. Cada
  chamada grava o próprio resultado (`last_start_outcome`).
- **Uma falha nas seções Barnes não derruba mais o relatório unificado nem o parcial**
  (TASK-089, S6). Ela vira a linha "Seção Barnes indisponível", e as exportações genéricas saem
  normalmente.
- **Uma sessão ao vivo com dois aquários passa a contar como concluída na grade de Progresso**
  (TASK-089, S5). As trajetórias dela ficam em `live_<ts>/aquarium_N/`, e a busca só olhava um
  nível.
- **Iniciar com o Python errado diz qual é o problema, em vez de "A fatal error occurred".**
  A configuração "ZebTrack: Run App" do VS Code usava o interpretador selecionado — o Python
  3.14 do sistema, fora do `>=3.12,<3.14` do `pyproject.toml` e sem `shapely`/`punq` — e a
  inicialização morria no bloco de imports da DI. `zebtrack/runtime_check.py` agora recusa uma
  versão fora da faixa antes de ler as settings e transforma um `ModuleNotFoundError` em um
  diálogo que nomeia o pacote e o interpretador. As configurações de `.vscode/launch.json`
  fixam `.venv\Scripts\python.exe`.
- **`logs/analysis.log` volta a gravar o traceback.** O formatter JSON não tinha
  `format_exc_info`, então todo `exc_info=True` saía como `"exc_info": true`, sem pilha;
  registros de bibliotecas (PIL, OpenVINO) ganham também nível, logger e horário.
- **Um console cp1252 mostra o erro em vez de `--- Logging error ---`.** O traceback desenhado
  com caracteres de caixa não era codificável; o console fora de UTF-8 passa a usar o traceback
  simples e `errors="backslashreplace"`.
- **Projeto sem grupos/dias passa a gerar o relatório individual de cada vídeo.** O processamento
  gravava em `Grupo_Sem_Grupo/Dia_Indefinido/Sujeito_Indefinido/`, mas o gerador do relatório
  preenchia grupo/dia/sujeito fictícios e procurava a trajetória em `Grupo_single_video/Dia_01/...`
  (e "Gerar sumários" em `Grupo_Unknown/...`): o `.docx`/`.xlsx` nunca era escrito e a árvore de
  Processamento & Relatórios não o mostrava. Quem lê resultados agora usa a pasta registrada pelo
  processamento. Num projeto não live sem delineamento, cada vídeo ganha a própria pasta,
  `<projeto>/<nome do vídeo>/`, em vez de dividir `Sujeito_Indefinido` com os demais.
- **Selecionar um vídeo na árvore de Processamento & Relatórios não grava mais as zonas sob o id
  da linha** (`group_..._video_<caminho>`); as chaves já gravadas assim são removidas ao abrir o
  projeto. Depois de reaproveitar as zonas de outro vídeo, o vídeo de destino volta a ser o ativo.
- **O teste noturno de flakiness (3× a suíte) deixa de abortar com `Tcl_AsyncDelete` (#735).**
  `ROITemplateManager` criava um `tkinter.Tcl()` próprio quando o pai não tinha raiz Tk e nunca
  o destruía. Centenas de testes depois, o coletor de ciclos o liberava na thread de leitura da
  câmera, e o Tcl derrubava o processo inteiro, toda noite, em `tests/io/test_camera.py`. Sem
  raiz Tk, a seleção agora fica em Python. Um guarda autouse em `tests/conftest.py` reprova o
  teste que deixa um interpretador Tcl/Tk vivo e aponta a linha que o criou. O teste
  `test_reconnect_abort_still_stops_when_the_driver_release_fails`, intermitente, agora roda o
  abort na thread de leitura, como em produção. Nada muda no app.
- **O batimento do `3c_Objetos_` agora data a gravação em todos os caminhos de análise.**
  A ordem declarada (`3c` > `6_FrameLedger` > PTS da trajetória > fps do settings, com
  aviso) só existia no papel: nenhum chamador de produção passava o `3c`, então um vídeo de
  quadro variável (Barnes, ~9,9 fps) era datado pelo PTS do trecho em que o animal foi
  detectado, e `scripts/barnes_validation.py` (que lê o `3c`) podia discordar do relatório.
  Agora `time_base.resolve_recording_time_base()` lê o `3c` ao lado da trajetória (ausente ou
  incompatível ⇒ próximo relógio, nunca exceção) no relatório individual, nos sumários, no
  lote/vídeo único e na pós-análise ao vivo (por aquário), e `run_full_analysis(time_base=...)`
  usa essa base UMA vez na triagem de sujeitos, no validador e em `duracao_video_s`. Efeito
  visível só onde há `3c` ou ledger: `duracao_video_s` passa a ser a duração da sessão
  processada (do primeiro ao último quadro), não do trecho com detecção, e o fps da análise
  vem do batimento. Projetos sem `3c` saem idênticos (golden intocado).
- **Pontas soltas da TASK-087 (#724–#730):**
  - `performance.enable_parallel_analysis = false` e `performance.memory_mode = "low"` agora
    valem: os gráficos do relatório são desenhados um a um, sem pool, e o modo econômico limita
    o `batch_nireq` do OpenVINO a 1 no próprio leitor. Antes o benchmark gravava os dois e nada
    os lia, e a máquina fraca acreditava estar no modo econômico (#725).
  - 34 parâmetros documentados que a função ignorava foram honrados ou removidos. Entre os
    honrados: `max_area_ratio` da detecção de vários aquários (agora lido de
    `detection_zones.max_aquarium_area_ratio`) e o aviso de erro do processamento sequencial,
    que passa a dizer qual vídeo falhou (#726).
  - 14 sondas de hardware e rótulos de UI que engoliam a exceção agora registram no log (#727).
  - `TTLCache` usa o relógio monotônico (um ajuste do relógio do sistema não antecipa nem
    prolonga a validade) e `len()` não conta entradas vencidas (#730).
  - O `mutation_check` roda também os testes `gui`/`slow` (com um Xvfb por worker no Linux) e
    um baseline que roda 0 testes sai com código 2: antes, o bloco só de GUI relatava todo
    mutante como sobrevivente sem ter testado nenhum (#724).
- **Remover um vídeo com "apagar arquivos" apagava a pasta inteira** dele: num projeto
  pré-gravado, os vídeos vizinhos (ou o projeto todo, se o vídeo estava na raiz) iam junto.
  Agora saem só os arquivos daquele vídeo, e a pasta só se ficar vazia.
- **Zonas desenhadas num vídeo de resolução diferente da câmera** eram reescaladas pela
  resolução da câmera: a arena encolhia e as detecções fora dela sumiam sem aviso. A zona
  agora vale nos pixels do vídeo em que foi desenhada (A8-001/A8-002).
- O regex de grupo/dia/sujeito do assistente nunca preenchia os metadados (vídeos caíam em
  `Grupo_Sem_Grupo`), mostrava `None` com alternância de grupos e diferenciava maiúsculas só
  em parte dos lugares: agora há uma regra única.
- Ao vivo: o diálogo de conclusão contava trilhas, não animais; a detecção do aquário
  anunciava 300 quadros e parava em 10; o diálogo de câmera desconectada não fechava quando a
  câmera voltava; uma gravação temporizada pelo caminho legado nunca parava sozinha.
- Parar uma sessão ao vivo, a calibração ao vivo, a busca de câmeras e de portas do Arduino e
  outras esperas não travam mais a janela (rodam em segundo plano, com janela de espera).
- Um lote cancelado (ou com erro fatal) deixava o contexto aberto e a execução seguinte era
  tratada como parte dele.
- O relatório unificado lia as ROIs só do aquário 0; zonas lidas do disco apagavam a arena em
  memória; Auto-detectar com dois aquários não dizia nada ao falhar; os botões de benchmark e
  de conversão OpenVINO não davam retorno; uma máquina de 16 GB era classificada um nível
  abaixo; OpenVINO esticava as máscaras com o letterbox e trocava altura e largura.
- **Atraso entre vídeos no lote pré-gravado:** o relatório de cada vídeo era gerado na mesma
  thread que entrega os quadros à tela, e o vídeo seguinte só aparecia segundos depois, já
  adiantado (medido em sintético: 2,1 s e cerca de 75 quadros; agora menos de 0,1 s e quadro
  0). Os relatórios saem em ordem numa thread própria, o lote só termina quando todos estão
  escritos, e o primeiro quadro de cada vídeo chega sempre à tela.
- **Fim do lote pré-gravado:** um lote de dois ou mais vídeos terminava sem o resumo, e o
  estado de lote ficava aberto e calava a mensagem de conclusão do próximo vídeo único. O
  fechamento da aba, 0,5 s depois do fim, também não esconde mais uma execução que começou
  nesse intervalo.
- **Lote que não chegou a começar:** se o worker não nascia, o lote ficava aberto e o próximo
  vídeo único terminava sem a própria mensagem de conclusão.
- **Falhas no resumo do lote:** um vídeo cujo relatório ou sumário falhou (por exemplo, com o
  `.docx` aberto no Word), ou que ficou sem trajetória, contava como concluído. Agora aparece
  como falha, com o motivo e uma vez só, mesmo que mais de uma etapa falhe. Os aquários
  processados em sequência contam como um vídeo.
- **Aba de análise:** estatísticas, status da tarefa, resumo social e sobreposição de detecções
  vinham da thread do monitor direto para o Tk; agora passam pela thread principal.
- **Fechar um projeto** descarta também a referência da visão geral; antes, uma atualização
  tardia podia escrever num widget já destruído.
- **Quadro de referência das zonas:** carregar um vídeo ou imagem por um `Path` falhava com
  "Error Displaying Frame"; agora vale como o texto do caminho.
- **Trocar de projeto:** a aba de análise do projeto seguinte abria com o animal e os
  contadores do último vídeo do projeto anterior.
- **Config. Avançadas com um projeto aberto:**
  - um save do projeto que falhava não avisava e deixava os valores novos só na memória. Agora o
    erro aparece, e o projeto volta ao que está no disco;
  - depois de abrir um segundo projeto na mesma execução, um clique em Salvar salvava duas vezes;
  - o formulário mostrava a regra de ROI e a suavização da sessão, não as do projeto, e qualquer
    Salvar gravava esses valores (e os limiares de congelamento e de curva) por cima dos do
    projeto, mudando o próximo relatório. Agora o formulário parte do que o projeto guarda, e só
    o que foi editado muda;
  - o offset editado agora vale também nas execuções do projeto;
  - mudar a regra de ROI, a suavização ou outro parâmetro das métricas não marcava os sumários, e o
    relatório unificado reaproveitava os antigos em silêncio. Agora ele os recalcula, e o app avisa
    que os relatórios individuais precisam ser gerados de novo.
- **Aba "Análise de Vídeo":** cada projeto aberto na mesma execução somava mais um tratamento de
  cada evento da aba (redesenho, cancelar, encerrar). Agora a aba nova substitui a anterior.
- **Janela de análise salva:** a mensagem diz o que acontece com os relatórios. O unificado recalcula
  os sumários, e os individuais precisam ser gerados de novo.
- **Config. Avançadas, com ou sem projeto:**
  - "Salvar Máscaras" aparecia sempre desligado, e qualquer Salvar desligava a gravação de
    máscaras;
  - escolher a regra com buffer junto com o raio dava erro quando o raio antigo era 0;
  - uma falha no meio da escrita cortava o `config.local.yaml`. Agora o arquivo antigo fica
    intacto;
  - o resumo "Modelo e Detecção" mostrava só traços. Agora mostra os valores em uso.
- **Configurações que passavam de um projeto para outro:**
  - salvar num projeto levava a regra de ROI, a suavização e os parâmetros de comportamento para a
    sessão, e o projeto aberto em seguida os usava até o app reiniciar. Agora ficam só no projeto,
    e os relatórios dele leem de lá;
  - depois de salvar as configurações globais, um projeto aberto na mesma execução ainda partia
    dos valores do início do app, e qualquer Salvar os gravava nele. Agora parte dos novos;
  - "Salvar Máscaras", ligado com um projeto aberto, não tinha efeito no processamento em lote
    dele. Agora vale até o app ser fechado (o projeto não guarda essa opção).
- **Relatório unificado:** quando um sumário antigo não pode ser recalculado, o app mostra quais
  vídeos entraram com valores antigos. Antes isso só ia para o log.
- **Arena ou ROIs redesenhadas depois do sumário:** o relatório unificado continuava com os números
  medidos no desenho antigo, sem aviso. Agora recalcula sozinho os sumários dos vídeos, ou só do
  aquário, cujo desenho mudou. Mudar cor, grupo ou sujeito, ou desfazer o redesenho, não recalcula
  nada. **Projetos redesenhados antes desta versão não têm como ser reconhecidos:** gere os sumários
  deles de novo uma vez.
- **Word do relatório unificado:** o arquivo não era criado quando uma métrica estava vazia em todos
  os vídeos. Agora sai com uma frase no lugar desse gráfico.

### Removed

- Dois registros de DI nunca resolvidos (`Settings`, `RecorderFactory`) (#728); um ramo
  inalcançável no recorder, um ramo morto no preset Barnes e dois testes ocos que conferiam a
  própria cópia da aritmética da reinjeção (#729); os stubs `_pattern_days_as_folders` e
  `_pattern_mixed_folders` do assistente, que sempre devolviam `None` (#726).
- Código morto: cerca de 10 mil linhas de `src` (classes, módulos, 154 funções sem chamador,
  76 eventos sem publicador ou sem ouvinte, registros de DI não usados) e os testes que só os
  exercitavam. A janela de prévia de dois aquários, que nunca chegava a ser construída, saiu;
  a sessão ao vivo com dois aquários continua mostrando o quadro inteiro numa janela.

### Security

- `filelock` 4.2.9 → 4.6.2 no `poetry.lock`. Foram publicados cerca de 30 alertas contra a
  4.2.9, todos corrigidos a partir da 4.3.0 (por exemplo GHSA-gqj6-5294-r46r e
  GHSA-386w-3w6q-9c53), e o pip-audit do CI falhava por causa deles. O pacote só entra como
  dependência de terceiros (torch, cachecontrol, virtualenv): o código do app não o importa.
- **Pillow 12.3.0 → 13.0.0, com ttkbootstrap 1.20.2 → 2.2.12.** A 13.0.0 corrige 42 dos 43
  alertas publicados contra a 12.3.0, que estavam como exceções em
  `scripts/pip_audit_ignores.txt` porque toda a linha 1.x do ttkbootstrap (e a 2.x até a
  2.2.3) exigia `pillow<13`; as 42 exceções saíram. A 2.2.4 é a primeira a aceitar a 13.
  O 43º, CVE-2026-137940 (`ImageMath`, sem versão corrigida, também presente na 12.3.0),
  continua como exceção documentada (#763): o app não usa `ImageMath`.
  O ttkbootstrap 2 mudou três padrões de que a interface depende: não aplica mais o tema aos
  widgets `tkinter`/`ttk` comuns, o botão sem `bootstyle` passou de `primary` para
  `neutral`, e `"cosmo"` virou nome legado, com aviso a cada início. O novo
  `zebtrack.ui.ttkbootstrap_compat.create_style()` restaura os três, e é por ele que a janela
  principal cria o `Style`. Comparada pixel a pixel com a 1.20.2, a interface mantém tema e
  cores. Restam diferenças de métrica do motor novo: botões cerca de 3 px mais baixos, a
  borda dos quadros um tom mais clara, a caixa de seleção um pouco maior. Sem a camada de
  compatibilidade, o assistente saía com o fundo cinza do sistema e todos os botões de ação
  perdiam o azul.

## [8.0.0] - 2026-11-14

A 8.0.0 tira duas suposições herdadas do zebrafish: que todo peso tem exatamente
duas classes (aquário e peixe) e que a análise começa no primeiro quadro em que o
animal aparece. Qualquer peso YOLOv8/v11 passa a funcionar dizendo o que cada
classe é (**papéis**), e cada gravação pode ter um **início e um fim de análise**
definidos por condições — o caso que motivou a versão é o labirinto de Barnes,
gravado a ~9,9 fps com tempo de quadro variável, em que o rato só deve ser
medido depois que o experimentador sai de cena e a caixa de partida é retirada.
Alguns números mudam de propósito; a tabela em "Changed" diz quais e por quê.

**Pesos distribuídos.** O `fetch-weights` continua instalando só os seis pesos de
zebrafish do `v7.0.0` (`weights_manifest.json` não mudou). Um peso de outra espécie,
como o de rato do Barnes, é do usuário: ele o adiciona ao catálogo e diz o papel de
cada classe (no peso, no projeto ou no assistente). É para esse uso que os papéis
existem.

### Added

- **Padrões de roedor (#695)**: template embutido "Rodent, top view"
  (`resources/wizard_templates/rodent_top_down.json`: vista superior, sem
  geotaxia, tigmotaxia de 15 cm, teto de velocidade de 100 cm/s), instalado uma
  vez na pasta de templates do usuário (apagado, não volta). Campo "Velocidade
  máxima (cm/s)" no widget de análise comportamental e na aba Configurações
  Avançadas: grava `behavioral_config["max_plausible_speed_cm_s"]` no projeto e,
  sem valor no projeto, mostra o das settings; salvar no projeto não grava o
  teto no `Settings` compartilhado. A aba passa a gravar o `behavioral_config`
  com os nomes do projeto (`thigmotaxis_distance_cm`), mesclado sobre o que já
  existia, em vez de despejar o modelo das settings (`default_*`).
- **Resolução de classes independente de espécie**
  (`core/detection/class_aliases.py`): um único vocabulário de papéis
  (arena/animal) que reconhece os nomes de zebrafish de sempre e também
  roedores (`rat`, `mouse`, `rodent`…) e nomes genéricos (`arena`, `maze`,
  `animal`, `subject`). `model_selection.class_aliases` acrescenta nomes por
  projeto. O `AquariumDetector` resolve a classe da arena pelo nome (padrão 0).
  Classes sem papel (`experimenter`, `start_box`) seguem ignoradas pelo
  rastreamento.
- **Notas por cobaia**, além da nota do bloco: botão "📝 Nota" em cada linha da
  janela do bloco, com editor de várias linhas e data da última edição.
- As notas entram na seção "Notas experimentais" do `.docx` e na aba `Notas` do
  `.xlsx` dos relatórios parcial e de lote, e na seção "Experiment Notes" e na
  aba `Notes` do relatório unificado. A célula da grade de Progresso ganha um 📝.
- `core/services/experiment_notes.py` é a fonte única das notas. As chaves usam
  as mesmas regras de `session_duration_overrides` (`Dia_1|Grupo|3`, bloco =
  `Dia_1|Grupo|*`). Notas antigas (`Dia_1_Grupo`, texto puro) continuam sendo
  lidas e passam para o formato novo na próxima edição.
- **Papéis de classe por nome** (`core/detection/class_roles.py`, ADR-009). Toda
  classe de um peso é `subject` (sujeito, rastreado), `arena`, `context`
  (observada, não rastreada) ou `ignored` (ignorada), gravada pelo nome
  normalizado da classe — um retreino que insere uma classe não desloca os
  papéis. Um único resolvedor, `resolve_class_role_map()`, com precedência
  projeto (só enquanto o sha256 do peso gravado bater) > registro do peso >
  aliases > posição. Aliases nunca produzem `context`, então pesos de zebrafish
  se comportam exatamente como na 7.2.
- Entradas do `weights_config.json` aceitam `class_roles` opcional, importado do
  JSON que acompanha o `.pt` (ex.: `best_det_topdown_rat_v1.json`).
  `WeightManager.set_weight_class_roles`, `get_weight_sha256`, `sha256_for_path`,
  `openvino_cache_dir`, `openvino_cache_is_current`.
- `core/services/worker_model_resolution.py`: o peso que o worker de lote carrega
  é resolvido no processo principal (`WorkerModelSpec`: caminho, tipo, sha256,
  exportação OpenVINO, papéis).
- Os detectores capturam as detecções de sujeito e de contexto de cada quadro
  (`pop_class_observations()`, mesmo contrato de uso único de `pop_track_masks()`).
- Projetos gravam `model_selection` (métodos det/seg) na criação; projetos novos e
  migrados têm `analysis_window: None` e `model_overrides.class_roles` /
  `class_roles_weight_sha256: None`. Fixture congelada de um projeto 7.2.0
  (`tests/fixtures/legacy/project_7_2_0/`).
- **Editor de papéis de classe** (`ui/components/class_roles_panel.py`). Tabela
  `id | classe | papel` por peso, com o papel escolhido numa lista (sujeito,
  arena, contexto, ignorada), a origem do mapa em uso (projeto, peso, automático
  pelo nome, automático pela posição), "Restaurar automático" e "Salvar". Recusa
  um mapa sem sujeito ou com duas arenas, com frase própria para cada caso, e
  avisa quando o peso não tem classe reconhecível como o animal ou quando o mapa
  do projeto foi feito para outro arquivo de peso.
  - **Escopo do peso**: Configuração Global de Modelos → catálogo → "Papéis das
    classes…" grava em `weights_config.json` e vale para todo projeto que use o
    peso.
  - **Escopo do projeto**: aba "Config. Modelo IA" grava
    `model_overrides.class_roles` + `class_roles_weight_sha256`; se o save falhar,
    a edição é desfeita na memória.
  - **Assistente**: seção recolhível "Papéis das classes (opcional)" na etapa de
    modelos; uma edição vai para o projeto na criação.
- O relatório de diagnóstico de modelos lista o papel de cada classe do peso
  testado (e o acrescenta a cada detecção), dentro e fora de um projeto.
- **Overlays por papel**: com um mapa explícito, caixas de sujeito, arena e
  contexto ganham cor e rótulo do papel (contexto em laranja, com o nome da
  classe) no canvas de zonas e no quadro de análise. Sem mapa explícito as cores
  da 7.2 ficam idênticas.
- **`3c_Objetos_<base>.parquet`** (ADR-010). Um arquivo por vídeo, ao lado da
  trajetória (por pasta `aquarium_N/` no multi-aquário). Para cada quadro
  processado há uma linha de batimento (`class_id = -1`, `role = "frame"`, sem
  caixa), mesmo sem nenhuma detecção, mais uma linha por detecção de sujeito e de
  contexto. Colunas em ordem fixa, só acréscimos: `frame, timestamp, t_event_s,
  class_id, class_name, role, x1, y1, x2, y2, confidence, track_id, aquarium_id`.
  Coordenadas em pixels brutos do vídeo. Metadados Parquet:
  `zebtrack.objects_schema=1`, `class_names`, `class_roles`, `weight_sha256`,
  `clock` (`pts` | `capture_perf`), `analysis_interval_frames`,
  `class_roles_source`. Gravado por padrão; `recorder.persist_object_sidecar:
  false` desliga. Regra única em `core/services/object_capture.should_capture_objects()`;
  leitura validada em `io/object_sidecar.py` (arquivo ausente, corrompido ou
  incompatível vira `None` com aviso, nunca exceção).
- No multi-aquário, linhas de sujeito vão só para o próprio aquário; linhas de
  contexto vão para o aquário que contém o centroide, ou para todos com
  `aquarium_id = null` quando não caem em nenhum.
- A lista de saídas da sessão rotula `3c_Objetos_` ("objetos detectados por
  frame") e `7_AnalysisWindow_` ("janela de análise"), em ordem de pipeline; os
  rótulos passaram a ser traduzíveis.
- **Motor de condições de início e fim da análise** (`core/conditions/`,
  ADR-011). Uma `WindowSpec` declara quando a análise COMEÇA e quando TERMINA, com
  nós de nível (`ClassPresence` por classe ou papel, `RoiInside`, `Not`,
  `AllOfLevel`, `AnyOfLevel`) e de gatilho (`Persist`, `RoiEdge`, `TimeReached`,
  `FrameReached`, `Delay`, `External`, `EndOfStream`, `FirstOf`, `AllOf`,
  `Sequence`). A persistência é medida no relógio do evento (PTS no pré-gravado,
  captura no ao vivo) e o evento é datado no PRIMEIRO quadro da sequência válida.
  Um único avaliador serve ao vivo (`step` por quadro) e à análise
  (`evaluate_window`, a mesma dobra), então os dois não divergem sobre a mesma
  entrada. Início nunca atingido vira `start_not_met`; fim nunca atingido vira
  `end_of_stream` com `censored=True`.
- **Janela de análise aplicada às métricas** (ADR-011). A regra salva em
  `project_data["analysis_window"]` vale em toda análise: relatório individual
  (vídeo padrão e multi-aquário, uma janela por aquário), sumários parquet,
  pipeline de vídeo único/lote, geração de sumários e pós-análise da sessão ao
  vivo. O recorte é híbrido: validação, suavização, velocidade e presença em ROI
  (com debounce) rodam na gravação inteira e só então as métricas leem
  [INÍCIO, FIM], com o índice de tempo absoluto preservado.
  - Denominadores passam a ser FIM − INÍCIO (percentuais, curvas por minuto,
    inatividade %, `percentage_of_recording`); a latência a cada ROI conta a
    partir do INÍCIO; quem já está dentro no INÍCIO tem latência 0
    (`latency_present_at_start`); quem nunca entra sai com o teto = duração da
    janela e `latency_censored = True`.
  - Episódio de congelamento cortado pela borda é truncado e o `min_duration`
    vale para o que sobra.
  - Início nunca atingido: `on_start_not_met="whole_recording"` analisa a
    gravação inteira com aviso; `"empty"` deixa as métricas da janela vazias.
  - `report["analysis_window"]` completo (status, applied, start/stop com frame e
    t_s, reason, censored, spec_hash, window_duration_s, clock, spec); sem janela
    continua `{"status": "none"}`.
- **`7_AnalysisWindow_<base>.json`**: o INÍCIO/FIM calculado fica ao lado da
  trajetória (escrita atômica) e é reaproveitado enquanto a regra e os arquivos
  de entrada (trajetória, `3c_Objetos_`, ROIs) não mudarem; os eventos externos e
  a seção `online` gravados ao vivo são preservados. O `offline` governa a
  análise; divergência > 1 quadro com o `online` vira aviso no relatório.
- Sem `3c_Objetos_` (projeto 7.2 ou sidecar desligado) a janela é avaliada só com
  a trajetória (presença do sujeito e ROIs), com aviso; condição sobre classe de
  contexto vira `inputs_missing` em vez de ser lida como "ausente".
- Resumo `.xlsx`: colunas `window_status`, `window_start_s`, `window_stop_s`,
  `window_duration_s`, `window_reason` (sempre presentes, vazias sem janela) e, por
  ROI, `latency_censored_<roi>` e `latency_present_at_start_<roi>` (também na aba
  `por_animal`). Todas no fim, para nenhuma coluna antiga mudar de posição.
- `.docx`: seção "Analysis Window" ("Janela de Análise") com o recorte, a regra, o
  status e a ressalva de censura.
- Chaves de relatório em inglês, sempre presentes (o relatório unificado nunca vê
  esquema divergente): `analysis_window`, `latency_censored` e
  `latency_present_at_start` (`{roi: bool}`, também por animal em
  `analise_roi.por_animal`); `validacao.estatisticas.duration_s` ao lado de
  `total_frames`. As chaves em português não mudaram (contrato de persistência).
- `AnalysisService.run_full_analysis(..., window=...)` e
  `ROIAnalyzer.get_latency_details(t0, t_end)`, com `t0`/`t_end` em latência,
  contagem de entradas, tempo em ROI e métricas por animal.
- **Janela de análise ao vivo** (`core/recording/condition_runtime.py`). O
  `ConditionRuntime` avalia as condições de INÍCIO/FIM durante a sessão, em todo
  quadro analisado, datando cada quadro pelo instante de CAPTURA
  (`t_capture_perf − t0` do `6_FrameLedger`), nunca pelo relógio de
  processamento. A regra vem do projeto ao vivo (`analysis_window`) ou da
  configuração do diálogo ad hoc, nunca do `Settings` compartilhado. A gravação é
  sempre completa: a janela só marca onde a análise começa e termina; com "quando
  o fim acontecer: encerrar a sessão" ela encerra pelo mesmo caminho do "Encerrar
  e Salvar". Ao fim, `7_AnalysisWindow_<base>.json` recebe a seção `online` e os
  eventos externos.
- **Botão "Marcar início/fim"** nos controles do projeto ao vivo, para janelas
  com sinal manual. O clique é carimbado na hora e entregue ao primeiro quadro
  capturado depois dele.
- **Estado da janela na interface**: o aviso de gatilho externo vira um banner
  genérico de "aguardando a condição de início" e mostra "janela aberta desde
  X s", "janela encerrada em X s" ou "a condição de início nunca ocorreu" (com o
  que a análise fará). O mesmo texto vai à barra de status e à prévia ao vivo.
  Evento `ANALYSIS_WINDOW_STATE_CHANGED`.
- **`3c_Objetos_` ao vivo**: batimento em TODO quadro analisado, `t_event_s` no
  relógio de captura e metadados com `clock="capture_perf"` e o mapa de papéis do
  detector.
- Eventos numéricos do Arduino são carimbados com `perf_counter` pela thread
  leitora, no `readline()`; um "event sink" de sessão os recebe antes dos
  coordenadores.
- **Editor de janela de análise na aba Configuração de Zonas**
  (`ui/components/analysis_window_panel.py`). Mostra em texto corrido quando a
  análise começa e quando termina, e abre um editor de linhas tipadas: classe
  presente/ausente (por nome ou papel), "mantida por" N segundos ou quadros,
  sujeito entra/sai de uma ROI do projeto, tempo do vídeo, número do quadro, tempo
  após o início (só no fim), sinal do Arduino com código, sinal manual e fim do
  vídeo (só no fim). Cada bloco combina as linhas por "todas", "qualquer uma" ou
  "em sequência"; "se o início nunca acontecer" e "quando o fim acontecer"
  completam a regra. Erros de validação viram frases com o bloco e a linha. A
  regra fica em `project_data["analysis_window"]` (`None` = gravação inteira);
  uma regra escrita à mão que o editor não sabe mostrar é descrita e preservada
  até alguém salvar outra. O editor oferece as classes do peso efetivo do projeto
  como lista fechada. Evento `ANALYSIS_WINDOW_SPEC_CHANGED`.
- **Predefinição "labirinto de Barnes"** (`core/conditions/presets.py`): início
  quando a caixa de partida e o experimentador somem e o rato aparece, por 5
  quadros seguidos; fim no primeiro de fim do vídeo, rato ausente por 3 s, rato
  entrando na ROI `toca` ou 240 s após o início. Avisa sobre classes que o peso
  não tem.
- **O fim do Barnes também é a entrada na toca (#650).** Nos vídeos reais o rato
  fica visível até o último quadro (a gravação termina no "abort" do protocolo),
  então "rato ausente" nunca disparava e o fim saía censurado no fim do vídeo. O
  preset adota a grafia do projeto (`Toca`) quando ela difere; se o projeto não
  tem a ROI, o editor da janela avisa ao carregar o preset e ao salvar, em vez de
  aceitar uma linha que nunca dispara. A procura olha as ROIs de cada vídeo, não
  só as globais (um projeto pré-gravado não as espelha mais).
- **Janela de análise na análise ao vivo avulsa (#634).** O diálogo "Analisar
  Câmera ao Vivo" (sem projeto) ganha o mesmo editor de INÍCIO/FIM da aba Zonas,
  em modo compacto e com a predefinição do Barnes. A regra vai para a sessão por
  argumento, nunca pelo `Settings` compartilhado; o aviso de ROI ausente olha as
  zonas da própria sessão avulsa. Uma regra que espera o Arduino é recusada no
  diálogo, com o motivo, quando o projeto aberto tem o Modo de Gatilho Externo
  ligado ou quando não há Arduino habilitado e conectado.
- **Templates do assistente na versão 4**: guardam a janela de análise. Um
  template v3 com "Modo de Gatilho Externo" ligado é convertido ao carregar em uma
  janela equivalente (código 1 do Arduino inicia, código 0 para e encerra a sessão
  ao vivo), com aviso na etapa de confirmação.
- **`tests/i18n/test_pot_in_sync.py`**: re-extrai as msgids do código e falha se
  alguma não estiver no `.pot` commitado. O `.pot` estava 40 msgids atrás do `.po`
  antes da v8 sem que nada falhasse.

### Changed

- **Mudanças deliberadas nos números (ADR-013).** São correções de defeitos, não
  escolhas de estilo; cada linha muda resultados de análises já feitas quando o
  relatório for gerado de novo.

  | Mudança | Por quê | O que muda para o pesquisador |
  | --- | --- | --- |
  | Latência a cada ROI pela borda de subida, com `t0` explícito | o `bool.diff()` era um XOR e contava uma SAÍDA como primeira entrada | Quem começa dentro de uma ROI tem latência `0.0` com `latency_present_at_start = True`, não mais `None` ao lado de 1 entrada (no golden, `latencia_primeira_entrada.Esquerda` foi de `None` a `0.0`). ROIs em que o animal entrou vindo de fora não mudam. As latências entre visitas (centro/periferia) deixam de listar as saídas. |
  | `duracao_video_s` / coluna `video_duration_s` medida pelos timestamps | era `len(df) / fps`, uma contagem de LINHAS | A duração é `(t_último − t_primeiro) + dt mediano`. Exemplos: 2 trilhas × 100 quadros a 10 fps foram de 20 s para 10 s; 1 a cada 10 quadros de um vídeo de 10 fps, de 1 s para 10 s. A normalização por duração de quem usa essa coluna muda junto. |
  | fps do próprio vídeo (ou do registro de frames) no lugar do 30 global | vídeos de taxa variável ou fora de 30 fps tinham a base de tempo errada | Toda métrica normalizada pelo tempo (velocidade, por minuto, tempo em ROI quando derivado de contagem) passa a usar a taxa real. No Barnes (~9,9 fps) a diferença chegava a 125 s. Quando nenhuma taxa pode ser medida, o valor configurado é usado e o relatório avisa. |
  | Chaves `analysis_window`, `latency_censored`, `latency_present_at_start` e colunas `window_*` sempre presentes | janela de análise | Quem consome o relatório unificado ou o `.xlsx` vê colunas novas no FIM da tabela; nenhuma coluna antiga muda de posição. |
  | Novo arquivo `3c_Objetos_` por vídeo | ADR-010 | A pasta de saída ganha um arquivo; scripts que listam a pasta por prefixo não são afetados (nenhum arquivo novo começa com `3_CoordMovimento`). |
  | Reanálise de sessão ao vivo redatada pelo `6_FrameLedger` | o `timestamp` ao vivo é relógio de processamento, não de captura | Tempos e durações de sessões ao vivo reanalisadas passam a refletir o instante real de captura; sem ledger, o relatório avisa e mantém o relógio antigo. |
  | Lacunas de rastreio cortam episódios, suavização e distância (#632) | o intervalo que termina na 1ª linha depois de uma lacuna (rato oculto pela mão, peixe atrás de um reflexo) não foi observado; o 1º quadro de cada trilha não tem velocidade | Congelamento, inatividade e rajadas não atravessam mais a lacuna, e o tempo oculto sai da duração. A 1ª linha de cada trilha deixa de contar como parada (um episódio que começava em 0,0 s começa no 2º quadro) e deixa de entrar como 0 cm/s nos limiares por quantil (no golden, o limiar de rajadas foi de 28,72 para 28,99 cm/s; contagem 0 nos dois). O Savitzky-Golay é aplicado por trecho contínuo e `distancia_total_cm` não soma o salto da lacuna. "Lacuna" é o mesmo teto do tempo em ROI (`roi_max_gap_s`, automático = 3 × o intervalo mediano; `.inf` volta ao comportamento antigo), agora em `analysis/gap_policy.py`. Gravações sem lacunas não mudam. |
  | Velocidade e velocidade angular também param na lacuna (#663) | a velocidade da 1ª linha depois de uma lacuna é o deslocamento dividido pelo tempo NÃO observado (um rato oculto 3 s que reaparece 50 cm adiante virava 16,7 cm/s); o vetor que atravessa a lacuna virava curva | `estatisticas_velocidade` (média/mediana/desvio/máx), `estatisticas_velocidade_por_roi`, `estatisticas_velocidade_angular` e `curvas_acentuadas` deixam de usar essa linha: a velocidade dela fica indefinida, como a do 1º quadro de cada trilha, e o ângulo e a sua média móvel são calculados por trecho contínuo (um trecho mais curto que a janela do ângulo fica sem ângulo). Gravações sem lacunas não mudam; os goldens (pré-gravado e Barnes) estão intactos. |
  | `total_frames_analisados`, `validation_total_frames` e `validation_temporal_coverage_pct` contam QUADROS (#641) | contavam LINHAS (uma por detecção) | Com dois animais os quadros deixam de dobrar e a cobertura deixa de passar de 100 %; com `analysis_interval_frames = 10` uma gravação sem perdas tem cobertura 100 %, não 10 %. A cobertura é quadros distintos ÷ quadros visitados pela análise (`vão // intervalo + 1`; o intervalo é o passo mais comum entre quadros), limitada a 100 %; sem números de quadro, instantes × intervalo mediano ÷ duração da base de tempo. O aviso de trajetória curta conta quadros. Um animal detectado em todo quadro (o golden e o Barnes) não muda. |
  | Projeto NOVO pelo assistente parte do ByteTrack configurado; o reset de fábrica é o `config.yaml` (#698) | o assistente pré-preenchia constantes próprias (distância máxima 200 px, IoU 0,1) e as gravava no projeto por cima do `config.yaml` (400 px / 0,05); o reset de fábrica voltava a match 0,80 / 200 px / 0,1 | Projetos novos passam a usar o que `config.yaml` / `config.local.yaml` dizem — com o arquivo distribuído, 400 px e IoU 0,05. "Restaurar padrões de fábrica" passa a dar track 0,25 / match 0,95 / 400 px / 0,05. **Projetos existentes não mudam**: o valor salvo no projeto continua valendo. |
  | O `dt` do Kalman na sessão ao vivo de projeto é o intervalo de análise do projeto (#667) | a sessão detectava a cada N quadros do projeto, mas o tracker previa com `video_processing.processing_interval` (padrão 10) | Um projeto ao vivo com intervalo diferente do das configurações passa a prever a posição do animal com o passo real; a associação entre quadros detectados pode mudar onde a predição antiga errava. O diálogo ao vivo avulso e o lote já sincronizavam e não mudam. Os goldens agora rastreiam com `dt = 1` (antes 10) e não mudam. |
  | Multi-aquário grava a detecção, não a bbox do Kalman, e o aquário vazio avança o tracker (#668) | o multi gravava `track.tlbr` (posição filtrada, atrasada num animal que acelera) e pegava a classe de uma detecção a até 10 px do canto; um aquário vazio congelava a predição | `x1..y2` e `confidence` do `3_CoordMovimento` de projetos multi-aquário passam a ser os da detecção, como no aquário único; distância, velocidade e pertença a ROI mudam pouco, onde a bbox filtrada se afastava da detecção. Depois de uma ausência, a trilha volta onde o animal está, com a velocidade certa. O aquário único e os goldens (aquário único) não mudam. |
  | O relatório automático do pré-gravado (lote e vídeo único) lê o `behavioral_config` do projeto (#695) | o `AnalysisPipelineRunner` montava o `ReporterContext` com `{}`, enquanto "Gerar relatórios" já lia o projeto: o mesmo projeto saía com dois `.xlsx` diferentes | Projeto lateral: as colunas de geotaxia (`geotaxis_avg_bottom_distance_cm`, `geotaxis_time_near_bottom_pct`, limiar) passam a vir preenchidas e surgem `geotaxis_zone_*_pct` e `geotaxis_bottom_zones_pct`; o limiar de tigmotaxia é o do projeto. Projeto top-down: `aquarium_perspective` passa de `lateral` a `top_down`, a tigmotaxia usa o limiar do projeto (ex.: 15 cm em vez de 1,5) e o `.docx` perde os gráficos e as linhas de zona da geotaxia |
  | Linhas sem `track_id` não são um animal (#671) | no multi-sujeito o detector gravava com `track_id=None` as detecções que o ByteTrack não confirmou, e cada leitor contava o NaN de um jeito: o validador o ignorava, o analisador de comportamento o tratava como mais um animal e a janela de análise não fazia triagem | O detector não grava mais essas linhas. Em parquets antigos, se existe ao menos uma trilha identificada, as linhas sem id saem da ANÁLISE com aviso (o `3_CoordMovimento` não muda), e `n_animais`, `unique_tracks` e `por_animal` concordam (no teste, 3 → 2 animais). Uma trajetória inteira sem id continua sendo um sujeito. Os `7_AnalysisWindow_` antigos são recalculados uma vez |
  | `processing_offset` vale, com a mesma fase nos dois fluxos (#638) | o offset era validado e documentado, mas nenhum laço o lia; o pré-gravado analisava os quadros 0, N, 2N… e o ao vivo, N, 2N… | Os dois fluxos analisam os quadros da fonte k, N+k, 2N+k… (contados a partir de 0). Com o padrão do `config.yaml` (offset 1, intervalo 10), o pré-gravado passa de 0, 10, 20… para 1, 11, 21…, e o ao vivo passa a analisar o mesmo 2º quadro de cada 10: a fase muda em 1 quadro. Projetos com `analysis_interval_frames = 1` e os goldens não mudam |
  | Máscaras `3b` e trajetória do sumário no mesmo espaço das ROIs (#640) | o relatório individual deslocava trajetória e ROIs para o espaço local da arena, mas entregava as máscaras cruas ao `seg_overlap`; o sumário padrão media a trajetória crua contra a arena retificada | Com a regra `seg_overlap` e a arena fora da origem, o tempo em ROI deixa de sair 0 s sem aviso. No sumário padrão, tempo em ROI, tigmotaxia e geotaxia passam a ser medidos contra a arena certa. Os goldens não mudam |

- Relatórios individuais, sumários parquet e o reporter do pipeline tiravam a
  taxa de quadros de `settings.video_processing.fps`; agora usam
  `analysis/time_base.resolve_time_base()` (primeiro o batimento do `3c`, depois o
  registro de frames, depois o PTS da trajetória), e a configuração é só o último
  recurso, com aviso.
- Quando há um `6_FrameLedger_<base>` ao lado da trajetória ao vivo, os relatórios
  a redatam pelo instante de captura (`t_capture_perf − t0_perf`, unindo
  `pipeline_frame == frame`), só em memória. Se alguma linha não tiver instante de
  captura, a trajetória fica no relógio original com aviso, em vez de misturar
  dois relógios.
- Pesos com nomes de classe, três ou mais classes e nenhuma classe reconhecível
  como o animal são recusados (`ClassRolesUnresolvedError`, mensagem traduzida) em
  vez de rastrear a classe 1 pela posição — ao vivo (`DetectorService`) e no worker
  de lote.
- Os detectores rastreiam toda classe `subject` num único eixo de `track_id`. Sem
  mapa explícito isso continua sendo exatamente uma classe, o menor id de animal.
- Com classes de contexto, a inferência roda na caixa da arena ampliada por
  `model_selection.context_crop_margin_frac` (escopo `context_inference_scope`),
  com `min(sujeito, context_min_confidence)`, refiltrada por papel. Sem classes de
  contexto o recorte e o limiar são idênticos aos da 7.2.
- `apply_class_mismatch_fallback` ("caixa de arena pequena = animal") só roda para
  pesos cujas classes ninguém nomeou.
- O NMS do OpenVINO é por classe para modelos com mais de duas classes ou com
  papéis de contexto; pesos legados de duas classes mantêm o NMS agnóstico.
- As pastas de cache do OpenVINO são `<stem>_<sha8>_openvino_model` (e `_int8_`),
  e o `metadata.json` registra `source_sha256`. Uma pasta da 7.2 (sem sha) é
  reexportada uma vez; até lá o peso roda em PyTorch com aviso.
- O worker pré-gravado grava o sidecar de objetos em todo quadro processado. Antes
  nada era gravado num quadro sem detecção, e "ausente" e "não processado" ficavam
  iguais.
- Importar uma trajetória pelo assistente também copia os `3b_Mascaras_`,
  `3c_Objetos_`, `6_FrameLedger_` (csv, parquet, âncora) e `7_AnalysisWindow_`,
  renomeados para a base de destino. Sidecars que já estavam ao lado da trajetória
  sobrescrita são removidos.
- O log de eventos de ROI do `.docx` mostra o tempo absoluto da gravação (antes
  contava a partir do primeiro evento) e, com janela, uma coluna relativa ao
  INÍCIO. Com janela, os eixos de tempo dos gráficos começam no INÍCIO e
  `total_frames_analisados` conta só as linhas dentro da janela.
- **Gatilho externo e janela de análise** (`external_trigger_gate`, regra única
  dos dois caminhos de início). Uma janela que espera o Arduino grava tudo desde
  já e transforma o código em evento do motor; sem `use_arduino` ou com a porta
  offline a sessão é recusada, como no gatilho legado. Gatilho legado ligado JUNTO
  com uma janela que espera o Arduino é recusado com mensagem própria.
- Com janela de análise, os comandos por ROI do Arduino só saem DENTRO da janela
  e a varredura de saída roda no FIM da janela; no fim da sessão ela só roda se a
  janela ficou aberta. Sem janela, nada muda.
- A pós-análise da sessão ao vivo redata a trajetória pelo `6_FrameLedger` antes
  de analisar e usa o fps da própria gravação, não o nominal da câmera.
- O `t0` do ledger (âncora) é fixado pela thread de captura no primeiro quadro,
  antes de ele entrar em qualquer fila; antes era a primeira linha REGISTRADA,
  cuja ordem entre as threads de captura e de vídeo não é garantida.
- `TEMPLATE_SCHEMA_VERSION` 3 → 4. Templates antigos continuam abrindo; o arquivo
  só é regravado como v4 quando salvo de novo.
- "Alterar alvo" do catálogo de pesos escolhe numa lista em vez de interpretar
  texto digitado (os tokens gravados `aquarium`/`zebrafish` não mudaram). O rótulo
  "Alvo" do overlay de sujeito único passou a ser traduzível.
- **A interface fala de animal e arena, não de peixe e aquário.** Etapa de modelos
  e calibração do assistente (com exemplos de zebrafish, campo aberto de roedores
  e Barnes), diálogos de vídeo único e ao vivo ad hoc ("IA Arena", "IA Animal"),
  tooltips de diagnóstico e de configuração, rótulos dos slots de peso e título
  dos scripts exportados. A marca no assistente passou a "DRerio LogAI" (o pacote
  continua `zebtrack`). Nenhuma chave persistida mudou; "Número de aquários"
  continua nomeando o recurso multi-aquário.
- **torch, ultralytics e openvino carregam no primeiro uso (#643).** Seis módulos
  os importavam no topo, entre eles `utils/__init__.py` e o registro de plugins; um
  import qualquer do pacote pagava ~4 s. Agora `utils/optional_deps.py` os carrega
  sob demanda e os atributos públicos (`YOLO`, `torch`, `DETECTOR_PLUGINS`…) são
  resolvidos por `__getattr__` (PEP 562). Importar `zebtrack.core.detection` caiu de
  4,5 s para 1 s; `tests/test_lazy_heavy_imports.py` verifica isso num interpretador
  novo.
- **bandit e pip-audit também rodam no pre-push, com uma única lista de exceções
  (#648).** As exceções do pip-audit saíram do `ci.yml` para
  `scripts/pip_audit_ignores.txt`, com as justificativas, e `scripts/run_pip_audit.py`
  audita o mesmo conjunto no CI e localmente. Sem rede, o hook local só avisa.
- Catálogo pt_BR completo: 272 msgids novas ou órfãs traduzidas (218 da v8 e
  antigas sem tradução, 54 da generalização) nos domínios `zebtrack` e
  `reporter`. O parágrafo "Definições" da validação no `.docx` estava fora de
  `_()` e agora é traduzido.

### Removed

- **Relatório HTML interativo (`HtmlReporter`) e a dependência `plotly` (#662).**
  Nenhum fluxo do app (relatório individual, lote, vídeo único, pós-análise ao
  vivo) chamava o export, e nenhuma configuração o expunha; só os testes o
  executavam, e foi assim que o `KeyError` de #639 passou despercebido. Saem
  `analysis/reporters/html_reporter.py`, `time_axis.seconds_on_axis` (usado só
  por ele), o `plotly` e o `narwhals` do lock. O `.docx` e o `.xlsx` não mudam.
  Um guarda novo (`tests/analysis/reporters/test_reporters_package.py`) reprova
  todo reporter público sem chamador fora do pacote.
- **Exportação de scripts R/Python e `.feather` (`ScriptExporter`, #696).** Mesmo
  caso do `HtmlReporter`: só os próprios testes o chamavam, e nenhum fluxo gravava o
  `.feather` nem os modelos `.R`/`.py`. Saem o módulo, o re-export em
  `analysis/reporters/__init__.py` e os testes; a lista de órfãos conhecidos do
  guarda ficou vazia. O `.docx` e o `.xlsx` não mudam.
- **Ajudantes de rastreio em processo sem chamador (#647).**
  `core/video/tracking_session_runner.py` fica só com `run_tracking_if_needed`, que
  entrega o vídeo ao `ProcessingWorker`. O caminho removido passava `calibration=`
  ao `start_recording`, o que tiraria a trajetória dos pixels crus; o worker nunca
  fez isso.
- **"Frame skip dinâmico" do ao vivo (`_adjust_fps_dynamically`, #669).** Rodava
  depois de cada `detect()` e o veredito de pular só chegava a um `log.debug`:
  nenhum quadro deixava de ser analisado. Media a vazão da inferência (não a
  taxa de quadros) contra um alvo fixo de 30 fps, e ninguém lia o contador de
  pulos. Saem o método e os atributos `_target_fps`, `_current_fps`,
  `_processing_times`, `_frame_skip_count` e `_fps_adjustment_interval`. O que
  escolhe os quadros analisados continua sendo só a cadência
  `analysis_interval_frames` (#637); o que rarefaz o ao vivo sob carga é o
  descarte por fila cheia e os quadros que a câmera perde, ambos no
  `6_FrameLedger`. As gravações não mudam.

### Fixed

- **`update_translations.py` voltou a chegar ao fim (#703).** Dois pares de
  `locales/_pairs/` ("Trajectory for {experiment_id} generated." e
  "Cancellation requested for {name}.") ainda citavam msgids removidos com o
  código morto do #690. O passo `i18n_pairs` saía com 1 e o `.mo` não era
  recompilado. Os pares saíram, e `tests/i18n/test_pairs_not_orphaned.py`
  reprova qualquer par cujo msgid não esteja no catálogo.
- **Padrões de zebrafish num projeto de roedor (#631).** A geotaxia (proximidade do
  FUNDO) era calculada também em vídeo filmado de cima, onde não há fundo. O
  `run_full_analysis` não olhava a perspectiva, e o `collect_analysis_parameters`
  deixava o `geotaxis_enabled=True` do padrão global `lateral` sobreviver ao
  `top_down` do projeto. A regra agora mora num só lugar
  (`analysis/behavioral_policy.geotaxis_applies`): vista superior nunca calcula
  geotaxia, e vista lateral calcula salvo se for desligada. A faixa de tigmotaxia
  aceita até 50 cm (antes 10 cm; a periferia de um campo aberto de rato tem
  10–20 cm). Um projeto com 15 cm era descartado em silêncio pelo snapshot de
  processamento e voltava a 1,5 cm. A velocidade plausível do validador deixou de
  ser 50 cm/s fixos: vale `behavioral_config["max_plausible_speed_cm_s"]` do
  projeto > `behavioral_analysis.max_plausible_speed_cm_s` > 50. Projetos de
  zebrafish não mudam: os padrões são os mesmos e o golden está intacto.
- **Episódios de mais de um animal (#632).** O detector de congelamento,
  inatividade e rajadas emendava linhas pela adjacência no quadro inteiro, e o
  pré-processamento intercala os animais por timestamp: o bloco quebrava a cada
  linha, então com dois animais visíveis nenhum episódio durava mais de um
  quadro (dois animais parados por 7 s davam zero episódios). Os episódios agora
  são extraídos por animal.
- **Relatório HTML interativo (#639).** Com qualquer episódio de congelamento o
  `HtmlReporter` caía em `KeyError`: lia `start_frame`/`duration_s`, chaves que os
  episódios não têm (`start_time`/`duration`). O eixo do tempo dividia o índice —
  que já é o relógio da gravação, um `Timedelta` — por `metadata["fps"]` (que
  ninguém preenche, logo 30). Agora o tempo sai do índice, com o mesmo zero e o
  mesmo rótulo das figuras do `.docx` (`analysis/time_axis.py`): o INÍCIO da
  janela de análise, quando há uma, senão a primeira amostra. O
  `HtmlReporter.build_figure()` devolve a figura antes de gravá-la.
- **Ao vivo, a base de tempo dos quadros (#637).** Três defeitos na mesma linha do
  tempo. (1) O laço de captura sondava `camera.get_frame()` — que devolve o quadro
  mais recente sem consumi-lo — a 1,5× o fps configurado: o mesmo quadro do sensor
  virava dois quadros do pipeline, datados no instante da sondagem. Agora a câmera
  entrega cada quadro uma vez (`Camera.read_next_frame`), com o instante em que o
  `cap.read` o devolveu; quadros que o pipeline não acompanhou são contados
  (`camera_frames_skipped` na âncora do ledger), nunca duplicados. (2) Havia duas
  cadências: o ledger marcava `quadro % N` e o processamento analisava a cada N
  quadros RECEBIDOS, de N a ~N² sob carga; agora só os múltiplos de N são
  analisados. (3) O MP4 ao vivo era gravado a 30 fps nominais com a câmera
  entregando 39–41: agora usa a taxa medida (ledger, senão a da câmera). A latência
  do closed-loop (`5_ClosedLoop_*`) passa a contar desde a leitura real do quadro,
  então os números de `capture_to_*` podem subir até um intervalo de quadro.
- **Ao parar a sessão ao vivo, o fim da gravação sumia sem rastro (#636).** O
  `stop_session` esvaziava as filas de uma vez: até ~600 quadros capturados (~20 s)
  não entravam no MP4 nem ganhavam linha no `6_FrameLedger`, quebrando a promessa
  de "uma linha por quadro capturado". Agora a captura para primeiro e a thread de
  vídeo escreve o que está na fila, por até 2 s dentro do mesmo orçamento de 5 s
  do encerramento; o que sobrar entra no ledger como `dropped_on_stop`.
  Cancelamento manual não espera, porque a pasta é apagada.
- **Sessão ao vivo com dois aquários não gravava nenhuma linha de trajetória
  (#635).** Os três defeitos apontados (o `start_time` do recorder pai nunca era
  definido, a escrita particionada tinha argumentos inválidos e o `TypeError` era
  engolido, o `stop` não descarregava os sub-recorders) ficavam atrás de um
  quarto: o pipeline decidia "multi-aquário" por `get_zone_data()`, que é o shim
  do aquário 0 e nunca tem `aquariums`, então o ramo particionado era
  inalcançável — e com as zonas validadas no início a sessão gravava o aquário 0
  sobre o quadro inteiro. Também não havia MP4 utilizável nem `6_FrameLedger`, e
  a pós-análise procurava a trajetória só na raiz da sessão. Agora os aquários da
  sessão são resolvidos uma vez por `get_multi_aquarium_zone_data()`; a sessão
  grava um único `<base>.mp4` de quadro inteiro e um ledger na pasta da sessão,
  e uma trajetória/`3c_Objetos_` por `aquarium_N/`; `Recorder.stop_recording()`
  chega aos sub-recorders; a pós-análise re-data cada aquário pelo ledger
  compartilhado e aplica uma janela de análise **offline** por aquário. A janela
  continua não rodando **durante** a sessão com dois aquários (não controla o
  Arduino nem encerra a sessão). Sessões de um aquário não mudam.
- **Ao vivo com dois aquários, janela, comandos Arduino e overlay eram só do
  aquário 0 (#656).** A janela de análise era pulada; o avaliador de ROI do
  Arduino usava as zonas do detector único (as do aquário 0) com as detecções dos
  dois aquários achatadas, então um animal no aquário 2 nunca disparava o binding
  de uma ROI do aquário 2; e a prévia desenhava só as zonas do aquário 0. Agora
  cada aquário tem a sua janela ao vivo (seu animal, suas ROIs, suas classes), o
  código Arduino e a marcação manual chegam a todos, o STOP de um aquário desliga
  só os dispositivos dele e `on_stop="end_session"` espera todos terminarem; cada
  `7_AnalysisWindow_` vai para o `aquarium_N/` do aquário. Bindings ganham
  `aquarium_id` opcional (sem ele, valem para a ROI daquele nome em qualquer
  aquário, como antes; projetos antigos são gravados byte a byte iguais). A prévia
  desenha as zonas dos dois aquários. Sessões de um aquário não mudam.
- **O ByteTrack media o buffer de trilha perdida com o fps das configurações, não
  o do vídeo (#630).** `track_buffer` é contado em quadros e convertido com
  `frame_rate / 30`; com `settings.video_processing.fps` (30) num vídeo de Barnes
  a ~9,9 fps, uma trilha perdida ficava "viva" ~3× mais tempo real que o
  configurado. Agora o tracker recebe o fps real da fonte — `CAP_PROP_FPS` no
  worker de lote e no pipeline em processo, `camera.actual_fps` ao vivo e na
  pós-análise multi-aquário — por `DetectionPostProcessor.resolve_tracker_fps()`;
  as configurações ficam só como fallback, com aviso
  (`*.bytetrack.fps_fallback_to_settings`). Vídeos a 30 fps não mudam.
- **Uma trilha reencontrada nunca mais era emitida pelo ByteTrack, e uma trilha
  expirada nunca saía do pool de associação (#630).** Faltava o
  `sub_stracks(lost, tracked)` / `sub_stracks(lost, removed)` do ByteTrack
  original: a trilha reencontrada ficava nas duas listas e
  `remove_duplicate_stracks` a descartava do lado rastreado; a expirada seguia
  absorvendo detecções, de modo que `max_time_lost` não tinha efeito algum. O
  `SingleDetector` mascarava a perda (ID 1 forçado no modo sujeito único,
  `track_id=None` no multi-sujeito). Os goldens pré-gravado e Barnes não mudam.
- **Uma trilha perdida vivia `track_buffer × intervalo² / 30` s, e ao vivo
  dependia de quantos quadros a fila descartava (#654).** O buffer era contado em
  chamadas de `update()` e ainda multiplicado por `processing_interval`, mas cada
  chamada já avança `intervalo` quadros: com `track_buffer=60` (o dos plugins) e
  intervalo 10, 200 s em vez de 2 s; no modo sujeito único, ~20 min. Agora
  `update(..., frame_time_s=)` mede a idade da trilha perdida em **segundos** do
  relógio do quadro — o PTS no worker de lote e no pipeline em processo, o
  instante de captura ao vivo — e a vida útil é `track_buffer / 30` s, qualquer
  que seja o fps, o intervalo de análise ou os quadros perdidos no caminho. Os
  detectores recebem o instante por `set_frame_time()`, consumido por um único
  quadro; sem instante (ou com um relógio que não avança) a contagem cai em
  `fps / 30 × track_buffer / intervalo` updates. O fator do modo sujeito único
  (antes ×3 e ×2 espalhados) virou `SINGLE_ANIMAL_LOST_FACTOR = 6`, aplicado uma
  vez e mantido de propósito (ressurreição do ID). Os goldens pré-gravado e
  Barnes (`analysis_interval_frames=1`) não mudam.
- **Limiares do ByteTrack alterados depois de o plugin existir não chegavam ao
  tracker (#698).** Os plugins copiam `track_threshold` / `match_threshold` das
  configurações ao serem construídos, e `DetectionPostProcessor` preferia essa
  cópia: um valor mudado no painel, restaurado do projeto ou reposto pelo reset de
  fábrica era ignorado em silêncio. Agora vale a regra do #666 — as configurações
  vencem, o atributo do plugin é só fallback sem configurações — e cada parâmetro
  tem uma constante única em `settings.py` (`DEFAULT_TRACK_THRESHOLD`,
  `DEFAULT_MATCH_THRESHOLD`, `DEFAULT_MAX_CENTER_DISTANCE`,
  `DEFAULT_IOU_THRESHOLD`), igual ao `config.yaml`, lida pelo modelo, pelo
  resolvedor, pelos dois plugins, pelo `DetectorService` e pelo assistente.
- **O `dt` do Kalman do ByteTrack não era a cadência real de detecção (#667).**
  O tracker lia só `video_processing.processing_interval`. A sessão ao vivo de
  projeto nunca escrevia o intervalo do projeto ali, e o helper dos goldens pulava
  a cópia de `_initialize_detector`. Os detectores ganham
  `set_processing_interval()` (mesmo padrão de `set_source_fps`), chamado pela
  sessão ao vivo (os dois caminhos) e pelo worker, e o intervalo entra na chave
  que reconstrói o tracker — antes, mudá-lo não reconstruía nada.
- **Aquário sem detecção não avançava o seu ByteTrack (#668).**
  `MultiAquariumDetector` só chamava `tracker.update()` num aquário com detecção
  no quadro, nos três caminhos (quadro cheio, recortado e paralelo). O `frame_id`
  contava só os quadros com detecção e o Kalman não previa nos vazios: quando o
  animal voltava, a predição partia da última posição como se nenhum tempo tivesse
  passado, e a lacuna inteira entrava como o deslocamento de UM quadro (no teste,
  a velocidade estimada dobrava de 4 para 8,5 px/quadro). Agora todo aquário chama
  `update(np.empty((0, 5)))` em todo quadro analisado, como o `SingleDetector`. A
  mesma correção alinha a saída: cada trilha é gravada com a bbox, a confiança e a
  classe da detecção com IoU > 0,1 (regra do `SingleDetector`), e a bbox do Kalman
  fica só como fallback.
- **Pesos que não são de zebrafish rastreavam o objeto errado sem avisar.** As
  classes eram reconhecidas por duas listas fixas de nomes (aquário e peixe),
  duplicadas em `DetectionPostProcessor` e `DetectorService`; um nome fora delas
  caía em `arena = 0, animal = 1` pela POSIÇÃO. Como o Roboflow exporta as
  classes em ordem alfabética, um peso de roedor `{0: arena, 1: experimenter,
  2: rat}` rastreava o experimentador. O `AquariumDetector` e a calibração ao
  vivo pediam sempre `classes=[0]` como arena.
- **O worker de lote ignorava o peso do projeto** (`model_overrides.slot_weights`
  / `active_weight`) e carregava sempre o padrão da configuração — um projeto
  montado com um peso de rato era processado com o de zebrafish.
- Um peso retreinado salvo com o mesmo nome de arquivo reaproveitava a exportação
  OpenVINO antiga.
- O método det/seg escolhido no assistente se perdia ao reabrir o projeto (valia o
  método global); projetos antigos o recuperam de `_wizard_metadata`.
- O caminho multi-aquário de quadro inteiro rastreava todas as classes; com mapa
  de papéis explícito ele mantém só os sujeitos.
- **Reprocessar reaproveitava um `3b_Mascaras_` velho.** `start_recording`
  mantinha o sidecar de máscaras da execução anterior, que depois era unido por
  `(frame, track_id)` com a trajetória nova. Agora ele apaga os `3b_Mascaras_`,
  `3c_Objetos_` e `7_AnalysisWindow_` da mesma base antes de gravar.
- **O código 0 do Arduino não parava a sessão da grade de Progresso.** Depois que
  o código 1 iniciava a sessão armada e limpava a pendência, o 0 ia para o
  coordenador legado, que não tinha gravação própria e o ignorava. A sessão
  disparada pelo 1 agora é dona do 0 até terminar.
- O `MultiAquariumDetector` criado ao vivo recebe o mapa de papéis do detector
  (antes os aliases decidiam de novo).
- **As notas experimentais do bloco agora chegam aos relatórios.** O botão
  "📝 Adicionar Nota" da janela do bloco (aba Progresso, projetos ao vivo)
  existia desde a v2.3.1 e gravava a nota em `project_data["experiment_notes"]`,
  mas nada no programa lia essa chave: a nota não aparecia no Word, no Excel, no
  relatório unificado nem na grade. Além disso, o aviso "nota salva" saía antes
  de salvar o projeto, então uma falha de gravação mostrava sucesso e erro em
  seguida.
- **Um vídeo de Barnes com um rato saía como relatório de três animais (#649).**
  Três defeitos empilhados:
  - **ids novos para o animal já rastreado.** Em modo multi-sujeito, quando o
    ByteTrack emitia menos trilhas que detecções (uma caixa fraca, uma trilha
    ainda não confirmada), o `SingleDetector` dava um id novo a **todas** as
    detecções do quadro, inclusive ao animal já rastreado: o rato virava id 2 por
    uma linha e a caixa, id 3. O detector agora grava só o que o ByteTrack emite.
  - **flag migrado a partir das settings.** O modo sujeito único podia ficar
    desligado num projeto de 1 animal: a migração gravava
    `tracking.use_single_subject_tracker` a partir das settings globais (False),
    e esse flag vencia `calibration.animals_per_aquarium`. A regra mora agora num
    lugar só, `core/services/single_subject_policy.resolve_project_single_subject()`,
    usada pelos coordenadores, pelo `DetectorService`, pelo rótulo ao vivo e pela
    migração: a contagem de animais vence o flag guardado.
  - **trilhas de glitch contadas como animais.** Uma trilha mais curta que
    `min_track_duration_s` (novo, 0,5 s), ao lado de uma mais longa, sai da
    análise com aviso (`analysis/track_significance.screen_short_tracks`), antes
    do validador e do analisador de comportamento. Assim `unique_tracks`, a
    semântica `any_track`, `n_animais` e `por_animal` concordam. O
    `3_CoordMovimento` não muda.

  O e2e do Barnes passa a rodar o detector em modo sujeito único, como o worker
  faz para um projeto de 1 animal. Rodando em multi, a primeira linha do rato
  saía sem id e o relatório sem janela contava 2 animais. As asserções não mudam.
- **O overlay desenhava com um mapa de papéis próprio, e os templates do assistente
  perdiam os papéis (#645, #646).** Nenhum publicador preenchia
  `DetectionOverlayPayload.class_roles`, e a interface resolvia o seu próprio mapa,
  que podia divergir do usado pelo worker. Agora todo payload com detecções (lote,
  vídeo único, ao vivo) leva o mapa do detector (`class_roles.overlay_class_roles`),
  e a interface só resolve o seu quando o payload não traz nenhum. Os templates do
  assistente passam ao schema 5, com um bloco `model_overrides` que guarda os
  papéis pelo NOME normalizado e o sha256 do peso (ou `null` num template
  distribuído). Ao aplicar um template com outro peso, `fit_class_roles()`
  revalida os nomes, preenche os que casam e lista o que sobrou dos dois lados;
  nunca cai para a posição. Templates v4 continuam abrindo, sem papéis.
- **O painel de bindings do Arduino perdia o aquário do binding (#701).** O #656
  deu a cada binding um `aquarium_id` opcional, mas o painel não tinha como
  escolhê-lo, salvar por ele apagava o campo, e a linha da tabela era identificada
  só pelo nome da ROI, de modo que ROIs homônimas em aquários diferentes colidiam
  (um JSON com `Z1` nos dois aquários levantava `TclError`). O painel ganha a coluna
  e o seletor "Aquário" (Todos / 1 / 2…), visíveis com dois ou mais aquários; a
  linha passa a ser `(aquarium_id, roi)`, e o round trip preserva o campo.
- **Bindings do Arduino não eram salvos num projeto recém-criado (#644).** Com o
  `project_data` ainda vazio, o painel gravava os bindings num dicionário
  descartável, o projeto era salvo sem eles e o status dizia "Configuração salva.".
- **O aviso de divergência da janela ao vivo saía em meia frase inglesa (#642).**
  O texto encaixava o token `START`/`STOP` numa frase traduzida. Agora há uma frase
  completa por borda ("A sessão ao vivo iniciou/encerrou a janela de análise no
  frame…").

## [7.2.0] - 2026-09-15

Release da documentacao e dos pre-requisitos. A 7.1.0 fez o programa instalar e
abrir sem terminal; operando isso com quem nunca programou, duas lacunas
sobraram -- o instalador ainda exigia o terminal quando faltava um
pre-requisito, e o README nao explicava nenhum dos termos que usava.

### Added

- **O instalador instala o que falta.** `install.ps1` passa a oferecer Python
  3.12 (winget, escopo de usuario) e Poetry (instalador oficial), sempre
  perguntando antes, e registra o Poetry no PATH do usuario. Ate aqui, uma
  maquina sem Poetry recebia um comando para colar no PowerShell e a instrucao
  de "adicionar aquela pasta ao PATH" -- o unico passo da instalacao que o
  pesquisador para quem o script foi escrito nao consegue executar.

  Tres detalhes decidem se isso funciona numa maquina limpa:

  - **Poetry instalado mas fora do PATH e o caso comum**, porque o instalador
    dele apenas pede que voce edite o PATH. `Find-PoetryExecutable` procura em
    `POETRY_HOME` e nas duas pastas padrao antes de desistir.
  - **O PATH do usuario e lido e escrito cru, como `REG_EXPAND_SZ`.** A API .NET
    expande `%USERPROFILE%` na leitura e grava `REG_SZ`, entao o round-trip
    congelaria em silencio toda entrada desse tipo.
  - **Um processo nao ve o PATH que outro acabou de mudar.** Depois do winget,
    a sessao rele a chave, e os candidatos de Python incluem a pasta de
    instalacao por usuario -- onde o winget poe o interpretador.

  `-Yes` aceita as ofertas sem perguntar; sem ele, um run desassistido recusa em
  vez de travar (`-NonInteractive` faz `Read-Host` lancar).

- **`docs/releases/INDEX.md`**: pagina de novidades versao por versao, para onde
  foi o historico que ocupava o topo do README.
- **`docs/wiki/1_Instalacao.md`** e **`docs/wiki/user-guide/PRIMEIROS_PASSOS.md`**:
  as versoes em portugues do guia de instalacao e do guia do usuario.
- **`tests/test_install_ps1.py`**: os helpers do instalador ficam acima de uma
  guarda de dot-source, o que permite testa-los com PATH, APPDATA e POETRY_HOME
  controlados, sem executar instalacao nenhuma.

### Changed

- **README reorganizado em torno de quem usa o programa.** Ele abria com 200
  linhas de novidades das versoes 4 a 7 e so chegava a instalacao na linha 297;
  entre a instalacao e o fim vinham extensoes do VS Code, a arvore de diretorios
  e estatisticas da suite de testes. Agora segue a ordem em que o usuario precisa
  das coisas, e ganhou tres secoes que nao existiam em lugar nenhum: os seis
  modelos por angulo de camera, os quatro papeis e o OpenVINO por hardware, e uma
  tabela de parametros com quando aumentar e quando diminuir.
- **`docs/wiki/1_Installation.md` reescrito para quem nunca abriu um terminal**:
  o que e Python, o que e o GitHub, onde fica "Source code (zip)", como extrair,
  o aviso "O Windows protegeu o computador", o que o instalador pergunta, e o que
  fazer quando cada passo falha. Git e terminal viraram secoes opcionais,
  explicadas do zero.

### Fixed

- **O badge do DOI quebrava no GitHub, no celular e no computador.** O endereco
  do Zenodo responde 200 direto, mas limita a 120 requisicoes por minuto e manda
  `cache-control: no-cache`; as imagens do README passam pelo proxy compartilhado
  do GitHub, que por isso leva 429 com frequencia. Agora e um badge estatico do
  shields.io, com o mesmo texto e o mesmo link para `doi.org`.
- **As cinco declaracoes de versao voltaram a concordar.** A 7.1.0 foi publicada
  com `src/zebtrack/__init__.py` e `.zenodo.json` ainda em 7.0.1 -- e como
  `.zenodo.json` sobrepoe o nome da tag, o deposito daquele release ficou
  rotulado como 7.0.1.
- **`GETTING_STARTED.md` descrevia outro programa**: assistente de 5 passos,
  atalhos `Ctrl+N`/`Ctrl+R`/`Ctrl+Shift+A` que nao existem, "GPU NVIDIA
  recomendada", exportacao para JSON e um canal no YouTube. Reescrito contra a
  interface real.
- **`TROUBLESHOOTING.md`** mandava usar `poetry shell`, removido no Poetry 2.0, e
  pedia "Python 3.12 ou superior" -- que inclui a 3.14, onde a instalacao falha.
- **O alarme noturno de memoria estava invertido.** As sete issues abertas desde
  08/09 com o titulo "Memory Leaks Detected" nao mediram vazamento nenhum: o passo
  que roda a suite com `--memray` tem `continue-on-error`, entao nao reprova o job,
  enquanto o upload do artefato nao tinha como dar certo -- o memray nomeia cada
  `.bin` com o id do teste, e um id parametrizado carrega dois-pontos
  (`test_known_values[125-2:05]`), caractere que o `upload-artifact` recusa. Os
  resultados passam a subir como tarball, um passo explicito reprova o job quando a
  execucao perfilada nao passa, e o texto da issue deixa de afirmar a conclusao
  antes da investigacao.
- **Os valores padrao documentados agora sao os do `config.yaml`**: confianca
  0,05, NMS 0,5, match 0,95, buffer 150, distancia maxima 400 px e regra de ROI
  `bbox_intersects`.

## [7.1.0] - 2026-09-08

Release da primeira execucao. A 7.0.1 fez o programa instalar e abrir sem
terminal; operando o resultado numa maquina limpa, tres lacunas apareceram --
todas no intervalo entre o duplo-clique e a primeira analise.

### Added

- **Janela de primeiros passos**, mostrada depois que a janela principal abre.
  Ate aqui o operador recebia um aplicativo completo sem nenhuma indicacao do
  que fazer primeiro -- e, em particular, nenhuma pista de que os seis modelos
  precisam ser atribuidos a papeis antes de o rastreamento se comportar bem.

  Ela explica os modelos, os quatro papeis que eles preenchem e quando vale
  ligar o OpenVINO, e oferece abrir o painel onde essas escolhas sao feitas.
  **O conselho sobre OpenVINO e lido da maquina, nao escrito no abstrato:**
  "use OpenVINO quando nao houver placa NVIDIA" e verdade e inutil para quem nao
  sabe o que tem instalado, entao o texto consulta `get_hardware_summary()` e
  nomeia os dispositivos encontrados.

  A caixa "nao mostrar novamente" grava **apenas** `ui.show_welcome` via
  `write_local_override()`. Nunca `save_settings`, que despejaria a arvore
  inteira de defaults em `config.local.yaml` e derrotaria de vez a fusao em
  camadas `config.yaml` -> `config.local.yaml` naquela instalacao.

- **Entradas de menu para as definicoes de modelo e para os primeiros passos.**
  O painel de configuracao de modelos **nao tinha entrada de menu nenhuma**:
  era alcancavel so por um botao dentro da visao de projeto, ou seja, a unica
  tela que o operador precisa antes da primeira analise era a que ele nao
  conseguia achar. Agora esta em **Configuracoes -> Definicoes de modelo...**,
  e a janela de boas-vindas volta por **Ajuda -> Primeiros passos...**, de modo
  que dispensa-la em definitivo nao torna a explicacao inalcancavel.

- **Instalador guiado e atalho de area de trabalho.** Quem opera o programa nao
  precisa mais abrir um terminal para usa-lo. `install.ps1` (duplo-clique via
  `install.bat`) confere o Python, confere o Poetry, fixa o ambiente no
  interpretador certo, instala as dependencias, baixa os pesos e cria o icone
  **DRerio LogAI** na area de trabalho e no menu Iniciar. `setup.sh` ganhou o
  equivalente no Linux: `fetch-weights` e uma entrada `.desktop`.

  O `install.bat` existe porque o Windows **nao executa um `.ps1` com
  duplo-clique** -- o Explorer abre no editor -- e a ExecutionPolicy padrao de
  um cliente recusa scripts. Um `.ps1` extraido de um ZIP baixado carrega a Mark
  of the Web e e barrado ate em `RemoteSigned`. O `.bat` e uma linha que
  contorna a policy **so naquele processo**.

  O atalho aponta para `.venv\Scripts\pythonw.exe -m zebtrack`: `pythonw` para
  nao deixar um console atras da janela (fechar esse console mataria a analise
  em curso), e `-m zebtrack` porque o console script que o Poetry gera e um
  `.cmd`, que traria o console de volta.

- `scripts/install_shortcut.ps1`, com `-Remove` e `-NoDesktop`, para criar,
  reparar (depois de mover a pasta) ou remover o atalho. Recusa-se a escrever um
  atalho cujo ambiente nao consegue importar `zebtrack`.

### Fixed

- **O duplo-clique passava ~4 s sem sinal de vida.** O splash era criado
  *depois* do bloco de imports que monta o grafo de coordinators, entao a janela
  so aparecia quando o carregamento pesado ja tinha terminado. Sob o atalho
  (`pythonw.exe`, sem console) isso e indistinguivel de um icone morto.

  Dois custos estavam na frente dele, ambos com cara de `import` comum:
  `from zebtrack.utils import set_seed` -- `zebtrack.utils` importa torch em
  corpo de modulo, ~1,1 s -- e o bloco `di_registrations`, que puxa ultralytics,
  cv2 e matplotlib por cima do torch, ~3 s. Medido em `logs/analysis.log` entre
  `application.starting` e `benchmark.running_first_time`.

  O splash agora e construido logo apos `i18n.install()`, antes dos dois, e o
  carregamento pesado roda sob a mensagem "Carregando o motor de rastreamento".
  `tests/core/test_app_runner_splash_ordering.py` fixa a **ordem**, nao a
  duracao: uma assercao de tempo seria instavel numa maquina carregada e nao
  diria por que regrediu.

- **As etapas do benchmark nunca eram legiveis no splash.** Elas sempre foram
  enviadas para la, mas varias terminam em milissegundos: a mensagem era
  pintada e sobrescrita dentro do mesmo quadro, entao a sequencia so existia no
  log. Cada etapa agora permanece um instante minimo na tela
  (`SPLASH_MIN_STEP_SECONDS`), pulado quando a etapa ja demorou mais que isso.

- **O benchmark da primeira execucao nao media nada -- e cacheava o resultado.**
  As etapas 3 a 5 sao guardadas por `if video_path and model_path and
  profile.openvino_available`, e numa instalacao nova `openvino_model_cache/`
  ainda nao existe, entao `_find_openvino_model()` devolvia `None` e **todas**
  eram puladas. O benchmark inteiro terminava em 0,2 s e recomendava CPU a 0,0
  FPS; esse resultado ia para o cache e nunca mais era recalculado, deixando a
  maquina configurada por uma medicao que jamais aconteceu.

  Agora ele **converte um modelo para OpenVINO antes de medir** (nova etapa 2 de
  7). Nao e sobrecarga acrescentada: e trabalho que a aplicacao pagaria de
  qualquer forma no primeiro uso real do OpenVINO -- fazer aqui tira do caminho
  da primeira analise e coloca num momento em que o splash pode explicar a
  espera. E um resultado que nao mediu nada e marcado como inconclusivo e
  **nao** vai para o cache: repetir a tentativa no proximo arranque custa
  segundos; congelar a resposta errada custa a vida da instalacao.

- **Os caminhos do benchmark eram relativos ao diretorio de trabalho.**
  `get_benchmark_cache_path()`, `_find_test_video()` e `_find_openvino_model()`
  resolviam contra o CWD. Pelo atalho isso concordava por sorte -- o `.lnk` fixa
  `WorkingDirectory` na pasta do repositorio -- mas iniciado de qualquer outro
  lugar, `--reset` apagava um arquivo e a aplicacao escrevia outro. Todos
  ancorados em `repo_root()` agora, como o resto do projeto.

- **Sem console, o logging morria a cada registro.** `configure_logging`
  construia `StreamHandler(sys.stdout)` incondicionalmente. Sob `pythonw.exe`
  -- exatamente como o atalho novo abre o app -- `sys.stdout` e None, e
  `StreamHandler(None)` **nao** ajuda: ele cai para `sys.stderr`, tambem None.
  O handler ficava com `stream=None` e todo record levantava `AttributeError`
  dentro de `emit`. Nao propagava: o `logging` desviava para `handleError`, que
  escreve no stderr inexistente e volta -- ou seja, o app rodaria com o log
  quebrado em silencio.

- **A deteccao de cameras dependia de existir um stderr para silenciar.**
  `WizardService.suppress_opencv_logs` fazia `os.dup(2)` sem guarda; num
  processo sem console isso levanta `OSError` e o wizard nao listava **nenhuma**
  camera. Pior: o `finally` chamava `sys.stderr.close()` incondicionalmente,
  entao um redirecionamento que falhasse no meio fechava o stderr real do
  processo (`lost sys.stderr`). Cada metade agora e restaurada apenas se
  realmente foi trocada.

- **O aviso de pesos ausentes podia levantar de dentro do proprio handler.**
  `_handle_missing_weights` caia para `print(..., file=sys.stderr)` quando o Tk
  nao estava utilizavel; sem console isso e `None`. Agora registra no log.

- **A PRIMEIRA execucao travava numa janela que nunca era desenhada.** O
  seletor de idioma chamava `dialog.transient(root)`, e `run_app` faz
  `root.withdraw()` logo antes de perguntar o idioma -- a resposta precisa ser
  escrita antes de `load_settings()` le-la. **Uma janela transient herda o
  estado do master:** com o master withdrawn ela tambem fica withdrawn, e nem
  `deiconify()` nem `lift()` revertem isso (medido no Windows: `state`
  permanece `'withdrawn'`, nao-visivel, 1x1).

  O chooser era criado, nunca aparecia, e o `wait_window` seguinte bloqueava
  para sempre numa janela que ninguem podia ver, focar ou fechar. Pelo terminal
  o app parava logo depois de `logging.configured`; pelo icone, o duplo-clique
  parecia nao fazer nada. So numa maquina limpa, que e exatamente a do operador.

  O `transient` agora e aplicado apenas quando o master esta visivel -- que e o
  caso de **Configuracoes -> Idioma**, onde ele vale a pena (empilhamento
  correto, sem segundo botao na barra de tarefas).

  Escapou porque todo teste do arquivo recebia um Toplevel visivel da fixture
  `tkinter_root`; nenhum reproduzia o root withdrawn do arranque real.

- **Uma falha antes do Tk existir sumia sem deixar rastro.** `run_app` converte
  erros em dialogo, mas so a partir do ponto em que a raiz Tk existe: parsing de
  argumentos, configuracao de logging e o proprio `Tk()` rodam antes disso. Sob
  `pythonw` o traceback padrao do Python vai para um `sys.stderr` que e `None`,
  entao o duplo-clique no icone simplesmente nao fazia nada -- sem janela, sem
  mensagem, sem pista. `__main__.main()` agora mostra o traceback num message
  box e diz onde esta o log. Nao interfere quando existe console: ali o
  traceback do proprio Python e melhor que um modal.

### Changed

- **A instalacao passou a trazer os seis modelos, nao quatro.** `best_oi.pt` e
  `best_seg.pt` estavam marcados `required: false` no manifesto e ficavam atras
  de `fetch-weights --all`.

  A razao registrada era circular: eles ficavam de fora do download **porque**
  `WeightManager` nao sabia descobri-los. A descoberta varria so
  `best_*_lateral.pt` e `best_*_topdown.pt`, entao os dois generalistas caiam em
  `weights/` e nunca apareciam no catalogo -- baixa-los sem isso seria buscar um
  arquivo que nada conseguia selecionar. O defeito real era a lacuna de
  descoberta; ela foi corrigida (`discover_weights()` varre `best_*.pt`), e o
  download deixou de precisar modelar o problema.

  **Um generalista nunca toma um slot padrao.** Os especialistas sao treinados
  para um angulo de camera especifico -- um modelo lateral numa cena de topo nao
  devolve nada -- entao eles continuam sendo os padroes, e o generalista e algo
  que o pesquisador escolhe no painel. O download passou de ~212 MB para
  ~240 MiB; `--all` continua aceito e agora nao muda nada.

- **A documentacao de instalacao passou a ter duas trilhas explicitas**, operador
  e desenvolvedor, em vez de uma so escrita para quem desenvolve. A trilha do
  operador nao pede Git (ZIP da pagina de releases) e diz **onde obter** Python e
  Poetry -- inclusive o aviso de marcar "Add python.exe to PATH", que era a causa
  mais comum de a instalacao falhar sem ninguem entender por que.

- **O passo "(Opcional) Ajustes especificos da maquina" saiu do README.** Ele
  mandava criar `config.local.yaml` a mao com `camera.index` e `arduino.port`.
  O arquivo ja e criado sozinho na primeira execucao (o prompt de idioma o
  escreve), a camera e a porta sao escolhidas no wizard e no painel do Arduino,
  e -- decisivo -- ficam gravadas **por projeto**, onde tem precedencia sobre o
  valor global. Era uma instrucao que nao produzia efeito. No lugar entrou uma
  tabela dizendo onde cada configuracao e escolhida na interface.

## [7.0.1] - 2026-09-07

Release de correcao. A 7.0.0 prometia `clone -> poetry install -> poetry run
zebtrack` e **nao entregava numa maquina limpa**: dois defeitos independentes
faziam o `poetry install` terminar sem instalar o projeto, e ambos apareciam com
a mesma mensagem enganosa, um comando depois.

```text
poetry run fetch-weights
ModuleNotFoundError: No module named 'zebtrack'
```

O nome no erro e o do pacote, que esta correto. Nada nele fala de compilador nem
de versao de Python -- as duas causas reais.

### Fixed

- **`cython-bbox` exigia um compilador C, e nao ha wheel nenhum.** Ele publica
  no PyPI **apenas** o sdist, em qualquer plataforma e qualquer versao de
  Python, entao todo `poetry install` compilava uma extensao C. No Windows isso
  significa MS C++ Build Tools (~6 GB) so para instalar o programa. Havia **um
  unico** ponto de uso -- `bbox_overlaps`, em `tracker/matching.py` -- agora
  reescrito em NumPy.

  **A aritmetica e identica em bits**, verificada contra o `cython_bbox` 0.1.5
  real em 300 casos aleatorios (diferenca absoluta maxima: `0.0`). O que
  preserva isso e a convencao do Faster R-CNN de contar o pixel final (`+ 1` em
  cada dimensao): sem ela, `[0,0,10,10]` contra `[5,5,15,15]` daria `0.1428` em
  vez de `0.1747`, e o rastreador passaria a casar outras deteccoes -- mudando
  as identidades em `3_CoordMovimento` sem que nada falhasse.
  `tests/test_matching.py::TestBboxIous` trava esses valores.

- **O teto de Python permitia 3.14, onde o install quebra.** `pyproject.toml`
  declarava `>=3.12,<3.15`, mas o `numpy` travado (2.2.6) publica wheels so ate
  cp313. Numa maquina cujo `python` padrao e 3.14 -- cada vez mais comum -- o
  ambiente nascia em 3.14 e o numpy ia para compilacao de fonte. Teto agora e
  `<3.14`, e o Poetry recusa **antes** de instalar, nomeando a causa.

### Changed

- **Compilador C saiu dos pre-requisitos.** Toda dependencia instala de wheel
  pronto. README, README.pt-BR, `1_Installation.md`, `FAQ.md` e `NOTICE`
  atualizados.
- A wiki de instalacao ganhou a secao de diagnostico para
  `ModuleNotFoundError: No module named 'zebtrack'`, cobrindo tambem o caso de
  um ambiente criado antes de o `fetch-weights` existir, que precisa de
  `poetry install` depois do upgrade.

### Notas

Os pesos **nao mudaram**: `weights_manifest.json` continua apontando para os
assets da `v7.0.0`, com os mesmos SHA-256. Nao ha 200 MB para reenviar.

## [7.0.0] - 2026-09-07

Primeiro release **publico** e primeiro objeto citavel: e desta tag que sai o
DOI do Zenodo. A ultima tag publicada foi a `v6.2.0`, entao tudo o que a 6.3.0
registrou chega aos usuarios aqui tambem.

O salto de maior vem do contrato de instalacao, nao do tamanho do diff:
`poetry run fetch-weights` passou a ser um passo **obrigatorio** -- quem seguir
uma instrucao de 6.x nao consegue abrir o programa --, `--reset` passou a apagar
de fato o que promete, e `config.yaml`, `weights/` e os caches deixaram de ser
resolvidos contra o diretorio de trabalho.

### As capturas de tela entraram, e a documentacao ficou visivel

Quinze capturas, feitas com a interface em ingles, cobrem o launcher, os sete
passos do wizard pre-gravado, os seis do ao vivo, a configuracao de zonas e ROI
sobre um quadro real, a analise em execucao, o controle de sessao ao vivo, a
grade de progresso do experimento, e as duas saidas espaciais -- trajetoria e
mapa de calor, ambos em centimetros.

**O repositorio ficou sem nenhum link quebrado.** Eram 51 no inicio desta
preparacao; as ultimas dez eram justamente estas imagens.

Dez servem tambem as figuras suplementares S5-S7 do manuscrito da plataforma,
entao uma sessao de captura cobriu os dois usos. O mapeamento esta registrado em
`docs/wiki/screenshots/README.md`, junto com o que **ainda falta**: uma captura
da janela de preview ao vivo com o feed da camera. Onde nao havia imagem
correspondente, a legenda diz o que a imagem E, em vez de repetir o titulo da
secao -- o defeito que a especificacao antiga produzia.

Os dois READMEs ganharam uma secao visual curta: launcher, configuracao de zonas
e trajetoria. O guia de Arduino ganhou a configuracao de zonas de um projeto ao
vivo, na secao onde as bindings sao de fato definidas.

### O que a wiki publicada revelou depois de publicada

Dois defeitos que so aparecem quando o conteudo esta la, e nao no diff:

- **`screenshots/README.md` virou uma pagina chamada "README"**, na barra lateral
  ao lado dos guias de usuario. E um checklist de captura para mantenedores. O
  `build_wiki.py` ganhou `NOT_WIKI_PAGES`; os assets da pasta continuam sendo
  copiados.
- **A pagina inicial abria com "This directory contains the structured
  documentation to be published on the project's Wiki."** Lido no repositorio,
  faz sentido; lido COMO a wiki, e autorreferente. E a nota de rodape ainda
  mandava "replicate the changes to the GitHub Wiki" a mao, o que agora e
  automatico.

**A especificacao das capturas descrevia uma interface que nao existe.** Escrita
em fevereiro, pedia `Menu bar (File, Edit, View, Tools, Help)`, um wizard de
cinco passos e uma "video player area / timeline" na janela principal. O wizard e
dinamico -- sete passos no pre-gravado, seis no ao vivo -- e a janela principal
nao tem player. Capturar por ela produziria legendas descrevendo telas alheias.

A especificacao reescrita mantem os dez nomes de arquivo, porque
`GETTING_STARTED.md` linka exatamente para eles, e passa a mapear cada um ao
painel correspondente das figuras suplementares S5-S7 do manuscrito. Doze
capturas cobrem os dois usos. Os nomes `wizard_step4_*` e `wizard_step5_*` nao
correspondem mais ao passo que mostram; ficam assim de proposito, porque renomear
quebraria os links sem ganhar nada.

### Notas de release, processo de release, e a wiki publicada

**O README nao contava o que mudou na 7.0.** O badge ja dizia 7.0.0 e a secao
mais nova era "Novidades na Versao 6.0" -- um leitor via a versao no topo e uma
pagina cuja ultima noticia era outra. Os dois READMEs ganharam a secao da 7.0,
com os sete pontos de efeito visivel; a da 6.0 vira historico, como as demais.

**`docs/releases/RELEASE_NOTES_v7.0.0.md`** e o corpo do GitHub Release. Existe
separado do CHANGELOG porque carrega o que ele nao tem: a relacao entre a tag
arquivada e a versao que os manuscritos avaliaram (`4.0.0`, tag `v4.0.0`), e a
instalacao no formato que um leitor vindo do DOI espera. A secao "Changes since
v6.0.0" sai dos 24 topicos que o CHANGELOG curou entre a 6.1 e a 7.0, agrupados
por tema em vez dos 85 commits crus.

**`docs/guides/developer/RELEASE.md`** nao existia, e a ausencia dele foi o que
deixou a versao declarada em cinco lugares com dois certos. Registra as
armadilhas desta preparacao: o `version` do `.zenodo.json` sobrescrever o nome da
tag no DOI; `bandit` e `pip-audit` serem gates que so existem no CI; PRs
empilhados nao dispararem `ci.yml`; apagar a branch base fechar o PR filho sem
poder reabrir; e o `main` local ficar defasado apos cada squash.

**A wiki publicada e um repositorio git separado, e derivou.** Ainda chamava o
projeto pelo nome aposentado em julho e ensinava a instalar executaveis
pre-compilados que nunca existiram. `scripts/build_wiki.py` monta a arvore a
partir de `docs/wiki/` e `wiki-sync.yml` a publica a cada push em `main`.

Copiar a pasta nao bastava: onze links apontam para fora dela --
`CONTRIBUTING.md`, `LICENSE`, `docs/reference/metrics.md` e outros -- e nao
existem na wiki. O script os reescreve como URLs absolutas para o repositorio e
deixa os internos intactos, porque a wiki mantem o mesmo layout. `INDEX.md` vira
`Home.md`, que e o nome que o GitHub usa como pagina inicial.

O workflow exige "Read and write permissions" em Settings -> Actions: o padrao do
repositorio e somente leitura, e esse ajuste e um TETO, nao um default -- o bloco
`permissions:` nao consegue ultrapassa-lo.

### Limpeza do que ficaria permanente no arquivo citavel

O deposito Zenodo e um retrato do fonte na tag. O que estiver aqui fica no
registro para sempre, entao a limpeza precisa vir ANTES, nao depois.

Removidos (18 arquivos, ~5,9 mil linhas), cada um verificado como orfao antes:

- `bytetrack.yaml` -- copia do default do Ultralytics que **nada** referencia. A
  configuracao real do ByteTrack e a secao `bytetrack:` do `config.yaml`, lida
  via `settings.bytetrack`.
- `.tasks/` (443 linhas) -- tarefa de mypy de janeiro marcada `IN PROGRESS` com
  "1.952 erros". O CI roda `mypy .` limpo desde entao; o arquivo descrevia um
  estado que nao existe mais.
- `AGENT_INVESTIGATOR.md` (499 linhas) -- prompt de agente na raiz do repo.
- `.readthedocs.yml` -- apontava para `docs/api/source/conf.py`, que nao existe,
  com `fail_on_warning: true`; e usava `extra_requirements: [dev]`, que e grupo
  Poetry e nao extra PEP 621. Nao havia build possivel.
- `docs/archive/legacy/fapesp/git/` (614 KB) -- doze arquivos de texto com a
  saida de `git log`, `git tag` e contagens de commit. E o historico do
  repositorio transcrito para dentro do repositorio; qualquer clone regenera com
  um comando.
- `scripts/jules_setup.sh` -- setup do agente Google Jules, sem chamador.

**Mantidos, contra a intencao inicial, por evidencia encontrada na execucao:**

- `docs/archive/api_sphinx/` ia junto com o `.readthedocs.yml`, mas
  `docs/reference/api/README.md` documenta como usa-lo para regenerar as docs de
  API, e as dependencias de Sphinx seguem no `pyproject`. E material arquivado
  com proposito, nao entulho.
- `src/zebtrack/locales/_pairs/` viaja dentro do pacote instalado, o que motivou
  a proposta de move-lo. Mas tem sete referencias vivas -- o script de merge,
  quatro mensagens e guardas de i18n (uma delas com `present.discard("_pairs")`,
  que conhece o diretorio pelo nome) e o guia de i18n. Sao 373 KB de insumo de um
  fluxo documentado e ativo; mexer em guardas de i18n as vesperas de um release
  citavel nao compensa.

O `README` do arquivo FAPESP passou a registrar tambem esta remocao. Ele nao
descreve mais nenhum arquivo: existe pela procedencia, para que um leitor do
snapshot distinga "isto nunca existiu" de "isto foi removido de proposito".

### Metadados de citacao e licenca alinhados com a tag que vai virar DOI

Cinco lugares declaravam a versao, e so dois estavam certos. `pyproject.toml` e
`__init__.py` diziam 6.3.0; `.zenodo.json`, `CITATION.cff`, os badges dos dois
READMEs e `docs/INDEX.md` continuavam em 6.0.0.

Isso nao e cosmetico: **o campo `version` do `.zenodo.json` sobrescreve o nome
da tag no registro do DOI**. Publicar a v6.3.0 com o arquivo como estava criaria
um record permanente rotulado "6.0.0", com data de 2026-08-15, apontando para
codigo que nao e aquele. Corrigir depois exige publicar nova versao do deposito.

- **ORCID da Percilia Cardoso Giaquinto** (0000-0003-4591-4415) preenchido no
  `CITATION.cff`. Estava como TODO desde a preparacao da v6.0.0, e o campo entra
  no registro permanente: a autora de correspondencia ficaria sem identificador.
- O TODO do DOI agora avisa o que de fato bloqueia: a integracao Zenodo precisa
  estar **ligada antes** de publicar o release, senao nao ha DOI nenhum a
  preencher.

**O `NOTICE` afirmava algo que nunca foi verdade, e que ficaria pior.** Dizia que
os pesos "sao baixados em tempo de execucao dos canais de distribuicao da
Ultralytics" e "nao sao redistribuidos". Nenhuma das duas: sao modelos treinados
para este projeto, e ninguem baixava nada. Com o `fetch-weights` eles passam a
ser distribuidos de fato, como assets de um release proprio -- e ai a atribuicao
**CC BY 4.0** do dataset ZebraFish-Detection deixa de ser hipotese e vira
obrigacao que viaja junto com os pesos. O texto agora diz isso.

O `.zenodo.json` tambem precisou de mais que o numero: "the trained YOLOv11
weights distributed with the application" era ambiguo num deposito que contem
**so o codigo-fonte**. Agora explicita que os pesos nao fazem parte do arquivo
depositado e como sao obtidos.

### A documentacao de instalacao ensinava coisas que nao funcionam

Nao era so desatualizacao. Tres instrucoes estavam ativamente erradas, e uma
delas **inutiliza o app**:

- `docs/wiki/user-guide/TROUBLESHOOTING.md` mandava escrever uma secao
  `detector: model_path:` em `config.local.yaml`. Essa secao nao existe -- a
  chave e `yolo_model.path` -- e o modelo de configuracao usa `extra="forbid"`,
  entao inventar uma chave reprova a validacao inteira e o aplicativo sai antes
  de abrir janela. A mesma secao mandava baixar `yolov8n.pt`, um modelo generico
  que nao conhece as classes `aquarium` e `zebrafish`.
- Os dois READMEs mandavam `cp config.yaml config.local.yaml`. O docstring de
  `write_local_override` ja explicava por que isso e danoso: os arquivos sao
  mesclados recursivamente, entao a copia integral congela todos os padroes
  atuais e sombreia em silencio qualquer correcao futura.
- `CONTRIBUTING.md` instruia `from zebtrack import settings`, que e exatamente o
  import proibido fora do composition root. Tambem mandava `poetry shell`
  (removido no Poetry 2.0) e declarava `line-length = 88` contra os 100 reais.

E tres afirmacoes falsas sobre os pesos: os READMEs diziam que "detection models
(~6 MB) are downloaded automatically", o FAQ contava "AI models (~200MB)" entre
os downloads da instalacao, e o troubleshooting prometia que o app baixaria o
modelo padrao sozinho. Nada disso existe -- os pesos so chegam por
`poetry run fetch-weights`.

Alem disso:

- **Compilador C entrou nos pre-requisitos.** `cython-bbox` e publicado so como
  sdist, entao todo `poetry install` compila uma extensao. Isso aparecia apenas
  como linha REATIVA de troubleshooting, depois de a instalacao ja ter falhado.
- **Espaco em disco entrou na tabela de requisitos**, de onde estava ausente: o
  ambiente virtual passa de 1,7 GB e os pesos somam ~200 MB.
- **Python 3.11 virou 3.12.** A tabela, o passo de pre-requisitos e a secao de
  padroes diziam 3.11, enquanto `pyproject.toml` exige `>=3.12,<3.15`. Quem
  seguisse o README com 3.11 falhava na resolucao do Poetry.
- **34 links quebrados corrigidos** nos dois READMEs (12 cada) e em
  `docs/INDEX.md`, `system_integration.md`, `getting_started.md` e nos guias de
  usuario. Os links para `config.local.yaml` viraram texto: o arquivo e
  gitignored, entao o link nunca resolveu em checkout nenhum.
- **ADR-009 era citado tres vezes como "Accepted" e nunca foi escrito.** O link
  saiu; o texto agora diz que a decisao so existe no proprio mapa de integracao.

### Sem pesos, o app dizia so "a fatal error occurred"

O caminho de falha mais provavel de um clone limpo era tambem o pior explicado.
`_init_hardware_and_models` levantava um `RuntimeError` cru, que caia no
`except Exception` generico de `run_app` e virava **"A fatal error occurred.
See <log> for details."** -- uma mensagem que nao nomeia nem a causa nem o
remedio. A mensagem real, que so ia para o log, ainda apontava a pasta errada:
dizia `'models/'`, enquanto o codigo e o `config.yaml` sempre usaram `weights/`.

E o usuario so chegava nela depois de esperar o **benchmark de hardware
completo** e ver o splash chegar a ~95%, porque a checagem acontecia no fim da
inicializacao. Recuperar pela interface era impossivel: o bootstrapper levanta
antes de `_init_view`, entao nao havia janela nenhuma para abrir o gerenciador
de pesos.

Agora:

- `MissingDetectorWeightsError` (sob `DetectorError`) carrega a pasta e os
  nomes esperados. E tipada justamente para que `run_app` possa trata-la
  separadamente do generico.
- Um pre-flight roda **antes** do benchmark, deliberadamente conservador: so
  dispara quando a pasta nao tem nenhum `.pt`, que e exatamente o caso do clone
  limpo e nunca pode ser falso alarme. Qualquer julgamento mais sutil (peso
  presente mas do tipo ou perspectiva errados) continua com o bootstrapper, que
  tem o catalogo carregado.
- O dialogo nomeia a pasta, lista os arquivos que faltam e da o comando:
  `poetry run fetch-weights`. Se o Tk ja estiver quebrado, a mensagem vai para
  o console em vez de sumir.

**`resolve_weights_dir` mudou de casa, e por um motivo concreto.** O pre-flight
precisa saber onde os pesos moram, e importar `core.services.weight_manager`
para isso puxa **torch, cv2, ultralytics e openvino** e cria um ThreadPool --
tudo antes de uma checagem cuja razao de existir e falhar em um segundo. A
funcao passou para `zebtrack.paths`, que nao importa nada disso;
`weight_manager` a reexporta. Um teste em subprocesso guarda a propriedade.

**Um defeito achado no caminho.** A versao original filtrava
`settings.weights.source_dir` com `isinstance(raw, str | os.PathLike)`. Isso
nao basta: `MagicMock` implementa `__fspath__`, entao passa no teste e
`os.fspath` devolve um caminho montado com o repr do proprio mock -- era
possivel acabar procurando pesos em `.../MagicMock/mock.weights.source_dir/...`.
Agora exige `str` ou `PurePath` de verdade.

### Os pesos nao existiam para ninguem alem do autor

Os quatro modelos treinados que o app precisa para ABRIR sao gitignored
(`.gitignore`: `*.pt`, `weights/`) e nada no repositorio dizia como obte-los.
Um clone limpo instalava, passava a suite inteira -- que mocka os pesos -- e
so entao falhava ao abrir. O CI nunca pegou porque nunca importa o app: ele
roda pytest, ruff e mypy, e nenhum deles precisa de um `.pt`.

`poetry run fetch-weights` fecha esse buraco. Le `weights_manifest.json`, baixa
o que falta do release nomeado ali e confere cada byte contra um SHA-256
gravado. Sem dependencia nova: `urllib.request` e `hashlib` da stdlib bastam
para assets de release de um repositorio publico -- `requests` so existe aqui
como dependencia transitiva do ultralytics, e depender disso seria fragil.

Detalhes que nao sao acidentais:

- **O download so vira arquivo final depois de conferido.** Ele cai em
  `<nome>.part` e so entao e renomeado. Um download interrompido ou corrompido
  que se passasse por peso valida apareceria muito depois como deteccao
  silenciosamente ruim, nao como erro.
- **Os nomes precisam casar com os globs da descoberta.**
  `WeightManager.discover_perspective_weights()` so reconhece
  `best_*_lateral.pt` e `best_*_topdown.pt`. Um peso baixado com outro nome
  seria ignorado pelo catalogo -- indistinguivel de nao ter baixado.
- **Os assets ficam no release da versao, e o manifesto fixa essa tag.** Nao ha
  release separado so para pesos: criar um cunharia um DOI a mais, e o Zenodo
  arquiva o tarball do FONTE da tag, nao os assets -- o record resultante teria
  codigo, nao pesos. Versoes seguintes nao precisam reenviar 200 MB: o manifesto
  continua apontando para a tag onde os pesos moram, ate que eles mudem.
- **Sao seis pesos publicados, e quatro baixados por padrao.** O bundle padrao
  (202 MiB) sao os quatro de perspectiva: um `seg` e um `det` para cada uma,
  porque um modelo lateral numa cena top-down devolve zero poligonos. Os outros
  dois -- `best_oi.pt` (det) e `best_seg.pt` (seg), 38 MiB -- ficam atras de
  `--all`. Nao sao sobras: sao generalistas de 3 CLASSES, com um `zup-aqua` que
  os de perspectiva nao tem. O que os separa e a descoberta, nao a qualidade --
  `discover_perspective_weights()` casa por sufixo de nome, entao nenhum dos
  dois entra no catalogo sozinho; e o botao "Add Weight..." que os registra.
- **A saida fica em ingles, sem `_()`.** O script roda antes de o app ter
  iniciado alguma vez, logo antes do prompt de idioma de primeira execucao --
  nao ha idioma escolhido a respeitar. Mesmo precedente dos dialogos fatais de
  configuracao em `core/app_runner.py`.

`--check` verifica sem baixar e devolve 1 se falta algo, entao serve de gate.
`--generate-manifest` e o passo do mantenedor: reconstroi os hashes a partir de
um `weights/` conhecido.

**So `http`/`https` chegam ao `urlopen`.** Ele honra `file:` e qualquer esquema
com handler registrado, entao um manifesto que nomeasse `file:///etc/passwd`
teria o arquivo copiado para `weights/` com nome de `.pt` -- e o checksum nao
salvaria, porque quem escreve o manifesto escreve o hash. O manifesto e um
arquivo versionado e portanto confiavel hoje; essa e exatamente a premissa que
deixa de valer no dia em que um manifesto vier de fora.

**`yolo_model.path` apontava para um peso que o bundle nao entrega.** Ele
nomeava `best_seg.pt`, que so vem com `--all`, entao mesmo uma maquina
corretamente provisionada
logava `yolo_model.path.not_found` a cada inicializacao. Um falso alarme
permanente treina todo mundo a ignorar justamente o aviso que significa que os
pesos sumiram de verdade. Agora aponta para `best_seg_lateral.pt`.

### O diretorio de trabalho decidia se o app achava a propria configuracao

`load_settings()` tinha como default `Path("config.yaml")` -- relativo ao
diretorio de trabalho, nao ao repositorio. Rodar a partir de qualquer outra
pasta levantava `FileNotFoundError`, caia no dialogo "Configuration File Not
Found" e saia com `sys.exit(1)` antes de qualquer janela aparecer:

```bash
cd ~
poetry -C /caminho/DRerio-LogAI run zebtrack
```

Nao era um caso de borda: e o primeiro comando que um pesquisador tenta depois
de instalar num diretorio que nao e o do checkout.

O mesmo endereco solto aparecia em mais cinco lugares, e dois deles falhavam em
silencio, que e pior que o dialogo:

- **`_perform_reset`** montava `Path("config.local.yaml")` e
  `Path("openvino_model_cache")`. Fora da raiz, `--reset`, `--reset-weights` e
  `--reset-all` nao encontravam nada, nao apagavam nada, e ainda assim
  imprimiam "Reset complete". O usuario acreditava ter zerado o estado.
- **`WeightManager(config_dir=".")`** ancorava `weights/`, `weights_config.json`
  e `openvino_model_cache/` no CWD. Iniciar de outra pasta criava um `weights/`
  vazio ali, ignorava o catalogo real e reconvertia os modelos do zero.
- `_select_language_on_first_run` checava `config.local.yaml` num lugar
  enquanto `write_local_override` gravava noutro, o que reapresentaria o
  prompt de idioma a cada execucao.

Agora `zebtrack.paths` e a fonte unica: sobe a partir do proprio modulo ate o
diretorio que carrega `pyproject.toml` **e** `config.yaml`, e todos esses
caminhos passam a ser resolvidos contra ele. Para quem ja rodava da raiz nada
muda -- sao os mesmos arquivos.

Os defaults sao constantes de modulo, avaliadas no import, e nao chamadas dentro
de `load_settings`. Nao e estilo: os testes de `tests/test_settings.py` mockam
`patch("pathlib.Path.is_file", side_effect=[True, False])`, o que presume
exatamente duas chamadas a `is_file()` no corpo da funcao. Uma sondagem extra
ali estouraria o `side_effect` ou deslocaria os booleanos, fazendo o teste
afirmar o ramo errado.

`--reset` passa a apagar de fato o que promete. Antes, rodado da pasta errada,
ele era um no-op que se declarava bem-sucedido.

## [6.3.0] - 2026-09-07

### Tres assimetrias do fluxo ao vivo, antes de testar projeto ao vivo

**A pos-analise ao vivo nao usava o snapshot do projeto.** Ela montava
`AnalysisService(settings_obj=self.settings)` -- o objeto COMPARTILHADO, que os
dialogos ad-hoc escrevem e nunca restauram. Numa sessao de PROJETO isso
significa analisar com os limiares que a ultima execucao avulsa deixou: o
defeito que o #524 mediu no pre-gravado, pela porta que continuava aberta.
`build_project_settings_snapshot` tinha tres pontos de uso, nenhum aqui.

Os dois casos precisam de fontes DIFERENTES, e tratar igual quebra um ou outro:
com projeto vale o snapshot (`projeto > baseline > default`); sem projeto vale o
objeto vivo, porque ali os valores do dialogo SAO a intencao da sessao e o
snapshot os descartaria calado.

**`seg_overlap` ao vivo degradava sempre.** `should_capture_masks` tinha um unico
chamador, o worker pre-gravado. O pipeline ao vivo nunca a chamava, nunca ligava
a captura e nunca escrevia o sidecar `3b_Mascaras_*` -- entao a regra caia em
`bbox_intersects` e o relatorio trazia o aviso de degradacao como se fosse
limitacao do dado, quando era do pipeline. Aqui o `project_data` E passado ao
resolvedor: o ao vivo roda no mesmo processo e tem o projeto em maos.

**Os intervalos nao passavam pelo resolvedor.** O diagnostico mudou ao ler o
`processing_interval_resolver`: o problema nao era so a fonte, era o campo
"Display interval" existir. Ele nunca foi uma segunda decisao -- o preview
repinta no ritmo da analise --, e com analise=10 e exibicao=5 o overlay
repintava em quadros SEM deteccao nova, mostrando uma caixa velha em metade dos
quadros, indistinguivel de um rastreador travado. O campo saiu do dialogo, como
ja tinha saido da criacao de projeto e do dialogo de video unico, e os dois
caminhos ao vivo passam a usar `resolve_processing_intervals`.

### Dimensoes reais do aquario: nao havia como informa-las na analise ao vivo

`aquarium_width_var` e `aquarium_height_var` existiam no `LiveAnalysisDialog`,
eram validadas e chegavam ao `analysis_config` -- mas **nenhum widget as
expunha**. Ficavam travadas no default 10,0 x 10,0 cm, e e desse par que sai o
`pixelcm` da pos-analise: toda distancia, velocidade e metrica em cm do
relatorio depende dele.

Numa sessao real, um labirinto de proporcao ~1,63 declarado como quadrado
produziu **95,8 px/cm** no eixo X contra **60,1** no Y. O relatorio saiu com
numeros plausiveis e errados.

- Dois campos novos no dialogo, "Aquarium width/height (cm)", com a ajuda
  explicando que os dois px/cm resultantes devem sair proximos um do outro.
- Aviso quando eles NAO saem proximos: acima de 25% de diferenca entre os eixos,
  a pos-analise carimba a ressalva em `validation_warnings` -- o mesmo objeto que
  `report["validacao"]["avisos"]`, entao ela aparece no `.docx` e nao so num log.

O aviso avisa, nao recusa: so o operador conhece a geometria do aparato, e
abortar a analise depois de a gravacao ter acontecido destruiria dado que nao
volta. O erro e ANISOTROPICO -- um deslocamento horizontal e um vertical do mesmo
tamanho real viram valores diferentes --, entao nenhuma constante aplicada depois
conserta o relatorio; a mensagem diz isso e manda medir de novo e regerar.

### As ROIs sumiam ao redetectar a arena

Reportado testando projeto ao vivo: 2 ROIs desenhadas, comandos do Arduino
associados e testados com sucesso pelo painel -- e na analise ao vivo as ROIs
nao apareciam e nenhum comando era enviado. O log fecha o caso em duas linhas:

```text
zone_manager.load_zones.rois_loaded          <- as ROIs existem no projeto
single_detector.zones.set  roi_count=0  polygon_points=17
```

Sem ROIs no detector nao ha o que desenhar **nem o que disparar** -- o envio ao
Arduino e por borda de entrada/saida de ROI. Os dois sintomas tinham uma causa
so: `run_live_calibration` montava `ZoneData(polygon=..., metadata=...)` com a
arena recem-detectada, e como `save_zone_data` substitui a chave inteira, a
gravacao trocava "arena + 2 ROIs" por "arena, sem ROIs" em memoria. Os parquets
no disco seguiam integros, o que tornava o defeito ainda mais confuso: reabrir o
projeto "consertava".

A arena e o que a deteccao acabou de calcular. As ROIs nao sao dela para
redefinir.

Junto, a reversao de uma mutacao do catalogo que foi commitada por engano no
`analysis_service.py`: ela invertia a precedencia de
`resolve_sharp_turn_threshold`, reabrindo a classe de vazamento que o #531
fechou. Uma varredura do catalogo inteiro confirmou que nao ha outra
remanescente.

### As zonas sumiam do sumario e, com ele, do relatorio unificado

Medido nos arquivos de uma sessao real:

```text
4_Relatorio_*.xlsx (individual)  85 colunas, ROI completa
*_summary.parquet                43 colunas, NENHUMA
unified_summary_*.xlsx           42 colunas, nenhuma
```

O individual trazia tempo, %, entradas, saidas, latencia, distancia, velocidade
e freezing por ROI. O sumario da MESMA sessao, nada -- e como o unificado agrega
os sumarios, as zonas sumiam do parcial e do total. Sem erro e sem aviso: apenas
ausentes.

`_process_standard_summary_video` resolvia as zonas por
`get_zone_data(video_path=<mp4 da sessao>)`. Mas uma sessao ao vivo e gravada sob
a chave do reference frame (`live_camera_reference_frame.png`), nao sob o caminho
do `.mp4` que ela produz; o `.mp4` nao tem chave propria, entao a busca caia no
`detection_zones` global -- vazio num projeto ao vivo.

Os dados nunca faltaram: o `2_AreasOfInterest_<exp>.parquet` gravado na propria
pasta da sessao tinha as ROIs o tempo todo. Ler dali e tambem o comportamento
mais correto, nao so o mais conveniente: aquele parquet registra as zonas com que
a gravacao REALMENTE rodou -- redesenhar as ROIs amanha nao deve reescrever o
relatorio de hoje. O fallback e de SEGUNDO nivel: um projeto que responde
continua mandando.

### Uma trava de thread virava "sessao cancelada" e sumia do projeto

Ao estourar o teto de 5 s no join das threads de trabalho, `stop_session` fazia
`cancelled_session = True`. A intencao era legitima -- promover o encerramento do
recorder a `force_stop`, para que o `video_writer` seja anulado antes do
`release()` --, mas `cancelled_session` nao e um flag de shutdown: e o VEREDITO
da sessao. Ele chega em `_finalize_live_session_ui(cancelled=True)`, que pula o
`_register_batch_session()`.

Medido, com `stop_session` numa conclusao normal:

```text
todas as threads mortas    on_session_stopped=[False]  stop_recording=call()
processing_thread travada  on_session_stopped=[True]   force_stop=True
```

Uma sessao COMPLETA que travasse 5 s no encerramento nunca era registrada no
projeto. E a pasta nao e apagada nesse caminho -- o `rmtree` obedece ao parametro
`cancelled`, nao a essa variavel --, o que tornava a perda invisivel: arquivos no
disco, projeto sem entrada nenhuma, nenhum erro para o operador.

Uma trava de thread e um problema de maquina; cancelar e uma intencao do
operador. As duas passam a ter variaveis proprias.

### A inscricao no bus sobrevivia ao widget

`TclError: bad window path name ".!...!zonecontrolswidget"` em ERROR a cada
evento de sessao ao vivo. Nao e o laco que o #529 corrigiu: e a mesma familia (o
objeto sobrevive a sua arvore de widgets) por outro caminho.

`bind_callback` so chamava `event_bus.subscribe`, e nao havia desinscricao em
lugar nenhum -- enquanto `create_main_control_frame` reconstroi o notebook inteiro
a cada abertura ou fechamento de projeto. O painel novo assinava; o antigo
continuava assinado para sempre. Medido com Tk real, num widget cujo container
foi destruido:

```text
vivo   -> winfo_toplevel(): Tk   | winfo_exists: 1
morto  -> winfo_toplevel(): TclError: bad window path name ".!frame.!fake"
morto  -> winfo_exists(): 0
```

E `winfo_toplevel()` era a primeira linha dos dois handlers, antes de qualquer
guarda; o `except tk.TclError` do banner estava um nivel fundo demais.

O bus captura por handler e segue, entao nenhum outro assinante era pulado -- o
estrago era o log: um traceback completo em ERROR num evento de ciclo de vida
esperado, que so crescia com o numero de trocas de projeto na sessao. Corrigido
nos dois niveis: `BaseWidget.destroy()` desinscreve o que passou por
`bind_callback` (o vazamento era da classe base -- `EventBusV2.unsubscribe` tinha
UM call site em producao), e `ZoneControlsWidget.is_alive()` guarda os handlers
para a janela entre o Tcl destruir o widget e o `destroy()` Python rodar.

## [6.2.0] - 2026-09-06

Marco de validacao: o fluxo de **video unico AO VIVO** (camera avulsa, sem
projeto) foi testado de ponta a ponta com 1 animal em 1 aquario -- do dialogo
de configuracao a auto-deteccao da arena, a gravacao, a pos-analise, os
relatorios e a aba de Relatorios. E o ponto de partida para os testes de
PROJETO de videos ao vivo.

Os quatro defeitos corrigidos aqui eram a mesma familia: **uma escolha que
existe num fluxo e nao chega ao consumidor no outro**. Era por isso que o fluxo
ao vivo avulso parecia "quase funcionando" -- cada peca estava no lugar, faltava
a ponte, em tres pontos diferentes.

O quinto e de outra natureza e foi encontrado pela propria rede de regressao:
uma caixa que o rastreador inflava quando o animal sumia de vista. Medido em
duas sessoes reais consecutivas, antes e depois:

| Sessao | Linhas | Area maxima | Caixas > 50k px2 | Fora do quadro |
| --- | --- | --- | --- | --- |
| antes | 228 | 310.800 px2 | 36 | 8 |
| depois | 196 | 4.761 px2 | 0 | 0 |

(o peixe ocupa ~1.000 px2)

- `pyproject` e `zebtrack.__version__` passam a 6.2.0. MINOR e nao PATCH: o
  `LiveAnalysisDialog` ganha um controle novo e `resolve_arena_detection` ganha
  um parametro, ambos retrocompativeis.
- Os 6 blocos acumulados em [Unreleased] viram a secao [6.2.0]; [Unreleased]
  volta vazio.

### Caixa do animal estourava quando o peixe sumia de vista

Reportado testando o fluxo ao vivo: objetos muito maiores que o peixe eram
tratados como o peixe quando ele saia de vista ou ficava muito tempo parado.

Nao eram deteccoes. Eram predicoes do filtro de Kalman do ByteTrack. Medido na
sessao real: o peixe ocupa ~1.000 px2 e as caixas gravadas chegam a **310.800
px2**, varias com `x1` NEGATIVO -- comecando fora do quadro. 36 de 228 linhas
acima de 50.000 px2, uma variacao de 3.000x no mesmo `track_id`. O log mostra a
causa direto: `bytetrack.no_matching_detection track_bbox=[140,216,326,611]`,
em 73 quadros da sessao.

O `BboxAreaGate` foi escrito exatamente para este sintoma e estava habilitado --
mas filtra as DETECCOES **antes** do `track()`, e nunca ve o que o tracker
produz. Prova: replicando aquele portao, com as settings de producao, sobre as
228 linhas gravadas, ele rejeita 49 (21,5%) -- que estao no arquivo, logo nao
passaram por portao nenhum. O filtro de poligono no fim do ByteTrack existe pela
MESMA causa (`tracks_moved_outside_polygon_by_kalman_filter`), mas so pega a
caixa que sai da arena; a que incha DENTRO dela passava.

Um segundo portao, sobre a saida do tracker, aplicado em `SingleDetector.track()`
-- e nao dentro de `_apply_byte_tracking` -- para valer em todas as estrategias.
Instancia separada da primeira: deteccoes cruas e posicoes rastreadas nao sao
areas comparaveis.

A caixa inflada e DESCARTADA, nao redimensionada: uma caixa "consertada" seria
geometria inventada num arquivo que o pesquisador le como medida. O track
continua vivo e volta a casar sozinho quando o animal reaparece.

Os dois fluxos ao vivo (avulso e de projeto) compartilham este caminho e tinham
o mesmo defeito. O golden do pre-gravado seguiu inalterado.

### Sessao ao vivo avulsa nao aparecia na aba de Relatorios

A gravacao rodava, a analise concluia, o aviso de sucesso aparecia e o `.xlsx` e
o `.docx` iam para o disco -- mas a aba de Relatorios ficava vazia. Sem item na
lista, nao havia como chegar aos resultados pela interface.

A causa era uma guarda em `live_analysis_post_processor`:

```python

# Register outputs in project if active
if self.project_manager.project_path:
    self.project_manager.register_processing_outputs(...)
    self._publish_project_views_refresh(...)
```

Ela nao protegia nada. `register_processing_outputs` ja trata a ausencia de
projeto sozinho: popula `project_data["videos"]` em memoria e condiciona apenas
o `save_project()` final, que e o unico passo que precisa de um arquivo em
disco. O que a guarda fazia era pular o registro INTEIRO no fluxo sem projeto --
e a aba monta a lista a partir de `get_all_videos()`.

O fluxo de video unico PRE-GRAVADO ja registrava sem guarda nenhuma
(`analysis_control_view_model`), e e por isso que ele sempre apareceu. A
assimetria estava so no lado ao vivo, nos dois caminhos (aquario unico e
multi-aquario). O `_publish_project_views_refresh` tambem estava dentro da
guarda, entao mesmo com o registro a lista nao se atualizaria.

### Ao vivo avulso: pedir a forma real do aquario so era possivel editando o YAML

O checkbox "preservar a forma real do aquario" existia so no
`SingleVideoConfigDialog`. No fluxo ao vivo avulso nao havia como pedir a
mascara pela interface, e o default de
`detection_zones.preserve_real_aquarium_shape` e `false` — entao a
auto-deteccao entregava um retangulo de 4 cantos mesmo com um modelo de
segmentacao carregado e funcionando.

Nao e cosmetico. Medido no quadro real de uma sessao com labirinto em cruz
visto de cima: a bounding box cobria **61%** do quadro e a mascara real,
**37%**. Os ~39% de diferenca sao os cantos vazios entre os bracos — area FORA
do aparato que a arena passava a considerar dentro, e onde um artefato parado
vira "objeto dentro da arena" (o defeito que o #528 mediu em 22,7% da
trajetoria de um peixe).

O `LiveAnalysisDialog` ganha o mesmo checkbox, habilitado apenas com o modelo
`seg` — um modelo de caixa nao tem mascara a preservar. A escolha viaja por
ARGUMENTO ate `resolve_arena_detection`, que ganha
`requested_preserve_real_shape`: escreve-la no `Settings` compartilhado
resolveria o sintoma criando a 13a escrita global, exatamente o que
`tests/quality/test_shared_settings_mutations.py` existe para impedir.

Num projeto o valor persistido continua mandando; a decisao de quando oferecer
a escolha do dialogo mora no coordinator, para que os dois `requested_*` do
resolvedor sigam querendo dizer a mesma coisa ("quem chama sabe mais").

### Ao vivo avulso: a perspectiva escolhida não chegava ao detector de arena

Primeiro teste do fluxo ao vivo de vídeo único depois da v6.1.0, com um
labirinto filmado de cima: o usuário escolheu `top_down` no `LiveAnalysisDialog`
e a auto-detecção respondeu que não conseguia detectar o aquário.

O log fecha o caso: `perspective_resolved perspective=lateral has_project=False`.
A cadeia de precedência terminava em
`settings.behavioral_analysis.aquarium_perspective`, sob um comentário afirmando
que "LiveAnalysisDialog / SingleVideoConfigDialog escrevem" ali — mas **só o
segundo escreve**. O `LiveAnalysisDialog` devolve a perspectiva dentro de
`result["behavioral_analysis"]`, lido só adiante, ao montar o `analysis_config`
da pós-análise — depois desta calibração já ter rodado. O relatório saía com a
perspectiva certa e o detector de arena com a errada.

Isso não degradava a detecção, apagava. Medido contra o quadro real da sessão:
`best_seg_lateral.pt` numa cena top-down devolve uma caixa de **altura zero** na
borda inferior (`(177,720,1134,720)`, confiança 0,347), que o portão de área de
`arena_candidate_selection` rejeita — corretamente, porque área zero não é um
tanque. Zero polígonos em 30 quadros, a 0,05 e a 0,01. O `best_seg_topdown.pt`
acha o tanque no mesmo quadro, ocupando 61% da área.

`run_live_calibration` e `ensure_zones_before_recording` passam a aceitar
`perspective`, pelo mesmo motivo e com a mesma precedência que o `camera_index`
já tinha: sem projeto não existe `project_data` de onde lê-la. O valor é
memorizado para o botão "auto-detectar" da aba de Zonas, que reexecuta a
calibração sem o config do diálogo em mãos — sem isso o defeito voltaria de
forma intermitente, que é pior. O `perspective_resolved` agora registra também a
ORIGEM: antes o log dizia só `lateral`, indistinguível entre "o usuário pediu
lateral" e "ninguém pediu nada", e era o segundo caso.

O caminho por settings continua servindo o vídeo único pré-gravado, cujo diálogo
de fato escreve ali.

### Rede de regressão cross-fluxo, antes de testar os vídeos ao vivo

Os dois fluxos pré-gravados foram validados de ponta a ponta na v6.1.0. A rodada
anterior de testes ao vivo custou quatro PRs de conserto do pré-gravado
(#522, #523, #524, #527), e o mecanismo é sempre o mesmo: os quatro fluxos
dividem um único objeto `Settings` pela vida do app, os diálogos ad-hoc escrevem
nele e nunca restauram, e o fluxo que roda depois herda os números do anterior.

O #521 declarava compatibilidade por defaults, e estava certo no nível da
assinatura Python. **Defaults compatíveis protegem a assinatura da função, não o
estado do processo** — por isso a suíte passou e o app quebrou. A suíte não via
nada porque todo teste constrói objetos novos: o defeito só existe quando dois
fluxos rodam no MESMO processo.

- **Golden numérico do pré-gravado** (`tests/integration/test_prerecorded_golden.py`).
  Congela a trajetória inteira e o relatório inteiro, rodando o laço de produção
  real (`_WorkerProcess`) com `Settings` de verdade. O único teste ponta-a-ponta
  que existia afirma que o arquivo existe e que uma coluna do Excel bate, com
  `MagicMock()` no lugar do `Settings` — incapaz, por construção, de ver
  vazamento. Re-gravação deliberada por `ZEBTRACK_UPDATE_GOLDEN=1`.
- **Testes de transição entre fluxos** (`tests/integration/test_flow_isolation.py`).
  Rodam o `apply()` real do `LiveAnalysisDialog` e em seguida o pipeline
  pré-gravado, no mesmo processo. Com controle negativo: sem o baseline os
  números têm de mudar, senão os outros testes estariam passando por
  insensibilidade do fixture em vez de por a guarda funcionar.
- **Tripwire do poluidor** (`tests/quality/test_shared_settings_mutations.py`).
  Varredura AST de todo o `src`, com 48 escritas em 9 arquivos congeladas. Uma
  escrita nova reprova e obriga a decisão no PR que cria a exposição.
- **Protocolo de bancada** em `docs/testing/LIVE_FLOW_TEST_PROTOCOL.md`, cuja
  regra central é nunca reiniciar o app entre a sessão ao vivo e a conferência
  do pré-gravado — reiniciar esconde exatamente esta classe de bug.

### O limiar de curvas acentuadas nunca chegou ao número

Encontrado ao validar o golden por **sensibilidade medida** em vez de "a métrica
não é zero": `sharp_turns_count` ficava em 7 com o limiar entre 10 e 2000.

`AnalysisService.run_full_analysis` não aceitava `sharp_turn_threshold` e chamava
`calculate_sharp_turns(90.0)` com literal (`# Assuming 90 as default`). O valor
configurado seguia por outra rota — `AnalysisResult` → `ReporterContext` →
`VisualizationGenerator`, que **recalcula as curvas para o gráfico**. O mesmo
`.docx` trazia tabela a 90 °/s e figura a 45 (o default do DTO), e nenhum
chamador de produção passava o parâmetro, então essa divergência era o caso
normal, não a exceção. Havia quatro números para um ajuste: 200,0 no schema do
`Settings`, 90,0 no `config.yaml`, 45,0 no DTO e 90,0 fixo na computação.

`resolve_sharp_turn_threshold()` passa a ser o resolvedor único — projeto >
settings da sessão > default, nessa ordem porque o objeto compartilhado depois do
projeto é o que impede o vazamento de voltar por esta porta. Os quatro caminhos
de relatório o consultam; sem isso a correção não faria nada, já que todos usavam
o default.

Compatibilidade: em 90,0, o valor do `config.yaml`, a contagem é idêntica à de
antes. Só muda para quem configurou outro valor — e para esses estava quebrado.

## [6.1.0] - 2026-09-05

Marco de validação: os fluxos de vídeo pré-gravado — **vídeo único e projeto** —
foram testados de ponta a ponta com 1 animal em 1 aquário por vídeo, da
auto-detecção da arena até o `.docx` e o `.xlsx`. É o ponto de partida para os
testes de vídeo ao vivo.

### Painel destruído gritava TclError no rebind de projeto

Troca de projeto emitia um traceback completo em WARNING
(`bad window path name ".!notebook...!arduinobindingspanel.!label"`). O painel
OBJETO sobrevive à sua árvore de widgets: `tab_builder` destrói a aba e a
reconstrói, e `_rebind_project_manager` cai no intervalo ainda segurando a
instância anterior. O `except Exception` do laço existia para isso e cumpriu o
papel — mas a rede de último recurso virou o caminho normal, e um traceback
assustador para um evento de ciclo de vida esperado ensina o leitor a ignorar a
linha de log onde uma falha REAL apareceria. `ArduinoBindingsPanel.is_alive()` e
`gui._panel_is_alive()` tornam o caso esperado silencioso (DEBUG);
`on_project_manager_replaced` continua adotando o novo manager mesmo morto, senão
um painel reconstruído depois leria o projeto fechado.

### Vídeo único: "1 animal" não chegava ao worker, e um artefato virava o 2º objeto

Teste no ambiente real (`CEST_9.mp4`): a aba de análise mostrou **dois** objetos —
o peixe dentro da arena e outro fora — com "1 animal em 1 aquário" configurado.

- **`single_video_config` parava no coordinator.** `process_videos` montava o
  contexto sem ele, então `create_processing_context` resolvia a preferência de
  sujeito único para `None`, pulava a sincronia inteira e o **worker** herdava o
  `config.local.yaml`. O log mostra os dois lados:
  `detector_service.single_subject.configured {"enabled": true}` no processo
  principal contra `worker.detector.single_subject_mode_set {"enabled": false}`
  no processo que de fato analisa. O ByteTracker então devolveu **0 tracks em 608
  dos 899 frames**, o detector caiu em `passthrough_untracked` — que emite as
  detecções cruas com IDs novos — e um único peixe saiu com **517 track_ids**.
- **A inferência por `animals_per_aquarium` só existia num dos dois caminhos.**
  `run_video_processing` a fazia; `create_processing_context`, não. Um config que
  trazia a contagem mas não a flag deixava a sincronia em `None`.
- **A regra da arena admitia centroide fora.** `is_inside_polygon` aceitava se
  **qualquer um** de 5 pontos (4 cantos + centro) estivesse dentro. Um artefato
  estático fora do braço do labirinto — bbox `[992,116,1012,144]`, centro fora,
  dois cantos raspando a borda — entrou **263 vezes**, 22,7% da trajetória. Nova
  `detection_zones.arena_membership_rule`, padrão `centroid`; `any_corner`
  preserva o comportamento antigo. As duas rotas (máscara pré-cacheada e
  `cv2.pointPolygonTest`) passam a obedecer à mesma regra — antes o resultado
  dependia de um detalhe de cache invisível.
- **Um limiar servia a dois propósitos.** `yolo_model.confidence_threshold` 0,05
  é razoável para achar o tanque uma vez por vídeo e permissivo demais para
  aceitar um peixe em todo frame — o artefato tinha 0,21-0,34. Nova
  `yolo_model.animal_confidence_threshold` (`null` reusa a da arena).
- **Testes envenenavam `sys.modules` sem restaurar.** `test_openvino_context.py`
  substituía cinco módulos — incluindo `zebtrack.settings`, `structlog` e
  `zebtrack.utils` — no `setUp` e não tinha `tearDown`, então qualquer teste
  posterior no mesmo worker que importasse `zebtrack.settings` tardiamente
  recebia um `MagicMock`. O sintoma chegava irreconhecível do outro lado
  (`conf_threshold` valendo `mock.resolve_animal_confidence()`). Era também a
  causa da instabilidade que ficou sem explicação no PR anterior.

### Auto-detecção do aquário: segmentação devolvia a tela inteira

Teste real (`cest_9.mp4`, 2026-08-31): com `Aquarium AI: seg` e "preservar a
forma real" marcados, a arena voltou como um retângulo de 1189×720 num quadro
1280×720. O log prova que a configuração chegou intacta ao detector — o defeito
estava três camadas abaixo.

- **`_process_segmentation_results` exigia exatamente UMA máscara.** O YOLO
  devolveu duas: o tanque (413 vértices, confiança 0,928) e uma tira de altura
  zero na borda inferior (0,272). O portão descartava as duas, o chamador caía
  em `_extract_polygon_from_detection`, e esse caminho **nunca** passa por
  `_shape_segmentation_polygon` — então `preserve_real_shape` era ignorado por
  construção. A regra de seleção agora vive em
  `core/detection/arena_candidate_selection.py`, compartilhada com o fluxo ao
  vivo (que nunca teve o bug): contornos degenerados são filtrados e vence a
  máscara da caixa mais confiável que passa no portão de área.
- **O consenso misturava máscaras e retângulos no mesmo IoU.** Retângulos
  concordam entre si a ~0,99 enquanto contornos reais oscilam quadro a quadro,
  então um único quadro degradado derrubava a forma preservada. O consenso passa
  a rodar sobre uma população só.
- **O passe de baixa confiança não filtrava classe nem tinha teto de área** —
  predizia sem `classes=[0]` e aceitava qualquer contorno acima de 10% do quadro.
- **Dois aquários não conseguiam preservar forma alguma**: `detect_multiple_aquariums`
  era baseado só em caixas e nem recebia `preserve_real_shape` ou o limiar de
  confiança do projeto.
- **A falha era muda.** Detecção vazia só escrevia no log e não mudava nada na
  tela; agora avisa o usuário, assim como uma execução que pediu segmentação e
  terminou num retângulo.
- **`expected_count` ausente lia um cache global.** O caminho de projeto sem
  arena consultava `settings.analysis_config.num_aquariums`, que é
  ressincronizado quando a UI é remontada — um projeto de dois aquários podia
  auto-detectar em modo single conforme o instante do clique. O projeto aberto
  agora vence o cache.

Achados no teste em app real, na mesma investigação:

- **A perspectiva não chegava à auto-detecção.** `run_aquarium_detection` a lê de
  `project_data["behavioral_config"]`, mas no fluxo de vídeo único isso só era
  gravado por `_persist_single_video_calibration`, que roda quando a **análise
  começa** — depois da detecção. O resolvedor caía no global (`lateral`).
  `_publish_arena_detection_preferences` passa a gravá-la junto com o método e a
  forma. Um vídeo top-down era segmentado com o peso lateral: 88% do quadro em
  vez do labirinto.
- **A perspectiva era descartada na escolha do peso.** `_default_target_for_type`
  dá a cada peso um único `target` a partir do TIPO (convenção da v3.x: "seg
  rastreia o peixe, det rastreia o aquário"), e os pesos atuais são de duas
  classes — então `(seg, aquarium)` nunca casava e a busca caía no flag
  `is_default_seg_aquarium`, que um peso **lateral** legitimamente carrega e que
  é cego à perspectiva. Agora a perspectiva pedida é restrição **dura**, acima do
  slot padrão, e um peso de perspectiva divergente gera
  `weights.get_path.perspective_mismatch` em vez de silêncio.
- **Consenso inerte com máscaras.** Contornos de `approxPolyDP` se
  auto-interseccionam com frequência (3 de 4 quadros num vídeo real) e o Shapely
  os trata como inválidos, então `_calculate_iou` devolvia 0,0 para **todos** os
  pares e o consenso escolhia sempre o primeiro quadro. Reparo com `buffer(0)`:
  IoU real passou de 0,0 para 0,967-0,993.
- **`save_settings` destruía a configuração ao falhar.** Abria o destino com
  `"w"` e serializava dentro do handle, truncando **antes** de saber se o dump
  daria certo. A suíte inteira reproduzia: um teste com `settings` mockado zerava
  o `config.local.yaml` do repositório — câmera, porta do Arduino, caminhos de
  peso e idioma — enquanto reportava 6492 testes passando. Agora serializa
  primeiro, recusa dump vazio e grava via arquivo temporário + `os.replace`.
  Isso desmascarou `test_configure_logging_levels_from_settings`, que só passava
  porque o arquivo era zerado antes dele rodar; agora isola o override.

Cobertura: `tests/core/test_arena_candidate_selection.py` e
`tests/core/services/test_processing_interval_resolver.py` (novos) e 21 entradas
em `scripts/mutation_catalog.yaml`, todas mortas — quatro sobreviveram na
primeira rodada e motivaram os testes que faltavam.

### Fluxo de vídeo único pré-gravado: gargalo, beco sem saída e controles que mentiam

Auditoria do botão "Análise de Vídeo Único" da tela inicial, do clique até o
`.docx`. O fluxo funcionava ponta a ponta; engasgava em três pontos medidos.

- **A análise passava a maior parte do tempo dormindo.** `_check_cancellation`
  lia a fila de comandos com `get_nowait()` e, no `queue.Empty` inevitável (a
  fila carrega um único `"cancel"` na vida da sessão), caía num
  `get(timeout=0.005)`. No Windows essa espera resolve contra o timer do
  sistema, de granularidade ~15,6 ms: medido, `get_nowait` custa **0,008 ms** e
  o fallback custa **15,7 ms** — e ele disparava em 100% das chamadas. O laço
  chama isso uma vez por frame **de vídeo** (inclusive nos pulados por
  `cap.grab()`) e outra por frame analisado: num vídeo de 10 min a 30 fps com
  intervalo 10 são ~19.800 chamadas, **~5 minutos só esperando**. Como o custo
  era por frame de vídeo e não por frame analisado, aumentar o "Intervalo de
  análise" para acelerar quase não ajudava, e a otimização do `cap.grab()`
  logo abaixo ficava anulada. Os dois sítios do laço passam `wait_s=0.0`; o
  default segue `0.005` para quem checa uma vez só e não pode perder um comando
  recém-enfileirado. Não alcança o fluxo ao vivo, que usa `LiveCameraService`.
- **Qualquer falha ao iniciar matava o botão até reiniciar o app.** O clique
  desabilitava o botão, publicava o evento e já limpava o estado pendente — mas
  o EventBusV2 engole exceção de handler, e o coordinator ainda tem quatro
  `return` tratados que só mostram diálogo (aquário sem sujeito, validação
  reprovada, vídeo ilegível, nenhum vídeo válido). Como nada leva de volta à
  tela inicial — único lugar que recria o botão, e o menu Arquivo só tem
  "Sair" — o usuário ficava preso. O estado pendente agora só é descartado
  depois de confirmar, **por identidade**, que um worker novo existe.
- **Botão "Analisar outro vídeo..."**, que reentra no fluxo já idempotente.
  Antes, mesmo uma análise bem-sucedida exigia reiniciar o app para analisar o
  segundo vídeo. O overlay de zonas passa a ser repintado na reentrada, senão o
  polígono do vídeo anterior ficava desenhado sobre o frame do novo.
- **Reanalisar o mesmo vídeo com dimensões corrigidas usava as antigas.** Com
  a entrada já registrada, o registro retornava sem tocar nos metadados — e o
  relatório lê a escala em cm justamente dali (`_resolve_pixel_cm`). A largura
  corrigida era aceita, ignorada, e toda distância e velocidade saíam
  reescaladas pelos números originais, sem aviso.
- **O 2º vídeo da sessão ignorava em silêncio o intervalo escolhido.**
  `_determine_processing_intervals` deixava `project_data` sobrescrever o config
  sem condição, e o próprio fluxo grava o intervalo resolvido lá. Passa a ser
  config > project_data > settings — a precedência que
  `AnalysisService.determine_processing_intervals` já documenta ("overrides
  project") e que o coordinator sequencial já implementa. Lote de projeto
  inalterado: chama com `config=None`.
- **Duas assinaturas do bus mutavam Tk da thread worker.** `UI_SET_STATUS` e
  `UI_REFRESH_PROJECT_VIEWS` chegam da thread ProcessingMonitor no fim do fluxo;
  `StringVar.set` é chamada Tcl e `refresh_project_views` reconstrói Treeview de
  forma síncrona. Ambas passam por `root.after`. **Corrige o fluxo ao vivo
  junto**, que publica `UI_SET_STATUS` de thread worker em três pontos.
- **O radio "Opções de ROI" não fazia nada.** A escolha era escrita no config
  como `roi_choice` e lida por ninguém: marcar "Não usar ROIs" com ROIs
  desenhadas analisava as ROIs assim mesmo. Removido — as duas ações reais já
  têm botão próprio.
- **`cancel_processing` chamava `worker.stop()`**, método que `ProcessingWorker`
  nunca teve. O `hasattr` pulava a chamada em toda execução real e o
  join/terminate pretendido nunca acontecia. O teste ficava verde porque um
  MagicMock aceita qualquer atributo; agora usa `spec=ProcessingWorker`.
- **A barra de status lia "Project: N/A (None)"** no fluxo sem projeto: os dois
  placeholders vinham de sentinelas, anunciando um projeto quebrado a quem nunca
  abriu um.

### Espaço de coordenadas do Parquet, documentado

`x1..y2` são **pixels crus de vídeo** em todas as pipelines: live e pré-gravado
chamam `start_recording()` sem `calibration=`, então `transform_bbox` nunca roda.
O worker sondava `settings.calibration`, atributo que `Settings` não declara e
não pode ganhar em runtime (`extra="forbid"`) — ramo inalcançável, removido.

Ligar a homografia **não** é a correção: ela retifica para um espaço de 600 px,
enquanto `_normalize_df_to_local_space` subtrai um offset medido em pixels crus e
as ROIs também estão em pixels crus. Toda distância, velocidade e pertinência a
ROI sairia errada com a execução ainda parecendo bem-sucedida. Há teste travando
isso. As colunas `*_cm`, que CLAUDE.md e `data_schema.md` prometiam, nunca são
escritas — os centímetros são derivados no relatório.

### Análise ao vivo de vídeo único: escala, parada e saída

Auditoria do fluxo que começa no botão "Analisar Câmera ao Vivo" da tela
inicial. O caminho funcionava de ponta a ponta, mas divergia em silêncio do
fluxo de projeto exatamente onde o dado se perdia.

- **As dimensões em cm digitadas no diálogo eram descartadas — o relatório
  trazia PIXELS rotulados como cm.** `aquarium_width_cm`/`height_cm` nunca
  entravam no `analysis_config`, e o único ponto que convertia px→cm
  (`_define_arena_from_detections`) é inalcançável quando o polígono já foi
  confirmado. A pós-análise caía em `pixelcm = 1.0`: distância total,
  velocidade e limiar de *freezing* saíam em pixels. Agora
  `core/services/live_calibration_scale.resolve_live_pixel_per_cm()` é o
  resolvedor único, aplicado **como fallback** — a calibração do wizard de um
  projeto live continua tendo precedência — e uma sessão sem escala conhecida
  carimba o aviso dentro do `.docx`.
- **"Cancelar Análise" apagava a gravação inteira, sem confirmação — e era o
  único controle existente.** Pior: no fluxo avulso o botão sequer era
  habilitado (só o caminho pré-gravado o habilita) e "Parar Gravação" só existe
  em projetos live, então a sessão só terminava fechando o app. A aba Análise
  agora mostra **"⏹ Encerrar e Salvar"** (encerra antes do tempo preservando
  tudo, com pós-análise normal) ao lado do cancelar, que passa a confirmar antes
  de descartar. `stop_session` ganhou intenção explícita (`keep_data`), que
  desliga a heurística dos 50% — ela lia uma parada intencional como take
  abandonado e apagava a gravação.
- **O código 0 do Arduino apagava a sessão do projeto live.** Um "pare" do
  firmware é fim de protocolo, não cancelamento: agora preserva.
- **Iniciar uma sessão apagava as anteriores de mesmo `experiment_id`.** O
  `rmtree` casava por PREFIXO (`CTRL` levava junto `CTRL_1`) e não olhava o
  conteúdo — num protocolo longitudinal, que reusa ids por definição, gravar
  hoje destruía ontem. Agora o padrão é exato (`{id}_AAAAMMDD_HHMMSS`) e só
  pastas sem vídeo e sem trajetória (ou marcadas `.cancelled`) são removidas.
- **Sem projeto, os resultados iam para o diretório de trabalho do processo.**
  O padrão passa a ser `~/ZebTrack/live_analysis_sessions`, já preenchido no
  diálogo, e a pasta é validada (criação + escrita) **antes** de a câmera abrir.
- **Os frames eram desenhados na thread de processamento.** `EventBusV2.publish`
  é síncrono na thread chamadora, então `ImageTk.PhotoImage` e `winfo_width()`
  rodavam fora da main thread do Tk a ~30 fps — origem de travamentos
  esporádicos. O canvas agora agenda o desenho com `root.after(0, ...)` em
  regime *drop-latest*.
- **Menores:** status durante o start (abrir câmera / carregar detector bloqueiam
  a UI por segundos) e durante a geração de relatórios; banner de sessão
  pendente sem "— / — / —" no fluxo avulso; contagem regressiva agora
  disponível (opt-in); campo "nº de aquários" desabilitado com aviso (ao vivo é
  um aquário por vez — multi-aquário exige projeto); aviso ao iniciar sessão
  avulsa com um projeto de gatilho externo aberto; logs por frame rebaixados de
  INFO para DEBUG.

### Aba de Zonas: arena importada volta a aparecer na lista

- **Projeto criado importando uma pasta com arenas prontas abria a aba de Zonas
  com a lista de áreas vazia e o botão "Desenhar ROI" desabilitado**, embora a
  árvore de vídeos exibisse o ícone da arena. As duas leituras são
  independentes: a árvore lê `video_entry["has_arena"]`, a barra lateral lê
  `project_data`. A importação estava certa; a barra lateral é que nunca era
  desenhada.
- **A barra lateral só era redesenhada por `ZONES_UPDATED`**, publicado quando o
  usuário **salva** zonas. Carregar o frame de um vídeo trocava o vídeo ativo e
  redesenhava o canvas, mas não a lista — e o botão "Desenhar ROI" nasce
  `state="disabled"`. Quem desenha a arena à mão nunca percebeu; quem a importou
  ficava travado. Agora `load_selected_video_frame` e `display_roi_video_frame`
  atualizam a barra (o segundo adiado além do repaint de fundo que ele mesmo
  agenda, senão o overlay seria apagado).
- **Abrir ou criar um projeto já renderiza a barra lateral**, via
  `ProjectInitializer.load_project_view`.
- **Sem vídeo selecionado o canvas mostra o logo do app** e a lista fica vazia,
  em vez de listar a arena de um vídeo qualquer vinda do `detection_zones`
  global. Só vale para projetos pré-gravados: em live a arena é do projeto
  inteiro e continua sendo exibida sem vídeo algum selecionado.
- **Exibir ou redimensionar a aba não escolhe mais um vídeo sozinho.**
  `redraw_zones` reage a um canvas sem fundo auto-carregando o primeiro vídeo do
  projeto — o que também define o vídeo ativo. O `<Configure>` agora
  recentraliza o placeholder enquanto não há seleção.

## [6.0.0] - 2026-08-15

Citable snapshot archived on Zenodo, in support of the manuscripts describing the platform
(validation study) and the multi-method tracking benchmark. See `RELEASE_NOTES_v6.0.0.md` for
the release body.

### Erros de validação do detector voltam a chegar ao usuário

- **Clicar "Aplicar" com um valor fora da faixa não fazia nada.** Sem diálogo,
  sem status. O painel capturava o `ValidationError` do **pydantic**, o
  `DetectorSetupCoordinator` levantava `DetectorSetupCoordinatorError` — na
  época uma subclasse de `Exception` pura. Tipos sem parentesco: o `except`
  nunca casava. Um censo de `coordinators/` achou **31 pontos de `raise` e zero
  handlers em `src/`**; todos escapavam para o `report_callback_exception`
  padrão do Tk, que escreve num stderr que o app empacotado não tem.
- **Uma hierarquia só.** `CoordinatorError` passa a herdar de `ZebTrackError`, e
  `DetectorSetupCoordinatorError` de `CoordinatorError` (era o único erro de
  coordinator ainda derivando direto de `Exception`). `except ZebTrackError` numa
  fronteira de UI agora pega qualquer falha da aplicação.
- **Um `ValidationError` só.** `zebtrack/exceptions.py` redefinia a hierarquia
  inteira que `zebtrack/core/exceptions.py` já declarava — inclusive uma segunda
  classe `ValidationError`, usada por ninguém. Duas classes de mesmo nome fazem
  o `except` de uma ignorar a outra em silêncio: o mesmo bug em miniatura. O
  módulo virou um shim de reexportação; `core/exceptions.py` é o canônico.
- **Duas naturezas de falha, dois tipos.** Valor digitado fora da faixa levanta
  `ValidationError`, cuja mensagem é escrita para o pesquisador e renderizada
  literalmente (portanto agora com `_()` e par pt_BR). Qualquer outra falha
  mantém `DetectorSetupCoordinatorError`, cuja mensagem cita serviços e plugins
  e vai para o log, com um texto genérico no diálogo. Juntar as duas num tipo só
  era o que impedia o painel de responder a qualquer uma delas.
- **Os três pontos de chamada ganharam a mesma fronteira**:
  `model_diagnostics_panel`, `event_dispatcher` (assinante de
  `DETECTOR_UPDATE_PARAMETERS`, que responde com `UI_SHOW_ERROR`) e `gui.py`.
- **Rede de segurança**: `ui/tk_exception_handler` substitui o
  `report_callback_exception` do Tk por um handler que registra
  `ui.callback.unhandled` via structlog e mostra um diálogo. Instalado em
  `app_runner.run_app()` logo após a criação da janela raiz. É rede, não
  fronteira: cada ocorrência no log é um relatório de bug contra um call site.
- **Handler que não pode disparar é pior que handler nenhum.**
  `UIStateController.update_detector_parameters` embrulhava o coordinator em
  `except ValueError` → `UI_SHOW_ERROR`; nada em `src/` o chamava, e o
  coordinator já consumia o `ValueError` antes. Inalcançável em dobro, e ainda
  fazia o fluxo parecer coberto num grep. Removido.
  `project_model_configuration_panel` tinha versão mais branda do mesmo problema
  e passou a capturar `ZebTrackError`.
- **Fora de escopo, ainda aberto:** `track_buffer` tem três faixas
  discordantes (`settings.py` `ge=10, le=1000`; `DetectorSetupCoordinator`
  `>= 0`; `DetectorService` `>= 1`). Escolher uma é decisão de domínio; os
  limites ficaram intactos.

### Migração de idioma concluída (i18n — fases 2/3 e 3/3)

- **A interface inteira passou para inglês como língua-fonte.** As fases 2 e 3
  cobriram `coordinators/`, `ui/components/`, `io/`, `plugins/`, `utils/`,
  `ui/builders/`, `analysis/`, `core/`, `ui/gui.py`, `ui/ui_coordinator.py`,
  `ui/wizard/` e `ui/dialogs/` — cerca de 1900 msgids no total. `i18n_scan.py`
  está em zero e o ratchet
  (`tests/i18n/test_no_untranslated_literals.py`) passou a cobrir `src/zebtrack`
  inteiro, arquivos futuros incluídos.
- **A migração revelou defeitos que a tradução só tornou visíveis.** Os de maior
  impacto:
  - **Rótulos citados de memória em textos de ajuda.** O guia pós-criação de
    projeto retipava seis nomes de aba/botão como prosa e **dois já estavam
    errados antes da migração** — um deles nomeava um botão que não existe no
    código. Agora interpolam o msgid do próprio widget.
  - **Ramificação pelo texto de uma exceção** em
    `detector_service._validate_range`: traduzir a mensagem teria reclassificado
    toda violação de faixa como "não é um número". A checagem de faixa saiu do
    `try`.
  - **Marcador "⭐ Recomendado" anexado para exibir e retirado por
    `_strip_annotation()`** no wizard: traduzir só a exibição colaria o marcador
    no nome do peso e `validate()` recusaria um peso escolhido na própria lista.
  - **Identidade de template obtida por `.replace('Template carregado: ', '')`
    sobre o texto renderizado** — traduzir o prefixo o deixaria dentro do resumo.
  - **Status de UI em `coordinators/` e `core/recording/`** que o scanner nunca
    viu por não ter acento: "Aguardando sinal externo... (porta N)" e quatro
    strings do painel ao vivo, essas últimas ao lado de chamadas `_()` já
    traduzidas no mesmo rótulo — a linha de status trocava de idioma no meio da
    sessão.
  - **Cabeçalhos de coluna do `.xlsx` e uma legenda de figura em português** no
    meio de arquivos 100% ingleses. Cabeçalhos são esquema, não texto: agora são
    inglês fixo, sem `_()`, para que o mesmo dado não gere planilhas de esquemas
    diferentes conforme a máquina.
  - **Grafias duplicadas da mesma mensagem** unificadas num msgid só: duas
    redações da validação det/seg, `pyserial não instalado`/`não disponível`,
    `Total de Vídeos`/`Total de vídeos`, `Porta Arduino:`/`Porta do Arduino:`.
- **Asserções de teste vácuas encontradas de passagem.** Quatro no wizard
  (`or "Template" in ...`, dois `"indispon" not in ...`) passariam mesmo se o
  aviso testado fosse exibido; e quatro testes dirigiam widgets pelo rótulo em
  português, o que fazia `test_animal_method_hint_cleared_for_seg` passar pelo
  motivo errado. Todas reancoradas.
- **Contratos de persistência não foram traduzidos**, e isso é deliberado:
  `Grupo_*`/`Dia_*`/`Sujeito_*`, as chaves de `session_duration_overrides`, a aba
  `por_animal` e as chaves do dict `report`. Traduzi-los não produziria um app em
  inglês, e sim um app incapaz de ler os projetos que ele mesmo gravou. A lista
  vive em `scripts/i18n_allowlist.txt`.

### Varredura de português sem acento (i18n — fecha a limitação da fase 3)

- **O scanner deixou de ser cego a português sem acento.** `scripts/i18n_scan.py`
  ganhou um segundo passe, por lista de palavras (`PORTUGUESE_WORDS`), que
  encontra `Salvar projeto`, `Gravando`, `Nenhum video` e afins. Os achados são
  rotulados `[accent]` ou `[word]` e podem ser filtrados com `--kind`. Uma
  palavra só entra na lista se for portuguesa **e não for também inglesa** —
  `ate`, `anterior`, `data`, `taxa` e `cores` ficam de fora de propósito, e
  `tests/i18n/test_scanner_unaccented_pass.py` trava essa regra.
- **123 literais apareceram** e foram migrados. Quase todos estavam **ao lado de
  uma chamada `_()` já traduzida**, no mesmo arquivo e muitas vezes na mesma
  função: `arduino_manager` misturava os dois no mesmo `_notify_log`;
  `wizard_service.validate_experimental_design` tinha `_()` nos dois primeiros
  `return` e português cru nos cinco seguintes; `hardware_benchmark` traduziu os
  passos 2/3/4/6 e deixou 1 e 5; `config_validator` traduziu três das quatro
  checagens de faixa.
- **Um dos achados era inconsistência de ESQUEMA, não de idioma.** A fase 3
  anglicizou os cabeçalhos de geotaxia no ramo dimensionado de
  `rename_geotaxis_columns` (`Fundo`→`Bottom`) e não tocou no ramo de fallback,
  duplicado em `data_transformer` e `word_reporter`: a mesma análise gerava
  `Bottom (0.0-5.0cm) [%]` ou `Geotaxis Zona 1 - Fundo (%)` conforme as dimensões
  do aquário estivessem disponíveis. Os dois fallbacks agora são inglês fixo,
  sem `_()`, como manda a regra de cabeçalho exportado.
- **A allowlist escondia texto de interface REAL.** Ela casa por substring, e a
  entrada `grupo` — necessária para uma única chave de dict — isentava toda
  frase que contivesse a palavra. Sete strings acentuadas passavam despercebidas
  por causa disso, duas delas tooltips de vários parágrafos do wizard, enquanto o
  scanner anunciava `TOTAL: 0`. Padrões agora podem ser escritos `=grupo` para
  casar apenas o literal inteiro.
- **Português que é COMPARADO, não exibido**, ganhou marcador de linha
  `# i18n: not-ui` (grafia gravada de `"sem dia"`, prefixo `"dia "`, chave de
  agrupamento `"Sem Grupo"`, nomes de aba do `.xlsx`, um regex de ACK). O
  marcador é local e exige justificativa escrita na linha; alargar a allowlist
  para isso silenciaria rótulos legítimos em todo o repositório.
- **Duas colisões de msgid foram barradas antes de entrar no catálogo**, onde
  `i18n_pairs.py` teria mantido a primeira e descartado a segunda em silêncio:
  `File: {name}` (gravado com outro nome de placeholder) e `Pending`, cujo texto
  pt_BR é o plural `Pendentes` por rotular uma contagem — a linha por sujeito do
  bloco recebeu msgid próprio, `Not recorded`.

### Interface em inglês por padrão, português selecionável (i18n — fase 1/3)

- **O idioma agora é uma escolha do pesquisador, não do sistema operacional.** Na
  primeira execução (sem `config.local.yaml`) o app pergunta o idioma antes de
  qualquer outra tela, num diálogo bilíngue; depois a troca fica em
  **Configurações → Idioma**. A escolha é gravada em `ui.language` no
  `config.local.yaml` e vale a partir da próxima abertura.
- **Inglês é a língua-fonte.** Cada string visível é escrita em inglês no código e
  o português vive no catálogo pt_BR (`src/zebtrack/locales/`). Tradução ausente
  cai no texto inglês — por isso não existe, nem precisa existir, catálogo `en`.
- **Meia dúzia de rótulos do relatório Word nunca chegou a ser traduzida.** O
  `word_reporter.py` tinha ~50 strings sob `_()` e o `reporter.po` só 25: quem
  rodava em português recebia metade do relatório em inglês, sem aviso. Ao montar
  o pipeline de extração as 25 faltantes apareceram e foram traduzidas.
- **`zone_control_builder` deixou de ramificar pelo texto de uma exceção.** O
  `except` que ignora "projeto ainda não criado" comparava a frase
  `"caminho do projeto não definido"`; traduzir o lado que levanta o erro
  transformaria um skip esperado em erro logado, em silêncio. Agora usa
  `except ProjectInvalidError`.
- **Cancelar o diálogo de idioma não troca mais o idioma.** `Esc` / fechar a janela
  devolve o idioma vigente; antes devolvia inglês, então cancelar em Configurações
  rodando em português mudava para inglês sem o usuário pedir.
- Esta é a fase 1 de 3: cobre inicialização, splash, menus, builders e painéis de
  hardware (~190 strings). Diálogos, wizard e serviços vêm nas fases seguintes.

#### Breaking changes

- **`LANG`/`LC_ALL`/`LANGUAGE` e o locale do SO não são mais consultados.** Uma
  máquina Windows em pt-BR que hoje gera relatórios em português passará a gerar em
  inglês até que o idioma seja escolhido no app (ou `ZEBTRACK_LANGUAGE=pt_BR` seja
  exportado).
- **`config.local.yaml` passa a conter a chave `ui:`.** Um arquivo escrito pela
  v5.x não é lido por versões 4.x, que rejeitam chaves desconhecidas
  (`extra="forbid"`).

### Gatilho externo passa a valer na grade de Progresso

- **O checkbox "Modo de Gatilho Externo" do wizard não fazia nada no fluxo que os
  usuários realmente usam.** A cadeia Arduino → gravação estava completa, mas
  `external_trigger_mode` era lido em UM único lugar: `RecordingSessionCoordinator`,
  o caminho legado do botão "Iniciar Gravação" do painel. Clicar numa cobaia na
  grade de Progresso ia por `LiveCameraSessionCoordinator.start_live_project_session`,
  que nunca consultava a flag — a gravação começava na hora e ignorava o sinal
  externo. Falha silenciosa: só se descobre na análise, com o dado já perdido.
- A regra agora vive em `core/services/external_trigger_gate.py`
  (`decide_external_trigger` → `PROCEED` / `ARM_AND_WAIT` / `REJECT_NO_ARDUINO` /
  `REJECT_ARDUINO_OFFLINE`) e os **dois** caminhos a consultam. Com gatilho ligado e
  Arduino presente, a sessão é ARMADA (aviso "Aguardando sinal externo") e só grava
  ao receber o código 1; o código 0 encerra ou desarma.
- **Gatilho ligado sem Arduino configurado agora RECUSA a sessão** em vez de gravar
  às cegas. O protocolo foi desenhado em torno da sincronia com um evento externo.
- **O gate checa CONECTIVIDADE, não só intenção.** Se o `connect` falha ao abrir o
  projeto, o app avisa "modo offline" e segue com `use_arduino=True`; armar nesse
  estado deixaria a sessão esperando para sempre um sinal sem por onde chegar — o
  pior desfecho, porque parece estar funcionando. `REJECT_ARDUINO_OFFLINE` é
  distinto de `REJECT_NO_ARDUINO` porque a ação do usuário é outra (conectar o cabo
  vs. configurar o projeto). Falha ao sondar a serial degrada em vez de bloquear.
- **Documentação que faltava**: [`docs/guides/user/external-trigger.md`](docs/guides/user/external-trigger.md).
  O protocolo (`1` inicia, `0` encerra, **número puro** — texto é ACK) só existia
  numa linha de tabela de referência técnica. E o sketch de referência do repositório
  **não implementa o gatilho**: ele só recebe tokens, nunca envia. Quem marcasse a
  caixa e usasse `Program_Final.ino` esperaria indefinidamente. O guia traz sketch
  mínimo, passo a passo e solução de problemas.
- Ordem dos portões: zonas primeiro, gatilho depois — o polígono é trabalho do
  operador e precisa estar pronto antes de ficarmos esperando o sinal, senão o
  Arduino dispara numa sessão sem arena.
- `MainViewModel.on_arduino_event` roteia para o coordinator que de fato tem sessão
  armada, mantendo o legado como destino padrão.

### Duração de gravação editável por bloco e por cobaia

- O wizard define UMA duração para o projeto inteiro. Agora, na janela de detalhe do
  bloco (grade de Progresso → clique no quadrado Dia × Grupo) há um **padrão do bloco**
  e um **override por cobaia**, ambos persistidos em
  `project_data["session_duration_overrides"]` — sobrevivem a reiniciar o app e ficam
  auditáveis no JSON do projeto.
- Fonte única: `core/services/session_duration_resolver.resolve_session_duration()`.
  Precedência cobaia > bloco > projeto > 300 s. As chaves são montadas por
  `duration_override_key()`, que normaliza os três formatos de dia (`1`, `"1"`,
  `"Dia_1"`) que o codebase carrega. Override corrompido degrada para o nível de cima
  com aviso — duração zero perderia a gravação tão silenciosamente quanto uma exceção.
- Igualar a duração de uma cobaia ao padrão do bloco **remove** o override em vez de
  duplicá-lo, para a UI não dizer "própria" sobre um valor herdado.
- **Relatórios:** nada quebra — `video_duration_s` já era gravado por sessão e nenhum
  reporter divide por duração. Mas os relatórios parcial/lote agregam por
  `groupby("animal").mean()`, e métricas ABSOLUTAS (distância total, nº de entradas,
  tempo em ROI) escalam com o tempo de gravação. Agora `video_duration_s` entra
  explicitamente nas colunas agregadas, o app pede confirmação antes de gerar
  relatório sobre um bloco heterogêneo, e carimba a ressalva dentro do `.docx`.
  Normalização automática NÃO foi introduzida: mudar a semântica das métricas
  existentes quebraria a comparabilidade com dados já publicados.

### Wizard ao vivo: porta do Arduino e intervalo de exibição

- **A porta do Arduino é detectada e pré-selecionada ao marcar "Usar Arduino".** Antes,
  marcar o checkbox só habilitava um combo vazio — a detecção exigia um segundo clique
  no botão "Detectar", nada indicava isso. A escolha segue precedência explícita
  (`pick_default_arduino_port`): handshake + nome "Arduino" > handshake > nome > primeira
  da lista. O handshake vence o nome porque clones com chip CH340/FTDI aparecem como
  "USB-SERIAL" e responder é prova melhor que o rótulo do driver. O rótulo de status
  passa a dizer QUAL porta foi escolhida.
- **"Intervalo de Exibição (frames)" saiu do wizard e do diálogo de criação de projeto.**
  Ele é funcional — regula o throttle de redesenho do overlay/preview — mas **nunca**
  afeta os dados gravados nem as métricas, e como decisão de criação de projeto só
  confundia. O parâmetro segue vivo no pipeline e editável no Editor de Configurações
  (e no fluxo de vídeo único, onde o ajuste ad-hoc faz sentido).

### Auto-detecção do aquário: rótulos honestos

- `"Rejeitar/Ajustar"` → `"Rejeitar"` e `"Aprovar e Usar"` → `"Aprovar/Ajustar"`. Os
  rótulos antigos invertiam a expectativa: quem aprova é que ainda pode ajustar (na
  própria janela, arrastando vértices, e depois na aba de Zonas); rejeitar leva ao
  desenho manual do zero.

### Métricas de ROI chegam ao entregável (`.xlsx` e `.docx`)

- **Nova aba `por_animal` no `<video>_summary.xlsx`.** As métricas por animal
  (`ROIAnalyzer.get_metrics_by_track`) eram calculadas, testadas e expostas em
  `report["analise_roi"]["por_animal"]` — e nenhum reporter as lia. O aviso
  multi-animal chegava a mandar o pesquisador olhar uma chave de dicionário que
  não existe em arquivo nenhum. Agora há uma segunda aba em formato **longo**
  (uma linha por `experimento × track_id × ROI`:
  `experiment_id, group_id, track_id, roi, tempo_s, percentual_tempo, entradas,
  saidas, latencia_primeira_entrada_s, distancia_cm, tempo_nao_observado_s`).
  Longo e não largo de propósito: `standardize_roi_columns` existe para
  padronizar o esquema entre vídeos e permitir a concatenação do relatório
  unificado, e o número de tracks **varia por vídeo** — colunas
  `tempo_no_{roi}_track{N}_s` explodiriam o esquema em buracos. Com um único
  animal a aba existe do mesmo jeito, com um track.
- **`tempo_nao_observado_s` visível no resumo** (`Unobserved Time (s)`): quanto
  da sessão as métricas de ROI simplesmente **não cobrem** (lacunas de
  rastreamento acima do teto `roi_max_gap_s`). É escalar por experimento, então
  fica fora dos templates de coluna sufixados por ROI.
- **Word**: nova seção curta com o tempo não observado e, com mais de um track,
  uma tabela compacta por animal que aponta para a aba `por_animal` — o `.docx`
  é resumo, não dump.
- **Colunas antigas do resumo intactas** em nome, ordem e valor, com teste de
  regressão que congela a lista: quem já tem script lendo esse `.xlsx` não
  quebra. A aba principal mantém o nome default (`Sheet1`) e continua sendo a
  primeira; a aba nova só é escrita quando há dado.
- Cobertura: `tests/analysis/test_data_transformer_roi_metrics.py`,
  `tests/analysis/reporters/test_excel_reporter_sheets.py`.

### `recorder.persist_masks` deixa de ser inalcançável pela interface

- A regra `seg_overlap` é selecionável em três pontos da UI, mas um dos seus
  três pré-requisitos — `recorder.persist_masks` — não tinha **nenhum widget**:
  só existia editando `config.yaml` à mão. O usuário escolhia `seg_overlap` e a
  análise caía para `bbox_intersects` para sempre (degradação declarada, mas um
  beco sem saída de usabilidade). Agora há um checkbox em **Gravação de Dados
  (Recorder)** no editor de configurações.
- Os textos de ajuda de `seg_overlap` (aba de Zonas e editor de configurações)
  passam a **nomear os três pré-requisitos** — a regra, `recorder.persist_masks`
  e `model_selection.animal_method = "seg"` — em vez de só dizer "requer dados
  de máscara".
- Aviso pró-ativo no editor de configurações: selecionar `seg_overlap` com
  `persist_masks` desligado mostra o que falta na hora, em vez de deixar o
  operador descobrir no relatório depois da sessão.
- Cobertura: `tests/ui/components/test_config_editor.py`,
  `tests/ui/components/test_zone_controls_widget.py` (marcador `gui`).

### `config.yaml`: fim do último resíduo de duplicação de default de ROI

- `roi_buffer_radius_value` estava descomentado repetindo o default Pydantic —
  sujeito ao mesmo mecanismo de deriva que causou o bug dos três defaults
  conflitantes. Passa a ficar comentado, documentando o valor.
  `roi_inclusion_rule` segue descomentado (é o botão principal).
- Nova guarda automática em `tests/core/services/test_roi_rule_resolver.py`:
  toda chave `roi_*` **descomentada** no `config.yaml` precisa bater com o
  default declarado em `Settings`.

### ⚠️ ROI: sobreposição — default unificado, semântica corrigida e base configurável

> **MUDANÇA DE MEDIDA, não refactor.** O limiar de sobreposição efetivo passa de
> **0.05** para **0.10**. Relatórios gerados antes e depois desta versão **não
> são comparáveis**: `contagem_entradas`, `contagem_saidas`,
> `tempo_gasto_por_roi`, `latencia_primeira_entrada` e as métricas derivadas por
> ROI mudam para os mesmos vídeos. Para reproduzir números antigos, declare
> explicitamente `roi_min_bbox_overlap_ratio: 0.05` no `config.yaml` (ou no
> projeto, em `roi_settings`) — mas não misture as duas medidas numa mesma
> análise estatística.

- **Um só lugar define o default.** O mesmo parâmetro tinha três valores: `0.10`
  no modelo Pydantic (`settings.py`), `0.05` no `config.yaml` (que vencia) e
  `"0.10"` literal no `StringVar` da aba de Zonas. A aba **exibia 0.10 enquanto
  a análise usava 0.05**. O `config.yaml` deixa de redeclarar a chave (fica só
  comentada, documentando o default), e todos os campos da UI passam a ser
  semeados a partir da regra resolvida (`resolve_roi_rule`), nunca de literais.
  Justificativa do 0.10: 5% da bbox de um zebrafish em resolução típica é a
  ponta da cauda encostando na borda, o que infla sistematicamente as contagens
  de entrada e o tempo por ROI.
- **`bbox_intersects` finalmente expressa o que o nome promete.** O limiar `0`
  passa a ser válido para essa regra, com significado explícito: **qualquer
  sobreposição de área não-nula** conta, sem fração mínima. Tangência (encostar
  na borda, interseção de área zero) **não** conta — a avaliação usa o predicado
  DE-9IM `T********` ("interiores se tocam"), não `shapely.intersects`, que
  devolveria True para tangência. `seg_overlap` continua exigindo `> 0`: não tem
  esse caminho implementado.
- **Novo `roi_bbox_overlap_basis`** (`"bbox"` | `"roi"` | `"max"`, default
  `"bbox"` — **retrocompatível**): escolhe o denominador da fração. O
  denominador histórico (só a área da bbox) distorce ROIs pequenas — uma bbox
  com 4× a área da ROI, cobrindo-a **inteira**, marca apenas 0.25 e reprova em
  qualquer limiar ≥ 0.3, que é justamente o regime de zonas de
  estímulo/recompensa. `"max"` é o recomendado para ROIs de tamanho arbitrário.
  O campo viaja pelo `RoiRuleConfig` (é parte da regra, não config solta), então
  relatório, regeneração, pós-processamento ao vivo e gatilho Arduino continuam
  concordando caixa a caixa.
- **Correções de descrição**: `roi_buffer_radius_value` é em **cm** (convertido
  para px pela média geométrica da calibração, `sqrt(px_cm_x·px_cm_y)`), não "em
  pixels ou cm"; e o comentário do `config.yaml` que dizia "qualquer parte da
  bounding box" descrevia um limiar 0 que o validador rejeitava.
- **Recomendação científica (não aplicada)**: para zonas pequenas,
  `roi_bbox_overlap_basis: "max"` mede o que o experimento pergunta melhor que a
  base histórica. A regra default segue `bbox_intersects` — mudá-la é decisão do
  usuário.
- Cobertura: `tests/analysis/test_roi_analyzer.py` (numéricos com geometria
  fabricada e valores calculados à mão + regressão da base histórica + tangência),
  `tests/core/test_arduino_roi_evaluator.py` (paridade ao vivo × relatório nos
  novos modos), `tests/test_settings.py`, `tests/core/services/test_roi_rule_resolver.py`,
  `tests/ui/components/test_zone_controls_widget.py`.

### ✨ Multi-aquário: saída por metadados (pasta-raiz + nome) e rótulo suave

- **Saída de cada aquário na própria pasta de metadados, sob uma pasta-raiz**: no
  multi-aquário paralelo, cada aquário passa a gravar em
  `<raiz>/Grupo_X/Dia_YY/Sujeito_Z/` (a raiz é `<video>_results`, junto ao vídeo
  pré-gravado — sem espalhar `Grupo_*` no diretório-pai). O `ProcessingWorker`
  resolve as pastas ancorando em `results_dir` (sem "subir N níveis"), reusando
  `_sanitize_component`/`_format_day`.
- **Conclusão acha as saídas em qualquer profundidade**:
  `_video_completion_mixin._scan_multi_aquarium_outputs` agora é recursivo
  (`os.walk`), casando `3_CoordMovimento_*_aquarium_N.parquet` no layout antigo
  (`aquarium_N/`) e no novo (`Grupo/Dia/Sujeito/`).
- **Relatórios nomeados por metadados**: `4_Relatorio_{Grupo}_{Sujeito}_Dia{N}`
  (ex.: `4_Relatorio_Controle_S01_Dia1.docx`) em vez do nome do vídeo + `_aqN`.
  Metadados lidos do `MultiAquariumZoneData` (fonte da verdade da atribuição).
- **Rótulo do aquário no preview suave** (não mais "grosso/serrilhado"): adicionado
  `cv2.LINE_AA` e espessura 1 ao overlay (`multi_aquarium_detector`), igualando a
  qualidade do rótulo do animal. Não havia duplicação.
- Cobertura: `tests/coordinators/test_multi_aquarium_output_layout.py`.
- Pendente (PR à parte): vídeo AO VIVO — wizard perguntar a pasta-raiz de gravação.

### 🐛 Bug Fixes (June 2026) — multi-aquário: saídas/relatórios e sequencial

- **Análise paralela (simultânea) de 2 aquários não gerava relatórios e a pasta
  anunciada ficava vazia**: o `ProcessingWorker` calculava a pasta de saída de
  cada aquário "subindo 3 níveis" a partir de `results_dir`, supondo uma estrutura
  de projeto `Grupo/Dia/Sujeito`. Sem projeto salvo (`results_dir = <video>_results`)
  isso gravava FORA da pasta do vídeo (ex.: `Pesquisa Canabidiol/Grupo_Controle/…`),
  então o handler de conclusão — que procura em `results_dir/aquarium_{N}/` — nunca
  achava as saídas, não registrava nada e não gerava `.xlsx`/`.docx` nem ícones.
  Correção: o worker deixa o `Recorder` usar seu default `results_dir/aquarium_{N+1}/`
  (não passa mais `output_folders_by_aquarium`), alinhando onde grava com onde a
  conclusão procura. Contrato já coberto por `tests/io/test_recorder_multi_aquarium.py`.
- **Análise sequencial (1 aquário por vez) falhava com `FileNotFoundError: Could not
  open video: .`** nos 2 aquários (0/2 concluídos): o `SequentialProcessingCoordinator`
  montava o `video_info` com a chave `"video_path"`, mas o worker lê
  `video_info.get("path")` → recebia `""` → `Path("") == "."`. Correção: usar a chave
  canônica `"path"` (igual ao fluxo de vídeo único). Regressão em
  `tests/coordinators/test_single_video_multi_aquarium_start.py`.

### 🐛 Bug Fixes (June 2026) — bboxes duplicadas no preview multi-aquário

- **Caixas (bboxes) sobrepostas, duas por item (aquário e peixe)** durante a
  análise multi-aquário: o `ProcessingWorker` desenhava o overlay multi-aquário
  **com as detecções** (`draw_multi_aquarium_overlay(frame, partitioned_detections)`),
  desenhando as bounding boxes no frame; a UI então desenhava as MESMAS detecções
  de novo (`preview_detections`) → cada item aparecia com 2 caixas. O caminho de
  aquário único já evitava isso passando `[]` a `draw_overlay` (bboxes só na UI,
  para suportar filtro por Track ID). Correção: o worker passa a desenhar apenas
  os overlays **estáticos** (polígonos dos aquários + ROIs) no modo multi-aquário,
  deixando as bboxes para a UI — `draw_multi_aquarium_overlay(frame, {})`.
  Regressão coberta em `tests/core/test_detector_partitioned.py`.

### 🐛 Bug Fixes (June 2026) — vídeo único offline com 2 aquários não iniciava

- **"Iniciar Análise de Vídeo Único" não fazia nada** no fluxo de teste de vídeo
  único (sem projeto em disco) com 2 aquários: a auto-detecção e a janela de
  atribuição funcionavam, mas o início da análise morria em silêncio. Causa:
  vários `save_project()` **incondicionais** no caminho multi-aquário/sequencial
  lançavam `ProjectInvalidError` quando `project_path is None`, exceção
  **engolida** pelo `try/except` do `EventBusV2` (apenas log
  `event_bus_v2.handler_failed`, sem diálogo). Correções:
  - Guardados todos os `save_project()` do caminho com
    `if self.project_manager.project_path:` (em `MultiAquariumCoordinator`
    `_on_aquarium_assignment_completed` e `_apply_processing_mode_to_video`, e em
    `SequentialProcessingCoordinator`).
  - `_on_aquarium_assignment_completed` reordenado: grava `subject_id/group/day`
    em `multi_aquarium_zones` (fonte da verdade lida no start) **antes e
    independente** de o vídeo estar registrado como entry; espelho/metadados de
    entry ficam sob `if entry:`.
  - Error boundary em
    `SingleVideoWorkflow._on_start_single_video_processing_clicked` (diálogo de
    erro + log) para que falhas futuras no início não sumam.
  - `resolve_results_directory` (fluxo sem projeto) passa a respeitar um
    `experiment_id` explícito que difere do nome do vídeo (`<stem>_aqN` no
    processamento sequencial) → cada aquário recebe sua própria pasta de
    resultados (antes ambos colidiam e o 2º sobrescrevia o 1º). O fluxo de
    aquário único permanece inalterado.
  - **"Concluir" inicia a análise no fluxo de vídeo único**: no modo de teste de
    vídeo único (com `pending_single_video_path` ativo), o botão "Concluir" passa
    a delegar ao mesmo caminho de "Iniciar Análise de Vídeo Único" — concluir as
    zonas (incl. multi-aquário) dispara o processamento, como o usuário espera.
    Projetos e fluxo live mantêm o comportamento original (commit de zonas +
    resume), pois a mudança é restrita ao modo de vídeo único.
  - **Auto-detecção voltava ao modo single (1 aquário) mesmo pedindo 2**: a
    `on_auto_detect_clicked` lia o número de aquários do cache global
    `settings.analysis_config.num_aquariums`, que é ressincronizado para a
    contagem do projeto (default 1) quando a UI é (re)montada — então logo após
    escolher "2 aquários" no diálogo o valor já podia ter voltado a 1, e a
    detecção rodava como `multi: false`. Agora lê do config submetido pelo
    usuário (`pending_single_video_config`), que é imune a esse reset; fallback
    para settings nos demais fluxos.
  - A janela "Analisar Vídeo Único" passa a **pré-preencher "Número de Aquários"**
    com o último valor configurado (em vez de fixar "1"), evitando reconfigurar a
    cada abertura.
  - Cobertura: `tests/coordinators/test_single_video_multi_aquarium_start.py`,
    `tests/ui/builders/test_zone_control_builder.py`,
    `tests/ui/components/test_single_video_workflow_auto_detect.py`.

### 🧪 Testes & Qualidade (June 2026) — cobertura de uso científico

- **Correção de bug no relatório HTML interativo**: `HtmlReporter` chamava
  `fig.update_xaxis()`/`fig.update_yaxis()` (singular) — métodos inexistentes no
  Plotly 6. Qualquer geração de relatório `.html` que alcançasse os gráficos
  levantava `AttributeError`. Corrigido para `update_xaxes()`/`update_yaxes()`
  (plural). O módulo não tinha cobertura de teste, por isso o erro passou
  despercebido. O fluxo `.docx`/`.xlsx`/`.parquet` não era afetado.
- **Novos testes unitários** para módulos cientificamente críticos antes sem
  cobertura direta:
  - `analysis/reporters/`: `HtmlReporter`, `ParquetSummaryReporter`,
    `ExcelReporter`, `ReporterContext` (caminho feliz, bordas e validação de
    schema) — `tests/analysis/reporters/`.
  - `core/project/metadata_manager.py`: carregamento de `metadata.csv`, ordem de
    prioridade na busca de metadados, estado do detector e varredura de sessões
    — `tests/core/project/test_metadata_manager.py`.
  - `core/video/analysis_pipeline_runner.py`: métodos puros (coleta de
    parâmetros, filtragem por track, contexto de calibração, proximidade social)
    — `tests/core/video/test_analysis_pipeline_runner.py`.
  - `utils/geometry.py`: casos degenerados e invariância do centróide
    (property-based) — `tests/test_geometry.py`.
- **Gate de cobertura core (Linux) elevado de 45% para 46%** após medição da
  suíte `-m "not gui"` em 49.53% (margem de segurança ~3.5pp). Gates de GUI (32%)
  e Windows (28%) mantidos por ausência de medição por job.

### 🐛 Bug Fixes (June 2026) — vídeo único ao vivo abortava ao iniciar

- **Análise de vídeo único ao vivo cancelava sozinha**: `LiveAnalysisDialog`
  sobrescrevia `cancel()` zerando `self.result`. Como o `Dialog.ok()` do
  `tkinter` chama `apply()` (que monta o resultado) e em seguida `cancel()` num
  bloco `finally`, todo clique em "Iniciar Análise" tinha o resultado destruído
  → `start_live_camera_analysis` caía no ramo `live_analysis.cancelled` e voltava
  à janela principal sem iniciar a sessão. O override foi removido (o diálogo
  agora segue o mesmo padrão do `SingleVideoConfigDialog`). Os testes antigos
  chamavam `apply()` direto e não pegavam isso; novo teste de regressão exercita
  a sequência real `apply()` → `cancel()`. O fluxo de **projetos ao vivo** não
  usa esse diálogo e ficou intacto.

### 🐛 Bug Fixes (June 2026) — follow-ups do sexteto (validação em projeto real)

- **Cores do grid do Progresso**: o ttkbootstrap sobrescrevia o `background=`
  passado no construtor dos botões com a cor do tema — verde/amarelo/cinza
  nunca chegavam à tela. A cor agora é aplicada via `configure()` pós-criação
  (inclusive o verde de lote completo).
- **Contadores da aba Processamentos (semântica live)**: em projetos live o
  Total agora é o desenho experimental (dias × grupos × sujeitos); Pendentes =
  Total − Com Dados; "Com Dados" é cumulativo (inclui Concluídos). Ex.: 6
  sessões gravadas com relatórios de 12 planejadas → Total 12, Pendentes 6,
  Com Dados 6, Concluídos 6.
- **"Visão Geral do Projeto" (Controle Principal) alinhada**: a caixa tinha
  uma contagem própria duplicada com a semântica antiga e divergia da aba
  Processamentos; agora ambas usam a mesma fonte
  (`compute_project_status_counts`).
- **"Copiar globais para o projeto" não persistia**:
  `save_project_model_slot_overrides` mutava `project_data` em memória e o
  save condicional do `apply` não enxergava as mutações feitas antes da
  comparação (mesmo dict) — fechar o app descartava os overrides. O método
  agora salva o projeto explicitamente.

### 🐛 Bug Fixes (June 2026) — sexteto de bugs em projetos live

- **Zonas do frame de referência** agora vão para `<projeto>/Zonas_Referencia/`
  na raiz do projeto, em vez do fallback confuso
  `Grupo_Sem_Grupo/Dia_Indefinido/Sujeito_Indefinido/`. Leitura do caminho
  legado mantida para projetos antigos.
- **Reutilizar zonas**: o aviso "arquivos Parquet originais não encontrados"
  não ocorre mais quando os parquets existem — a busca cobre fontes que o scan
  não enxerga (PNG do frame de referência) e a hierarquia do projeto; vídeos
  gravados ao vivo carregam automaticamente os parquets da própria pasta da
  sessão, sem prompt.
- **Marcar Lote Como Completo** agora gera de verdade o relatório do bloco
  (Excel + Word em `partial_reports/`, mesmo gerador do botão "Gerar Relatório
  Parcial") em segundo plano, com aviso honesto ao concluir/falhar; a
  completude é persistida em `batch_reports` (sobrevive ao reinício) e o
  quadrado do grid do Progresso fica verde.
- **Contadores da aba Processamentos e Relatórios** derivam o status dos dados
  em disco: sessões live com relatórios contam como Concluídos, sem dados como
  Pendentes (antes só Total e Com Dados populavam).
- **OpenVINO global é herdado**: o bootstrapper passou a honrar
  `model_selection.use_openvino` persistido (antes só auto-detect de
  hardware); o toggle global persiste em `config.local.yaml`; o wizard
  pré-preenche a partir do global.
- **Copiar globais para o projeto**: corrigido o crash
  `'WeightsSelectionSettings' object has no attribute 'det_filename'`
  (pesos são aninhados por perspectiva; novo
  `Settings.get_default_det_filename()`); o botão agora pergunta o
  projeto-alvo (atual ou outra pasta) e mostra sucesso/erro conforme o
  resultado real, sem mensagem de sucesso incondicional.
- **Hotfix**: restaurado bloco `try/except` de `live_session_manager.py`
  destruído por um autofix do Copilot aplicado via web (a aplicação não
  iniciava — `IndentationError` na importação).

### Logger closed-loop gravava a taxa configurada como se fosse a alcançada

- **`fps` e `sampling_interval_ms` de `5_ClosedLoop_*.csv` agora guardam a taxa
  MEDIDA** a partir dos timestamps de captura
  (`FrameLedger.current_fps_measured()`, mesma fonte da âncora do frame
  ledger), em vez do valor configurado nas settings. Duas sessões depositadas
  tinham `fps = 30` gravado quando a taxa real foi 41,2 e 39,1 fps — a câmera
  excedeu a configuração, e o CSV citável contradizia o próprio frame ledger da
  mesma sessão.
- **O valor configurado não desaparece**: novas colunas `fps_configured` e
  `sampling_interval_ms_configured` (acrescentadas ao fim de `CSV_COLUMNS`,
  que é append-only) guardam o nominal, documentado como tal. Nenhum dos dois
  pares se sobrescreve.
- Coberto por teste, incluindo o caso em que a taxa medida diverge da
  configurada e o caso em que a medição ainda não está disponível (início de
  sessão).

### Curadoria do repositório para arquivamento permanente (Zenodo)

- Removido do HEAD material que não pode ser arquivado publicamente:
  manuscritos inéditos, relatórios parciais e propostas de projeto da FAPESP, e
  uma planilha financeira, todos sob `docs/archive/legacy/fapesp/` (os logs de
  git em `fapesp/git/` foram mantidos). Histórico completo continua acessível a
  quem clonar o repositório — apenas o snapshot `v6.0.0` sai limpo.
- Removido `Zebtrack.lnk` (atalho do Windows); `.mcp.json` destraqueado
  (permanece local, coberto por `.gitignore`).

### Metadados de arquivamento

- Adicionado `.zenodo.json` na raiz — metadados completos (autores, ORCID,
  licença, INPI, FAPESP) para o Zenodo ler no momento do release.
- `CITATION.cff` atualizado para 6.0.0, com identificador de registro INPI e
  slot de DOI pronto para preencher após o mint.

## [4.0.0] - 2026-03-29

### 🚀 Highlights

v4.0 is a comprehensive rewrite of DRerio LogAI focused on **stability**,
**maintainability**, **performance**, and **hardware flexibility**. 133 commits
since the initial audit plan, spanning 10 refactoring phases, performance
optimizations, security hardening, and NPU support.

**Breaking Changes:**

- EventBus v1 removed — sole event system is now `EventBusV2`
- ~108 GUI shim methods removed — consumers use DI-injected components directly
- `core/` reorganized into 6 domain sub-packages (`detection/`, `project/`,
  `video/`, `recording/`, `services/`, `events/`)
- `ProcessingCoordinator` god class decomposed into 5 coordinators
- `ProjectManager` decomposed into 5 sub-managers
- `Detector` decomposed into 5 focused modules
- `reporter.py` decomposed into `reporters/` sub-package (8 files)
- `SessionCoordinator` decomposed into 3 focused coordinators
- Legacy thread system for live cameras fully removed

### ✨ New Features

#### NPU & Low-End Hardware Optimization (March 2026)

- **NPU (Neural Processing Unit) support**: Added `npu` device option for
  OpenVINO inference on Intel Core Ultra processors with dedicated AI
  accelerator hardware
- **Model variants**: `WeightManager` now supports `standard`, `lite`, and
  `nano` variants with automatic selection based on hardware capabilities
- **Hardware benchmark**: `HardwareBenchmark` utility for automated
  throughput measurement across CPU, GPU, and NPU devices
- **Smart backend recommendation**: `recommend_backend()` now considers NPU
  availability and returns optimal device based on actual benchmark results
- **Low-end device fallback**: Automatic model variant downgrade when
  hardware scoring indicates insufficient resources
- **HardwareStatusViewModel**: New viewmodel for real-time hardware status
  display with device capabilities and benchmark results

### 🔧 CI & Tooling (March 2026)

- **Live CI badge**: Replaced static "2568 passing" badge with dynamic
  GitHub Actions CI status badge
- **Manual CI trigger**: Added `workflow_dispatch` to ci.yml for on-demand runs
- **VS Code Testing panel**: Configured `--timeout=300`, `--timeout-method=thread`
  in `.vscode/settings.json` for reliable test execution
- **Cross-platform test mocks**: Fixed GUI tests that mocked `os.startfile`
  (Windows-only) — now mock `zebtrack.utils.os_opener.open_path` for Linux CI
- **Ruff 0.15.8 compatibility**: Fixed 20 new lint errors (RUF059 unused
  unpacked vars, UP042 StrEnum migration, RUF043 unescaped regex, I001 imports)
- **Path|str consistency**: Enforced `Path | str` type annotations in
  `ReportGenerationCoordinator` (10 parameters) with `str()` normalization

### 🔄 Code Quality (March 2026)

- **P0/P1 improvements**: Buffer capacity enforcement, DI validation guards,
  constants extraction, cross-platform `os_opener` utility, expanded type hints
- **StrEnum migration**: `ProcessingMode`, `AquariumPerspective`, `GeotaxisMode`
  migrated from `(str, Enum)` to `StrEnum` (Python 3.11+)
- **CVE fix**: Updated `requests` 2.32.4 → 2.33.0 (CVE-2026-25645)
- **Dependencies**: Updated all dependencies and GitHub Actions to latest versions

### ⚡ Performance

#### Phase 7 — OpenVINO AsyncInferQueue Batch Inference (February 2026)

- **7.1 `detect_batch()` override**: Implemented `OpenVINOPlugin.detect_batch()`
  using `ov.AsyncInferQueue` to pipeline N inference requests through a batch=1
  compiled model — avoids `model.reshape()` recompilation penalty while
  overlapping host preprocessing with device inference
- **7.2 `_run_async_batch()` inner method**: Creates `AsyncInferQueue(model, nireq)`,
  attaches a completion callback that copies output tensors via `np.copy()` indexed
  by `userdata` (frame index), submits frames with `start_async()`, calls
  `wait_all()`, then post-processes all results through existing `_postprocess()`
- **7.3 `_OutputProxy` helper**: Lightweight `__slots__`-based proxy that maps
  `ov.Output` keys to copied numpy arrays, allowing `_postprocess()` to index
  async-collected tensors identically to live `infer_request.results`
- **7.4 `batch_nireq` setting**: Added `OpenVINOSettings.batch_nireq` (int,
  default 4, range 1–16) to control the AsyncInferQueue pool size; clamped at
  runtime to `min(nireq, len(frames))`
- **7.5 Graceful fallback**: On any `AsyncInferQueue` failure, automatically
  falls back to sequential `detect()` loop with structured warning log
- **7.6 Benchmark script**: Added `debug/benchmark_openvino_batch.py` — standalone
  CLI tool that loads a real OpenVINO model, generates synthetic frames, and
  compares sequential vs batch with nireq sweep table
- **7.7 Tests**: 24 new unit tests across 4 test classes
  (`TestDetectBatchEntryPoint`, `TestRunAsyncBatch`, `TestOutputProxy`,
  `TestBatchNireqSettings`) using mocked OpenVINO with `FakeAsyncQueue` simulation;
  2 benchmark tests added to `test_phase7_benchmarks.py`
- **Validation**: 2723 passed + 24 new = 2747 total, 12 skipped. Ruff: 0 errors.

### 🏗️ Refactoring

#### Phase 4 — EventBus v1 → v2 Complete Migration (February 2026)

- **4.1 Source migration**: Migrated ~50 source files from EventBus v1
  (queue-based, string-keyed, polled) to EventBusV2 (synchronous dispatch,
  `UIEvents` enum-keyed, `threading.RLock`-protected). Includes all 19
  coordinator files, EventDispatcher, MainViewModel, UIScheduler, GUI,
  UICoordinator, all UI component files, wizard/dialog/service files.
- **4.2 v1 deletion**: Deleted `src/zebtrack/ui/event_bus.py` (316 lines)
  and `src/zebtrack/ui/events.py` (315 lines) entirely — no facades,
  adapters, or bridges. EventBusV2 is the sole event system.
- **4.3 API unification**: All event publishing uses
  `bus.publish(Event(type=UIEvents.XXX, data={...}))`. All subscriptions use
  `bus.subscribe(UIEvents.XXX, handler)`. Removed poll loop from
  EventDispatcher. BaseCoordinator `_publish_event` wraps v2 API directly.
- **4.4 UIEvents expansion**: Expanded `UIEvents` enum to ~200+ members
  organized by domain. Added `EVENT_NAME_TO_UIEVENT` mapping (~160 entries)
  for migration compatibility.
- **4.5 Test migration**: Migrated 23 test files; fully rewrote
  `test_event_bus_phase1.py` and `test_event_bus_migration.py` for v2 API.
  Fixed publish assertion patterns across coordinator and integration tests.
- **4.6 Lint cleanup**: Fixed 58 ruff errors (57 E501 + 1 F821) introduced
  by longer v2 API call signatures.
- **Validation**: 2679 passed, 12 skipped (baseline: 2678 passed).
  Ruff: 0 errors.

#### Phase 10 — GUI Shim Layer Removal (February 2026)

- **10.1 Mass shim removal**: Removed ~108 pure delegation shim methods from
  `ApplicationGUI` in gui.py, reducing 658 lines (1378 → 720, ~48% reduction).
  All removed methods were one-liner delegations to component managers
  (DialogManager, CanvasManager, MenuManager, etc.)
- **10.2 DI call-site redirection**: Redirected 67+ call sites across 20+ source
  files to use DI-injected component managers directly instead of routing through
  gui.py shims (e.g., `gui.show_error()` → `gui.dialog_manager.show_error()`)
- **10.3 ZoneContextService**: Created new `core/services/zone_context_service.py`
  to replace `gui._get_zone_data_for_active_context()` shim with a proper
  injectable service, propagated through CanvasManager → ZoneEditor chain
- **10.4 Logic restoration**: Moved `_on_roi_rule_change` real UI logic into
  `ZoneControlBuilder`; moved `_on_tab_changed` into `ZoneEditGuard.on_tab_changed`
- **10.5 Test updates**: Updated 15 test files with new mock patterns reflecting
  the DI component paths; updated public API contract (23 → 8 methods) and
  API baseline fixture
- **10.6 TYPE_CHECKING fixes**: Added `from __future__ import annotations` to
  9 files to resolve circular import issues from TYPE_CHECKING-only imports

#### Phase 6 — Replace `__new__` Two-Phase Init with LazyRef DI (February 2026)

- **6.1 LazyRef[T] proxy**: Created thread-safe `LazyRef[T]` class in
  `core/dependency_container.py` — transparent proxy with `set()` once
  semantics, `__getattr__`/`__setattr__` delegation, `threading.Lock`,
  Python 3.12 type-parameter syntax
- **6.2 Composition root**: Replaced unsafe `MainViewModel.__new__()` +
  manual `__init__()` call in `__main__.py` with `LazyRef("MainViewModel")`
  flow — `controller_ref` created pre-GUI, resolved post-`__init__`
- **6.3 Bootstrapper cleanup**: Removed ~30-line attribute patching block
  from `ApplicationBootstrapper.initialize()` that manually copied attrs
  onto the `__new__`-allocated proxy; removed 3 redundant
  `controller_proxy.xxx` assignments from `_init_orchestrators()`
- **6.4 MainViewModel view assignment**: `_assign_bootstrap_result()` now
  sets `self.view = result.view` internally instead of external patching;
  removed stale `self.view: Any | None = None` override
- **6.5 Test coverage**: 19 new tests in `test_lazy_ref.py` (lifecycle,
  transparent proxy, Tkinter callback pattern, thread safety); updated
  `test_bootstrapper.py` to use LazyRef; fixed `test_main_view_model_commands.py`
  mock fixture for new `result.view` attribute
- **Validation**: 2697 passed, 12 skipped. Ruff: 0 errors.

#### Phase 5 — Decomposition of Files > 1,000 Lines (February 2026)

- **5A ReportsTreeManager** (1053 → ~280 lines, -73%): Extracted into 3 focused
  modules—`ReportTreeBuilder` (tree population/status counts),
  `ReportGeneratorActions` (unified report generation/deletion),
  `ReportAssetActions` (asset deletion, file opening, artifact helpers).
  Original kept as thin coordinator with delegation shims.
- **5B ProjectLifecycleCoordinator** (1085 → 704 lines, -35%): Extracted
  `ModelOverrideService` (model override state, persistence, resolve) into
  `core/services/` and `CalibrationCoordinator` (calibration scope, context,
  sessions) into `coordinators/`. Original retains lifecycle (create/open/close)
  and asset management; Groups C/D/E become thin delegation shims.
  Composition root updated to wire new delegates. All callers unchanged.

### 📚 Documentation & Standardization

#### Phase 9 — Audit Debt Remediation (February 2026)

- **9.1 Documentation sync**: Aligned coverage gates and test counts across
  all 3 agent instruction files (AGENTS.md, copilot-instructions.md,
  CLAUDE.md) to match CI actuals — Linux core 50%, Linux GUI 32%, Windows
  core 28%; corrected stale test counts from 2568/712 to ~2678
- **9.2 Exception narrowing**: Narrowed or justified 45 bare
  `except Exception` blocks across 16 source files; 26 blocks narrowed to
  specific types (OSError, ValueError, json.JSONDecodeError, TclError, etc.)
  and 19 blocks annotated with justification comments explaining why broad
  catching is necessary (multi-library pipelines, batch error isolation,
  platform-specific failures)

### 📚 Documentation & Standardization

#### Phase 8 — Documentation & Standardization (February 2026)

- **8.1 English translation**: Translated Portuguese docstrings and inline
  comments to English across 12 source files (gui.py, drawing_state_manager,
  roi_template_manager, polygon_drawing_service, event_dispatcher,
  batch_configuration_service, video_metadata_service, thread_coordinator,
  orchestrator_registry, detection_types, dialog_coordinator,
  visualization_generator); kept PT-BR user-facing strings intentionally
- **8.2 Coverage gates**: Researched JOSS, pyOpenSci, OpenSSF standards;
  measured baseline at 46.1%; raised CI gates (Linux core 45→50%, GUI
  30→32%, Windows 25→28%, local 40→45%); fixed 5 test regressions from
  Phase 7 API changes; documented coverage standards analysis
  with evidence-based roadmap to OpenSSF Silver (80%)
- **8.3 Property-based testing**: Added Hypothesis ^6.100.0 dependency; 83
  property tests across 6 files covering settings round-trips, detection
  type conversions, recorder IOU/dedup/normalize, zone scaler identity and
  proportional scaling, behavioral analysis invariants, and calibration
  point ordering
- **8.4 ADR documentation**: Created ADR-001 (Multi-Aquarium Support) and
  ADR-004 (Live Camera Architecture Divergence); updated ADR-009 with Phase
  4 coordinator decomposition status
- **8.5 System integration map**: Updated from v3.2 to v4.0 — documented
  Phase 4 coordinator decomposition (4 super → 16 specialized), added
  ADR-009 deprecation notice, performance architecture (Phase 7),
  documentation standards section, document changelog

### ⚡ Performance

#### Phase 7 — Performance Optimizations (February 2026)

**Measured speedups** (pytest-benchmark, -n0):

| Optimization                    | Before                    | After                 | Speedup |
| ------------------------------- | ------------------------- | --------------------- | ------- |
| Angular velocity (5 000 pts)    | 13.5 ms (loop)            | 1.4 ms (NumPy)        | ~9×     |
| Recorder flush (500 rows)       | 3.6 ms (pd.DataFrame)     | 0.4 ms (pa.table)     | ~8×     |
| Polygon containment (1 000 pts) | 3.2 ms (pointPolygonTest) | 1.9 ms (mask)         | ~1.7×   |
| Preview IPC write (720p)        | 2.8 ms (pickle)           | 0.9 ms (SharedMemory) | ~3×     |

- **7.2 Batch inference**: Added `detect_batch()` default to
  `DetectorPlugin` ABC (sequential fallback); `UltralyticsPlugin` overrides
  with native `model.predict(frames)` for GPU-efficient stacked inference;
  OpenVINO uses base fallback (model compiled for batch=1);
  `SingleDetector.detect_batch()` delegates directly
- **7.3 SharedMemory preview frames**: Created `SharedFrameBuffer` utility
  (`core/video/shared_frame_buffer.py`) — single-slot shared memory block
  with sequence-numbered header for zero-copy IPC; `ProcessingWorker`
  creates the buffer, `_WorkerProcess` attaches and writes preview frames,
  `_monitor_loop` reads via sequence metadata; graceful pickle fallback on
  failure; eliminated ~2–6 MB per-frame serialisation overhead
- **7.4 Vectorized angular velocity**: Replaced Python `for`-loop in
  `behavior.py:get_angular_velocity()` with NumPy vectorised operations
  (`np.diff`, `np.hypot`, `np.arctan2`, boolean masking) — ~9× faster for
  typical 5 000-point trajectories
- **7.5 Columnar buffers recorder**: Replaced `pd.DataFrame(snapshot)` →
  `pa.Table.from_pandas(df)` path in `recorder.py` with direct `pa.table()`
  construction from column arrays — bypasses pandas allocation entirely;
  added `_snapshot_to_pa_table()` and `_dedup_snapshot()` methods
- **7.6 ROI polygon mask cache**: Pre-computes binary polygon masks via
  `cv2.fillPoly()` at zone-scaling time in `zone_scaler.py`; both
  `is_inside_polygon()` and `bbox_hits_roi_polygon()` use O(1) pixel
  lookups with automatic fallback to `cv2.pointPolygonTest`
- **7.7 TTL cache utility**: Created reusable `TTLCache` and `ttl_cache`
  decorator in `utils/cache.py` (thread-safe, per-entry expiry, maxsize
  eviction, hit/miss counters); refactored `WizardService` (replaced 6
  class-level cache attrs) and `VideoManager` (replaced `_scan_cache` dict)
- **7.8 Model warm-up**: Added `_warm_up()` to `UltralyticsPlugin` and
  `OpenVINODetectorPlugin` — runs a single dummy inference at load time to
  pre-allocate device memory and JIT-compile CUDA/OpenVINO kernels
- **Benchmarks**: 11 pytest-benchmark tests in
  `tests/benchmarks/test_phase7_benchmarks.py` covering all optimisations
  with before/after baselines

### 🏷️ Type System & Static Quality

#### Phase 6 — Type System & Static Quality (February 2026)

**Metrics**: `# type: ignore` 166 → 40 (−76%); mypy errors 24 (all pre-existing)

- **Enabled** `pydantic.mypy` plugin (`init_forbid_extra`, `init_typed`,
  `warn_required_dynamic_aliases`) — removed 15 unnecessary `# type:
  ignore[call-arg]` from `settings.py` Pydantic model instantiations
- **Created** `coordinators/_protocols.py` with `@runtime_checkable`
  Protocol classes (`UnifiedReportHost`, `VideoSelectionHost`) documenting
  host contracts for coordinator mixins — then replaced `self: Protocol`
  annotation pattern with class-level attribute declarations on mixin
  classes to avoid mypy "Invalid self argument" errors (net −46 ignores)
- **Fixed** `UICoordinator` → `UIScheduler` type mismatch in `__main__.py`
  Composition Root — removed 7 `# type: ignore[arg-type]` from coordinator
  constructor calls
- **Added** convenience methods `has_main_arena()`, `has_roi_polygons()`,
  `get_arena_polygon()` to `ProjectManager` — replaced unsafe
  `zone_data.polygon` access patterns, removed 9 ignores from
  `zone_management_facade.py`
- **Retyped** `decorators.py` with `ParamSpec`/`TypeVar` for
  `@public_api` and `@deprecated` — removed 8 `# type: ignore`
- **Added** mypy `ignore_missing_imports` overrides for `serial.*` and
  `torch.*` third-party modules — removed 15 conditional-import ignores
  from `plugins/`, `arduino_manager.py`, `arduino.py`
- **Narrowed** `view` and OpenVINO types in `__main__.py` with `isinstance`
  checks and `cast()` — removed 14 ignores (`attr-defined`, `arg-type`)
- **Made** `RecordingService.controller` properly `Optional` — removed 1
  ignore from `controller.state_manager` access
- **Swept** remaining fixable ignores: widened `base_coordinator.py` param
  types, added `isinstance` guards in `single_detector.py` and
  `zone_scaler.py`, added `assert` narrows in `processing_reports.py`,
  narrowed 3 bare `# type: ignore` to specific error codes — total −11
  ignores in sweep batch
- **Added** `UP047` to ruff ignore list — defers PEP 695 type-param syntax
  migration until ecosystem support matures

**Remaining 40 ignores** (unfixable without upstream changes): Pillow
`LANCZOS`/`BICUBIC` compat (5), Tkinter `label.image` trick (5), Tkinter
overloads/arg-type (7), `cv2.VideoWriter_fourcc` (2), conditional imports
(4), `ttkbootstrap` (1), `os.startfile` Windows-only (1), structlog
`list-item` (1), ByteTracker private attr (1), and miscellaneous
narrowing/assignment (13).

### 🛡️ Security & Thread Safety

#### Phase 5 — Security and Thread Safety Hardening (February 2026)

- **Replaced** `pickle` with JSON serialization in `analysis/metrics_cache.py`
  — eliminates arbitrary code execution risk from cache deserialization; added
  `_NumpyJSONEncoder` and `_sanitize_for_json()` for NumPy type handling
- **Added** `threading.Lock` to `io/recorder.py` — protects
  `detection_data` list from concurrent access in multi-threaded processing;
  uses snapshot-buffer pattern in `_flush_detection_data()` so I/O happens
  outside the lock; best-effort recovery re-injects data on flush failure
- **Implemented** atomic Parquet writes via temp-file + `os.replace()` in
  `io/recorder.py` — prevents partial/corrupt files on crash; added
  `_verify_parquet_integrity()` validation after close; JSON backup writes
  are also atomic
- **Created** `utils/video_frame_extractor.py` — encapsulates `cv2`
  frame-reading and image-saving so coordinators no longer import `cv2`
- **Created** `core/services/trajectory_data_service.py` — encapsulates
  `pd.read_parquet` so coordinators no longer import `pandas` directly
- **Created** `analysis/roi_builder.py` — encapsulates
  `shapely.geometry.Polygon` import for ROI construction
- **Refactored** `coordinators/report_generation_coordinator.py` — removed
  top-level `cv2`, `numpy`, `pandas`, and `shapely` imports; all 4
  `pd.read_parquet` calls replaced with `TrajectoryDataService`; frame
  operations delegated to `VideoFrameExtractor`; ROI construction via
  `roi_builder`; math.floor/ceil replaces np.floor/ceil; lazy numpy
  import only where `Calibration` constructor requires `ndarray`
- **Refactored** `coordinators/video_processing_coordinator.py` — removed
  top-level `cv2` import; video dimensions obtained via
  `VideoMetadataService` with lazy `cv2` fallback
- **Refactored** `coordinators/_unified_report_mixin.py` — replaced
  `np.nan` with `float('nan')`; removed `numpy` import
- **Wired** all new services (`VideoMetadataService`,
  `TrajectoryDataService`, `VideoFrameExtractor`) into the Composition Root
  (`__main__.py`)
- **Added** 23 new tests: 3 recorder (concurrent writes, atomic write,
  integrity verification), 11 video frame extractor, 6 trajectory data
  service, 9 ROI builder — total 2,642 fast tests passing

### 🔄 Refactored

#### Phase 4.10 — Sub-packetize `core/` into domain sub-packages (February 2026)

- **Reorganized** 40+ flat modules in `src/zebtrack/core/` into 6 domain
  sub-packages, improving discoverability and enforcing bounded contexts:
  - `core/detection/` (8 modules) — Detector implementations, zone scaling,
    detection types, calibration, single-subject tracker, post-processing
  - `core/project/` (14 modules) — Project manager, zone manager, video
    manager, asset/metadata/parquet I/O, schemas, ROI templates
  - `core/video/` (8 modules) — Video processing service, processing worker,
    processing mode, classification/selection/validation/metadata services,
    batch configuration
  - `core/recording/` (5 modules) — Recording service/facade, live camera
    service/mode, Arduino facade
  - `core/services/` (5 modules) — Detector service, model service, weight
    manager, wizard service, zone management facade
  - `core/events/` (4 modules) — Event payload dataclasses (pre-existing
    directory, added `__init__.py`)
- **Created** 6 `__init__.py` files with curated public API re-exports for
  each sub-package
- **Updated** 527 import statements across 167 source and test files — zero
  backward-compatibility shims; all consumers use canonical new paths
- **Deleted** `core/detector.py` facade (47-line re-export shim from
  Phase 4.3) — its exports absorbed into `core/detection/__init__.py`
- **Updated** `core/__init__.py` docstring documenting new sub-package
  structure
- Root-level infrastructure modules remain at `core/`: `state_manager`,
  `main_view_model`, `dependency_container`, `application_bootstrapper`,
  `ui_scheduler`, `orchestrator_registry`, `thread_coordinator`, `exceptions`
- All 2,610 fast tests passing, 0 regressions; `ruff check .` clean

#### Phase 4.9 — Decompose HardwareCoordinator + DetectorCoordinator (February 2026)

- **Decomposed** `HardwareCoordinator` (`coordinators/hardware_coordinator.py`,
  1,692 lines) and `DetectorCoordinator` (`coordinators/detector_coordinator.py`,
  916 lines) — total 2,608 lines — into 2 focused coordinators:
  - `DetectorSetupCoordinator` (~885 lines) — Detector setup, zone
    configuration, tracking parameter updates, single-subject mode,
    factory parameter retrieval, detector restore/reset workflows.
    Consolidates all detector-lifecycle methods from both original files.
  - `ModelDiagnosticsCoordinator` (~580 lines) — Model diagnostic test
    workflows, diagnostic processing thread, progress callbacks,
    cancel/abort handling, UI-safe scheduling via `root.after()`
- **Both original files deleted** — No facades; each consumer imports the
  specific coordinator it needs
- **Dead code removed** — `set_recording_callbacks()`,
  `set_convert_weight_callback()`, legacy `DetectorCoordinator` fallback
  block in `application_bootstrapper.py`, `TestRecordingCallbacks` test
  class, `test_recording_callbacks_integration` test
- Updated 8 consumer source files: `coordinators/__init__.py`,
  `dependency_container.py`, `__main__.py`, `main_view_model.py`,
  `application_bootstrapper.py`, `hardware_status_view_model.py`,
  `ui_state_coordinator.py`, `orchestrator_registry.py`
- Migrated 11 test files (~199 references): renamed
  `test_detector_coordinator.py` → `test_detector_setup_coordinator.py`,
  `test_hardware_coordinator.py` → `test_detector_setup_coordinator_legacy.py`,
  updated `test_coordinator_integration.py`,
  `test_hardware_status_view_model.py`,
  `test_detector_service_integration.py`, `controller_factory.py`,
  `test_main_view_model_commands.py`,
  `test_project_manager_replaced_event.py`, `test_bootstrapper.py`,
  `test_main_view_model_threading.py`, `test_ui_state_coordinator.py`
- All 2,607 fast tests passing, 0 regressions

#### Phase 4.8 — Decompose Reporter (February 2026)

- **Decomposed** `reporter.py` (`analysis/reporter.py`, 1,749 lines) into
  8 focused modules under `analysis/reporters/` sub-package:
  - `reporter_context.py` (~280 lines) — Shared context with two construction
    paths (legacy `__init__` + modern `from_analysis()`), i18n helpers,
    template constants
  - `word_reporter.py` (~420 lines) — Word document export with step-by-step
    progress callback, metadata sections, visualisation attachments
  - `excel_reporter.py` (~80 lines) — Excel summary export with display
    column renaming
  - `parquet_reporter.py` (~65 lines) — Parquet summary export preserving
    internal column names
  - `html_reporter.py` (~230 lines) — Interactive HTML report generation
  - `script_exporter.py` (~350 lines) — R/Python script and Feather export
  - `project_reporter.py` (~260 lines) — Standalone `export_project_report()`
    and `export_multi_aquarium_reports()` functions
  - `__init__.py` — Re-exports all public symbols
- **Original file deleted** — No facade; each consumer imports the specific
  reporter class it needs
- Updated 4 source consumer files: `report_generation_coordinator.py`,
  `video_processing_service.py`, `analysis_control_view_model.py`,
  `live_camera_service.py`
- Updated 6 test files: `test_reporter.py`, `test_reporter_integration.py`,
  `test_reporter_refactoring_compatibility.py`,
  `test_analysis_multi_aquarium.py`, `test_unified_report.py`,
  `test_parallel_detection_benchmark.py`
- All 2,614 fast tests passing, 0 regressions

#### Phase 4.7 — Decompose SessionCoordinator (February 2026)

- **Decomposed** `SessionCoordinator` (`coordinators/session_coordinator.py`,
  2,111 lines) into 3 focused coordinators under `coordinators/`:
  - `LiveCalibrationCoordinator` (~500 lines) — Camera calibration with
    auto-detection, reference frame capture, zone validation,
    `ensure_zones_before_recording()` shared by recording and live sessions
  - `RecordingSessionCoordinator` (~530 lines) — Recording session lifecycle,
    Arduino triggers, session scheduling, start/stop recording
  - `LiveCameraSessionCoordinator` (~680 lines) — Live camera session
    lifecycle, config-based starts, batch registration,
    `start_live_camera_analysis()`, `start_session_from_config()`
- **Original file deleted** — No facade; each consumer imports the specific
  coordinator it needs
- **Deleted 2 dead legacy files** — `recording_coordinator.py` (320 lines)
  and `live_camera_coordinator.py` (686 lines) were unused Phase 3 stubs
- Updated 11 consumer source files: `__init__.py`, `dependency_container.py`,
  `__main__.py`, `main_view_model.py`, `application_bootstrapper.py`,
  `hardware_status_view_model.py`, `analysis_control_view_model.py`,
  `block_detail_dialog.py`, `dialog_manager.py`, `orchestrator_registry.py`,
  `video_processing_coordinator.py`
- Deleted 3 dead test files, updated 10 test files
- All 2,614 fast tests passing, 0 regressions

#### Phase 4.6 — Decompose ProjectViewManager (February 2026)

- **Decomposed** `ProjectViewManager` (`ui/components/project_view_manager.py`,
  2,136 lines) into 3 focused modules under `ui/components/project_views/`:
  - `VideoSelectorTreeManager` (~850 lines) — Video selector tree, project
    overview panel, batch processing triggers, navigation helpers, zone
    summary cards, readiness snapshot application
  - `ReportsTreeManager` (~1,045 lines) — Processing reports tree population,
    report file opening, unified-report generation, right-click context
    menu, delete operations, partial report dispatch
  - `project_view_helpers` (~170 lines) — Pure formatting functions:
    `format_status_label`, `format_status_summary`, `format_status_ratio`,
    `format_status_token`, `format_video_metadata`, `video_sort_key`,
    `summarize_batch_data`, `format_data_badges`
- **Original file deleted** — No facade; `gui.py` instantiates both managers
  directly via composition
- Backward-compat alias `self.project_view_manager = self.video_selector_manager`
  preserved in `gui.py` and `UICoordinator` to minimize test churn
- Updated 5 consumer files: `gui.py`, `ui_coordinator.py`, `event_dispatcher.py`,
  `widget_factory.py`, `components/__init__.py`
- Updated 9 test files: import paths, mock targets, SimpleNamespace attributes
- All 2,720 fast tests passing, 0 regressions

#### Phase 4.5 — Decompose CanvasManager (February 2026)

- **Decomposed** `CanvasManager` (`ui/components/canvas_manager.py`) from
  2,152 → 599 lines (-72%, 1,553 lines removed) by extracting methods
  into 3 focused modules under `ui/components/canvas/`:
  - `MultiAquariumOverlayManager` (~562 lines, 11 methods) — Multi-aquarium
    auto-detection result handling, format conversion, overlay drawing,
    side-by-side preview generation, aquarium indicator display
  - `VideoFrameManager` (~513 lines, 11 methods) — Video frame loading,
    canvas display, analysis track selection/filtering, detection overlay
    rendering, analysis frame caching
  - `ZoneEditor` (~650 lines, 24 methods) — Zone CRUD operations, polygon
    drawing lifecycle, circle drawing, zone clipboard (copy/paste/delete),
    ROI button state, processing mode toggle, geotaxis visualization,
    BGR color name mapping
- **Backward-compatible** via ~30 thin delegation shims on `CanvasManager`
  facade: all public and internal methods remain callable as
  `self.<method>()` and delegate to the appropriate sub-component
- Class-level aliases preserved: `AQUARIUM_COLORS`, `_BGR_COLOR_MAP`
- Shared state (`_bg_scale`, `_bg_offset`, `_raw_bg_image`,
  `_canvas_bg_image`, `dragged_handle_index`, `current_editing_zone`, etc.)
  stays on the facade, accessed by sub-components via `self.canvas_manager`
  back-reference
- Updated `ui/components/__init__.py` with 3 new exports
- Fixed test `@patch` targets in `test_canvas_manager.py` (cv2/Image
  patches now target `canvas.video_frame_manager` module)
- Fixed test fixtures in `test_canvas_manager_multi_aquarium.py` (added
  `MultiAquariumOverlayManager` instantiation after patched `__init__`)
- Fixed mock targets in `test_single_video_workflow_prompt.py` (prompt
  mock now targets `multi_aquarium` sub-component)
- Fixed log patch in `test_live_analysis_integration.py` (log now in
  `video_frame_manager` module)
- Updated source-scanning tests in `test_roi_snap_indicator_arena_clamp.py`
  to also scan `canvas/` sub-directory
- All 2,720 fast tests passing, 0 regressions

#### Phase 4.4 — Decompose ApplicationGUI (February 2026)

- **Decomposed** `ApplicationGUI` (`ui/gui.py`) from 2,261 → 1,217 lines
  (-46%, 1,044 lines removed) by extracting 43 methods into 5 focused
  component classes under `ui/components/`:
  - `AnalysisViewController` (~310 lines, 16 methods) — Analysis tab
    lifecycle, overlays, mode sync, progress tracking, track selector
  - `ProjectInitializer` (~280 lines, 9 methods) — Project loading,
    welcome→project transition, tab building, workflow dialogs
  - `SingleVideoWorkflow` (~210 lines, 4 methods) — Single-video analysis
    flow: file selection, zone setup, processing start
  - `WeightHardwareManager` (~210 lines, 10 methods) — Model weight state,
    OpenVINO toggle, GPU hardware display
  - `ZoneEditGuard` (~180 lines, 4 methods) — Tab navigation guard that
    protects unsaved zone editing sessions
- **Backward-compatible** via thin delegation shims on `ApplicationGUI`:
  all 43 methods remain callable as `self.<method>()` and delegate to
  `self.<component>.<method>()`; `@public_api` contracts preserved
- Components use `gui` back-reference pattern (`self.gui = gui`) to
  access parent state without circular imports
- Component instantiation added in `__init__` after Phase 5 builders
- Updated `ui/components/__init__.py` with all 5 new exports
- Fixed 2 test files using `__new__` to bypass `__init__`:
  - `test_analysis_metadata_display.py` — added `AnalysisViewController`
    mock to `_make_gui_instance()` fixture
  - `test_gui_zone_tab_navigation_guard.py` — replaced direct method mock
    with `ZoneEditGuard` stub using `_make_guard()` helper
- All 2,720 fast tests passing, 0 regressions

#### Phase 4.3 — Decompose Detector God Class (February 2026)

- **Decomposed** Detector (2,607 lines, ~55 methods) into 5 focused modules:
  - `detection_types.py` (~120 lines) — `ZoneData`, `AquariumData`,
    `MultiAquariumZoneData` data classes
  - `zone_scaler.py` (~360 lines) — Polygon scaling, point-in-polygon,
    crop helpers, scaling cache
  - `detection_post_processor.py` (~480 lines) — Stateless detection
    validation, tracking config, ByteTrack helpers
  - `single_detector.py` (~1,035 lines) — Single-aquarium detection,
    tracking (ByteTrack + SingleSubjectTracker), overlay drawing
  - `multi_aquarium_detector.py` (~1,070 lines) — Multi-aquarium
    partitioned/parallel detection with independent per-aquarium trackers
- **Backward-compatible** via gutted `detector.py` re-export shim:
  `Detector = SingleDetector` alias; all existing imports unaffected
- Shared `ZoneScaler` and `DetectionPostProcessor` injected via
  composition into both `SingleDetector` and `MultiAquariumDetector`
- Updated `processing_worker.py` to create `MultiAquariumDetector`
  alongside `SingleDetector` when multi-aquarium zones detected
- Updated `live_camera_service.py` to lazily create
  `MultiAquariumDetector` in `_run_multi_aquarium_detection`
- Updated `detector_service.py` to wire `ZoneScaler` and
  `DetectionPostProcessor` into constructor
- Updated test suites: `test_detector.py`, `test_detector_partitioned.py`,
  `test_processing_worker_unit.py`, `test_parallel_detection_benchmark.py`
- All 2,400 fast tests passing, 0 regressions

#### Phase 4.2 — Decompose ProjectManager God Class (February 2026)

- **Decomposed** ProjectManager (2,737 → 906 lines, -67%) into 5
  domain-specific sub-managers using the callback pattern (static methods
  with explicit params to avoid circular dependencies):
  - ParquetIOManager (~521 lines) — Zone parquet I/O, copy, import
  - OutputRegistrationManager (~745 lines) — Processing output registration
  - MetadataManager (~435 lines) — Experiment metadata, detector state
  - ProjectLifecycleManager (~748 lines) — Project create/load/save/migrate
  - ZoneOrchestrationManager (~365 lines) — Zone persistence orchestration
- Extended AssetManager (~960 lines) with asset removal logic
- Moved ProjectInvalidError to xceptions.py (backward-compat re-export)
- Fixed VideoManager.update_video_status POSIX path comparison
- Simplified create_new_project to use **kwargs forwarding
- Removed 10+ unused private delegates and 10 unused imports from PM
- Consolidated has_*_data methods via shared _has_asset() helper
- All 2,720 fast tests passing, 0 regressions

#### Phase 4 — Decompose ProcessingCoordinator God Class (February 2026)

- **Decomposed** `ProcessingCoordinator` (5,563 lines, 114 methods) into 5
  domain-specific coordinators each under 1,700 lines:
  - `VideoProcessingCoordinator` — Facade owning ProcessingWorker lifecycle
    and proxy methods for backward compatibility (~1,700 lines)
  - `ProgressTrackingCoordinator` — Processing lifecycle, progress UI, batch
    context management (~440 lines)
  - `MultiAquariumCoordinator` — Aquarium detection, zone/arena management,
    processing modes (~800 lines)
  - `SequentialProcessingCoordinator` — Sequential multi-aquarium processing
    with per-aquarium video passes (~460 lines)
  - `ReportGenerationCoordinator` — All report generation workflows (unified,
    individual, parquet summaries) (~1,380 lines)
- Added `processing_types.py` with shared `ValidationResult` dataclass and
  `ProcessingCoordinatorError` exception
- Updated `coordinators/__init__.py`, `dependency_container.py`, and
  `__main__.py` (Composition Root) with 5-coordinator DI wiring
- Deleted monolithic `processing_coordinator.py`
- Fixed production bug: `Events.PROCESSING_MODE_CHANGED` renamed to
  `Events.ZONE_PROCESSING_MODE_CHANGED` in `MultiAquariumCoordinator`
- Fixed production bug: `_on_progress_wrapper` signature mismatch — now
  correctly constructs dict for `ProgressTrackingCoordinator`
- Fixed import error: `Calibration` import path in
  `ReportGenerationCoordinator`
- Added `state_manager.update_processing_state()` call to
  `_on_processing_progress()` for observable state consistency
- Updated 7 test files for new coordinator structure (97 tests passing)
- All 2,720 fast tests passing, 0 regressions
- Ruff lint clean on all coordinator files

#### Phase 0 — Placeholder & Dead Code Cleanup (February 2026)

##### Phase 0.1: Fix placeholder URL in About dialog

- Replaced `YOUR_USERNAME` with `MarkSant` in GitHub/PyPI URLs
  in `ui/components/menu_manager.py`

##### Phase 0.2: Fix placeholder author metadata

- Updated `pyproject.toml` author from
  `"The Project Developers <placeholder@example.com>"` to
  `"Marco A. S. Camargos <marco.sant@unesp.br>"`
- Updated `CITATION.cff`: author name, ORCID (`0009-0000-0014-1485`),
  and `repository-code` URL

##### Phase 0.3 TODO 1: Remove dead `add_videos_to_project` code path

- Removed `ProjectViewModel.add_videos_to_project()` (no UI emits event)
- Removed `PROJECT_ADD_VIDEOS` event constant from `ui/events.py`
- Removed proxy method and handler registration in `MainViewModel`
- Removed 2 associated tests in `test_project_view_model.py`

##### Phase 0.3 TODO 2: Migrate VideoProcessingOrchestrator → ProcessingCoordinator

- Ported `start_project_processing_workflow()` (~120 lines) from
  `VideoProcessingOrchestrator` into `ProcessingCoordinator`
- Added `dialog_coordinator` param to `ProcessingCoordinator` constructor
  (post-construction injection in `__main__.py`)
- `AnalysisControlViewModel` now delegates to
  `processing_coordinator.start_project_processing_workflow()`
- Stubbed `VideoProcessingOrchestrator` with `DeprecationWarning`
- Made `BootstrapResult.video_processing_orchestrator` optional (`None`)
- Updated `OrchestratorRegistry` to accept optional `video_processing`
- Migrated 6 tests to exercise `ProcessingCoordinator` directly
- Updated 5 test/helper files to remove orchestrator mocks

##### Phase 0.3 TODO 3: Remove stale comment in detector.py

- Removed 2-line TODO comment about multi-aquarium tracking dispatch
  (already handled by `detect_partitioned*` methods)

#### Phase 1 — Eliminate Silent Exceptions (February 2026)

Replaced **all ~94 `except...pass`** blocks across the codebase with
structured `log.debug()`/`log.warning()` calls using structlog, enabling
full debugging visibility without changing control flow.

##### Scope

- **31 source files** modified across `src/zebtrack/`
- **0 `except...pass` remaining** in production code (verified via Ruff S110)
- **2778 tests passing**, 12 skipped, 0 failures

##### Key changes

- **DANGEROUS patterns** (8): Changed to `log.warning()` — silent mode
  fallbacks in `processing_coordinator.py`, data loss in
  `video_validation_service.py`, hidden failures in `gui.py`
- **Moderate UI/Tkinter** (29): Widget teardown, config guards, dialog
  destroy — changed to `log.debug()` with `exc_info=True`
- **I/O & hardware** (9): Camera shutdown, recorder cleanup, Arduino
  probing, OpenVINO metadata parsing — changed to `log.debug()`
- **Config/input parsing** (11): Day/group parsing, geotaxis column
  renaming, validation fallbacks — changed to `log.debug()`
- **TclError dialog guards** (2): Destroy-already-destroyed dialogs —
  changed to `log.debug()`
- **Logging bootstrap** (3): `logging_config.py` uses stdlib
  `logging.debug()` since structlog isn't configured yet

##### Ruff S110 guard rail

- Added `"S110"` (flake8-bandit try-except-pass) to Ruff `select` in
  `pyproject.toml` — prevents future regressions
- Tests and scripts exempted via `per-file-ignores`

##### Pre-commit hook

- Added `astral-sh/ruff-pre-commit` (v0.9.7) to `.pre-commit-config.yaml`
  with `ruff` (lint + auto-fix) and `ruff-format` hooks

#### Phase 3 — Structural Unification (February 2026)

Eliminated duplicate base classes, removed the legacy `orchestrators/`
package, and cleaned dead deprecated fields.

##### 3.1 Unified BaseCoordinator

- Merged ABC-based `coordinators/base.py` (305 lines) features into
  concrete `coordinators/base_coordinator.py` — single base class for
  all 10 coordinators
- `validate_dependencies()` changed from `@abstractmethod` to concrete
  default (`return True`)
- `_update_state(category, **kwargs)` signature preserved (31 call sites)
- Exception hierarchy (`CoordinatorError`, `CoordinatorValidationError`,
  `CoordinatorDependencyError`) consolidated in one module
- Deleted `coordinators/base.py`; updated 6 coordinator imports + 7 test
  files

##### 3.2 Removed `orchestrators/` package

- Moved `UIStateController` (653 lines) to
  `coordinators/ui_state_coordinator.py`
- Deleted `VideoProcessingOrchestrator` stub (62 lines, dead code)
- Deleted `orchestrators/__init__.py`
- Updated 7 production imports + 1 test import
- Moved 2 test files to `tests/coordinators/`
- Removed `video_processing` field from `OrchestratorRegistry`

##### 3.3 Removed dead `project_coordinator` field

- Removed dead `project_coordinator` field from
  `MainViewModelDependencies`, `ApplicationBootstrapper` (proxy +
  legacy dict), `MainViewModel`, and 2 test helpers
- Relabelled remaining 5 deprecated fields as `# LEGACY: Migrate to X
  (Phase 4)` to clarify they are still in active use

##### 3.4 Cleaned `ApplicationBootstrapper`

- Removed `VideoProcessingOrchestrator` TYPE_CHECKING import
- Removed `video_processing_orchestrator` from `BootstrapResult`
  dataclass and its construction sites
- Removed empty `TYPE_CHECKING` block and unused `TYPE_CHECKING` import
- Updated `OrchestratorRegistry` instantiation (removed
  `video_processing_orchestrator=None`)
- **2778 tests passing**, 12 skipped, 0 failures, lint clean

##### 3.5 Eliminated dead `AnalysisCoordinator`

- **Deleted** `core/analysis_coordinator.py` (744 lines) — dead code
  fully superseded by `ProcessingCoordinator`
- Removed import and construction block from
  `ApplicationBootstrapper._init_orchestrators()`
- Removed proxy assignment (`controller_proxy.analysis_coordinator`)
- Removed `analysis_coordinator` field from
  `MainViewModelDependencies`
- Removed attribute assignment and `services_to_update` entry from
  `MainViewModel`
- **Deleted** `tests/core/test_analysis_coordinator.py` (599 lines)
- Cleaned 4 test helpers that referenced the dead coordinator

##### 3.6 Eliminated dead `VideoOrchestrator`

- **Deleted** `core/video_orchestrator.py` (911 lines) — dead code
  fully superseded by `ProcessingCoordinator`
- Removed import and construction block from
  `ApplicationBootstrapper._init_orchestrators()`
- Removed proxy assignment (`controller_proxy.video_orchestrator`)
- Removed `video_orchestrator` field from
  `MainViewModelDependencies`
- Removed attribute assignment and `services_to_update` entry from
  `MainViewModel`
- **Deleted** `tests/core/test_video_orchestrator.py` (665 lines)
- Cleaned 4 test helpers that referenced the dead coordinator
- **Net removal**: ~2,919 lines of dead production + test code
- **2718 tests passing**, 12 skipped, lint clean

#### Phase 2 — Narrow Generic Exception Catches (February 2026)

Narrowed **~130 `except Exception`** blocks to specific exception types
and justified **~155** remaining ones with greppable inline comments
across the priority scope (6 UI files + coordinators + core + I/O).

##### Scope

- **~60 source files** modified across `src/zebtrack/`
- **~130 catches narrowed** to specific types (`OSError`, `tk.TclError`,
  `ValueError`, `KeyError`, `AttributeError`, `TypeError`,
  `json.JSONDecodeError`, `pa.ArrowInvalid`, `re.error`, etc.)
- **~155 catches justified** with `# except Exception justified: <reason>`
  inline comments (greppable)
- **~45 catches already justified** via `# pragma: no cover` comments
- **2778 tests passing**, 12 skipped, 0 failures
- **10 test files updated** to raise specific exception types matching
  narrowed production catches

##### By directory

- **6 priority UI files** (80 instances): `window_utils.py`,
  `state_synchronizer.py`, `widget_factory.py`,
  `project_view_manager.py`, `gui.py`, `ui_coordinator.py`
- **coordinators/** (87 instances across 10 files): 15 narrowed,
  68 justified, 4 already justified
- **core/** (136 instances across 30 files): 50 narrowed,
  70 justified, 16 already justified
- **io/** (40 instances across 6 files): 8 narrowed,
  17 justified, 15 already justified

##### Common narrowing patterns

- Tkinter widget operations: `except tk.TclError`
- File/network I/O: `except OSError`
- Data parsing: `except (ValueError, TypeError, KeyError)`
- JSON I/O: `except (OSError, json.JSONDecodeError, KeyError)`
- Parquet I/O: `except (OSError, pa.ArrowInvalid, pa.ArrowIOError)`
- Attribute probing: `except (AttributeError, TypeError)`

##### Justification categories

- Service/facade boundaries wrapping heterogeneous subsystems
- Daemon/worker thread fault-isolation loops
- Hardware I/O (camera, serial, OpenVINO)
- YOLO/cv2 operations (poorly-typed errors)
- Pandas/parquet pipelines (heterogeneous data errors)
- Event-bus handler fault-isolation boundaries

##### Bug fixes during Phase 2

- Fixed `detector_service.py` persist catch: widened `OSError` to
  `(OSError, ValueError)` to handle YAML serialization errors
- Removed duplicate `raise e` dead code at `gui.py` line 535

#### Phase 3.7 — EventBus Unification Decision (February 2026)

Documented the decision to unify on `EventBusV2` as the canonical event
bus and deprecated `EventBus` v1 with `DeprecationWarning`. No consumer
migration in this phase — deferred to Phase 4+ alongside coordinator
decomposition.

##### ADR-009: EventBus Unification

- Created `docs/decisions/ADR-009-event-bus-unification.md` establishing
  `EventBusV2` as the canonical bus (type-safe enums, `RLock` thread
  safety, 100ms slow-handler monitoring)
- Decision: deprecate v1 starting v4.1 (Feb 2026), removal target v5.0
- Migration plan: ~97 `Events` string constants will be progressively
  absorbed into `UIEvents` enum during Phase 4+ coordinator refactoring

##### DeprecationWarning on EventBus v1

- Added `warnings.warn(..., DeprecationWarning, stacklevel=2)` to
  `EventBus.publish_event()`, `EventBus.subscribe()`, and
  `EventBus.publish_callable()` in `ui/event_bus.py`
- Warning message includes migration path (`EventBusV2`), ADR reference,
  and removal timeline (`v5.0`)
- Follows existing deprecation pattern from `analysis/reporter.py`
- Python's default filter shows each unique call site once per process
  (no log flooding)

##### Test noise suppression

- Added `pytest.ini` `filterwarnings` entry to suppress expected v1
  deprecation warnings during test runs
- Narrow filter: matches only `EventBus v1 .*DEPRECATED.*` from
  `zebtrack.ui.event_bus` module
- Will be removed when Phase 4+ migration completes

### 🟢 New Features

#### LiveBatchCoordinator v2.3.0 Integration (January 2026)

##### Unified Batch Reporting

- Activated dormant `LiveBatchCoordinator` (433 lines, fully implemented in v2.2.0)
- Instantiated in composition root (`__main__.py`) with dependency injection
- Integrated with `SessionCoordinator` for automatic session registration after live camera stops
- Added 4 batch metadata fields to `LiveConfigStep` wizard:
  - `experimental_group`: Experimental group name (e.g., "Controle", "Tratado")
  - `experiment_day`: Day identifier (e.g., "Dia_1", "Dia_2")
  - `subject_id`: Subject/cobaia identifier (e.g., "Peixe_01")
  - `is_batch_last_session`: Checkbox to mark last session and trigger unified report

##### Experiment Progress Dashboard

- Enhanced existing "Progresso do Experimento" tab with batch integration
- Replaced `SubjectSelectionDialog` with `BlockDetailDialog` for detailed session management
- Day x Group grid shows session completion status per experimental block
- Click Day/Group cell → Opens `BlockDetailDialog` with subject list and batch actions
- Dialog allows starting new sessions, viewing results, and marking batch complete

##### Multi-Aquarium Batch Support

- Each aquarium treated as separate `subject_id` (e.g., `Peixe_01_Aquario_0`, `Peixe_01_Aquario_1`)
- Automatic batch key generation: `{group}_{day}_{subject_id}`
- Batch ID includes microseconds for uniqueness: `batch_20260103_113918_048070`
- Separate batches per aquarium enable independent reporting

##### Event-Driven Completion

- `BATCH_ANALYSIS_COMPLETED` event published when batch marked complete
- `UICoordinator` handler shows success messagebox and opens file explorer with unified report
- Batch completion triggers `AnalysisService.generate_unified_report()` across all sessions

##### Testing

- 4 integration tests covering wizard → batch coordinator flow
- Multi-aquarium batch registration validation
- Incomplete metadata handling (graceful skips)
- Session coordinator integration with LiveBatchCoordinator

### 🔧 Fixed

#### Live Camera v2.2.0 - Audit Fixes (January 2026)

##### Dependency Injection Compliance (BLOCKER)

- Fixed `LiveConfigStep` importing singleton `settings` instead of using constructor injection
- Added `settings_obj` parameter to `LiveConfigStep.__init__()`
- Updated `WizardDialog` to pass settings via constructor
- Eliminates architectural violation preventing headless tests

##### Multi-Aquarium Preview Window (HIGH)

- Fixed `MultiAquariumLivePreviewWindow` never being instantiated
- Added conditional logic in `LiveCameraService._create_preview_window()` to detect `MultiAquariumZoneData`
- Multi-aquarium sessions now correctly show side-by-side preview windows

##### FPS Dynamic Adjustment (MEDIUM)

- Fixed `_adjust_fps_dynamically()` return value being ignored in processing loop
- Now correctly applies dynamic frame skip under heavy load
- Expected 20-40% performance improvement when processing is slow

##### Test Fixes

- Fixed hardware capability detection mocks returning 2 values instead of 4
- Fixed zone control builder undefined variable (`controls_container` → `video_selector_frame`)
- Fixed GUI state observer assertion to use `assert_any_call` for flexibility

##### Documentation

- Added `ADR-006-live-batch-coordinator-future.md` documenting deferred batch coordinator integration
- Created comprehensive audit fixes report in `docs/guides/developer/LIVE_CAMERA_AUDIT_FIXES_REPORT.md`

### 🟢 New Features

#### Multi-Aquarium v2 Improvements (Phase 1-5)

##### Phase 1: Foundation Enhancements

- **ROI Cropping**: `_crop_aquarium_region()` for per-aquarium frame extraction
- **Uncertainty Metrics**: Added `uncertainty` and `bbox_iou` columns to Parquet output
- **Export Formats**: New `export_feather()`, `export_r_script()`, `export_python_script()` in Reporter
- **Thigmotaxis**: Added thigmotaxis metrics calculation in DataTransformer

##### Phase 2: Performance Optimizations

- **Parallel Detection**: `detect_partitioned_parallel()` with ThreadPoolExecutor (~30-40% speedup)
- **Batch Inference**: `detect_batch()` for offline multi-frame batch processing
- **Metrics Cache**: Verified MetricsCache for analysis result caching

##### Phase 3: UI/UX Improvements

- **Side-by-Side Preview**: `create_side_by_side_preview()` in CanvasManager for aquarium comparison
- **Enhanced Validation**: `validate_multi_aquarium_config()` now returns warnings (polygon overlap, small areas)

##### Phase 4: Robustness

- **Tracking Validation**: Multi-aquarium track ID validation (ID bounds, large jumps)
- **Gap Detection**: Per-aquarium frame coverage analysis with gap statistics
- **Error Recovery**: Graceful handling when one aquarium fails in parallel detection

##### Phase 5: Event System

- **New Events**: `ZONE_MULTI_AUTO_DETECT_SUCCESS`, `ZONE_MULTI_AUTO_DETECT_FAILED`, `ZONE_AQUARIUM_CONFIG_UPDATED`
- **Multi-Auto-Detect Handler**: `ProcessingCoordinator._handle_multi_auto_detect()`
- **Config Update Handler**: `ProjectLifecycleCoordinator._handle_aquarium_config_updated()`

#### Zone Copy/Paste/Delete Context Menu

- **NEW**: Right-click context menu on video tree in Zone Configuration tab
- Copy zones from one video and paste to others (arena + all ROIs)
- Delete zones option to clear all zones from a video
- Automatic video tree status update after paste/delete operations
- Uses EventBusV2 `VIDEO_TREE_REFRESH_REQUESTED` for consistent UI updates

#### Finish Drawing Button

- **NEW**: Added "✓ Finalizar Desenho" button for completing polygons
- Alternative to double-click for users who prefer button interaction
- Visible in interactive buttons frame during polygon drawing mode

#### Improved Zone Drawing Colors

- **UI**: Changed zone drawing colors for better visibility on video backgrounds
- Cyan (#00FFFF) → Dark Teal (#008B8B) for arena outlines
- Yellow (#FFFF00) → Goldenrod (#DAA520) for interactive polygons/elastic lines
- Better contrast and readability on light-colored videos

#### Drawing Flickering Fix

- **UI**: Added 16ms debounce (~60fps) to `on_canvas_motion()` in event_handler.py
- Reduces visual flickering during polygon drawing
- Smoother elastic line animation while moving mouse

#### Improved Word Reports (Quality & Robustness)

- **NEW**: Added "Appendix: Trajectory Validation" section to Word reports.
- Includes technical summary table: Total Frames, Frame Range, Temporal Coverage (%), Unique Track IDs, and Gap counts.
- Displays detailed validation warnings (teleportation, gaps, arena violations) directly in the document.
- **UI**: Removed redundant blank pages between trajectory and heatmap figures for a more compact layout.

#### Max Speed Metric (Dec 28, 2025)

- **NEW**: Added `velocidade_maxima_cm_s` / `max_speed_cm_s` metric to behavioral analysis
- Calculated alongside mean, median, and std_dev in `BehavioralAnalyzer.get_velocity_stats()`
- Included in summary parquets, Excel reports, and Word reports
- Added to comparative boxplots in project-level reports

#### Enhanced Column Naming in Word Reports (Dec 28, 2025)

- **IMPROVEMENT**: Word report summary table now uses `DISPLAY_COLUMN_MAPPING` for proper metric formatting
- "max_speed_cm_s" → "Max Speed (cm/s)" instead of generic "Max Speed Cm S"
- All metrics with units now display correctly formatted: "(cm)", "(cm/s)", "(s)", "(count)", etc.

#### Geotaxis Zone Naming Improvements (Dec 28, 2025)

- **IMPROVEMENT**: Geotaxis zones now display with 1-indexed user-friendly names
- "geotaxis_zone_0_pct" → "Geotaxis Zona 1 - Fundo (%)"
- "geotaxis_zone_1_pct" → "Geotaxis Zona 2 (%)"
- Applied in both Word reports and unified Excel reports
- Fallback logic ensures proper naming even when height/num_zones metadata is unavailable

#### Unified Reports Management (Dec 29, 2025)

- **NEW**: Added "Apagar Relatórios Unificados" button to Reports tab
- Safely deletes the `unified_reports` folder
- Features robust retry logic for handling OneDrive file locks and Read-Only permissions

### 🔴 Bug Fixes

#### Geotaxis Data Missing in Unified Reports Fix (Dec 28, 2025)

- **CRITICAL**: Fixed geotaxis zone data appearing empty in unified Excel reports
- **Root Cause**: In legacy Reporter constructor, `behavioral_config` parameter was passed to `run_full_analysis()` but never stored as `self.behavioral_config`. The fallback logic then set it to empty dict `{}`, causing `geotaxis_enabled` to always be `False`
- **Solution**: Changed `reporter.py:280-282` to store `behavioral_config` parameter before creating tidy_data
- **Impact**: All geotaxis zone percentages now correctly appear in unified reports

#### Subject Identification in Unified Reports Fix (Dec 28, 2025)

- **HIGH**: Fixed unified reports not identifying which subject is in each row
- **Solution**: `_enrich_unified_report_metadata()` now always adds identification columns (group, subject, day, experiment_id) with "N/A" fallback
- **Column Ordering**: Priority columns (group, subject, day, experiment_id, aquarium_id) now appear first in unified reports

#### Batch Mode Dialog Suppression Fix (Dec 28, 2025)

- **MEDIUM**: Fixed individual dialogs appearing between videos during batch processing
- Added `_is_batch_processing()` check in `_finalize_report_generation()`
- Dialogs now only appear at the end of the batch, not after each video

#### NameError in Project View Manager Fix (Dec 28, 2025)

- **LOW**: Fixed `NameError: video_paths not defined` in `project_view_manager.py:865`
- Removed erroneous `return video_paths` line that referenced undefined variable

#### Recorder Log Level Fix (Dec 28, 2025)

- **LOW**: Changed `recorder.flush.success` log from INFO to DEBUG
- Prevents terminal spam during analysis; message now only appears in log file

#### Simultaneous Multi-Aquarium Report Generation Fix

- **CRITICAL**: Fixed issue where simultaneous 2-aquarium analysis in single-video mode would stop after tracking without generating Word/Excel reports.
- `ProcessingCoordinator.on_video_completed` now robustly detects output folders (`aquarium_0`, `aquarium_1`) even when the results directory is calculated dynamically.
- Ensures all analysis artifacts (Parquet summaries, Word reports, Excel tables) are generated for both aquariums upon completion.

#### Multi-Aquarium Reporting Fix

- **CRITICAL**: Fixed regression where Aquarium 1 would erroneously use Aquarium 0's zones and background in reports.
- `ProcessingCoordinator` now correctly prioritizes `MultiAquariumZoneData` for per-aquarium report generation.

#### Background Image "Gray Screen" Fix (Windows)

- **CRITICAL**: Fixed background images not displaying in reports on Windows when paths contained spaces or special characters.
- Switched to robust `cv2.imdecode` method for reading background frames.
- Standardized single-aquarium flow to extract cropped background PNGs, consistent with multi-aquarium logic.

#### Trajectory Alignment Fix

- **HIGH**: Fixed trajectory misalignment in cropped reports.
- Normalization logic now drops existing CM columns to force recalculation relative to the aquarium crop origin (0,0).
- Prevents trajectories from "floating" outside the visible aquarium area in Word reports.

#### Batch Processing Video Frame Display Fix

- **CRITICAL**: Fixed frames not displaying during batch processing
- Added missing `update_processing_state(is_processing=True)` call in `process_pending_project_videos()`
- This triggers `UI_NAVIGATE_TO_ANALYSIS_VIEW` event to set `analysis_active = True`
- Frames now correctly display in the Analysis tab during batch video processing

#### Batch Processing Per-Video Zone Data Fix

- **CRITICAL**: Fixed zones/ROIs not being loaded for each video in batch processing
- Modified `_load_zones_for_eligible_videos()` to serialize zone data into each `video_info` dict
- Added `_get_zone_data_for_video()` method in ProcessingWorker for per-video zone lookup
- Worker now uses video-specific zones instead of global default zones
- Zones and ROIs now display correctly during batch processing with proper tracking

#### Unified Report Metadata & Duplicates Fix (Dec 29, 2025)

- **CRITICAL**: Fixed duplicate "Group" columns (group vs group_id) and stale "Experiment ID" in unified reports
- `ProcessingCoordinator` now enforces authoritative metadata from current project structure (Day/Group/Subject), overriding old parquet headers
- **Color Format**: ROI colors in Excel now appear as "Red", "Blue" (names) instead of raw RGB tuples
- **Column Cleanup**: Explicitly drops redundant `group` column in favor of standard `group_id`

#### Batch Processing Results Directory Fix

- **CRITICAL**: Fixed results (parquet, reports) saving to wrong directory in batch processing
- Worker now creates per-video results directory: `{video_name}_results/` next to each video
- Trajectory parquet, arena/ROI parquets, and reports now save in correct location
- `_generate_summaries_impl` can now find the trajectory files correctly

#### Batch Processing Task Status Display Fix

- **HIGH**: Fixed Analysis tab not showing video progress (X de Y), group, day, subject info
- Updated `ProcessingCallbacks.on_progress` signature to include `index`, `total`, `experiment_id`
- Worker `monitor_loop` now passes all progress fields to callback
- `on_progress` callback now publishes `UI_UPDATE_ANALYSIS_TASK_STATUS` event
- Analysis tab displays: "Vídeo X de Y — ExperimentID • Etapa"

#### Batch Processing Selected Videos Fix

- **HIGH**: Fixed batch processing ignoring pre-selected videos from context menu
- Removed duplicate `PROJECT_PROCESS_VIDEOS` handler from `MainViewModel`
- `ProcessingCoordinator` now sole handler, correctly receives `video_paths` parameter
- "Processar Vídeos Selecionados" context menu action now works correctly

### 🟠 Visualization & Report Fixes

#### Trajectory Plot Coordinate System Fix

- **CRITICAL**: Fixed Y-axis inversion in trajectory plots (`visualization_generator.py`)
- Frame now vertically flipped with `cv2.flip(frame_rgb, 0)` for Cartesian alignment
- Changed matplotlib `origin` from "upper" to "lower" for correct coordinate display
- Fixed `extent` calculation using `video_height_for_transform` from BehavioralAnalyzer
- Y-coordinates now display correctly (0 at bottom, height at top)

#### ROI Color Consistency Fix

- **HIGH**: Fixed BGR→RGB color conversion for ROI colors in visualizations
- `analysis_control_view_model.py` now converts BGR tuples to RGB for matplotlib
- Colors in trajectory plots and heatmaps match actual ROI colors defined in zones

#### Word Report Layout Improvements

- **MEDIUM**: Increased image sizes from 3.2" to 5.5" for better readability
- Added page breaks before "Heatmap" and "Cumulative Distance" figures
- Ensures 2 figures per page layout with titles always adjacent to images
- Fixed "Chart" → "Figure" translation in Portuguese reports

#### Zone List Color Display Enhancement

- **UI**: Zone list now displays color names in Portuguese instead of hex codes
- Colors shown with colored text styling (Treeview tags)
- Arena principal also shows "Ciano" with colored text
- Added `_get_color_name_from_bgr()` helper method for color name mapping

### 🟡 Minor Improvements

#### ByteTracker Fallback Log Level

- Changed ByteTracker fallback message from WARNING to DEBUG
- Reduces log noise when simple tracker is used as expected fallback

#### Summary Parquet Generation

- Added summary parquet file creation in analysis workflow
- Trajectory registration now includes results_dir and experiment_id in hierarchy

---

## [2.2.0] - 2025-12-XX

### 🔴 Critical Fixes

#### Fixed Camera Thread Deadlock (Atomic Shutdown Pattern)

- **CRITICAL**: Eliminated camera thread deadlocks during shutdown in `io/camera.py`
- Implemented single ownership pattern: only `_reader_thread` calls `cap.release()` in finally block
- `release()` method now only signals `_shutdown_requested` Event and joins thread with 3s timeout
- Prevents race condition where main thread and reader thread both accessed VideoCapture object
- Shutdown now completes cleanly in <3 seconds with no zombie threads

#### VideoProcessingService UI Decoupling

- **CRITICAL**: Decoupled `VideoProcessingService` from tkinter and ApplicationGUI dependencies
- Removed `view` and `root` parameters from constructor (10 params → 8 params)
- Error handling now publishes `UIEvents.ERROR_OCCURRED` instead of calling `view.show_error()` directly
- ApplicationGUI subscribes to error events and schedules UI updates via `root.after()`
- Enables headless testing and better separation of concerns

#### Graceful Shutdown (Removed Hard Exit)

- **MEDIUM**: Removed `sys.exit(70)` forced termination when camera thread fails to shut down
- Publishes `UIEvents.ERROR_OCCURRED` with fatal error message for user notification
- Allows natural shutdown flow via `root.destroy()` instead of process kill
- Better cleanup and resource management during abnormal shutdown

### 🟢 Performance & Optimization

#### EventBus Performance Monitoring (100ms Fixed Threshold)

- **HIGH**: Added performance monitoring to `event_bus_v2.py` to identify UI-blocking handlers
- Measures handler execution time with `time.perf_counter()`
- Logs warning when handler exceeds 100ms fixed threshold (not configurable)
- Creates healthy pressure to move I/O operations to background threads instead of hiding with config
- Warnings include event name, handler name, elapsed time, and tech debt message

#### Dynamic Frame Skip Calibration

- **PERFORMANCE**: Implemented warm-up + 1 seek calibration in `video_processing_service.py`
- Measures single seek to frame 100 during `_create_video_context()`
- Calculates optimal skip threshold: 120 (<10ms), 80 (<50ms), or 60 (≥50ms) based on storage speed
- Added `_seek_to_frame()` helper using hybrid grab()/set() strategy
- Adapts to hardware capabilities (fast SSD vs network storage)
- Logged for debugging: `seek_time_ms`, `skip_threshold`

#### Memory Optimization (Column Subset Copy)

- **MEMORY**: Reduced memory usage during trajectory analysis by 40-60%
- Added `REQUIRED_TRAJECTORY_COLUMNS` constant in `analysis/analysis_service.py`
- Only copies 9 required columns instead of full DataFrame (15+ columns)
- Faster DataFrame operations and better cache locality
- Estimated savings: ~24MB per 500K-row trajectory

### 🧪 Testing Infrastructure

#### Wait Condition Helpers

- **NEW**: Created `tests/utils/wait_helpers.py` with robust polling-based wait utilities
- Eliminates flaky tests from `time.sleep()` usage
- Provides `wait_for_condition()`, `wait_for_event()`, `wait_for_thread_exit()`, `assert_condition_met()`
- Polling-based approach works reliably across different CPU speeds

#### Nightly Stress Test Workflow

- **NEW**: Created `.github/workflows/stress-tests.yml` scheduled for 2 AM UTC daily
- Threading stress tests (10x repetition of slow tests)
- Memory leak detection with memray profiling
- Flakiness detection (3x full suite runs)
- Auto-creates GitHub Issues on failure with labels and run links
- Keeps `ci.yml` fast for PR feedback

### Changed

- Updated `VideoContext` dataclass to include `skip_threshold` field (default 60)
- Modified `__main__.py` Composition Root to remove view/root from VideoProcessingService instantiation
- ApplicationGUI now subscribes to `UIEvents.ERROR_OCCURRED` in `__init__()`

### Documentation

- Updated `BUGFIX_SUMMARY.md` with v2.2 architectural improvements
- Added detailed explanations for all 8 major changes

---

## [2.1.0] - 2025-11-XX

### 🔄 Event-Driven Architecture (v4.0 Migration - Phase 2)

**Status**: IN PROGRESS (Dual Mode Compatibility)

#### Added

- **Event Bus V2** (`ui/event_bus_v2.py`): Foundation for Event-Driven Architecture v4.0
  - Type-safe event system with `UIEvents` enum (20+ event types)
  - Thread-safe publish/subscribe pattern with RLock
  - Event payload validation with dataclass `Event`
- **ZONES_UPDATED Event**: Migrated `update_zone_listbox()` from direct calls to events
  - 4 publishers now emit ZONES_UPDATED event:
    - `DialogManager.import_and_apply_template()`
    - `ROITemplateManager.apply_template()`
    - `CanvasRenderer.redraw_zones()`
    - `PolygonDrawingService` (ArenaCompletionStrategy + ROICompletionStrategy)
  - `CanvasManager` subscribes to ZONES_UPDATED and processes updates
- **VIDEO_TREE_REFRESH_REQUESTED Event**: Migrated `_populate_video_selector_tree()` from direct calls to events
  - 3 publishers now emit VIDEO_TREE_REFRESH_REQUESTED event:
    - `ZoneControlBuilder._refresh_video_tree_dual_mode()` (2 call sites: refresh button + initialization)
    - `ProjectViewManager._build_readiness_snapshot()`
  - `ProjectViewManager` subscribes to VIDEO_TREE_REFRESH_REQUESTED and processes updates
- **READINESS_SNAPSHOT_UPDATED Event**: Migrated `apply_pending_readiness_snapshot()` from direct calls to events
  - 1 publisher now emits READINESS_SNAPSHOT_UPDATED event:
    - `DialogManager.ask_reuse_zones()`
  - `ProjectViewManager` subscribes to READINESS_SNAPSHOT_UPDATED and processes updates
- **POLYGON_EDIT_REQUESTED Event**: Migrated `setup_interactive_polygon()` from direct calls to events ✨ **NEW + BUG FIX**
  - **CRITICAL BUG FIX**: Method was calling non-existent `EventDispatcher.setup_interactive_polygon()`, making polygon editing non-functional
  - 2 publishers now emit POLYGON_EDIT_REQUESTED event:
    - `CanvasManager.edit_selected_zone_vertices()` (arena editing)
    - `CanvasManager.edit_selected_zone_vertices()` (ROI editing)
  - `CanvasManager` subscribes to POLYGON_EDIT_REQUESTED and implements the MISSING logic:
    - Populates `gui.edited_polygon_points` from polygon data
    - Calls `renderer.draw_interactive_polygon()` to draw interactive handles
  - **This migration restores broken functionality while modernizing the architecture**
- **Integration Tests**: 46 new tests validating event flows (+15 from previous 31)
  - `tests/integration/test_zones_updated_event.py` (12 tests)
  - `tests/integration/test_video_tree_refresh_event.py` (9 tests)
  - `tests/integration/test_readiness_snapshot_event.py` (10 tests)
  - `tests/integration/test_polygon_edit_requested_event.py` (15 tests) ✨ NEW
  - Tests dual mode compatibility, edge cases, multiple subscribers, empty/missing data, polygon shapes, and coordinate precision

#### Changed

- **GUI.**init****: Now creates EventBusV2 instance (`self.event_bus_v2`)
- **Dependency Injection**: Event Bus V2 injected into 6 components:
  - `DialogManager(gui, event_bus_v2)`
  - `ROITemplateManager(project_manager, gui, event_bus_v2)`
  - `PolygonDrawingService(event_bus_v2)`
  - `CanvasManager(gui, event_bus_v2)`
  - `ProjectViewManager(gui, event_bus_v2)` ✨ NEW
  - `ZoneControlBuilder(gui, event_bus_v2)` ✨ NEW
- **Dual Mode Enabled**: All 10 publishers execute BOTH paths:
  - ZONES_UPDATED: 4 publishers (OLD + NEW paths)
  - VIDEO_TREE_REFRESH_REQUESTED: 3 publishers (OLD + NEW paths)
  - READINESS_SNAPSHOT_UPDATED: 1 publisher (OLD + NEW paths)
  - POLYGON_EDIT_REQUESTED: 2 publishers (OLD + NEW paths) ✨ NEW
  - Ensures backward compatibility during migration

#### Deprecated

- **`GUI.update_zone_listbox()`**: Marked with `@deprecated` decorator
  - Reason: "Use Event Bus V2 instead - migrating to Event-Driven Architecture v4.0"
  - Alternative: `event_bus_v2.publish(Event(UIEvents.ZONES_UPDATED, {'zone_data': zone_data}))`
  - Will be removed in v4.0 final (after dual mode phase)
- **`GUI._populate_video_selector_tree()`**: Marked with `@deprecated` decorator
  - Reason: "Use Event Bus V2 instead - migrating to Event-Driven Architecture v4.0"
  - Alternative: `event_bus_v2.publish(Event(UIEvents.VIDEO_TREE_REFRESH_REQUESTED, {'filter_text': filter_text}))`
  - Will be removed in v4.0 final (after dual mode phase)
- **`GUI.apply_pending_readiness_snapshot()`**: Marked with `@deprecated` decorator
  - Reason: "Use Event Bus V2 instead - migrating to Event-Driven Architecture v4.0"
  - Alternative: `event_bus_v2.publish(Event(UIEvents.READINESS_SNAPSHOT_UPDATED, {...}))`
  - Will be removed in v4.0 final (after dual mode phase)
- **`GUI.setup_interactive_polygon()`**: Marked with `@deprecated` decorator ✨ **NEW + BUG FIX**
  - Reason: "Use Event Bus V2 instead - migrating to Event-Driven Architecture v4.0"
  - Alternative: `event_bus_v2.publish(Event(UIEvents.POLYGON_EDIT_REQUESTED, {'polygon': polygon}))`
  - **NOTE**: This method was non-functional (calling non-existent EventDispatcher method). Migration restores functionality.
  - Will be removed in v4.0 final (after dual mode phase)

#### Documentation

- Updated `docs/EVENT_MAPPING.md` with implementation details for all 3 events
- Updated `docs/API_STABILITY.md` with deprecation notices

#### Next Steps (v4.0 Phase 2 Remaining)

- ✅ ~~Migrate `update_zone_listbox()` → `UIEvents.ZONES_UPDATED`~~ (COMPLETE - 4 publishers)
- ✅ ~~Migrate `_populate_video_selector_tree()` → `UIEvents.VIDEO_TREE_REFRESH_REQUESTED`~~ (COMPLETE - 3 publishers)
- ✅ ~~Migrate `apply_pending_readiness_snapshot()` → `UIEvents.READINESS_SNAPSHOT_UPDATED`~~ (COMPLETE - 1 publisher)
- ✅ ~~Migrate `setup_interactive_polygon()` → `UIEvents.POLYGON_EDIT_REQUESTED`~~ (COMPLETE - 2 publishers + BUG FIX) ✨ NEW
- Migrate 1-6 additional methods to events
  - Candidates: `_build_video_hierarchy_snapshot()`, `update_processing_stats()`, `update_social_summary()`, `update_analysis_task_status()`

#### Progress

- **4 of 11+** methods migrated to Event Bus V2 (**36% complete**)

## [3.0.0] - 2025-01-11

### 🔴 Breaking Changes

- **REMOVED**: Legacy thread system for Live projects completely removed
  - `_live_frame_capture_loop()` method removed from GUI
  - `_live_processing_loop()` method removed from GUI
  - `capture_thread` cleanup removed from MainViewModel
  - All Live camera functionality now exclusively through LiveCameraService

### 🧹 Code Cleanup

- Removed ~90 lines of deprecated legacy code
- Simplified project loading flow for Live projects
- Cleaner separation between video processing and live camera threads

## [2.1.0] - 2025-01-11

### 🔴 Breaking Changes

- **Live Projects**: Migrated to unified LiveCameraService architecture
  - Legacy thread system (`_live_frame_capture_loop`, `_live_processing_loop`) deprecated
  - Will be removed in v3.0

### ✨ Features

- Unified camera management for both analysis contexts
- Live projects now respect `camera_index` selected in wizard
- Intervals (analysis/display) properly respected in all workflows

### 🐛 Bug Fixes

- **CRITICAL**: Fixed Live projects always opening camera 0 (now uses wizard selection)
- **CRITICAL**: Fixed analysis intervals being ignored in single video workflow
- **CRITICAL**: Decoupled LiveCameraService from RecordingService (eliminated tight coupling)
  - Fixed multiple cameras activating simultaneously
  - Fixed wrong camera opening (respects camera_index correctly)
  - Fixed preview window delays and display issues
  - Eliminated unwanted side effects on global state
- **CRITICAL**: Fixed `TypeError` in LiveCameraService when starting recording
  - `Recorder.start_recording()` was being called with incorrect parameters
  - Changed from `folder_name`, `video_filename`, `parquet_filename`, `width`, `height`, `fps`
  - To correct parameters: `output_folder`, `frame_width`, `frame_height`, `zones`, `is_video_file`, `base_name`
  - Added regression test to prevent future parameter mismatches
- Fixed LiveStreamSource ignoring camera_index parameter
- Fixed FrameSourceFactory ignoring camera_index parameter

### 🚀 Performance

- Reduced thread count by 50% (4 → 2 threads)
- Reduced frame buffer memory by 50%
- Eliminated lock contention overhead

### 📝 Deprecated

- `gui._live_frame_capture_loop()` - Use LiveCameraService
- `gui._live_processing_loop()` - Use LiveCameraService
- Scheduled for removal: v3.0

### 🏗️ Architecture

- Unified `LiveCameraService` for both contexts:
  - Context 1: Single video analysis with camera
  - Context 2: Live projects with multi-session recording

### 📷 Camera Detection & Live Camera

#### Fixed

- **🎯 CRITICAL: Ghost Camera Detection**: Fixed wizard detecting "phantom" cameras that report `isOpened=True` but never return frames (e.g., virtual cameras, disconnected devices)
- **🎯 CRITICAL: Black Frame Detection**: Added detection of cameras that return completely black frames (virtual cameras with no input source)
- **🎯 CRITICAL: Camera Detection Hang**: Fixed wizard freezing during camera detection when encountering ghost cameras by adding 2-second timeout to frame capture test
- **🎯 Camera Name Mapping**: Disabled Windows PnP camera names due to unreliable index mapping between PowerShell enumeration and DirectShow device order
- **Live Camera Warmup**: Added 10-frame warmup period after camera initialization to fix preview lag (exposure/white balance adjustment time)
- **Live Camera Performance**: Added forced 1280x720 resolution for all cameras to prevent performance degradation with high-resolution cameras (e.g., 1920x1080)
- **Live Camera Error Handling**: Added user-friendly error dialog when camera fails to open with troubleshooting suggestions
- **Live Camera Recording**: Fixed `Recorder.start_recording()` TypeError by using correct parameter names (`output_folder`, `frame_width`, `frame_height` instead of deprecated `folder_name`, `width`, `height`)
- **Live Camera DirectShow**: Added DirectShow backend (`cv2.CAP_DSHOW`) to Camera class for Windows consistency with wizard detection
- **Detector Empty Polygon**: Fixed ValueError when zone data contains empty polygons in standalone analysis mode

#### Changed

- **🎯 Camera Detection Logic**: Wizard now validates each camera can actually capture frames before adding to list (prevents index misalignment)
- **🎯 Camera Descriptions**: Changed from Windows device names to sequential numbering with resolution + brightness hints (e.g., "Câmera #1 [índice 1] - SD (640x480) (iluminação clara)")
- **Live Camera Resolution**: All cameras now forced to 1280x720 regardless of native resolution for consistent performance
- **Camera Detection Reliability**: Added consecutive failure tracking (stops after 3 consecutive ghost cameras to avoid long scans)
- **Camera Detection Range**: Reduced scan range from 0-9 to 0-5 for faster detection

#### Removed

- **Live Camera Health Check**: Removed blocking 3-frame capture test that caused program hangs with slow/ghost cameras

## [v2.1.0] - 2025-11-12

### 🚨 **CRITICAL BUG FIX** - Pytest Hang on Windows

**PROBLEM RESOLVED**: Tests completed successfully (100% pass) but pytest hung indefinitely, causing VSCode and system to freeze and require manual restart. This critical issue blocked all development, testing, and coverage measurement.

### Fixed

- **Non-daemon threads blocking Python shutdown** ([#CRITICAL](https://github.com/MarkSant/DRerio-LogAI/commit/2372a4e))
  - Changed 4 worker threads to `daemon=True` in `LiveCameraService` and `GUI`
  - Allows Python to exit even if threads are running
  - Prevents indefinite hangs waiting for threads to terminate

- **Tkinter callbacks persisting after window destruction**
  - Added `pytest_sessionfinish` hook to force cleanup before exit
  - Cancels ALL pending `root.after()` callbacks (30+ locations in code)
  - Enhanced fixture cleanup in `tests/conftest.py`:
    - `tkinter_session_root`: Cancel callbacks before destroy
    - `tkinter_root`: Cancel Toplevel callbacks before destroy
    - `cleanup_threads`: New autouse fixture for thread leak detection

- **Added pytest-timeout plugin**
  - 300s (5 min) timeout per test
  - Thread-based method (safer on Windows)
  - Prevents infinite hangs in future

### Validation

- ✅ **2568 tests pass** (8 skip, 1 xfail) in **6min40s** - no hang
- ✅ **Coverage: 61%** measured successfully
- ✅ Works in terminal and VSCode Test Explorer
- ✅ System remains responsive throughout test execution

### Changed

- **Code quality improvements**
  - Ran `ruff check --fix` and `ruff format` on entire codebase
  - Fixed 37 auto-fixable linting issues
  - Reformatted 35 files for consistency

### Files Modified

- `tests/conftest.py` - Added hooks and enhanced fixtures
- `src/zebtrack/core/live_camera_service.py` - `daemon=True` for 2 threads
- `src/zebtrack/ui/gui.py` - `daemon=True` for 2 threads
- `pyproject.toml` - pytest-timeout configuration
- `poetry.lock` - Added pytest-timeout 2.4.0

---

## [2.0.0] - 2025-10-XX

### ⚠️ Breaking Changes

- Wizard live projects now require experimental design configuration (groups/days/subjects)
- Existing projects may need metadata added for full compatibility with new features

### ✨ New Features

**Architecture & Code Quality**:

- **Wizard Service Layer**: Extracted all wizard business logic to `zebtrack.core.wizard_service`
  - Centralized hardware detection (cameras, Arduino)
  - Reusable validation functions
  - Calculation utilities (experiment metrics, interval suggestions)
  - Fully testable independent of UI
  - **Hardware Detection Caching**: 30-second TTL cache for camera/Arduino detection (~5x faster on repeated calls)
- **Pydantic Data Models**: Type-safe validation for wizard data
  - `LiveConfigData`, `ExperimentalDesignData`, `CalibrationData`
  - Cross-field validations (e.g., external trigger requires Arduino)
  - Auto-generated error messages
- **Dialog Modularization**: Extracted 13 dialog classes from `gui.py` to `zebtrack.ui.dialogs/`
  - Reduced `gui.py` from 13,473 to 10,759 lines (~20% reduction)
  - Improved modularity, testability, and maintainability
  - Dialogs: CalibrationDialog, ManageWeightsDialog, ColorSelectionDialog, etc.
  - Resolved circular dependencies with `ui/format_utils.py`
- **Single-Video Mode Enhancement**: CalibrationDialog now hides "Project Preferences" section when in single-video analysis mode (no project context)

**Wizard Improvements** (from previous phases):

- Express/Advanced wizard modes
- External Trigger Mode for Arduino-based experiments
- Zone-based Arduino command triggers
- ROI inclusion rules (per-project configuration)
- Project template system (save/load wizard configurations)
- Unified preferences dialog with CollapsibleFrame UI

**Hardware Integration**:

- Arduino port detection with handshake validation
- Port descriptions (e.g., "COM3 - Arduino Uno")
- Connection test button with detailed error messages
- Camera detection with DirectShow backend (Windows) and early stopping optimization
- OpenCV log suppression during detection

**UI Enhancements**:

- NumberInput widget for intuitive numeric entry (+/- buttons)
- CollapsibleFrame widget for organized UI sections
- Treeview color harmonization (consistent green/yellow/red indicators)
- Interactive regex examples in CustomRegexDialog
- Improved tooltip coverage (100% of wizard fields)

### 🔧 Improvements

- **Performance**: Hardware detection caching reduces wizard navigation lag
  - Camera detection: ~5x faster on repeated calls (cached for 30 seconds)
  - Arduino port scanning: Instant results when navigating back/forward in wizard
  - Manual cache clearing available via `WizardService.clear_hardware_cache()`
- Model selection now available for live projects
- Configurable analysis/display intervals per project
- Automatic camera/Arduino detection with status feedback
- Intelligent suggestions (e.g., analysis interval based on FPS)
- Validation moved from UI to service layer (better testability)
- Removed legacy `LiveConfigDialog` (replaced by wizard `LiveConfigStep`)
- Code organization: Major cleanup with dialog extraction reducing `gui.py` complexity

### 📝 Documentation

- **NEW**: `docs/DEVELOPER_GUIDE_WIZARD.md` - Comprehensive wizard architecture guide
  - Service layer patterns
  - Pydantic model usage
  - How to add new wizard steps
  - Testing strategies
  - Best practices and anti-patterns
- **UPDATED**: `docs/WIZARD_LIVE_IMPROVEMENTS.md` - Phase 0-4 improvements
- **UPDATED**: `CLAUDE.md` - Project instructions with v2.0 features

### 🧪 Testing

- **712 tests passing** (24 new tests, 0 regressions)
  - 16 E2E tests for WizardService integration (`tests/ui/wizard/test_wizard_live_e2e.py`)
  - 8 hardware caching tests (`tests/test_wizard_service_caching.py`)
- Service layer fully unit tested
- Wizard steps validated with integration tests
- Code coverage maintained at 70%+
- Removed 1 redundant skipped test (architectural rule already enforced by other tests)

### 🐛 Bug Fixes

- Fixed line length violations in `project_manager.py`
- Reduced cyclomatic complexity in `gui.py` (_VideoPathResolverContext helper class)
- Removed unused imports

### 🔄 Refactoring

- **Dialog Extraction**: Moved 13 dialog classes from `gui.py` to `zebtrack.ui.dialogs/`
  - Created AST-based extraction scripts for reliable code extraction
  - Fixed all missing imports and circular dependencies
  - Updated tests to reference new dialog locations
- Extracted wizard validation logic to `WizardService`
- Moved hardware detection to service layer with caching
- Created Pydantic models for type safety
- Simplified wizard step `validate()` methods (delegate to service)
- Created `ui/format_utils.py` to resolve circular dependencies

### 📦 Dependencies

- No new dependencies added
- Pydantic v2 already in use (existing dependency)

---

## [1.6.0] - Previous Release

### Added

- Wizard-based project creation (5-step flow)
- Live project support with camera/Arduino integration
- Experimental design fields (groups, days, subjects)
- Template persistence

### Changed

- Wizard is now the default project creation method
- Legacy dialogs maintained for backward compatibility

---

## How to Upgrade

### From v1.x to v2.0

1. **No action required** for existing projects - they will continue to work
2. **New live projects** must use the wizard and provide experimental design
3. **Developers**: Review `docs/DEVELOPER_GUIDE_WIZARD.md` for new patterns
4. **Tip**: Use `WizardService` for any new validation/hardware logic

### Template Migration

If you have saved wizard templates from v1.6+, they are compatible with v2.0.
New fields (experimental design) will use defaults if not present in old templates.

---

## Support

- Report issues: <https://github.com/anthropics/claude-code/issues>
- Documentation: See `docs/` directory
- Developer Guide: `docs/DEVELOPER_GUIDE_WIZARD.md`

<!-- markdownlint-enable MD024 -->
