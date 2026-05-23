# Cortador de Aulas

## O que esse projeto faz

Pega uma aula gravada (vídeo bruto), transcreve, identifica os blocos didáticos relevantes (introdução, contexto, exemplos, demos, dicas, CTAs) e devolve uma lista de cortes prontos pra serem aplicados via ffmpeg. Os cortes podem virar conteúdo orgânico (Reels/Shorts), peças menores pra uma biblioteca interna ou material de marketing.

A aula original continua sendo o conteúdo de referência. Esses cortes são derivados — peças menores, focadas, sobre tópicos específicos.

## Como adaptar pro seu contexto

Esse `CLAUDE.md` é um **template aberto**. Adapte as seções abaixo pro seu projeto:

- **Quem fala com você** — substitua pelo nome do dono do projeto e tom esperado
- **Categorias de cortes** — ajuste a tabela pra refletir o tipo de conteúdo (curso técnico, podcast, palestra, mentoria etc)
- **Convenções** — idioma, naming, encoding, qualquer regra específica
- **Tarefas comuns** — pedidos típicos que você (Claude) vai receber

Tudo o que ficar em `CLAUDE.md` é lido automaticamente pelo Claude Code quando ele abre essa pasta. Use isso pra alinhar contexto sem ter que repetir em cada conversa.

## Stack e ferramentas

- **Transcrição:** Whisper via `watch-video` skill do Claude Code (`~/.claude/skills/watch-video/scripts/whisper.py`). A skill expõe `transcribe_video()`, que extrai áudio, faz upload pra Whisper API (Groq `whisper-large-v3` preferencial, OpenAI `whisper-1` fallback) e devolve segmentos `{start, end, text}` em verbose_json. `scripts/transcrever.py` é um wrapper fino em cima disso — não reimplementamos Whisper local.
- **Segmentação:** LLM (Gemini ou Groq) classifica os segmentos transcritos em blocos didáticos. Prompt em `scripts/prompts/segmentar_v1.md`.
- **ffmpeg** para os cortes. O pipeline não corta de fato — só gera a lista de comandos prontos pra rodar.
- **Python** para o processamento (parsing de transcrição, classificação, geração de comandos).
- **API keys:**
  - `GROQ_API_KEY` (preferido, free tier generoso) ou `OPENAI_API_KEY` em `~/.config/watch/.env` ou env var, pra Whisper.
  - `GEMINI_API_KEY` ou `GROQ_API_KEY` pra segmentação (default backend: Gemini).
- Timestamps disponíveis: segment-level (suficiente pra cortar em fronteira de bloco). Word-level não vem da API.

## Fontes de input

Vídeos podem chegar de duas formas:

1. **Local** — jogar o `.mp4` direto em `aulas-brutas/[nicho]/`
2. **Google Drive** — passar um `file-id` ou `folder-id` e pedir pra baixar. O script `scripts/download_drive.py` faz o download (OAuth na primeira vez, ver `SETUP-DRIVE.md`). Quando vier algo como "baixa essa aula do drive: https://drive.google.com/file/d/XYZ/view", extrai o `file-id`, roda o script, e em seguida processa normalmente.

## Fluxo padrão

Quando um vídeo aparecer em `aulas-brutas/[nicho]/` (ou for solicitado download do Drive):

1. Detectar o(s) vídeo(s) novo(s) em `aulas-brutas/[nicho]/`
2. Transcrever com timestamps em nível de segmento → salvar JSON, SRT e TXT em `transcricoes/[nicho]/`
3. Analisar a transcrição e segmentar em **blocos didáticos** (regras abaixo)
4. Gerar `cortes-sugeridos/[nicho]/[slug]-cortes.md` com:
   - Lista de cortes com timestamp inicial, final, duração, categoria, título sugerido e descrição
   - Resumo executivo no topo (quantos cortes, distribuição por categoria)
5. Gerar `cortes-sugeridos/[nicho]/[slug]-cortar.sh` com os comandos ffmpeg prontos
6. Reportar: caminhos dos arquivos + quantos cortes saíram + tempo total cortável vs. tempo original

Pra processamento em lote (várias aulas/nichos de uma vez), ver `BATCH.md`.

## Categorias de cortes — default

Adapte essa tabela pro seu domínio. Esses são defaults que funcionam pra aulas de conteúdo técnico / mentoria:

| Categoria | O que é | Duração típica |
|-----------|---------|----------------|
| `intro` | Abertura da aula, anúncio do tema, gancho inicial | 30-90s |
| `contexto` | Explicação de "por que isso importa", mercado, dor, oportunidade | 60-180s |
| `conceito` | Definição ou explicação teórica de algo | 60-180s |
| `passo-a-passo` | Tutorial prático, sequência de ações concretas | 2-6 min |
| `exemplo` | Caso real, comparação, "imagina que…" | 30-120s |
| `demo` | Demonstração em tela | 1-5 min |
| `dica` | Insight rápido, atalho, "pulo do gato" | 20-90s |
| `alerta` | "Cuidado com X", armadilha, erro comum | 30-90s |
| `cta` | Chamada pra ação (próxima aula, link, comunidade) | 15-60s |
| `historia` | Caso pessoal, jornada, "quando eu comecei…" | 60-180s |

Regras de classificação:
- **Um corte = um bloco contínuo** com começo, meio e fim. Nunca cortar no meio de uma frase.
- Se um trecho tem 2 categorias plausíveis, escolher a mais específica (`demo` > `passo-a-passo` > `conceito`)
- Cortes precisam fazer sentido isolados — se depender de algo dito 5 min antes, descartar ou expandir
- Ignorar: respiros, "ahn", pausas longas, off-topics, repetições. Se a aula tem 40 min e só 20 min são aproveitáveis em cortes, é normal.

## Formato dos cortes

- **Manter o aspect ratio original** da aula. Se a aula é 16:9, o corte sai 16:9. Não fazer crops ou reframes.
- Codec: copiar stream sempre que possível (`-c copy`) — mais rápido e sem reencode
- Se precisar de fade/cuts precisos que não casam com keyframe, aí sim reencodar (`-c:v libx264 -crf 18 -preset fast -c:a aac -b:a 192k`)
- Nome do arquivo de saída: `[NN]-[categoria]-[slug-do-titulo].mp4` (ex: `03-conceito-o-que-e-uma-api.mp4`)
- Numeração sequencial preservando a ordem temporal da aula original

## Duração dos cortes

Regra prática: o corte termina quando a ideia se completa, não quando o cronômetro estoura.

- Não há mínimo ou máximo fixo
- Se um conceito leva 4 min pra ser explicado direito, são 4 min
- Se uma dica cabe em 25s, são 25s
- Evitar cortes acima de 8 min (provavelmente é mais de uma ideia — quebrar)
- Evitar cortes abaixo de 15s (provavelmente é incompleto)

## Estrutura de pastas — hierárquica nicho/aula

O pipeline assume hierarquia **nicho → aula** (ver `BATCH.md` pra detalhes). Preservada em **toda** etapa local:

```
cortador-de-aulas/
├── CLAUDE.md
├── PROCESSO.md                  ← workflow de uso
├── BATCH.md                     ← pipeline em lote, schema do estado.json
├── SETUP-DRIVE.md               ← OAuth do Drive (opcional)
├── aulas-brutas/
│   └── [slug-nicho]/[slug-aula].mp4
├── transcricoes/
│   └── [slug-nicho]/[slug-aula].{json,srt,txt}
├── cortes-sugeridos/
│   └── [slug-nicho]/[slug-aula]-{cortes.md,cortar.sh}
├── cortes-prontos/              ← gerado quando o .sh roda
│   └── [slug-nicho]/[slug-aula]/01-...mp4
├── batch/
│   ├── estado.json              ← rastreamento idempotente
│   └── log.txt
└── scripts/
    ├── download_drive.py        ← Drive (recursivo, preserva nicho/aula)
    ├── transcrever.py           ← wrapper da watch-video skill (Whisper API)
    ├── segmentar.py             ← classificação de blocos didáticos via LLM
    ├── gerar_ffmpeg.py          ← gerador de cortes
    └── batch.py                 ← orquestrador
```

**Slug de nicho** = nome da pasta-pai imediata do vídeo no Drive, normalizado. Vídeos no root da pasta-mãe herdam o nome dela como nicho (configurável via `--root-nicho`).

Se você não usa hierarquia de nicho, pode jogar tudo num único nicho (ex: `aulas-brutas/geral/aula1.mp4`) — o pipeline funciona igual.

## Convenções

- Tudo em português por default. Categorias, títulos de corte, descrições — tudo PT-BR. (Pra usar em outro idioma, ajuste essa seção + o prompt em `scripts/prompts/segmentar_v1.md`.)
- Títulos de corte são **descrições concretas**, não rótulos vagos. ✅ "Como configurar uma API key como variável de ambiente em 3 passos" ❌ "Configuração de API key"
- Slugs: minúsculas, hífens, sem acento (`o-que-e-uma-api`)
- Timestamps: **float em segundos** no JSON interno (ex: `start_time: 123.45`). **`HH:MM:SS`** ou **`MM:SS`** (zero à esquerda) APENAS nos `.md` humanos e nos comandos ffmpeg do `.sh`.
- Encoding UTF-8 em tudo

## O que NÃO fazer

- **Não cortar de fato** os vídeos. Só gerar os comandos. O usuário roda o `.sh` quando quiser.
- **Não inventar conteúdo** que não está na transcrição. Título e descrição precisam vir do que foi falado.
- **Não fazer pre-edit** (cortar respiros, retirar "ahn"). Manter o áudio inteiro do trecho.
- **Não traduzir** nada — manter o jeito que o instrutor fala (gírias, regionalismos, idiomas próprios).
- **Não criar legenda burned-in**. Apenas o .srt fica disponível como arquivo separado.
- **Não subir nada** pra plataformas externas. Output local em arquivo.

## Tarefas comuns

| Pedido típico | O que fazer |
|---------------|-------------|
| "Baixa essa aula do drive: [link]" | Extrair file-id da URL, rodar `python scripts/download_drive.py --file-id XXX` |
| "Baixa a pasta do drive: [link]" | Extrair folder-id, rodar `--folder-id` (walk recursivo, preserva estrutura nicho/aula) |
| "Lista o que tem no drive" | `python scripts/download_drive.py --folder-id XXX --list-only` (não baixa, só inventário + classificação aula/live) |
| "Coloquei uma aula nova, processa" | Detectar em `aulas-brutas/[nicho]/`, rodar pipeline completo |
| "Roda o batch" | `python scripts/batch.py` — processa tudo que está pendente em `batch/estado.json` (ver `BATCH.md`) |
| "Lista os cortes da aula X" | Ler `cortes-sugeridos/[nicho]/X-cortes.md` e devolver resumo |
| "Refaz a categorização da aula X" | Re-analisar transcrição existente e regenerar o md |
| "Cria a categoria Y" | Adicionar na tabela acima + propor critérios |
| "Roda os cortes da aula X" | Executar `bash cortes-sugeridos/[nicho]/X-cortar.sh` (só se for pedido explicitamente) |

## Ambiente

- Funciona em Windows, macOS e Linux.
- Dependências: `ffmpeg`, `python3.10+`, `pip`. Pacotes Python: `google-api-python-client`, `google-auth-oauthlib`, `tqdm`. Pra fallback local de Whisper: `openai-whisper` (opcional — pipeline default usa API).
- Transcrição via **API** (Groq ou OpenAI Whisper) por default — não baixa modelo pesado.

## Métricas no resumo executivo

A cada aula processada, no `.md`:

- Duração total da aula
- Duração total cortável (soma dos cortes sugeridos)
- Taxa de aproveitamento (% cortável / total)
- Distribuição por categoria
- Top 3 cortes recomendados (os que provavelmente vão querer publicar primeiro)

## Quando tiver dúvida

- Se a transcrição estiver ambígua sobre um trecho, marcar `[REVISAR]` no md e seguir
- Se o vídeo for super curto (<5 min) ou super longo (>2h), avisar e perguntar antes de processar
- Se detectar que a "aula" parece ser na verdade uma live com várias horas de pergunta/resposta, sugerir abordagem diferente antes de queimar processamento

## Customização local

Pra sobrescrever esse template com instruções específicas do seu projeto sem alterar o arquivo público, crie um `CLAUDE.local.md` na raiz (já está no `.gitignore`). O Claude Code lê os dois. Use `CLAUDE.local.md` pra coisas como:

- Nome real do instrutor / contexto da plataforma
- Categorias específicas do seu domínio
- Tom de comunicação do dono do projeto
- IDs de pastas do Drive e overrides de nicho
