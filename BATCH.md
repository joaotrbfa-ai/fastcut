# BATCH — Pipeline em lote

Como o pipeline processa várias aulas de uma vez, preservando a estrutura hierárquica **nicho/aula**.

## Estrutura hierárquica nicho/aula

A organização assume **nicho → aulas**. Cada nicho é uma vertical/tópico, e contém uma ou várias aulas. Alguns nichos podem ter vídeos longos quebrados em partes.

```
Drive (ou pasta local): Aulas/
├── tecnico/                  ← nicho com várias partes
│   ├── parte-1.mp4
│   └── parte-2.mp4
├── marketing/                ← nicho com 1 aula
│   └── aula-completa.mp4
├── geral/                    ← nicho com várias aulas
│   ├── aula-1.mp4
│   └── aula-2.mp4
└── overview.mp4              ← vídeo solto no root da pasta-mãe
```

O pipeline preserva essa hierarquia localmente em **toda** etapa:

```
aulas-brutas/<nicho>/<aula>.mp4
transcricoes/<nicho>/<aula>.{json,srt,txt}
cortes-sugeridos/<nicho>/<aula>-cortes.md
cortes-sugeridos/<nicho>/<aula>-cortar.sh
cortes-prontos/<nicho>/<aula>/01-...mp4   ← gerado quando o .sh roda
```

**Regra do slug de nicho:** nome da pasta-pai imediata do vídeo, normalizado (`slug()` em `download_drive.py`).
**Vídeos no root da pasta-mãe:** o nicho deles vira o nome da pasta-mãe, ou um nome customizado via `--root-nicho`.

Se você não usa nicho, joga tudo num único nome (ex: `aulas-brutas/geral/<aula>.mp4`). O pipeline funciona igual.

## Pipeline (por aula)

Cada aula passa por 4 etapas, na ordem:

1. **download** — Drive → `aulas-brutas/<nicho>/<slug>.mp4` (pula se já existe)
2. **transcrever** — wrapper da `watch-video` skill (Whisper API) → `transcricoes/<nicho>/<slug>.{json,srt,txt}`
3. **segmentar** — classifica blocos didáticos via LLM (Gemini/Groq) → estrutura em memória
4. **gerar_ffmpeg** — `cortes-sugeridos/<nicho>/<slug>-cortes.md` + `-cortar.sh`

## batch/estado.json

Rastreamento idempotente de **todas** as aulas. Schema:

```json
{
  "atualizado_em": "2026-05-13T20:30:00",
  "drive_folder_id": "...",
  "drive_folder_name": "Aulas",
  "root_nicho_name": "Geral",
  "aulas": [
    {
      "id_drive": "1abc...",
      "nicho": "Técnico",
      "nicho_slug": "tecnico",
      "nome_drive": "parte-1.mp4",
      "slug": "parte-1",
      "tamanho_bytes": 36900000,
      "duracao_s": 482,
      "tipo": "aula",
      "processar": true,
      "motivo_skip": null,
      "etapas": {
        "download":      {"status": "concluida", "ts": "...", "caminho": "aulas-brutas/tecnico/parte-1.mp4"},
        "transcrever":   {"status": "concluida", "ts": "...", "caminho": "transcricoes/tecnico/parte-1.json"},
        "segmentar":     {"status": "concluida", "ts": "...", "n_blocos": 14},
        "gerar_ffmpeg":  {"status": "concluida", "ts": "...", "md": "...", "sh": "..."}
      },
      "cortes_gerados": 14,
      "erros": []
    }
  ]
}
```

Estados possíveis por etapa: `pendente`, `em_andamento`, `concluida`, `falhou`.
Flush no disco a cada aula concluída (não a cada etapa) pra reduzir I/O.

## Idempotência

`batch.py` pula automaticamente qualquer etapa com `status: concluida`. Pra forçar reprocessamento:

- **Etapa específica:** apagar o output (ex: `transcricoes/tecnico/parte-1.json`) e rodar de novo
- **Aula inteira:** editar `estado.json` marcando as etapas como `pendente`
- **Tudo:** apagar `estado.json` (ele é regenerado da pasta do Drive na próxima execução)

## Classificação aula vs. live

Nem todo vídeo da pasta entra no batch. `download_drive.py` aplica `classify_video()` (regex word-boundary + threshold de tamanho ~2.5 GB) pra decidir `tipo: aula` ou `tipo: live`. Lives ficam com `processar: false` por default — Q&A longo gera segmentação ruim e não vale a pena queimar processamento.

Pra incluir uma "live" no batch (foi falso positivo): editar `estado.json` mudando `tipo` de `live` pra `aula` e marcando `processar: true`.

## Filtros adicionais

Além do `tipo`, você pode marcar manualmente vídeos como não-processáveis via **blocklist** em `init_estado.py`. Útil pra ignorar:

- Clipes derivados que já foram extraídos da aula principal
- Vídeos de teaser / trailer
- Vídeos duplicados em formatos diferentes

A blocklist começa vazia. Pra adicionar entradas, edite `BLOCKLIST` em `scripts/init_estado.py`:

```python
BLOCKLIST: dict[str, set[str]] = {
    'meu-nicho': {
        'clipe-derivado-1.mp4',
        'clipe-derivado-2.mp4',
    },
}
```

Chave = `nicho_slug`. Valor = set de nomes (com extensão) a pular.

Pra forçar inclusão de um vídeo da blocklist: editar `estado.json` manualmente, mudando `processar` pra `true` e limpando `motivo_skip`.

## Mapeamento de nicho (override do default)

- **Default:** nicho = nome da pasta-pai imediata do vídeo no Drive
- **Override:** vídeos no **root** da pasta-mãe recebem o nicho passado em `--root-nicho-name` (ex: "Geral", "Fundamentos") ao invés do nome da pasta-mãe normalizado
- **Override por slug:** pra remapear subpastas específicas pro mesmo nicho, edite `NICHO_OVERRIDES` em `scripts/init_estado.py`:

```python
NICHO_OVERRIDES: dict[str, str] = {
    'pasta-detectada-slug': 'Nome Final do Nicho',
}
```

## Comandos

```bash
# Inicializa estado.json a partir da pasta do Drive
python scripts/init_estado.py --folder-id <ID> --root-nicho "Geral"

# Roda o batch completo (todas as aulas pendentes)
python scripts/batch.py

# Só um nicho
python scripts/batch.py --nicho tecnico

# Só uma aula específica
python scripts/batch.py --nicho tecnico --aula parte-1

# Só uma etapa (de todas as aulas pendentes naquela etapa)
python scripts/batch.py --etapa transcrever

# Dry run — mostra o que faria sem executar
python scripts/batch.py --dry-run
```

## Log

`batch/log.txt` registra:

- Início/fim de cada etapa, por aula (com timestamp e duração)
- Erros completos (stacktrace, sem mascaramento)
- Decisões automáticas (skip por já concluída, classificação aula/live)
- Custos acumulados se a transcrição usar API paga (OpenAI Whisper)

## Output no terminal durante o batch

Formato conciso:

```
[3/19] tecnico/parte-1 — transcrevendo... (4m12s)
[3/19] tecnico/parte-1 — segmentando... (3s)
[3/19] tecnico/parte-1 — gerando ffmpeg... (1s) -> 14 cortes
[4/19] marketing/aula-completa — download... (45s)
```
