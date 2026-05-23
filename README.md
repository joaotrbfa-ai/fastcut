# Cortador de Aulas

Transforma aulas longas (palestras, mentorias, cursos gravados, podcasts) em **cortes curtos categorizados**, prontos pra virar Reels/Shorts, vídeos de biblioteca, material de marketing ou repostagem.

O pipeline:

1. **Baixa** o vídeo (local ou Google Drive)
2. **Transcreve** com timestamps em nível de segmento (Whisper via API — Groq grátis ou OpenAI)
3. **Segmenta** a transcrição em blocos didáticos usando LLM (Gemini ou Groq)
4. **Gera** um `.md` legível com a lista de cortes + um `.sh` com os comandos ffmpeg prontos

Você revisa o `.md`, e quando estiver satisfeito, roda o `.sh` pra cortar de fato. O pipeline **nunca** corta sem você pedir.

## Como funciona

Cada vídeo passa por 4 etapas:

```
download  ─►  transcrever  ─►  segmentar  ─►  gerar_ffmpeg
   ↓             ↓                 ↓               ↓
.mp4         .json/.srt/.txt   blocos          cortes.md + cortar.sh
```

A segmentação classifica cada bloco em uma categoria (`intro`, `contexto`, `conceito`, `passo-a-passo`, `exemplo`, `demo`, `dica`, `alerta`, `cta`, `historia`). Você ajusta as categorias e prompts no `CLAUDE.md` e em `scripts/prompts/segmentar_v1.md` pro seu domínio.

## Por que existe

Editar aulas longas à mão pra extrair clipes leva horas. A maioria dos cortes que importam pra distribuição (uma dica de 40s, um exemplo de 2min, um alerta de 30s) tem início e fim bem demarcados na fala — então o trabalho de identificar onde cortar pode ser delegado pra um LLM, e o de cortar de fato pro ffmpeg. Sobra pra você: revisar e decidir o que publicar.

## Requisitos

- **Python 3.10+**
- **ffmpeg** no PATH
- API key de transcrição: `GROQ_API_KEY` (grátis, generoso) **ou** `OPENAI_API_KEY` (~$0.006/min)
- API key de segmentação: `GEMINI_API_KEY` **ou** `GROQ_API_KEY`
- (Opcional) Conta Google Cloud com Drive API ativada — se quiser baixar de pastas do Drive em vez de jogar arquivos manualmente

Os pacotes Python necessários estão em `requirements.txt`:

```bash
pip install -r requirements.txt
```

## Começando

### 1. Clona e configura

```bash
git clone <esse-repositório>
cd cortador-de-aulas
pip install -r requirements.txt
```

Cria um `.env` ou exporta as keys:

```bash
export GROQ_API_KEY=gsk_...
export GEMINI_API_KEY=AIza...
```

### 2. Processa o primeiro vídeo

**Opção A — Local.** Joga o `.mp4` em `aulas-brutas/<nicho>/<nome-aula>.mp4`:

```bash
python scripts/transcrever.py --input aulas-brutas/geral/aula-1.mp4
python scripts/segmentar.py --input transcricoes/geral/aula-1.json
python scripts/gerar_ffmpeg.py --input transcricoes/geral/aula-1.json --blocos cortes-sugeridos/geral/aula-1-blocos.json
```

**Opção B — Google Drive.** Configura OAuth uma vez (ver `SETUP-DRIVE.md`), depois:

```bash
python scripts/download_drive.py --file-id 1Tr-tMCqYqZ-S15dYlmBicyWfCqJsT0MD
# ou pasta inteira:
python scripts/download_drive.py --folder-id 1FoLdEr-Id-AqUi
```

### 3. Revisa e roda os cortes

Abre `cortes-sugeridos/<nicho>/<aula>-cortes.md`. Vai estar assim:

```
# Aula: Como configurar X em produção
Duração total: 47:23
Duração cortável: 32:18 (68%)
Cortes sugeridos: 14

## Top 3 recomendados
1. #08 — Como travar a API key como variável de ambiente (45s · alerta)
2. ...

## Lista completa
### #01 · intro — Abertura da aula sobre integrações
- Timestamp: 00:00:00 → 00:01:12 (1m 12s)
- ...
```

Se gostar, roda o `.sh`:

```bash
bash cortes-sugeridos/geral/aula-1-cortar.sh
```

Os cortes vão pra `cortes-prontos/geral/aula-1/01-...mp4`, `02-...mp4`, etc.

## Pipeline em lote (várias aulas)

Pra processar dezenas de aulas de uma vez, organizando por **nicho** (vertical/tópico), ver [`BATCH.md`](BATCH.md).

```bash
# Gera batch/estado.json a partir de uma pasta do Drive
python scripts/init_estado.py --folder-id <ID> --root-nicho "Geral"

# Roda tudo o que está pendente
python scripts/batch.py

# Ou só um nicho específico
python scripts/batch.py --nicho aulas-tecnicas
```

O `batch/estado.json` é idempotente: pular tudo que já foi feito, retomar de onde parou se cair.

## Estrutura

```
cortador-de-aulas/
├── CLAUDE.md            ← contexto pro Claude Code (template aberto, adaptável)
├── PROCESSO.md          ← workflow de uso passo a passo
├── BATCH.md             ← pipeline em lote (hierarquia nicho/aula)
├── SETUP-DRIVE.md       ← OAuth do Google Drive (opcional)
├── aulas-brutas/        ← onde os vídeos entram
├── transcricoes/        ← .json/.srt/.txt gerados
├── cortes-sugeridos/    ← .md humano + .sh com comandos ffmpeg
├── cortes-prontos/      ← saída dos cortes (gerado quando .sh roda)
├── batch/               ← estado e logs do pipeline em lote
└── scripts/
    ├── download_drive.py
    ├── transcrever.py
    ├── segmentar.py
    ├── gerar_ffmpeg.py
    ├── init_estado.py
    ├── batch.py
    └── prompts/
        └── segmentar_v1.md
```

## Customização

O projeto é pensado pra ser usado com **Claude Code** — o `CLAUDE.md` é lido automaticamente e dá ao Claude todo o contexto sobre como o pipeline funciona, quais categorias existem, qual o tom dos títulos, etc.

Pra adaptar pro seu caso:

1. **Categorias** — edite a tabela em `CLAUDE.md` (e o prompt em `scripts/prompts/segmentar_v1.md`)
2. **Idioma** — todo o prompt e o `CLAUDE.md` estão em PT-BR; pra outro idioma, traduza ambos
3. **Tom dos títulos** — ajuste os exemplos e regras em `scripts/prompts/segmentar_v1.md`
4. **Contexto privado** — coloque em `CLAUDE.local.md` (gitignored): nome do instrutor, contexto da plataforma, IDs de pastas, overrides de nicho

## Licença

MIT. Ver [`LICENSE`](LICENSE).

## Contribuindo

Issues e PRs bem-vindos. Esse é um projeto pessoal aberto pra qualquer um usar — não tem roadmap formal nem garantia de manutenção contínua.

Se você adaptar pro seu domínio (categorias diferentes, idioma diferente, prompt customizado), abre uma issue contando — é útil pra outras pessoas verem casos de uso reais.
