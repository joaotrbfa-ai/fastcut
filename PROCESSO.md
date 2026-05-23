# PROCESSO — Cortador de Aulas

Workflow detalhado pro dia a dia. Pra setup inicial e visão geral, ver [`README.md`](README.md).

## Setup inicial (uma vez só)

1. Clona o repositório
2. `pip install -r requirements.txt`
3. Configura as API keys (`GROQ_API_KEY`, `GEMINI_API_KEY`, opcionalmente `OPENAI_API_KEY`)
4. (Opcional) Configura OAuth do Google Drive — ver `SETUP-DRIVE.md`
5. Abre o Claude Code dentro da pasta: `claude`
6. Diz: "lê o CLAUDE.md e me confirma o ambiente"
7. Pronto

## Fluxo de uma aula (modo manual)

```
1. Coloca o .mp4 da aula em aulas-brutas/<nicho>/
2. Pede pro Claude Code: "processa a aula nova em aulas-brutas/<nicho>/"
3. Espera (transcrição leva tempo — aula de 1h = 5-10 min de processamento)
4. Lê cortes-sugeridos/<nicho>/<aula>-cortes.md
5. Se gostar dos cortes: bash cortes-sugeridos/<nicho>/<aula>-cortar.sh
6. Cortes salvos em cortes-prontos/<nicho>/<aula>/
7. Publica onde quiser
```

## O que o pipeline entrega

Pra cada aula processada, 5 arquivos:

```
transcricoes/<nicho>/<aula>.txt        # transcrição corrida
transcricoes/<nicho>/<aula>.srt        # legenda com timestamps
transcricoes/<nicho>/<aula>.json       # dados estruturados pra reprocessar depois
cortes-sugeridos/<nicho>/<aula>-cortes.md   # lista + classificação + resumo (humano)
cortes-sugeridos/<nicho>/<aula>-cortar.sh   # script ffmpeg pronto pra rodar
```

## Formato do .md de cortes

```markdown
# Aula: [Título]
Duração total: 47:23
Duração cortável: 32:18 (68%)
Cortes sugeridos: 14

## Distribuição
- 1 intro / 2 contexto / 3 conceito / 4 passo-a-passo
- 1 demo / 2 dica / 1 alerta

## Top 3 recomendados
1. **#08 — Como travar API key como variável de ambiente** (45s · alerta)
   Salva o vídeo da galera errar isso e ter conta estourada.
2. ...

## Lista completa

### #01 · intro — Abertura da aula sobre integrações
- Timestamp: 00:00:00 → 00:01:12 (1m 12s)
- Por que cortar: gancho forte, serve como teaser separado
- Trecho-chave: "Hoje você vai aprender a fazer um sistema falar com outro..."

### #02 · contexto — Por que integrações valem caro no mercado
- Timestamp: 00:01:12 → 00:03:45 (2m 33s)
- ...
```

## Refinamento de categorias

A primeira aula vai sair com as categorias padrão definidas em `CLAUDE.md`. Provavelmente vão ter ajustes — renomear, fundir, separar. Quando isso acontecer:

```
"Adiciona a categoria 'objecao' pra quando o instrutor responde 'sim mas e se...'"
"Renomeia 'historia' pra 'caso-real'"
"Funde 'dica' e 'alerta' em 'insight'"
```

Claude Code atualiza o `CLAUDE.md` e o prompt de segmentação. Pra reprocessar aulas anteriores com as novas categorias, peça explicitamente.

## Quando NÃO usar esse fluxo

- **Lives muito longas (>2h) com Q&A** — melhor pedir um corte manual; segmentação automática vira ruído
- **Aulas com participação de aluno em mic diferente** — qualidade da transcrição cai
- **Conteúdo já editado (formato curto)** — não tem o que cortar

## Naming sugerido das aulas

Pra ficar organizado em `aulas-brutas/<nicho>/`:

```
aulas-brutas/
├── tecnico/
│   ├── 2026-05-13-fundamentos-api.mp4
│   └── 2026-W19-q-and-a-live.mp4
└── geral/
    └── 2026-05-13-onboarding-novos-membros.mp4
```

Padrão recomendado: `YYYY-MM-DD-nome-curto.mp4` ou `YYYY-WNN-nome-curto.mp4`.

Mas o pipeline aceita qualquer nome — ele normaliza pra slug minúsculo automaticamente.

## Pasta de outputs dos cortes

Quando o `.sh` rodar, ele cria automaticamente:

```
cortes-prontos/<nicho>/<aula>/
  ├── 01-intro-abertura.mp4
  ├── 02-contexto-por-que-integracoes-valem-caro.mp4
  ├── 03-conceito-o-que-e-uma-api.mp4
  └── ...
```

Daí é só pegar e subir onde quiser.

## Fluxo em lote (várias aulas)

Pra pipeline em lote, idempotente, rastreado em `batch/estado.json`, ver [`BATCH.md`](BATCH.md).
