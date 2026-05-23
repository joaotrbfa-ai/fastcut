"""
Segmentacao de transcricao em blocos didaticos via LLM.

Backends suportados:
    - gemini (default): Google Gemini 2.0 Flash via AI Studio API.
        URL:   https://generativelanguage.googleapis.com/v1beta/models/<model>:generateContent
        Key:   GEMINI_API_KEY (env ou ~/.config/gemini/.env ou .env)
        Limits free tier: 1M context, RPM=10, sem TPM rigido — passa input grande sem problema.
        Modelo: gemini-2.0-flash-exp (default), fallback gemini-2.0-flash, gemini-1.5-flash.
    - groq: Groq Llama 3.3 70B via OpenAI-compatible API.
        URL:   https://api.groq.com/openai/v1/chat/completions
        Key:   GROQ_API_KEY (env ou ~/.config/watch/.env)
        Limits free tier: TPM=12000 — bate em aulas longas. Usar so se aula <8min.

Lê:
    transcricoes/<nicho>/<slug>.json
    scripts/prompts/segmentar_v1.md

Saida:
    cortes-sugeridos/<nicho>/<slug>-blocos.json (com schema validado)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import sys
import time
import urllib.error
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).parent.parent
PROMPT_PATH = Path(__file__).parent / 'prompts' / 'segmentar_v1.md'

# ---------- Endpoints ----------

GROQ_CHAT_URL = 'https://api.groq.com/openai/v1/chat/completions'
GEMINI_BASE = 'https://generativelanguage.googleapis.com/v1beta'

# Ordem de preferencia se o modelo pedido nao existir.
# IMPORTANTE: NUNCA usar aliases "-latest". Sempre versao fixa.
# Probe 2026-05-14 na key atual: 2.5-flash-lite, 3.1-flash-lite e 2.5-flash funcionam.
# 3-flash-preview deu 429 (20 RPD batido). 2.0-flash-lite/2.0-flash: limit:0 nesta conta.
# Lite primeiro porque nao tem thinking — output JSON respeita maxOutputTokens.
# Mesmo modelos com thinking ja recebem thinkingConfig.thinkingBudget=0 em call_gemini.
GEMINI_FALLBACK_MODELS = [
    'gemini-2.5-flash',         # primario: thinking ativo, executa meta-regras de fusao
    'gemini-2.5-flash-lite',    # fallback ultimo recurso (gera AVISO ALTO)
    'gemini-3.1-flash-lite',    # fallback ultimo recurso (gera AVISO ALTO)
]
# Modelos "lite" (sem thinking real) que devem disparar AVISO quando usados:
LITE_MODELS_FLAG_REVIEW = {'gemini-2.5-flash-lite', 'gemini-3.1-flash-lite', 'gemini-2.0-flash-lite'}

# Safety: BLOCK_NONE em tudo pra nao censurar girias PT-BR ("véio", etc)
GEMINI_SAFETY_SETTINGS = [
    {'category': 'HARM_CATEGORY_HARASSMENT', 'threshold': 'BLOCK_NONE'},
    {'category': 'HARM_CATEGORY_HATE_SPEECH', 'threshold': 'BLOCK_NONE'},
    {'category': 'HARM_CATEGORY_SEXUALLY_EXPLICIT', 'threshold': 'BLOCK_NONE'},
    {'category': 'HARM_CATEGORY_DANGEROUS_CONTENT', 'threshold': 'BLOCK_NONE'},
]

VALID_CATEGORIAS = {
    'intro', 'contexto', 'conceito', 'passo-a-passo', 'exemplo',
    'demo', 'dica', 'alerta', 'cta', 'historia',
}

DOTENV_PATHS = {
    'gemini': [
        Path.home() / '.config' / 'gemini' / '.env',
        Path.home() / '.gemini' / '.env',
        ROOT / '.env',
        Path.home() / '.env',
    ],
    'groq': [
        Path.home() / '.config' / 'watch' / '.env',
        Path.home() / '.config' / 'groq' / '.env',
        ROOT / '.env',
        Path.home() / '.env',
    ],
}

ENV_KEY_NAMES = {'gemini': 'GEMINI_API_KEY', 'groq': 'GROQ_API_KEY'}


# ---------- Key loading ----------

def load_key(backend: str) -> str | None:
    key_name = ENV_KEY_NAMES[backend]
    val = os.environ.get(key_name)
    if val:
        return val.strip()
    for p in DOTENV_PATHS[backend]:
        if not p.exists():
            continue
        for line in p.read_text(encoding='utf-8-sig', errors='ignore').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, _, v = line.partition('=')
            if k.strip() == key_name:
                v = v.strip()
                if len(v) >= 2 and v[0] in ('"', "'") and v[-1] == v[0]:
                    v = v[1:-1]
                return v or None
    return None


# ---------- Prompt rendering ----------

def split_prompt(prompt_md: str) -> tuple[str, str]:
    parts = re.split(r'^#{1,3}\s+(SYSTEM|USER)\s*$', prompt_md, flags=re.MULTILINE)
    if len(parts) < 5:
        sys.exit("ERRO: prompt nao tem secoes # SYSTEM e # USER")
    return parts[2].strip(), parts[4].strip()


def render(template: str, vars: dict[str, str]) -> str:
    out = template
    for k, v in vars.items():
        out = out.replace('{{' + k + '}}', str(v))
    return out


def agrupar_em_paragrafos(segments: list[dict], target_dur_s: float = 18.0) -> list[dict]:
    """Agrupa segments consecutivos em paragrafos de ~target_dur_s segundos.

    Reduz ~500 segments de uma aula de 27min em ~80-100 paragrafos. Cada paragrafo
    preserva o range de segments originais (`first_seg`/`last_seg`) pra mapear de
    volta na hora de pos-validar os blocos.

    Heuristica: junta enquanto a duracao do paragrafo < target. Quebra no fim de
    frase quando possivel (texto termina com .?!) pra evitar cortar no meio de uma
    ideia.
    """
    paragrafos = []
    cur_segs = []
    cur_start = None
    for i, s in enumerate(segments):
        if not cur_segs:
            cur_start = s['start']
        cur_segs.append(i)
        cur_dur = s['end'] - cur_start
        text_so_far = ' '.join(segments[j]['text'].strip() for j in cur_segs)
        # Fecha o paragrafo se atingiu target_dur e termina em pontuacao,
        # ou se passou de 1.5x target (forca quebra)
        ends_punctuation = text_so_far.rstrip().endswith(('.', '?', '!'))
        if (cur_dur >= target_dur_s and ends_punctuation) or cur_dur >= target_dur_s * 1.5:
            paragrafos.append({
                'idx': len(paragrafos),
                'first_seg': cur_segs[0],
                'last_seg': cur_segs[-1],
                'start': cur_start,
                'end': segments[cur_segs[-1]]['end'],
                'text': text_so_far,
            })
            cur_segs = []
            cur_start = None
    # ultimo grupo (se houver)
    if cur_segs:
        paragrafos.append({
            'idx': len(paragrafos),
            'first_seg': cur_segs[0],
            'last_seg': cur_segs[-1],
            'start': cur_start,
            'end': segments[cur_segs[-1]]['end'],
            'text': ' '.join(segments[j]['text'].strip() for j in cur_segs),
        })
    return paragrafos


def build_transcript_block(paragrafos: list[dict]) -> str:
    """Renderiza paragrafos pra incluir no prompt. Cada linha:
       #P{n} [segs first-last] [start-end] texto
    O LLM responde com start_seg_idx/end_seg_idx do segment original
    (escolhendo first do primeiro paragrafo e last do ultimo paragrafo do bloco).
    """
    return '\n'.join(
        f"#P{p['idx']} [segs {p['first_seg']}-{p['last_seg']}] "
        f"[{p['start']:.1f}s-{p['end']:.1f}s] {p['text']}"
        for p in paragrafos
    )


# ---------- Gemini ----------

def list_gemini_models(api_key: str) -> list[dict]:
    """Lista models disponiveis. Retorna [{'name':'models/...', 'supportedGenerationMethods':[...]}]."""
    url = f'{GEMINI_BASE}/models?key={api_key}'
    req = Request(url, headers={'User-Agent': 'cortador-de-aulas/1.0'})
    try:
        with urlopen(req, timeout=30, context=ssl.create_default_context()) as r:
            data = json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        body_err = ''
        try:
            body_err = e.read().decode('utf-8', errors='replace')[:400]
        except Exception:
            pass
        sys.exit(f"ERRO list-models Gemini HTTP {e.code}: {body_err}")
    return data.get('models', [])


def pick_gemini_model(api_key: str, preferred: str | None = None) -> str:
    """Retorna o primeiro modelo disponivel que aceita generateContent.
    Ordem: preferred -> GEMINI_FALLBACK_MODELS."""
    models = list_gemini_models(api_key)
    available = set()
    for m in models:
        name = m.get('name', '')
        # name = 'models/gemini-2.0-flash'; tira o prefix
        short = name.split('/', 1)[1] if '/' in name else name
        if 'generateContent' in (m.get('supportedGenerationMethods') or []):
            available.add(short)

    candidates = []
    if preferred:
        candidates.append(preferred)
    for fb in GEMINI_FALLBACK_MODELS:
        if fb not in candidates:
            candidates.append(fb)

    for c in candidates:
        if c in available:
            return c

    sys.exit(f"ERRO: nenhum modelo Gemini compativel encontrado. "
             f"Tentados: {candidates}. Disponiveis: {sorted(available)[:20]}")


def call_gemini(api_key: str, model: str, system: str, user: str,
                max_output_tokens: int = 8192, temperature: float = 0.1,
                max_retries: int = 3, thinking_budget: int = 4096) -> dict:
    """POST :generateContent com responseMimeType=application/json, safetySettings BLOCK_NONE,
    retry com backoff exponencial (1s, 2s, 4s).

    thinking_budget limita o thinking pra deixar mais espaco pro output JSON.
    Sem limite, thinking explode em aulas longas e trunca o output em ~800 tokens.
    """
    url = f'{GEMINI_BASE}/models/{model}:generateContent?key={api_key}'
    body = {
        'systemInstruction': {'parts': [{'text': system}]},
        'contents': [{'role': 'user', 'parts': [{'text': user}]}],
        'generationConfig': {
            'responseMimeType': 'application/json',
            'temperature': temperature,
            'maxOutputTokens': max_output_tokens,
            'thinkingConfig': {'thinkingBudget': thinking_budget},
        },
        'safetySettings': GEMINI_SAFETY_SETTINGS,
    }
    headers = {
        'Content-Type': 'application/json',
        'User-Agent': 'cortador-de-aulas/1.0',
    }

    last_err = None
    for attempt in range(max_retries):
        req = Request(url, data=json.dumps(body).encode('utf-8'),
                      headers=headers, method='POST')
        try:
            with urlopen(req, timeout=600, context=ssl.create_default_context()) as r:
                return json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            body_err = ''
            try:
                body_err = e.read().decode('utf-8', errors='replace')[:600]
            except Exception:
                pass
            last_err = f"HTTP {e.code}: {body_err}"
            # 4xx (exceto 429) → nao adianta retry
            if 400 <= e.code < 500 and e.code != 429:
                sys.exit(f"ERRO Gemini {last_err}")
            # 429/5xx → retry com backoff
            if attempt < max_retries - 1:
                delay = 2 ** attempt  # 1s, 2s, 4s
                print(f"[gemini] HTTP {e.code} — retrying in {delay}s "
                      f"(attempt {attempt + 2}/{max_retries})", file=sys.stderr)
                time.sleep(delay)
                continue
        except (urllib.error.URLError, TimeoutError, ConnectionResetError, OSError) as e:
            last_err = f"network: {type(e).__name__}: {e}"
            if attempt < max_retries - 1:
                delay = 2 ** attempt
                print(f"[gemini] network error — retrying in {delay}s "
                      f"(attempt {attempt + 2}/{max_retries})", file=sys.stderr)
                time.sleep(delay)
                continue

    sys.exit(f"ERRO Gemini apos {max_retries} tentativas: {last_err}")


def extract_gemini_text(resp: dict) -> tuple[str, dict, str]:
    """Retorna (text, usage_metadata, finish_reason)."""
    candidates = resp.get('candidates') or []
    if not candidates:
        # Checa blocked
        pf = resp.get('promptFeedback', {})
        block = pf.get('blockReason')
        sys.exit(f"ERRO Gemini: sem candidates. blockReason={block}, feedback={pf}")
    c = candidates[0]
    finish = c.get('finishReason', '?')
    parts = (c.get('content') or {}).get('parts') or []
    text = ''.join(p.get('text', '') for p in parts)
    if not text:
        sys.exit(f"ERRO Gemini: candidate sem texto. finishReason={finish}, "
                 f"safetyRatings={c.get('safetyRatings')}")
    usage = resp.get('usageMetadata', {})
    return text, usage, finish


# ---------- Groq ----------

def call_groq(api_key: str, model: str, system: str, user: str,
              max_tokens: int = 4500, temperature: float = 0.0) -> dict:
    body = {
        'model': model,
        'messages': [
            {'role': 'system', 'content': system},
            {'role': 'user', 'content': user},
        ],
        'temperature': temperature,
        'max_tokens': max_tokens,
        'response_format': {'type': 'json_object'},
    }
    headers = {
        'Authorization': f'Bearer {api_key}',
        'Content-Type': 'application/json',
        'User-Agent': 'cortador-de-aulas/1.0',
    }
    req = Request(GROQ_CHAT_URL, data=json.dumps(body).encode('utf-8'),
                  headers=headers, method='POST')
    try:
        with urlopen(req, timeout=600, context=ssl.create_default_context()) as r:
            return json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        body_err = ''
        try:
            body_err = e.read().decode('utf-8', errors='replace')[:600]
        except Exception:
            pass
        sys.exit(f"ERRO Groq HTTP {e.code}: {body_err}")


def extract_groq_text(resp: dict) -> tuple[str, dict, str]:
    choice = (resp.get('choices') or [{}])[0]
    text = (choice.get('message') or {}).get('content', '')
    finish = choice.get('finish_reason', '?')
    usage_raw = resp.get('usage', {})
    usage = {
        'promptTokenCount': usage_raw.get('prompt_tokens'),
        'candidatesTokenCount': usage_raw.get('completion_tokens'),
        'totalTokenCount': usage_raw.get('total_tokens'),
    }
    return text, usage, finish


# ---------- JSON parsing ----------

def parse_llm_json(text: str) -> dict:
    """3 fallbacks: direto, strip fences, primeiro { ... ultimo }."""
    s = text.strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass

    fenced = s
    if fenced.startswith('```'):
        lines = fenced.split('\n')
        if lines[0].startswith('```'):
            lines = lines[1:]
        if lines and lines[-1].startswith('```'):
            lines = lines[:-1]
        fenced = '\n'.join(lines).strip()
        try:
            return json.loads(fenced)
        except json.JSONDecodeError:
            pass

    first = s.find('{')
    last = s.rfind('}')
    if first != -1 and last > first:
        try:
            return json.loads(s[first:last + 1])
        except json.JSONDecodeError:
            pass

    raise json.JSONDecodeError("nenhum fallback de parsing funcionou", s, 0)


# ---------- Validacao ----------

def validate_blocos(payload: dict, n_segments: int) -> tuple[bool, list[str]]:
    errors = []
    if 'blocos' not in payload or not isinstance(payload['blocos'], list):
        errors.append("payload nao tem 'blocos' como lista")
        return False, errors

    required = {'start_seg_idx', 'end_seg_idx', 'start_time', 'end_time',
                'duracao_s', 'categoria', 'titulo', 'slug', 'descricao',
                'motivo_pra_cortar', 'top_recommended'}
    for i, b in enumerate(payload['blocos']):
        miss = required - set(b.keys())
        if miss:
            errors.append(f"bloco {i}: campos faltando {miss}")
        if b.get('categoria') not in VALID_CATEGORIAS:
            errors.append(f"bloco {i}: categoria invalida '{b.get('categoria')}'")
        s, e = b.get('start_seg_idx'), b.get('end_seg_idx')
        if s is None or e is None or s > e:
            errors.append(f"bloco {i}: range invalido [{s},{e}]")
        if s is not None and s < 0:
            errors.append(f"bloco {i}: start_seg_idx negativo")
        if e is not None and e >= n_segments:
            errors.append(f"bloco {i}: end_seg_idx {e} >= total {n_segments}")
        dur = b.get('duracao_s', 0)
        if dur and dur < 15:
            errors.append(f"bloco {i}: duracao_s {dur} < 15s")
        if dur and dur > 480:
            errors.append(f"bloco {i}: duracao_s {dur} > 480s (8min)")

    blocos_sorted = sorted(payload['blocos'], key=lambda b: b.get('start_seg_idx', 0))
    for a, b in zip(blocos_sorted, blocos_sorted[1:]):
        if a.get('end_seg_idx', -1) >= b.get('start_seg_idx', 99999):
            errors.append(
                f"sobreposicao: {a.get('start_seg_idx')}-{a.get('end_seg_idx')} "
                f"sobrepoe {b.get('start_seg_idx')}-{b.get('end_seg_idx')}"
            )

    return not errors, errors


# ---------- Main ----------

def main() -> None:
    parser = argparse.ArgumentParser(description='Segmenta transcricao via LLM (Gemini/Groq)')
    parser.add_argument('--input', required=True, help='Caminho do .json da transcricao')
    parser.add_argument('--backend', choices=['gemini', 'groq'], default='gemini',
                        help='LLM backend (default: gemini)')
    parser.add_argument('--model',
                        help='Modelo (default gemini=gemini-2.0-flash-exp via list-models; '
                             'groq=llama-3.3-70b-versatile)')
    parser.add_argument('--speaker', default='instrutor',
                        help='Nome ou descricao do speaker (passado ao prompt como {{SPEAKER}})')
    parser.add_argument('--titulo-aula')
    parser.add_argument('--max-output-tokens', type=int, default=8192)
    parser.add_argument('--temperature', type=float, default=0.1)
    parser.add_argument('--dry-run', action='store_true',
                        help='Renderiza prompt e estima tokens, NAO chama API')
    parser.add_argument('--output-dir')
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        sys.exit(f"ERRO: input nao existe: {input_path}")

    api_key = load_key(args.backend)
    if not api_key and not args.dry_run:
        sys.exit(f"ERRO: {ENV_KEY_NAMES[args.backend]} nao setada. "
                 f"Coloca em env ou em {DOTENV_PATHS[args.backend][0]}. "
                 f"Use --dry-run pra ver tamanho do prompt sem chamar API.")

    trans = json.loads(input_path.read_text(encoding='utf-8'))
    segments = trans['segments']
    slug = trans.get('slug', input_path.stem)

    try:
        ix = input_path.resolve().parts.index('transcricoes')
        nicho = input_path.resolve().parts[ix + 1]
    except (ValueError, IndexError):
        nicho = 'sem-nicho'

    titulo = args.titulo_aula or slug.replace('-', ' ').title()
    duracao_s = trans.get('duration_total_s', segments[-1]['end'] if segments else 0)

    prompt_md = PROMPT_PATH.read_text(encoding='utf-8')
    system, user_tmpl = split_prompt(prompt_md)
    # Pre-processamento: agrupa segments em paragrafos de ~18s pra reduzir input
    # ~5x (500 segments -> ~100 paragrafos). Reduz thinking budget consumido.
    paragrafos = agrupar_em_paragrafos(segments, target_dur_s=18.0)
    transcript_block = build_transcript_block(paragrafos)
    user = render(user_tmpl, {
        'TITULO_AULA': titulo,
        'DURACAO_MIN': f"{duracao_s/60:.1f}",
        'DURACAO_S': f"{duracao_s:.0f}",
        'N_PALAVRAS': str(trans.get('n_words', '?')),
        'SPEAKER': args.speaker,
        'NICHO': nicho,
        'TRANSCRIPT': transcript_block,
    })

    # Heuristica corrigida: PT-BR tecnico ~2.6 chars/token (aprendido com o 413 do Groq)
    chars = len(system) + len(user)
    est_tokens = round(chars / 2.6)

    # Pick model
    model = args.model
    if args.backend == 'gemini':
        if api_key:
            chosen = pick_gemini_model(api_key, preferred=model)
        else:
            chosen = model or 'gemini-2.0-flash-exp'
        endpoint = f'{GEMINI_BASE}/models/{chosen}:generateContent'
    else:
        chosen = model or 'llama-3.3-70b-versatile'
        endpoint = GROQ_CHAT_URL

    print()
    print("=== Pre-call report ===")
    print(f"Input:        {input_path}")
    print(f"Aula:         {titulo}")
    print(f"Nicho:        {nicho}  |  Slug: {slug}")
    print(f"Duracao:      {duracao_s/60:.2f} min ({len(segments)} segments, "
          f"{trans.get('n_words','?')} palavras)")
    print(f"Backend:      {args.backend}")
    print(f"Modelo:       {chosen}{' (escolhido via list-models)' if args.backend == 'gemini' and api_key else ''}")
    print(f"Endpoint:     {endpoint}")
    print(f"System chars: {len(system):,}  |  User chars: {len(user):,}")
    print(f"Input tok est:{est_tokens:,}  (heuristico 2.6 chars/token PT-BR tecnico +-15%)")
    print(f"Max out tok:  {args.max_output_tokens}")
    print(f"Temperatura:  {args.temperature}")
    if args.backend == 'gemini':
        print(f"Safety:       BLOCK_NONE em todas as 4 categorias (preserva girias PT-BR)")
        print(f"Custo:        $0 (Gemini AI Studio free tier)")
    else:
        print(f"Custo:        $0 (Groq free tier; cuidado TPM=12000)")
    print()

    if args.dry_run:
        print("[dry-run] Nao chamando API. Sai aqui.")
        return

    t0 = datetime.now()
    used_lite_fallback = False

    def _try_gemini_with_thinking(thinking_budget: int) -> tuple[str, dict, str, str]:
        """Helper: tenta cada modelo da lista com o thinking_budget dado.
        Retorna (text, usage, finish, model_used). Sai (sys.exit) se todos falharem."""
        models_to_try = [chosen] + [m for m in GEMINI_FALLBACK_MODELS if m != chosen]
        last_err = None
        for attempt_model in models_to_try:
            print(f"[segmentar] chamando gemini ({attempt_model}, thinkingBudget={thinking_budget})...",
                  file=sys.stderr)
            try:
                resp = call_gemini(api_key, attempt_model, system, user,
                                   max_output_tokens=args.max_output_tokens,
                                   temperature=args.temperature,
                                   thinking_budget=thinking_budget)
                text, usage_, finish_ = extract_gemini_text(resp)
                return text, usage_, finish_, attempt_model
            except SystemExit as e:
                msg = str(e)
                if ('limit: 0' in msg or 'RESOURCE_EXHAUSTED' in msg or 'quota' in msg.lower()):
                    print(f"[segmentar] {attempt_model} sem quota — proximo fallback...", file=sys.stderr)
                    last_err = msg
                    continue
                raise
        sys.exit(f"ERRO: todos os modelos Gemini sem quota. Ultima err: {last_err}")

    if args.backend == 'gemini':
        # Tentativa 1: thinkingBudget=4096 (default robusto)
        text_out, usage, finish, chosen = _try_gemini_with_thinking(4096)
        # Detecta truncamento: finishReason MAX_TOKENS ou JSON invalido
        truncated = (finish == 'MAX_TOKENS')
        if not truncated:
            try:
                parse_llm_json(text_out)
            except json.JSONDecodeError:
                truncated = True
        if truncated:
            print(f"\n[segmentar] Truncamento detectado (finish={finish}). "
                  f"Retentando com thinkingBudget=2048...", file=sys.stderr)
            text_out, usage, finish, chosen = _try_gemini_with_thinking(2048)
            # Se ainda truncou: salva raw e exit clean (batch trata como erro)
            still_truncated = finish == 'MAX_TOKENS'
            if not still_truncated:
                try:
                    parse_llm_json(text_out)
                except json.JSONDecodeError:
                    still_truncated = True
            if still_truncated:
                raw_path = ROOT / 'cortes-sugeridos' / nicho / f"{slug}-blocos-RAW.txt"
                raw_path.parent.mkdir(parents=True, exist_ok=True)
                raw_path.write_text(text_out, encoding='utf-8')
                sys.exit(f"ERRO: truncou 2x (4096 + 2048 budgets). Raw em {raw_path}.")
        if chosen in LITE_MODELS_FLAG_REVIEW:
            used_lite_fallback = True
            print(f"\n!!! AVISO ALTO: aula processada com {chosen} (LITE sem thinking real). "
                  f"SUMARIO marcara como [REVISAR].\n", file=sys.stderr)
    else:
        print(f"[segmentar] chamando groq ({chosen})...", file=sys.stderr)
        resp = call_groq(api_key, chosen, system, user,
                         max_tokens=args.max_output_tokens,
                         temperature=args.temperature)
        text_out, usage, finish = extract_groq_text(resp)

    elapsed = (datetime.now() - t0).total_seconds()

    n_in = usage.get('promptTokenCount')
    n_out = usage.get('candidatesTokenCount')
    n_total = usage.get('totalTokenCount')
    print(f"\n[ok] {elapsed:.1f}s wall-clock | "
          f"input: {n_in} | output: {n_out} | total: {n_total} | finish: {finish}")

    try:
        parsed = parse_llm_json(text_out)
    except json.JSONDecodeError as e:
        raw_path = ROOT / 'cortes-sugeridos' / nicho / f"{slug}-blocos-RAW.txt"
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.write_text(text_out, encoding='utf-8')
        sys.exit(f"ERRO: JSON invalido apos 3 fallbacks. Raw em {raw_path}. err: {e}")

    ok, errors = validate_blocos(parsed, n_segments=len(segments))
    if not ok:
        print("\n=== ERROS DE VALIDACAO ===")
        for err in errors:
            print(f"  - {err}")

    payload_final = {
        'video_slug': slug,
        'nicho': nicho,
        'titulo_aula': titulo,
        'transcricao_path': str(input_path),
        'backend': args.backend,
        'modelo': chosen,
        'temperature': args.temperature,
        'gerado_em': datetime.now().isoformat(timespec='seconds'),
        'elapsed_s': round(elapsed, 1),
        'tokens': {
            'input': n_in, 'output': n_out, 'total': n_total,
        },
        'finish_reason': finish,
        'duracao_total_s': duracao_s,
        'used_lite_fallback': used_lite_fallback,
        'validacao': {'ok': ok, 'erros': errors},
        'blocos': parsed.get('blocos', []),
        'ignorados': parsed.get('ignorados', []),
    }

    outdir = Path(args.output_dir) if args.output_dir else ROOT / 'cortes-sugeridos' / nicho
    outdir.mkdir(parents=True, exist_ok=True)
    out_path = outdir / f"{slug}-blocos.json"
    out_path.write_text(
        json.dumps(payload_final, indent=2, ensure_ascii=False), encoding='utf-8'
    )

    blocos = payload_final['blocos']
    ignorados = payload_final['ignorados']
    print(f"\n=== {len(blocos)} blocos | {len(ignorados)} grupos ignorados ===")
    print(f"-> {out_path}")


if __name__ == '__main__':
    main()
