# Labirinto de Barnes (ratos)

Guia de uso do protocolo de Barnes, introduzido na versão 8.1 (#633), com as métricas v2 da
TASK-089. Para os detalhes técnicos, veja [`docs/tasks/v8.1/barnes/`](../../tasks/v8.1/barnes/).
Versão em inglês: [Barnes maze](BARNES_MAZE.md).

## 1. Criar o projeto

1. No assistente de criação, na primeira etapa, abra **Perfil do Experimento** e escolha
   **Modelo animal: Roedor (rato ou camundongo)** e **Protocolo: Labirinto de Barnes
   (roedores)**. Ou carregue o template embutido **Barnes maze (rat)**.
2. O Barnes fixa a vista de cima, analisa todo quadro (`analysis_interval_frames = 1`) e já cria
   a janela de análise com a predefinição Barnes v2.
3. Na **Calibração**, informe o **Diâmetro da mesa (cm)** (padrão 184 cm). Ele vale para largura
   e altura. O quadro **Tentativa do Labirinto de Barnes** traz o **Teto da tentativa (s)**: o
   tempo a partir do qual uma tentativa sem entrada é censurada. O padrão é 240 s; a planilha do
   laboratório usa 180 s.
4. Escolha o peso de detecção do rato. O peso precisa ter as classes `arena`, `experimenter`,
   `rat` e `start_box` com papéis definidos (arena, contexto, sujeito, contexto).
5. **Várias tentativas por dia:** quando cada rato faz várias tentativas no mesmo dia (por
   exemplo, `GC1-1.mp4`, `GC1-2.mp4`, `GC1-3.mp4`), declare a tentativa no assistente. No
   pré-gravado, use o **Padrão da tentativa** em **🔧 Regex personalizada**; ao vivo, preencha
   **Tentativas por Dia**. Cada tentativa ganha a sua pasta `Tentativa_N/`, e os relatórios contam
   animais, não tentativas. Veja
   [Tentativas](PRIMEIROS_PASSOS.md#tentativas-várias-sessões-do-mesmo-animal-no-mesmo-dia).

Para um vídeo avulso ou uma sessão ao vivo sem projeto, os mesmos campos aparecem no diálogo de
configuração.

## 2. Desenhar a arena com o Assistente Barnes

Na aba **Zonas**, o botão **Assistente Barnes** aparece só em projetos Barnes.

1. **Mesa:** **Detectar mesa (auto)** usa a classe `arena` do peso; se não servir, clique em 5 ou
   mais pontos da borda da mesa.
2. **Toca:** clique no buraco em que o rato consegue entrar (**Clicar na toca**). O app distribui
   os buracos em volta da mesa, encaixa cada um no buraco escuro real e mostra a prévia.
3. **Número de buracos:** o assistente testa 18 e 20 e mostra o resultado ("detectado: N ·
   projeto: M"). A mesa atual do laboratório tem 18. Se a contagem detectada for diferente da do
   projeto, ele pergunta antes de mudar.
4. **Tipo de sessão:** **Treino** ou **Teste (probe)**, por vídeo.
5. **Aplicar.** São criadas a arena, a ROI `quadrante_alvo` (a fatia com a toca e mais dois
   buracos de cada lado), a ROI `toca` e uma ROI por buraco-isca, nomeada pela distância à toca
   (`buraco_+01`, `buraco_-01`, …, `buraco_oposto`; positivo = sentido horário).
6. **Aplicar a outros vídeos…** copia o desenho e refaz o encaixe em cada vídeo. Na memória
   operacional, em que a toca muda a cada dia, clique a toca de cada vídeo. Uma cópia duvidosa vai
   para revisão manual, e um vídeo com enquadramento diferente não é gravado.

Não renomeie essas ROIs: os nomes são o que as métricas leem.

## 3. Como o app decide visitas, encontro e entrada

- **Início:** a caixa de partida e o experimentador saem de cena e o rato está visível.
- **Visita a um buraco (nose poke):** a caixa de detecção do rato cobre pelo menos 30 % do disco do
  buraco por 2 quadros. O rabo ou o flanco passando ao lado de um buraco também podem contar; veja
  a seção 5.
- **Encontro:** a primeira visita à toca. Nunca vem depois da entrada. Quando nenhuma investigação
  é detectada antes da entrada, o encontro é a entrada, com aviso (o rato não entra sem achar o
  buraco).
- **Entrada (quatro patas):** o rato fica majoritariamente sobre a toca e visivelmente menor do
  que no resto da tentativa (parte do corpo já dentro do buraco) por meio segundo, ou some com a
  última posição na toca. Sem entrada, a latência é o teto, marcada como censurada.
- **Teto efetivo:** o menor entre o teto da tentativa e o teto da janela de análise. Uma janela
  que parou antes nunca deixa o relatório afirmar um tempo que ninguém observou; o aviso diz qual
  teto valeu.

A janela de análise fecha na entrada, não no primeiro toque. Uma janela criada antes da 8.1 (v1)
continua valendo; no editor da janela, **Atualizar para a predefinição Barnes v2…** explica o que
muda antes de trocar.

## 4. Resultados

As métricas seguem a planilha de pontuação manual do laboratório (métricas v2):

- **Em toda tentativa** (treino e probe):
  - o **score do primeiro buraco** (o "Score Erro" da planilha: toca = 1, +1 por buraco de
    distância, oposto = 10);
  - a **latência do primeiro erro**;
  - as **tentativas** até a toca.
- **Estratégia:** **Direta** é até 2 erros. Para corrigir, clique com o botão direito no vídeo, na
  árvore de relatórios, e escolha a estratégia. O relatório marca o valor como "corrigido
  manualmente"; gere o relatório de novo depois de corrigir.
- **Intervalo da tentativa:** do início à entrada, ou ao teto quando não há entrada, limitado ao
  fim da gravação e ao STOP da janela. A **distância**, o **tempo no quadrante-alvo** e o **tempo
  fora dele** são medidos nesse intervalo, então os dois tempos somam o intervalo.
- **Nada é inventado.** Sem nenhuma visita real detectada, o score, as tentativas e a estratégia
  automática ficam "não medido". Uma visita já em curso no início guarda o buraco, mas a latência
  dela fica sem medida.
- **Relatório individual (`.docx`):** latências (as censuradas aparecem como "≥" o teto, por
  exemplo "≥ 240 s"), erros primários, totais e perseverativos, estratégia, primeiro buraco,
  tempos de quadrante, um diagrama dos buracos com a ordem das visitas e a trajetória numerada.
- **Planilha (`.xlsx`):** colunas `barnes_*` e a aba `barnes_visits` com a sequência de visitas.
- **Relatórios parcial e unificado:** curvas de aprendizagem por grupo e dia, e por sessão
  (D1-T1, D1-T2, …), distribuição das estratégias e comparação do probe, com **n = animais
  distintos**: as tentativas de um animal entram primeiro numa média. Latências censuradas são
  contadas à parte.
- **Relatórios da 8.1:** um relatório que mistura sumários da 8.1 e da v2 avisa quais métricas
  mudaram. Gere de novo os relatórios individuais para atualizá-los.
- **Falhas:** uma falha numa seção do Barnes vira a linha "Seção de Barnes indisponível", e o
  relatório genérico sai normalmente.

## 5. Calibrar contra a pontuação manual

Os limiares foram calibrados contra a pontuação manual de um laboratório em 45 tentativas
(15 ratos, 3 tentativas cada; resultados em [`VALIDATION.md`](../../tasks/v8.1/barnes/VALIDATION.md)
§7.6). Com as suas planilhas, dá para repetir a comparação nos seus vídeos. O passo a passo,
incluindo o que exportar das planilhas e uma divisão recomendada dos vídeos, está no mesmo
arquivo. O comando de partida é:

```bash
python scripts/barnes_validation.py init-mapping --out mapeamento.yaml
```

O que essa calibração mudou:

- **Entrada na toca:** os limiares antigos perdiam a maioria das entradas, porque o buraco de
  fuga é menor que um rato entrando. Os novos padrões (30 % da caixa sobre o buraco, no máximo
  metade do tamanho habitual, por 0,3 s) as encontram. Um projeto criado antes guarda a janela
  que salvou: abra o editor da janela de análise, clique em **Predefinição: labirinto de Barnes**, salve e gere
  os relatórios de novo.
- **Regra de visita:** `bbox_cover` continua. A regra `head_point` (a frente da caixa no sentido
  do movimento) perdia cutucadas reais, porque o rato anda pela borda e enfia a cabeça no buraco
  de lado.
- **Distância percorrida:** a do app é cerca de metade da que um rastreador por limiar mede nos
  mesmos vídeos, com a mesma ordem dos animais. Compare distâncias dentro de uma mesma ferramenta.

## 6. Limites conhecidos

- Uma tentativa por vídeo; várias tentativas do mesmo rato no mesmo dia são vídeos separados, um
  por tentativa.
- Uma arena com um animal (multi-aquário não é suportado no Barnes).
- Se a caixa de detecção inclui a cauda, uma visita pode ser contada onde só passou o rabo, e a
  entrada pode ser detectada mais tarde ou não ser detectada.
- Os padrões do roedor (congelamento 2,0 cm/s por 1,0 s) são provisórios.
