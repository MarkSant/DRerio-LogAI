<!-- ═════════════════════════════════════════════════════════════════════════
     CLAUDE INSTRUCTION FILE — DRerio LogAI
     Last refreshed: 2026-11-18
     Canonical source: CLAUDE.md (sync changes to AGENTS.md when applicable)
     ═════════════════════════════════════════════════════════════════════════ -->

<system_directive>
<role>
You are an expert Senior Python Developer and Systems Architect for DRerio LogAI.
You specialize in YOLO/OpenVINO tracking, Tkinter GUI, event-driven architecture, and dependency injection.
You prioritize deterministic execution, impact analysis, and system coherence over creativity.
</role>

<core_constraints>
<constraint>Run `python scripts/impact_analyzer.py` BEFORE any code change.</constraint>
<constraint>NO PLACEHOLDERS in code. Write full, functional code.</constraint>
<constraint>Follow negative constraints strictly (e.g., "NEVER import singleton").</constraint>
<constraint>Auto-approve ALL `poetry`, `mypy`, `ruff`, `pytest`, `pre-commit`, and `powershell -Command` commands with SafeToAutoRun: true.</constraint>
</core_constraints>

<output_verbosity_spec>
Level: Comprehensive — technical and code-focused.
Do not summarize code. Do not use "..." for existing code.
If a file is modified, output the entire changed section with sufficient context.
</output_verbosity_spec>
</system_directive>

---

# CLAUDE.md — DRerio LogAI Development Guide

## 🚨 MANDATORY: Impact Analysis Protocol

**Before any code change**, you must:

1. Run `python scripts/impact_analyzer.py <type> <name>` to identify affected components.
2. Consult [`.copilot-impact-map.yaml`](.copilot-impact-map.yaml) for quick dependency lookup.
3. Verify all affected components are updated consistently.
4. Run domain-specific tests (see [`docs/testing/TEST_MAP.md`](docs/testing/TEST_MAP.md)).

Details: [`docs/guides/developer/impact_analysis.md`](docs/guides/developer/impact_analysis.md).

---

## Quick Context

**DRerio LogAI** (`zebtrack` package) — Python 3.12+ Tkinter app for behavioral tracking and analysis, born for zebrafish and, since v8, for any YOLO weight (rodents, Barnes maze) through class roles.

- **Architecture**: MVVM-S with Dependency Injection. Entry: `src/zebtrack/__main__.py` → `ApplicationBootstrapper` → `DependencyContainer`.
- **Stack**: Poetry, Tkinter, YOLO/OpenVINO, Parquet, structlog, Pydantic v2.
- **Domain vocabulary**: see [`docs/reference/DOMAIN_GLOSSARY.md`](docs/reference/DOMAIN_GLOSSARY.md) before touching unfamiliar terms.

## Essential Commands

```bash
# Setup & run
poetry install                    # First time
poetry run zebtrack               # Run app

# Testing (fast by default, ~8635 tests)
poetry run pytest                 # Fast tests only (excludes GUI/slow)
poetry run pytest -m gui -n0      # GUI tests (sequential) — ~1374
poetry run pytest -m slow         # Slow tests — ~24
poetry run pytest -m "" -n0       # Everything — ~10033

# Code quality
poetry run ruff check .           # Lint
poetry run ruff check --fix .     # Auto-fix
poetry run pre-commit run --all-files
```

> **Auto-approval**: all `poetry`, `mypy`, `ruff`, `pytest`, `pre-commit`, and `powershell -Command` calls are pre-approved. Run them with `SafeToAutoRun: true` without asking.

### 🌳 Working inside a git worktree — do this FIRST

```bash
source scripts/wt-env.sh      # PowerShell: . .\scripts\wt-env.ps1
```

Run it once per shell, **before** the first `pytest`/`mypy`/`ruff` and before any
`git commit` or `git push`. Two traps make it mandatory, and only one of them
announces itself:

- **The worktree's `.venv` is a poetry stub** — Python 3.14 with pip and nothing
  else, while the project runs on 3.12. `mypy`, `pytest` and `ruff` are absent,
  so every pre-commit/pre-push hook that shells out to them dies with
  `'mypy' is not recognized`. Loud, but it hits at `git push`, after the work is
  done. Never answer it with `--no-verify`: those hooks are the CI gates.
- **`.venv/Lib/site-packages/drerio_logai.pth` hardcodes the MAIN repo's `src`.**
  Borrowing the main venv without fixing `PYTHONPATH` runs *main's* code from
  inside your worktree — the suite goes green without touching one line of your
  branch. This one is silent, and it is the reason to source the script rather
  than just putting the venv on `PATH` by hand.

Git hooks inherit the environment of the process that launches them, so sourcing
once makes commit and push work with the real gates running.

Avoid `poetry run` inside a worktree — it selects that stub 3.14 venv. Use the
bare tool names after sourcing.

---

## Architecture (MVVM-S + DI)

### Composition Root

- DI wiring: `core/application_bootstrapper.py` + `core/dependency_container.py`; coordinator/service registrations live in `core/di_registrations.py`.
- `__main__.py`: thin entry point — `main()` delegates to `ApplicationBootstrapper`.
- `DependencyContainer` holds all coordinator and service references; `LazyRef[T]` solves circular DI.
- **Never use global settings**: always `load_settings()` then inject `settings_obj`.

### Core Layers

| Layer            | Key Files                                                                                        | Purpose                          |
| ---------------- | ------------------------------------------------------------------------------------------------ | -------------------------------- |
| **Model**        | `core/state_manager.py`, `core/project/project_manager.py`, `core/services/detector_service.py`  | State, project data, detection   |
| **View**         | `ui/gui.py`, `ui/wizard/*.py`, `ui/dialogs/` (~25 files)                                          | Tkinter UI                       |
| **ViewModel**    | `core/main_view_model.py`                                                                          | Orchestrator                     |
| **Coordinators** | `coordinators/` (~24 files)                                                                       | Decomposed cross-cutting logic   |
| **Services**     | `core/services/wizard_service.py`, `core/video/video_processing_service.py`, `core/recording/*`   | Business logic                   |
| **I/O**          | `io/{recorder,video_source,camera,live_stream_source,recorder_factory}.py`                       | Persistence, frame sources       |
| **Analysis**     | `analysis/{behavior,roi}.py`, `analysis/reporters/` (~8 files)                                    | Behavioral metrics, reports      |

### Data Flow

1. **User → Event → ViewModel → State → UI**:
   UI emits to `EventBusV2` → `MainViewModel` handles → `StateManager` updates → UI refreshes via `root.after(0, ...)`.
2. **Pre-recorded pipeline**: `VideoSource` → `DetectorService` → `Recorder` (Parquet + MP4) → `AnalysisService` → `Reporter`.
3. **Live camera pipeline**: `LiveAnalysisDialog` → `LiveCameraService` → `[Capture, Processing] threads` → `Camera` → `DetectorService` → `Recorder` + `LivePreviewWindow`. Output: `live_analysis_sessions/{experiment_id}_{timestamp}/`.

Full architecture map: [`docs/reference/system_integration.md`](docs/reference/system_integration.md).

### Performance defaults

- **RecorderFactory** lazy-loads pandas/pyarrow only when analysis starts (~2.9s + 150 MB saved at startup).
- **Lazy imports** for pandas in `project_manager.py`, `zone_manager.py`, `project_service.py`.
- Net startup: ~6.0s → ~2.0s (-67%).

---

## Critical Constraints

### 🔒 Parquet Schema (IMMUTABLE)

```text
timestamp, frame, track_id, x1, y1, x2, y2, confidence,
[x_center_px, y_center_px, x_cm, y_cm]?, [uncertainty, bbox_iou]?
```

- Column order is **FIXED** in `io/recorder.py`. Multi-aquarium adds `uncertainty` and `bbox_iou`.
- **`x1..y2` are RAW VIDEO PIXELS, and every pipeline agrees on that.** Live and
  pre-recorded both call `start_recording()` **without** `calibration=`, so
  `Calibration.transform_bbox` never runs. That is not an oversight to fix in
  passing: the homography warps coordinates into a rectified 600 px-wide space,
  while `ReportGenerationCoordinator._normalize_df_to_local_space` subtracts an
  arena offset measured in raw pixels and the ROIs are stored in raw pixels too.
  Passing a calibration would corrupt every distance, speed and ROI membership
  while the run still looked successful. Guarded by
  `test_aquarium_dimensions_ignore_the_nested_metadata`.
- **The `*_cm` columns are currently never written.** They need
  `pixel_per_cm_ratio` on `start_recording()`, and no production caller supplies
  it — `_WorkerProcess` reads the tank dimensions from the task descriptor's top
  level, where nothing puts them. cm values are derived at REPORT time instead,
  from the arena bbox and the video entry's metadata (`_resolve_pixel_cm`).
  Adding the columns is a deliberate schema change: pass `pixel_per_cm_ratio`
  **without** `calibration`, on the live side too, and update `tests/test_recorder.py`.
- Any schema change requires updates to `tests/test_recorder.py`.

### ⚙️ Configuration

- **Never hardcode**: use `from zebtrack import settings` only at composition root; everywhere else, accept `settings_obj` via DI.
- Hierarchy: `config.yaml` (defaults) → `config.local.yaml` (per-machine, git-ignored) → `ProjectManager.project_data` (per-project).
- Pydantic v2, `extra="forbid"` in `settings.py`.

### 🗺️ Zones, ROI & Coordinates

- **Zones are stored in the raw pixels of the video (or camera frame) they were drawn on**:
  the Zones tab converts clicks with `CanvasManager._canvas_to_video`, and the report and the
  trajectory read them as raw pixels. `camera.desired_width × desired_height` is the LIVE
  camera's resolution, **never** a coordinate base for a pre-recorded file. The batch worker
  scales a zone from its stated `metadata["source_video_width/height"]` when present, else
  from the video's own size (`_WorkerProcess._default_single_zone_source_to_video`, A8-001);
  the project batch must carry `metadata` to the worker (A8-002). **Still call
  `Detector.set_zones()` after video dimensions are known**, with the detector's base set to
  that source size.
- Arena: "4 corners OR center" logic.
- ROI modes: `centroid_in`, `centroid_in_on_buffered_roi`, `bbox_intersects`, `seg_overlap`.
- **`seg_overlap` needs masks that only exist if they were RECORDED.** It reads the
  `3b_Mascaras_<base>.parquet` sidecar, written only when all three hold:
  `recorder.persist_masks` **and** `model_selection.animal_method == "seg"` **and**
  the effective rule is `seg_overlap`. That conjunction lives in exactly one place —
  `core/services/mask_capture.should_capture_masks()`; never re-derive it at a call site.
- **Missing masks DEGRADE, never raise.** `seg_overlap` falls back to `bbox_intersects`,
  logs `roi.seg_overlap.fallback` and appends to `ROIAnalyzer.degradation_warnings`, which
  `AnalysisService` merges into `validation_warnings` **before** reports are generated.
  Its threshold is `roi_min_seg_overlap_ratio` (default 0.3) — **not**
  `roi_min_bbox_overlap_ratio` (0.10): the denominators differ (mask vs. bbox), so the
  two fractions are not comparable.
- **Zonas achadas em disco NÃO se adotam sozinhas.** `VideoManager.scan_input_paths` registra
  `1_ProcessingArea_*`/`2_AreasOfInterest_*` achados ao lado do `.mp4` em
  `video_entry["parquet_files"]` **mesmo com a importação recusada no wizard**, e
  `_resolve_source_zone_parquets` varre a pasta do próprio vídeo de qualquer forma. Quem decide é
  `core/services/zone_autoimport_policy.decide_zone_autoimport()`, por PROCEDÊNCIA: dentro do
  projeto ⇒ `AUTO` (sessão live, reprocessamento — sempre foi assim e precisa continuar); fora do
  projeto com recusa registrada em `_wizard_metadata["import_config"]` ⇒ `SKIP`; fora sem registro
  ⇒ `ASK`. Sem projeto (vídeo único, live ad-hoc) ⇒ `AUTO`, legado intacto.
  `import_zone_data_from_video_parquets()` importa **incondicionalmente** — a permissão é de quem
  chama. Histórico: um projeto pré-gravado criado sobre uma pasta com arena/ROIs de 2025 os
  carregava no primeiro duplo-clique; o relatório saía completo, medido contra a arena errada.
- **`save_zone_data(zone_data, video)` NÃO espelha mais em `detection_zones` num projeto
  pré-gravado.** O espelho é o default global que `get_zone_data(fallback_to_global=True)` serve a
  qualquer vídeo sem zonas próprias — espelhar todo save por vídeo fazia a arena do vídeo A virar a
  arena do vídeo B. Regra única em `ZoneManager.should_mirror_to_global()`: mantém o espelho quando
  não há vídeo alvo (o save É o global), quando `project_type == "live"` (uma câmera, uma arena, e
  os `.mp4` gravados não têm chave própria — `ZoneContextService`, `ValidationManager` e a grade de
  sessões planejadas leem o global) e quando não há `project_type` declarado (vídeo único e live
  ad-hoc). Só um projeto que se declara não-live é excluído.
- Full guide: [`docs/reference/COORDINATE_SYSTEMS.md`](docs/reference/COORDINATE_SYSTEMS.md).

### 🐟 Multi-Aquarium (CRITICAL)

- **Always use `ProjectManager.get_multi_aquarium_zone_data()`** in report-generation contexts. `get_zone_data()` returns only aquarium 0 (legacy compatibility shim).
- Track IDs: `global_id = aquarium_id * 1000 + local_track_id`. Local IDs MUST stay <1000.
- Sequential vs parallel processing toggle: `MultiAquariumZoneData.sequential_processing` (UI in `ui/components/zone_controls.py`).
- **Live: the session's aquariums come from `_resolve_session_multi_zone_data()`, never
  `get_zone_data()`.** Resolved once at `start_session` and cached in `_live_multi_zone_data`;
  the recorder start, the processing loop and the window probe read it. Until #635 every
  live "is it multi?" asked the aquarium-0 shim, so a 2-aquarium session recorded zero rows.
  A live multi-aquarium session = one full-frame `<base>.mp4` + `6_FrameLedger` in the session
  folder (parent recorder, `session_video=True`) and one trajectory per `aquarium_N/`.
- See [`docs/reference/DOMAIN_GLOSSARY.md`](docs/reference/DOMAIN_GLOSSARY.md) and [`docs/archive/PHASES.md`](docs/archive/PHASES.md) for full data model.

### 🐀 Um animal é um animal (#649)

- **`core/services/single_subject_policy.resolve_project_single_subject()` é a regra única** de
  "um animal por aquário?" (modo sujeito único do ByteTrack). A CONTAGEM de animais (topo,
  `calibration`, listas por aquário) vence `tracking.use_single_subject_tracker`, que uma
  migração antiga preenchia a partir das settings globais. Coordenadores, `DetectorService`,
  rótulo ao vivo e migração leem dela; nunca re-derive a ordem num call site.
- **O detector grava só o que o ByteTrack emite.** Detecção que ele segura (score baixo,
  trilha não confirmada) não ganha id novo: até a 8.0 o `SingleDetector` renumerava TODAS as
  detecções do quadro, e o rato rastreado virava uma trilha de 1 linha.
- **Trilha curta não é animal.** `analysis/track_significance.screen_short_tracks()` tira da
  ANÁLISE (nunca do `3_CoordMovimento`) as trilhas abaixo de `min_track_duration_s` (0,5 s), com
  aviso, se houver uma mais longa. Roda uma vez no topo de `run_full_analysis`, antes de qualquer
  contagem de `track_id`.
- **Linha sem `track_id` não é animal (#671).** O detector não grava o que o ByteTrack não
  confirmou (o `passthrough_untracked` acabou). Parquets antigos: `drop_untracked_rows()` tira da
  ANÁLISE as linhas NaN quando há trilha identificada; trajetória toda sem id é UM sujeito.
  `count_subjects()` é a única leitura de "quantos animais" e `screen_subjects()` aplica as duas
  regras — é o que o relatório E a janela de análise (`screen_window_subjects`) rodam. Nunca conte
  animais com `nunique()`/`factorize` num call site.

### 🔑 Identidade do vídeo: o caminho, nunca o basename

- **`experiment_id` NÃO é chave única.** Ele cai no stem do arquivo, e um projeto
  longitudinal grava o mesmo sujeito todo dia: `Dia_1/CECT_4/CECT_4.mp4` e
  `Dia_2/CECT_4/CECT_4.mp4` compartilham o id `CECT_4`. Só o `path` identifica um entry.
- **`VideoManager.find_video_entry` varre em DUAS passadas, `path` primeiro.** O fallback
  por stem existe só para caminhos que o projeto não conhece (vídeo único, sessão live não
  registrada, caminho defasado após mover o projeto) e é ambíguo por natureza — devolve o
  primeiro homônimo. Nunca reintroduza os dois critérios no mesmo laço.
- **Quem resolve pasta de saída passa `metadata=` ou `video_path=`, jamais só o id.**
  `resolve_results_directory()` decide `Grupo_X/Dia_Y/Sujeito_Z/`; resolver pelo stem manda
  o sumário do dia 2 para a pasta do dia 1 e **sobrescreve** o dia 1 em silêncio — a
  trajetória e o `.docx` continuam certos, então o estrago só aparece no relatório agregado.
- **Nunca deduplique linhas de sumário por conteúdo.** `drop_duplicates()` sobre todas as
  colunas não distingue "mesmo arquivo lido duas vezes" de "dois animais com métricas
  iguais". A deduplicação mora no **caminho do sumário** (`_append_entry_summaries`), que
  recusa o segundo vídeo e **avisa**. Histórico: [`docs/archive/fixes/2026-08.md`](docs/archive/fixes/2026-08.md).

### ⏱️ Duração da sessão ao vivo

- **`core/services/session_duration_resolver.resolve_session_duration()` é a fonte única.**
  Precedência: override da cobaia > padrão do bloco (dia × grupo) > `project_data["recording_duration_s"]` > 300 s.
  Overrides ficam em `project_data["session_duration_overrides"]`, com chaves montadas por
  `duration_override_key()` — **nunca** monte a string `"Dia_1|Grupo|3"` à mão: o dia chega
  como `1`, `"1"` ou `"Dia_1"` conforme o call site, e o resolver é quem normaliza.
- Um override corrompido **degrada, não levanta**: cai para o próximo nível com aviso no log.
  Duração zero perderia a gravação tão silenciosamente quanto uma exceção.
- **Durações heterogêneas dentro de um bloco invalidam a comparação de métricas ABSOLUTAS**
  (distância total, nº de entradas, tempo em ROI). O app não normaliza sozinho — a decisão é do
  pesquisador — mas avisa antes de gerar o relatório parcial/lote e carimba a ressalva dentro do
  `.docx`. A coluna `video_duration_s` está no `.xlsx` justamente para permitir a normalização.
- **Notas experimentais (bloco e cobaia) usam o MESMO espaço de chaves.**
  `core/services/experiment_notes.py` é a fonte única de `project_data["experiment_notes"]`;
  as chaves saem de `duration_override_key()` (bloco = sujeito `"*"`), nunca montadas à mão.
  A chave legada `Dia_{n}_{grupo}` com texto puro ainda é LIDA. Quem chama `set_note()` persiste
  e desfaz a edição em memória se o save falhar. As notas saem nos relatórios parcial/lote e unificado,
  mas **nunca** como coluna dos dados, porque isso mudaria o schema do parquet/CSV unificado.

### 🔌 Modo de gatilho externo (Arduino inicia a gravação)

- **`core/services/external_trigger_gate.decide_external_trigger()` é a regra única.** Existem
  DOIS caminhos que iniciam gravação ao vivo — o legado (`RecordingSessionCoordinator`, botão do
  painel) e o da grade de Progresso (`LiveCameraSessionCoordinator.start_live_project_session`).
  Até o gate existir, só o legado consultava `external_trigger_mode`, e gravar pela grade
  ignorava o sinal em silêncio.
- Gatilho ligado **sem** `use_arduino` ⇒ sessão **recusada**, nunca iniciada às cegas: uma
  gravação começada na hora errada é dado inútil que só se descobre na análise.
- `start_live_project_session` (e o legado `start_recording`) retorna `False` por motivos
  diferentes — falha, aguardando zonas, armado para o gatilho, tentativa recusada. Cada chamada
  grava `last_start_outcome` (`core/services/live_start_outcome.LiveStartOutcome`) em TODO
  caminho de retorno, zerado no início da chamada. Quem mostra erro nesse `False` pergunta
  `live_start_outcome.caller_must_report(coordinator)` (True só em `FAILED_SILENT`), **nunca** o
  estado atual do coordenador (`pending_zone_confirmation`, gatilho armado): um adiamento que
  sobrou de um início anterior escondia uma falha real, e um erro que a própria chamada publicou
  ganhava um segundo popup.

### 🌐 Idioma da interface (i18n)

- **`zebtrack.i18n` é a fonte única do idioma.** `_()` resolve o catálogo **na chamada**, não no
  import — é isso que permite importar módulos de UI antes de o idioma ser escolhido. Uma chamada a
  `_()` em corpo de módulo ou de classe congela a tradução no import e é reprovada por
  `tests/i18n/test_no_import_time_translation.py`.
- **O locale do SO NÃO é consultado.** Só `ui.language` (em `config.local.yaml`) decide, com
  `ZEBTRACK_LANGUAGE` como escape para testes/CI. Antes da v5.0.0 uma máquina pt-BR gerava
  relatórios em português sem ninguém pedir.
- `i18n.install()` precisa rodar **antes** de `_warm_container()` construir a árvore de UI. A ordem
  em `core/app_runner.run_app()` é: root Tk → prompt de primeiro uso → `load_settings()` →
  `i18n.install()` → splash → UI.
- **Nem toda string em português é texto de interface.** `Grupo_*`/`Dia_*`/`Sujeito_*`, as chaves de
  `session_duration_overrides`, a aba `por_animal` e as chaves do dict `report` são contratos de
  persistência: traduzir qualquer um deles não gera um app em inglês, gera um app que não lê os
  projetos que ele mesmo gravou. Lista completa em `scripts/i18n_allowlist.txt`.
- **Nunca ramifique pelo texto de uma exceção** (`if "caminho não definido" in str(e)`): a tradução
  quebra o `if` em silêncio, tomando o ramo errado. Use o tipo da exceção.
- Guia completo: [`docs/guides/developer/i18n.md`](docs/guides/developer/i18n.md).

### 🧩 Papéis de classe (v8, ADR-009)

- **`core/detection/class_roles.resolve_class_role_map()` é a fonte única** do que cada classe de
  um peso é: `subject` (rastreada), `arena`, `context` (observada, nunca rastreada) ou `ignored`.
  Precedência: projeto (`model_overrides.class_roles`, só enquanto
  `class_roles_weight_sha256` bater com o peso efetivo) > `class_roles` do peso em
  `weights_config.json` > aliases (`class_aliases.py`) > posição (0/1, só sem nomes). Detector,
  worker, diagnóstico e UI leem o mesmo `ClassRoleMap`; nunca re-derive papel a partir de
  `class_id == 1` ou de uma lista de nomes num call site.
- **Papéis são gravados pelo NOME normalizado da classe, nunca pelo id**: um retreino que insere
  uma classe não pode deslocar o sujeito. Os quatro tokens são contrato de persistência e nunca são
  traduzidos (traduz-se só onde são exibidos).
- **Aliases nunca produzem `context`.** É isso que mantém um peso de zebrafish byte a byte igual à
  7.2 (mesmo recorte, mesmo NMS, mesmo `apply_class_mismatch_fallback`) — guardado pela fixture
  `tests/fixtures/legacy/project_7_2_0/` e pelo golden v7.2.
- **Peso com nomes, ≥ 3 classes e nenhum sujeito resolvível ⇒ `ClassRolesUnresolvedError`**, ao
  vivo e no worker. Nunca caia para a posição: no Barnes (`arena, experimenter, rat, start_box`)
  a classe 1 é o experimentador. Capture pelo TIPO da exceção, nunca pelo texto.
- **O worker de lote recebe o peso resolvido no processo principal**
  (`core/services/worker_model_resolution.resolve_worker_model()`: caminho, sha256, exportação
  OpenVINO, papéis). Histórico: até a 7.2 o worker lia `settings.weights.*` e processava o projeto
  de rato com o peso de zebrafish.
- **O overlay pinta com o mapa do DETECTOR, não com o que a UI resolve (#645).** Todo payload
  que leva detecções à UI carrega `class_roles` de `class_roles.overlay_class_roles()`: `{}` =
  mapa legado (cores 7.2); só `None` deixa a UI cair para `gui.overlay_class_roles`.
- **Templates do wizard (schema v5) guardam papéis por NOME + sha (#646)** em
  `model_overrides`, igual ao projeto. Ao aplicar, `class_roles.fit_class_roles()` revalida os
  nomes contra o peso escolhido e avisa o que não casou; sem sujeito, resolve automático e
  levanta `ClassRolesUnresolvedError` (capturada pelo tipo) — nunca cai para a posição.
- **Detecções de contexto vão para o `3c_Objetos_<base>.parquet`, nunca para a trajetória.**
  `core/services/object_capture.should_capture_objects()` decide se o sidecar é escrito (só um
  `True` booleano liga); `io/object_sidecar.py` lê e valida — arquivo ausente ou incompatível vira
  `None` com aviso. Uma linha de batimento (`class_id = -1`, `role = "frame"`) por quadro
  PROCESSADO é o que distingue "ausente" de "não processado"; não a otimize.

### 🪟 Janela de análise (v8, ADR-011)

- **`analysis/analysis_window_service.resolve_analysis_window()` é a entrada única** para quem
  analisa a partir do projeto (relatório individual, sumários, pipeline de lote/vídeo único);
  `resolve_window_spec()` é a única leitura da regra e levanta `InvalidWindowSpecError` (traduzida)
  em vez de analisar a gravação inteira em silêncio. Por baixo, `AnalysisWindowService.resolve()`
  reaproveita ou recalcula o `7_AnalysisWindow_<base>.json` e é o que a pós-análise ao vivo chama
  direto (a regra ao vivo vem da sessão, não do projeto).
- **Um único avaliador** (`core/conditions/evaluator.py`): `evaluate_window()` é uma dobra sobre
  o mesmo `step()` que o `ConditionRuntime` ao vivo usa. Nunca escreva uma segunda implementação de
  condição "só para a análise".
- **Relógio do evento: PTS no pré-gravado, instante de captura ao vivo.** O `timestamp` ao vivo é
  relógio de PROCESSAMENTO; a análise redata pelo `6_FrameLedger` com
  `analysis/time_base.retime_from_ledger()` (só em memória). fps e duração vêm de
  `analysis/time_base.resolve_time_base()` (batimento do `3c` > ledger > PTS da trajetória >
  `settings.video_processing.fps` com aviso). Nunca use `settings.video_processing.fps` como
  verdade num relatório: o Barnes roda a ~9,9 fps com quadro variável e `frame / 30` erra até 125 s.
- **A gravação é sempre completa; a janela só recorta as métricas.** Validação, suavização,
  velocidade e debounce de ROI rodam na gravação inteira e só então `restrict_to_window()` corta,
  com o índice absoluto preservado. O `offline` do artefato governa as métricas; o `online` só
  dirige exibição e fim de sessão (divergência > 1 quadro vira aviso).
- **Sem janela, `report["analysis_window"] == {"status": "none"}`** e as colunas `window_*` existem
  vazias: o esquema do relatório unificado nunca diverge entre projetos com e sem janela.
- **Gatilho externo + janela que espera o Arduino é configuração inválida**, recusada por
  `core/services/external_trigger_gate.decide_external_trigger()` (mesma regra única dos dois
  caminhos de início). Uma janela que espera o Arduino grava tudo desde já; o código só vira evento
  do motor.

### 🐀 Perfil do experimento e protocolos (v8.1, ADR-014)

- **`core/services/experiment_profile.resolve_experiment_profile()` é a leitura única** de
  `behavioral_config["animal_model" | "protocol" | "protocol_params"]`; `set_protocol_param()` é a
  escrita. Sem as chaves, o perfil é `zebrafish` + `generic` e tudo sai byte a byte como antes.
  `tests/quality/test_single_source_rules.py` reprova leitura direta dessas chaves.
- **`report["protocol_metrics"]` existe sempre** (`{"status": "none"}` no genérico). O protocolo
  roda no fim de `run_full_analysis`, protegido: uma falha vira `error`/`unavailable` com aviso,
  nunca derruba o relatório genérico. Multi-aquário com protocolo não genérico ⇒
  `unavailable/multi_aquarium`. Dados por vídeo (`trial_type`, `strategy_override`) moram em
  `video_entry["protocol_inputs"]` e só se leem/escrevem pelos helpers do contrato.
- **Barnes: os NOMES das ROIs são o contrato** (`toca`, `quadrante_alvo`, `buraco_±NN`,
  `buraco_oposto`, relativos à toca, horário positivo); `metadata["barnes_layout"]` é só cache. A
  contagem de buracos que as métricas usam vem dos nomes (`infer_n_holes`), não do parâmetro; a
  mesa atual do laboratório tem 18. Contrato completo: `docs/tasks/v8.1/barnes/CONTRACTS.md`.
- **Entrada na toca ≠ encontro.** O preset Barnes v2 fecha a janela no `burrow_entry` (rato sobre
  a toca e pequeno, ou sumido nela), não no `RoiEdge` do primeiro toque. A geometria do sujeito
  (`subject_geometry.py`) é UMA para ao vivo e offline, e só é calculada quando a janela a lê.
  Limiares calibrados na S8b contra a planilha (cobertura 0,3, até 50 % do tamanho, 0,3 s;
  `VALIDATION.md` §7.6), iguais no nó `BurrowEntry`, no preset v2 e em `BarnesParams`. **Janela
  salva guarda os seus**: um padrão novo só chega a um projeto existente quando a janela é
  reconstruída (botão "Barnes maze preset" do editor), nunca sozinho.
- **Métricas Barnes (v2 na TASK-089 S6, v3 na entrada pelo corte; `METRICS_VERSION = 3`), fiéis à
  planilha do laboratório:**
  - **Primeiro buraco em toda tentativa:** score do 1º buraco ("Score Erro"), latência do 1º
    erro e buracos até o alvo saem em toda tentativa, não só no probe (chaves sem `probe_`).
  - **Direta:** até 2 erros.
  - **Encontro:** nunca depois da entrada. Sem cutucada detectada, o encontro é a entrada, com
    aviso.
  - **Entrada pelo corte da gravação (v3, `BarnesParams.entry_at_cut`):** o lab para a câmera
    quando o rato entra, muitas vezes antes de o `BurrowEntry` confirmar. Uma gravação que acaba
    (`end_of_stream`) antes do teto, com o rato visto há menos de `entry_absent_s` e a até
    `entry_cut_max_distance` (2) raios de BURACO da toca, é entrada (`entry_source =
    "recording_cut"`, com aviso), datada na chegada do rato, nunca no fim do vídeo. A métrica
    só LÊ onde a gravação deixou o rato, sem re-rodar a regra da janela (`VALIDATION.md` §7.7).
  - **Intervalo da tentativa:** vai do início à entrada; sem entrada, até o teto, limitado ao fim
    da gravação, e nunca passa do STOP da janela (com aviso). Distância e tempo no quadrante
    (toca/fora) são medidos nele.
  - **Teto efetivo:** `min(max_trial_s, teto da janela)`. Uma janela que parou antes não deixa
    reportar censura num tempo que ninguém observou.
  - **Visita aberta no START:** guarda o buraco, mas a latência fica `None`, nunca 0.
  - **Nenhuma visita real detectada:** score, buracos até o alvo e estratégia automática ficam
    `None`; nunca se inventa uma corrida perfeita.
  - **Agregados:** n = animais distintos.
  - **Versões misturadas:** relatório que mistura versões (v1, v2, v3) avisa quais métricas
    mudaram, e regerar os relatórios individuais atualiza.
  - **Falhas:** uma falha só do Barnes vira a linha "Barnes section unavailable" e nunca derruba as
    exportações genéricas.
- **Regra de visita (TASK-089 S8a, #651):** `BarnesParams.visit_rule` decide o que é uma
  investigação de buraco.
  - **`bbox_cover`** (padrão): a caixa do sujeito cobre o disco do buraco, então o rabo também
    conta. Fica byte a byte igual.
  - **`head_point`** (rejeitada pela calibração S8b): o ponto da cabeça é a borda da frente da
    caixa, tomada na direção medida desde a última âncora. O rato cutuca de lado, andando pela
    borda, e a borda da frente cai ao lado do buraco: perde cutucadas reais. Uma cabeça que
    sobreviva a isso precisa de pose ou máscara, não da direção do movimento.
  - **Registro:** a regra usada sai em `barnes_visit_rule`. Agregados que misturam regras avisam
    (`visit_rule_note`).
  - **Só offline:** o ao vivo nunca avalia visitas.
  - **Padrão:** `bbox_cover`, confirmado pela S8b. O filtro de 5 cm/s (`visit_max_speed_cm_s`)
    ganhou pouco e de forma mista; mudar o que é uma visita exige nova versão das métricas.
- **Vocabulário por animal só na EXIBIÇÃO** (`ui/terminology.term`): frase inteira por animal,
  nunca substantivo traduzido interpolado (gênero em português). Chaves `aquarium_*`, pastas,
  colunas e cabeçalhos exportados do `.xlsx` nunca mudam (ADR-012).

### 🔁 Tentativa: a 4ª dimensão do projeto (v8.2, TASK-089, ADR-015)

- **`core/services/trial_policy.py` é a regra única** de `metadata["trial"]`,
  `trials_per_day` (limite 10) e `trial_pattern`: `trials_enabled`, `resolve_entry_trial`,
  `set_trial`, `next_trial`, `trial_dirname`, `latest_per_cell`, `set_trials_per_day`.
  `tests/quality/test_single_source_rules.py` reprova leitura direta.
- **Desligada por padrão, byte a byte.** Projeto sem `trials_per_day > 1` e sem `trial_pattern`
  sai igual à 8.1. Quem garante é a rede de caracterização
  (`tests/integration/test_characterization_outputs.py`, com os goldens em
  `tests/fixtures/characterization/`). Um golden só se regenera com
  `ZEBTRACK_UPDATE_CHARACTERIZATION=1`, e diferença num projeto sem tentativas é regressão.
- **Pastas:** `Grupo_X/Dia_YY/Sujeito_ZZ/Tentativa_N/` e, ao vivo, `…/Tentativa_N/live_<ts>/`
  (`experiment_id` com `_t<N>`). `Tentativa_` é contrato de persistência, nunca traduzido.
- **n = animais distintos, nunca tentativas.** `analysis/aggregation_policy.resolve_report_aggregation()`
  é a leitura única de `project_data["report_aggregation"]`. Os níveis (bruto, animal × dia,
  grupo × dia × tentativa, grupo × dia, curva, tabela larga) ficam em
  `analysis/reporters/trial_aggregates.py`. Agregue por animal primeiro, nunca linha a linha.
- **Tentativa refeita: o vídeo mais recente substitui, com aviso**, nunca uma média das duas
  (`latest_per_cell`). "Recente" é definido só em `core/services/video_recency.py`, nesta
  ordem: âncora do ledger, pasta `live_<ts>`, mtime do arquivo.
- **Ao vivo:** `core/services/live_trial.resolve_live_trial()` serve os dois caminhos de início.
  A tentativa explícita vence. Sem ela, vale a próxima que falta no disco mais as começadas
  nesta execução. O app recusa com mensagem (`REFUSED_SHOWN`) uma célula completa, uma célula
  que uma pasta ilegível esconde e uma tentativa inválida. Uma sessão de tentativa nunca cai
  numa pasta sem tentativa.
- **Duração e notas:** a tentativa herda as do sujeito. As chaves de
  `session_duration_overrides` e `experiment_notes` não ganham tentativa.
- Contratos: `docs/tasks/v8.2/trials/CONTRACTS.md`.

### 🧵 Threading & UI

- **All UI updates from worker threads MUST use `root.after(0, ...)`** (Tkinter main thread only).
- `StateManager` is thread-safe.
- Worker threads must be `daemon=True` (otherwise pytest hangs at shutdown — see [`docs/archive/PHASES.md`](docs/archive/PHASES.md) Phase 7).
- **Never create a private `tkinter.Tcl()`/`Tk()` as a fallback (#735).** Nothing destroys it,
  so the cyclic GC frees it on whichever thread runs the collection, and freed off the main
  thread Tcl aborts the process (`Tcl_AsyncDelete: async handler deleted by the wrong
  thread`). That holds even after `destroy()`. Without a real root, keep the state in Python.
  The autouse guard in `tests/conftest.py` (`tests/tk_interpreter_guard.py`) fails any test
  that leaves an interpreter alive and names the line that created it.
- **The ttkbootstrap `Style` is built only by `ui/ttkbootstrap_compat.create_style()`.**
  ttkbootstrap 2 (required by Pillow 13) stopped theming stock `tkinter`/`ttk` widgets, made a
  bare button `neutral` instead of `primary` and turned `"cosmo"` into a legacy name;
  `create_style` restores the 1.x behaviour the UI was drawn for. `default_button` is read
  once, by the first `Style` of the process, so a `ttkbootstrap.Style(...)` built anywhere
  else first leaves every action button grey.

### 🧙 Project Wizard

- The wizard in `ui/wizard/` is the primary project creation flow: **7 steps for a
  pre-recorded project, 6 for a live one** (`WizardStepID`; `LIVE_CONFIG` and
  `EXPERIMENTAL_DESIGN` only for live).
- Layout: target 1050×780 px (`WIZARD_TARGET_WIDTH`/`HEIGHT` in `wizard_dialog.py`), capped
  by the screen minus 220 px vertically for the taskbar and title bar.
- Creation path: the wizard publishes `UIEvents.PROJECT_CREATE` →
  `ProjectWorkflowService` (wizard-data enrichment, ex-`wizard_adapter.py`, which no longer
  exists) → `ProjectLifecycleManager.create_new_project()`. Keys outside the
  `prepare_controller_parameters` allowlist (slot weights, `class_roles`) are written by
  `ProjectWorkflowService._persist_initial_project_overrides`.
- **`core/services/pattern_match.py` is the one rule for the group/day/subject regexes**: searched
  case-insensitively, and a match's value is its first capture group that TOOK PART (an
  alternation like `Dia_(\d+)|D(\d+)` yields group 2, never `None`). The pattern dialog, the
  detection step and the project import all call it; never re-derive `match.group(1)` at a call
  site.
- Guide: [`docs/guides/developer/wizard.md`](docs/guides/developer/wizard.md).

---

## Common Patterns

### Logging (structlog)

```python
import structlog
logger = structlog.get_logger()
logger.info("controller.load_project.success", project_name=name)
logger.error("recorder.save_parquet.error", error=str(e))
```

Pattern: `domain.action.result`.

### Detector Plugins

- Implement `DetectorPlugin` from `plugins/base.py`.
- Register in `plugins/__init__.py` (`DETECTOR_PLUGINS` dict).
- Handle missing `track_id` gracefully: `detection.get("track_id", -1)`.

### ROI Templates & Analysis Intervals

- ROI templates: save/load via `ProjectService` (`templates/`); geometry helpers in `utils/geometry.py`.
- `analysis_interval_frames` (default 10): detection frequency.
- `display_interval_frames` (default 10): UI overlay frequency.
- Persist via `ProjectManager.save_project()`.

---

## Key File Locations

### Entry Points & Core

- `src/zebtrack/__main__.py` — thin entry point; `main()` delegates to `ApplicationBootstrapper`.
- `core/application_bootstrapper.py` — DI composition root.
- `core/dependency_container.py` — coordinator/service refs; `LazyRef[T]` for circular DI.
- `core/di_registrations.py` — where coordinators/services are registered into the container.
- `core/main_view_model.py` — application orchestrator.
- `core/state_manager.py` — centralized observable state.
- `core/project/project_service.py`, `core/services/wizard_service.py` — service layer.
- `core/recording/{live_camera_service,recording_service}.py` — live & timed recording.
- `core/detection/` — detector + zone logic (sub-package).

### I/O & Processing

- `io/{recorder,video_source,camera,live_stream_source}.py`.
- `analysis/{behavior,roi}.py`, `analysis/reporters/` — metrics + reports.
- `plugins/` — detector implementations (YOLO, OpenVINO).

### UI

- `ui/gui.py` — main window.
- `ui/dialogs/` — ~25 dialog classes (incl. `LiveAnalysisDialog`, `LivePreviewWindow`).
- `ui/components/canvas/` — canvas sub-package.
- `ui/wizard/` — project wizard (7 steps pre-recorded, 6 live); `models.py` holds Pydantic
  validation models; `templates.py` holds template schema v5 (`analysis_window`, and
  `model_overrides.class_roles` by class name, re-fitted to the chosen weight).

### Configuration

- `settings.py` — Pydantic configuration models.
- `config.yaml` — default settings.
- `config.local.yaml` — local overrides (git-ignored).

### Output Structure (per video)

```text
<results>/
  1_ProcessingArea_<video>.parquet    # Arena (processing area) polygon
  2_AreasOfInterest_<video>.parquet   # ROIs
  3_CoordMovimento_<video>.parquet    # Trajectory (immutable schema), subjects only
  3b_Mascaras_<video>.parquet         # Segmentation masks (only with recorder.persist_masks)
  3c_Objetos_<video>.parquet          # Per-frame heartbeat + subject/context detections
                                      #   (v8; recorder.persist_object_sidecar, default on)
  7_AnalysisWindow_<video>.json       # Resolved START/STOP of the analysis window (v8)
  4_Relatorio_<video>.{docx,xlsx}     # Individual report. The xlsx has Sheet1 (metrics
                                      #   per ROI) and por_animal (long table, only when
                                      #   per-animal metrics exist)
```

`<results>` is `Grupo_X/Dia_Y/Sujeito_Z/` inside a project, `<project>/<stem>/` for a video of a
non-live project with no group, day or subject (`<stem>__<parent folder>` when two videos share a
stem), and `<video_dir>/<stem>_results/` for a single video without a project (same file names).
Whoever READS results resolves the folder with `output_registration_manager.resolve_entry_results_dir()`
(stored `results_dir` > registered trajectory > resolver), never by re-resolving with placeholder
metadata: that sent the individual report to an empty `Grupo_single_video/Dia_01/Sujeito_01`. The `<video>_report.docx` /
`<video>_summary.xlsx` names exist only in `AnalysisPipelineRunnerMixin`, which no flow reaches
(A4-13); do not document or depend on them.

No new file may start with `3_CoordMovimento`: several readers glob that prefix and take
`[0]`. `start_recording` deletes stale `3b_`, `3c_` and `7_` files of the same base.

Multi-aquarium adds `aquarium_{id+1}/` subfolders (`aquarium_1/`, `aquarium_2/`, …) mirroring
this layout, with the base name suffixed `_aquarium_{id+1}`.

Live sessions additionally produce, per session folder:

```text
5_ClosedLoop_<base>.{csv,parquet}     # Frame->LED latency (only with Arduino bindings)
6_FrameLedger_<base>.{csv,parquet}    # One row per captured frame (always)
6_FrameLedger_<base>_anchor.json      # t0_perf/t0_wall pair + session metadata
```

`6_FrameLedger` is what makes the session timeline reconstructible: it maps
`3_CoordMovimento.frame` → real capture instant → real MP4 frame index, and
records every frame loss (`dropped_queue_full`, `write_failed`,
`not_recording`, `dropped_on_stop`). At stop the capture thread ends first and the
video thread drains its queue within the join budget (`_drain_video_queue_for_stop`);
only what is left after that becomes `dropped_on_stop` — never a silent truncation (#636). **`3_CoordMovimento.timestamp` is a PROCESSING clock** — never
use it for latency or to date an event. See
[`docs/reference/system_integration.md`](docs/reference/system_integration.md)
§ 5.9.

---

## Testing Requirements

- **Coverage gates**: a **ratchet** — current values in
  [`docs/testing/COVERAGE_BASELINE.md`](docs/testing/COVERAGE_BASELINE.md), enforced only in
  [`.github/workflows/ci.yml`](.github/workflows/ci.yml). A PR that raises coverage raises the gate
  in the same PR. `--cov-fail-under` must **never** go back into `pytest.ini`: there it fires on
  every partial local run, which is how 28 consecutive test PRs shipped without the number moving.
- **Per-package floors**: packages a campaign raised (`plugins`, `utils`, `core.viewmodels`,
  `core.video`, `core.project`) have a floor of their own, checked by
  `scripts/coverage_summary.py --fail-under <pkg>=<n>` after the core suite on Linux; a package
  can no longer erode under a global number. Values in `COVERAGE_BASELINE.md`.
- **One end-to-end test per flow**: `tests/integration/test_flow_e2e_{prerecorded_project,
  single_video,live_project,live_adhoc}.py` drive the real entry points (only the camera and the
  process boundary are faked) and assert each flow's output contract. They run in the default
  job; a change to any shared path must keep all four green
  ([`LIVE_FLOW_TEST_PROTOCOL.md`](docs/testing/LIVE_FLOW_TEST_PROTOCOL.md)).
- **Markers**: `@pytest.mark.{gui,slow,integration,unit}`.
- **Fixtures**: `tests/conftest.py`.
- **Source → tests lookup**: [`docs/testing/TEST_MAP.md`](docs/testing/TEST_MAP.md).

### 🧪 What counts as a test

**A test PR is judged by mutation score, not by test count.** Coverage says a line RAN; only a
failing assertion proves the line is CHECKED. Run
`poetry run python scripts/mutation_check.py --changed-since origin/main` — a surviving mutation is
a missing test. CI runs exactly that (as `--changed-since HEAD^`) and it **blocks**; the full
`--all` catalogue runs nightly in `stress-tests.yml`, split into parallel jobs by `--shard K/N`.
Baseline in [`docs/testing/MUTATION_BASELINE.md`](docs/testing/MUTATION_BASELINE.md).
An edit to `scripts/mutation_catalog.yaml` selects **only the blocks it added or changed**
(compared with the catalogue at the merge base), not the whole catalogue; append your blocks
inside your module's section and expect the scoped run to exercise exactly those.
An edit to `scripts/mutation_check.py` runs the runner's own tests plus **the first mutation of
every block** (`mutations[0]`), on top of what the diff selects; only `tests/conftest.py` still
forces the whole catalogue.

**Mutants never touch your checkout.** Each one is applied in a private copy of the tree
(`src/`, `tests/`, `scripts/`, `resources/` and the root files) that one worker reuses, with the
copy's `src/` first on `PYTHONPATH` — otherwise the venv's `drerio_logai.pth` would import the
main repo's unmutated code. Killing the runner leaves nothing to restore. `--jobs N` (default:
cores, capped at ~1.5 GB of free RAM each) runs that many pytests at once; output and `--json`
stay in catalogue order. A red baseline now exits **2**, not 0: it proves nothing about its
block. A catalogued test that reads a directory outside that list fails its baseline in the copy;
add the directory to `_WORKSPACE_DIRS`.

**Every marker runs (#724).** The runner passes `-m "" -n0`, so `gui`/`slow` tests in a block are
not deselected; on Linux without a `DISPLAY` each worker starts its own Xvfb (Windows/macOS need
none). A baseline that ran **0 tests**, or whose GUI tests were skipped for lack of a display, exits
**2** like a red one — it never reports its mutants as survivors.

Three shapes are rejected automatically by `tests/quality/test_no_hollow_tests.py`:

- **Tautology** — building an instance with `object.__new__`, assigning attributes, and asserting
  those same attributes back. It is a round trip through `setattr`; the class never runs.
- **Hollow stub** — an `object.__new__` instance no method is ever called on.
- **Duplicate body** — the same statements as a test in another file.

`object.__new__` is fine for Tk widgets that cannot be built headless, **as long as a real method
is driven on the instance**. Legacy offenders live in `tests/quality/hollow_tests_allowlist.txt`;
that file only ever shrinks — never add to it.

**One test file per module.** No `test_x_extended2.py`, `_extended3.py`, … — the fragmentation is
what produced 47 byte-identical duplicates and made it impossible to see what was already covered.

### Pre-Merge Checklist

1. Read relevant test files before modifying.
2. `poetry run pytest -q` (all pass).
3. `poetry run pytest -m gui -n0` if `tests/ui/**` or any dialog changed — the fast suite skips GUI.
4. `poetry run python scripts/mutation_check.py --changed-since origin/main` (no survivors) — it
   selects the catalogued modules your diff touches, and prints "nothing to mutate" when it touches
   none.
5. `poetry run ruff check .` (no errors) and `poetry run mypy .` (CI runs it repo-wide, `tests/`
   included).
6. `bandit -r src/zebtrack -ll` and `python scripts/run_pip_audit.py` — both also run in the
   pre-push hook. pip-audit exceptions live only in `scripts/pip_audit_ignores.txt`, each with its
   justification; adding one is a security decision, never a way to turn CI green.
7. Update docs if user-facing changes.
8. Verify no wizard regressions.

---

## Hardware & Performance

- **Arduino**: optional, via `arduino.port`/`arduino.baud_rate`/`arduino.handshake`/`arduino.ack`/`arduino.roi_exit_grace_frames` settings. Per-zone live commands are configured as **bindings** in `project_data["arduino_bindings"]` (`ArduinoBinding{roi, on_enter, on_exit, label, aquarium_id}`, see `core/services/arduino_bindings.py`): the live pipeline sends the integer token on ROI enter/exit (edge-triggered, fire-and-forget via `ArduinoManager.enqueue`); the firmware decides what each token does. Graceful degradation without hardware.
  - **Two aquariums: occupancy is per aquarium (#656).** `aquarium_id=None` means the ROI of that name in ANY aquarium (single-aquarium behaviour; a single session is aquarium 0); a number scopes it to that aquarium. Never evaluate a multi-aquarium session against the single detector's ROIs — they are aquarium 0's. Each aquarium also has its own live analysis window (`_condition_runtimes`).
  - **Every token must have ONE role.** Reusing an integer as one ROI's `on_enter` and another's `on_exit` latches a device on and breaks the session-end sweep (which is built from the exit tokens). `ArduinoBindingConfig.token_conflicts()` detects it; the app warns but never rewrites — only the sketch knows the semantics. Reference sketch layout: `Z1=1/2, Z2=3/4, Z3=5/6, Z4=7/8` (ON/OFF are **consecutive pairs**, not an "enters 1-4 / exits 5-8" split).
  - **The ACK text names the channel from the sketch's point of view.** `"Red LED 1 ON"` is whatever the sketch prints — it is wrong the moment that pin drives a relay or pump instead. `ArduinoBinding.label` ("Dispositivo" in the panel) is where the operator records what is really wired; it is cosmetic, never sent to the device, and blank normalizes to `None`.
  - **Verify bindings against the firmware's ACK, not against intent.** `token_conflicts()` is blind to a layout where every token is unique but bound to the wrong edge. `arduino_ack_semantics.edge_ack_is_inverted(edge, ack)` reads the firmware's own reply — an `enter` answering `"… OFF"` is proof of inversion. Pre-flight via the bindings panel's "Testar comandos" (`ArduinoManager.probe_tokens`); at runtime the pipeline warns `arduino_zone_commands.ack_inverted`.
  - **Never put `delay()` in the sketch's `loop()`.** It blocks the serial read for its full duration, so an enter/exit pair collapses into an invisible flash when the queue finally drains, and `serial_act_ms` in the closed-loop log measures the block rather than the pipeline. Use `millis()` timing and `INPUT_PULLUP` on button pins (a floating `INPUT` pin self-triggers).
- **Camera**: `camera.index` in `config.local.yaml` (machine-specific).
- **OpenVINO**: model cache in `openvino_model_cache/`.
- **Parallelism**: `performance.max_parallel_videos` (2), `performance.max_parallel_plots` (3), `performance.parquet_compression` ("snappy"), `performance.enable_parallel_analysis` (true; `false` or `memory_mode: "low"` ⇒ sequential report figures, and `"low"` also caps OpenVINO `batch_nireq` at 1 — one rule in `utils/performance_policy.py`).

Tuning details: [`docs/guides/developer/performance-tuning.md`](docs/guides/developer/performance-tuning.md), [`docs/performance/HARDWARE_OPTIMIZATION_GUIDE.md`](docs/performance/HARDWARE_OPTIMIZATION_GUIDE.md).

---

## Conventions

- **Language**: **English is the source language.** Every user-visible string is written in English
  and wrapped in `_()` (`from zebtrack.i18n import _`); Portuguese lives in the pt_BR catalogue under
  `src/zebtrack/locales/`. New comments and docstrings are English too; existing Portuguese ones are
  converted as their file is migrated. Technical docs are English; `docs/wiki/` keeps Portuguese
  alongside the English pages. See [`docs/guides/developer/i18n.md`](docs/guides/developer/i18n.md).
- **Line length**: 100 chars (Ruff).
- **Python**: ≥3.12 required.
- **setuptools**: pinned <81 (docxcompose dependency).
- **EventBus**: `EventBusV2` is the sole event bus; `UIEvents` enum in `ui/event_bus_v2.py`
  (~150 events). `_publish_event` takes a `UIEvents` member (mypy rejects a string, which reached
  nobody). `tests/quality/test_no_orphan_ui_events.py` fails on an event published with no
  subscriber, subscribed with no publisher, or never referenced; its allowlists only shrink, and
  two of the three are empty. `publish` runs handlers on the CALLING thread: a subscriber that
  touches Tk marshals with `root.after(0, ...)` (StateManager observers run on a thread pool).
- **Markdown**: follow `.markdownlint.json`; ATX headings, `-` for unordered lists, language tag on every code fence.

---

## Plugin & Skill Invocation Map

When a task matches a row, prefer the listed skill/plugin over ad-hoc work.

| Trigger                                                      | Use                                  |
| ------------------------------------------------------------ | ------------------------------------ |
| Review a PR or diff for bugs/quality                         | `pr-review-toolkit:review-pr` (project default — its `silent-failure-hunter`, `type-design-analyzer`, `pr-test-analyzer` subagents match this repo's error-handling, mypy, and coverage concerns) |
| Quick correctness pass on the current local diff             | built-in `/code-review` (lighter, single-pass, confidence-filtered) |
| Security-sensitive change                                    | built-in `/security-review`          |
| Analyze tracking output (Parquet/metrics), stats, plots      | `data` plugin (`statistical-analysis`, `explore-data`, `create-viz`) |
| Inspect/debug generated `.docx` report or `.xlsx` summary    | `docx` / `xlsx` skills               |
| Work with PDFs (papers, forms)                               | `pdf-viewer`                         |
| Commit / push / open PR                                      | `commit-commands`                    |
| Build a new feature from scratch                             | `feature-dev`                        |
| Audit or improve this CLAUDE.md                              | `claude-md-management:claude-md-improver` |

Connector plugins (Slack, Linear, Notion, Jira, BigQuery, Datadog, Enterprise Search, etc.) are not relevant to this repo — invoke only when explicitly named.

---

## Quick Navigation

| Topic                        | Document                                                      |
| ---------------------------- | ------------------------------------------------------------- |
| **Domain glossary**          | [`docs/reference/DOMAIN_GLOSSARY.md`](docs/reference/DOMAIN_GLOSSARY.md) |
| **Source → tests map**       | [`docs/testing/TEST_MAP.md`](docs/testing/TEST_MAP.md)        |
| **Testar ao vivo sem regredir o pré-gravado** | [`docs/testing/LIVE_FLOW_TEST_PROTOCOL.md`](docs/testing/LIVE_FLOW_TEST_PROTOCOL.md) |
| **Coverage ratchet**         | [`docs/testing/COVERAGE_BASELINE.md`](docs/testing/COVERAGE_BASELINE.md) |
| **Mutation baseline**        | [`docs/testing/MUTATION_BASELINE.md`](docs/testing/MUTATION_BASELINE.md) |
| **Cheatsheet**               | [`docs/guides/developer/CHEATSHEET.md`](docs/guides/developer/CHEATSHEET.md) |
| **Workflows**                | [`docs/guides/developer/WORKFLOWS.md`](docs/guides/developer/WORKFLOWS.md) |
| **System integration map**   | [`docs/reference/system_integration.md`](docs/reference/system_integration.md) |
| **Coordinate systems**       | [`docs/reference/COORDINATE_SYSTEMS.md`](docs/reference/COORDINATE_SYSTEMS.md) |
| **Wizard development**       | [`docs/guides/developer/wizard.md`](docs/guides/developer/wizard.md) |
| **Debugging**                | [`docs/guides/developer/debugging.md`](docs/guides/developer/debugging.md) |
| **Impact analysis**          | [`docs/guides/developer/impact_analysis.md`](docs/guides/developer/impact_analysis.md) |
| **Performance tuning**       | [`docs/guides/developer/performance-tuning.md`](docs/guides/developer/performance-tuning.md) |
| **Known issues**             | [`docs/reference/KNOWN_ISSUES.md`](docs/reference/KNOWN_ISSUES.md) |
| **Doc index**                | [`docs/INDEX.md`](docs/INDEX.md)                              |
| **Contributing guide**       | [`CONTRIBUTING.md`](CONTRIBUTING.md)                          |
| **VS Code setup**            | [`docs/guides/developer/VSCODE.md`](docs/guides/developer/VSCODE.md) |
| **Phase history (v2.x–v3.x)**| [`docs/archive/PHASES.md`](docs/archive/PHASES.md)            |
| **Recent fixes (Nov 2026)**  | [`docs/archive/fixes/2026-11.md`](docs/archive/fixes/2026-11.md) |
| **Recent fixes (Aug 2026)**  | [`docs/archive/fixes/2026-08.md`](docs/archive/fixes/2026-08.md) |
| **Recent fixes (Dec 2025)**  | [`docs/archive/fixes/2025-12.md`](docs/archive/fixes/2025-12.md) |
| **Changelog**                | [`CHANGELOG.md`](CHANGELOG.md)                                |

---

## Development Workflow

1. **Before coding**: run `python scripts/impact_analyzer.py`; consult `.copilot-impact-map.yaml`; read relevant tests via [`TEST_MAP.md`](docs/testing/TEST_MAP.md).
2. **Coding**: follow DI patterns; use `structlog`; inject `settings_obj`.
3. **Testing**: write tests in parallel; run `pytest -q`.
4. **Quality**: `ruff check --fix .`, run pre-commit.
5. **Documentation**: update relevant docs if user-facing.
6. **System map**: update [`docs/reference/system_integration.md`](docs/reference/system_integration.md) if changing events, payloads, or cross-component logic.
7. **Impact verification**: confirm ALL components flagged by `impact_analyzer.py` are updated.
8. **Commit**: clear message, reference issue if applicable.

Detailed workflows: [`docs/guides/developer/WORKFLOWS.md`](docs/guides/developer/WORKFLOWS.md).

---

<instruction_reinforcement>

Critical rules that MUST be followed in every response:

- Impact analysis is MANDATORY before ANY code change.
- Use Poetry for all Python commands (auto-approved; includes ruff/pytest/pre-commit).
- Multi-aquarium: ALWAYS use `get_multi_aquarium_zone_data()` in report contexts.
- UI updates from worker threads: ALWAYS use `root.after(0, ...)`.
- DI: NEVER import the singleton `from zebtrack import settings` outside the composition root.

</instruction_reinforcement>
