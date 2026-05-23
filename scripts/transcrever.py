"""
Wrapper fino sobre a watch-video skill (~/.claude/skills/watch-video) para
transcricao de aulas. Reusa:

- wv.extract_audio()    — converte video em audio mp3 16kHz/64kbps via ffmpeg
- wv.load_api_key()     — lê GROQ_API_KEY/OPENAI_API_KEY de env ou .env
- wv._build_multipart() — assembla multipart/form-data
- wv._segments_from_response() — converte verbose_json em [{start,end,text}]

Diferenca em relacao a wv.transcribe_video(): passamos language='pt' explicito
no form-data, pra melhorar robustez em vocabulario PT-BR e termos tecnicos.

Outputs: .json (segments + metadata) + .srt + .txt em transcricoes/[nicho]/.

Uso:
    python scripts/transcrever.py --input aulas-brutas/fundamentos/criando-do-zero.mp4
    python scripts/transcrever.py --input <path> --nicho fundamentos
    python scripts/transcrever.py --input <path> --output-dir transcricoes/<nicho>/
    python scripts/transcrever.py --input <path> --backend groq
"""
from __future__ import annotations

import argparse
import json
import re
import ssl
import sys
import tempfile
import urllib.error
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).parent.parent
SKILL_SCRIPTS = Path.home() / '.claude' / 'skills' / 'watch-video' / 'scripts'

if not (SKILL_SCRIPTS / 'whisper.py').exists():
    print(f"ERRO: watch-video skill nao encontrada em {SKILL_SCRIPTS}")
    print("Clona com: git clone https://github.com/Newuxtreme/watch-video-skill.git "
          "$HOME/.claude/skills/watch-video")
    sys.exit(1)

sys.path.insert(0, str(SKILL_SCRIPTS))
import whisper as wv  # noqa: E402  — modulo da skill


def transcribe_pt(video_path: str, audio_out: Path,
                  backend_pref: str | None = None) -> tuple[list[dict], str, dict]:
    """Transcreve um video forcando language='pt'. Reusa pecas da skill.
    Retorna (segments, backend_used, raw_response_dict)."""
    backend, api_key = wv.load_api_key(preferred=backend_pref)
    if not backend or not api_key:
        sys.exit(
            "Sem Whisper API key. Configura GROQ_API_KEY (preferido) ou "
            "OPENAI_API_KEY em ~/.config/watch/.env ou env."
        )

    print(f"[transcrever] extraindo audio para {backend}...", file=sys.stderr)
    audio_path = wv.extract_audio(video_path, audio_out)
    audio_kb = audio_path.stat().st_size / 1024
    # Groq/OpenAI Whisper limit: 25 MB. Skill default 64kbps gera ~480 kB/min,
    # entao aulas >50min estouram. Recomprime pra 32kbps (~240 kB/min) e tenta de novo.
    GROQ_LIMIT_KB = 25 * 1024
    if audio_kb > GROQ_LIMIT_KB - 256:  # margem 256 KB pra multipart overhead
        print(f"[transcrever] audio {audio_kb:.0f} kB > limit Groq 25 MB. "
              f"Recomprimindo com 32kbps mono...", file=sys.stderr)
        import subprocess as _sp
        small_path = audio_out.with_suffix('.32k.mp3')
        _sp.run([
            'ffmpeg', '-hide_banner', '-loglevel', 'error', '-y',
            '-i', str(audio_path),
            '-acodec', 'libmp3lame', '-ar', '16000', '-ac', '1', '-b:a', '32k',
            str(small_path)
        ], check=True)
        audio_path = small_path
        audio_kb = audio_path.stat().st_size / 1024
        print(f"[transcrever] audio recomprimido: {audio_kb:.0f} kB", file=sys.stderr)
    print(f"[transcrever] audio: {audio_kb:.0f} kB -> {backend} (lang=pt)...",
          file=sys.stderr)

    model = 'whisper-large-v3' if backend == 'groq' else 'whisper-1'
    endpoint = wv.GROQ_ENDPOINT if backend == 'groq' else wv.OPENAI_ENDPOINT

    fields = {
        'model': model,
        'response_format': 'verbose_json',
        'temperature': '0',
        'language': 'pt',  # diferenca crucial vs wv.transcribe_video()
    }
    body, boundary = wv._build_multipart(fields, audio_path)
    headers = {
        'Authorization': f'Bearer {api_key}',
        'Content-Type': f'multipart/form-data; boundary={boundary}',
        'User-Agent': 'cortador-de-aulas/1.0',
    }

    ctx = ssl.create_default_context()
    req = Request(endpoint, data=body, headers=headers, method='POST')
    try:
        with urlopen(req, timeout=600, context=ctx) as r:
            data = json.loads(r.read().decode('utf-8', errors='replace'))
    except urllib.error.HTTPError as e:
        err_body = ''
        try:
            err_body = e.read().decode('utf-8', errors='replace')[:500]
        except Exception:
            pass
        sys.exit(f"Whisper HTTP {e.code}: {err_body}")

    segments = wv._segments_from_response(data)
    if not segments:
        sys.exit("Whisper retornou zero segments")
    return segments, backend, data


def format_srt_timestamp(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def segments_to_srt(segments: list[dict]) -> str:
    out = []
    for i, seg in enumerate(segments, 1):
        out.append(str(i))
        out.append(
            f"{format_srt_timestamp(seg['start'])} --> "
            f"{format_srt_timestamp(seg['end'])}"
        )
        out.append(seg['text'].strip())
        out.append('')
    return '\n'.join(out)


def segments_to_txt(segments: list[dict]) -> str:
    return '\n'.join(seg['text'].strip() for seg in segments)


def count_words(segments: list[dict]) -> int:
    return sum(len(s['text'].split()) for s in segments)


# ---------- pos-processamento: correcoes de termos tecnicos ----------

def carregar_correcoes() -> dict:
    """Carrega scripts/correcoes.json. Schema: {termos: {key: value}, regex: [...]}."""
    p = Path(__file__).parent / 'correcoes.json'
    if not p.exists():
        return {'termos': {}, 'regex': []}
    return json.loads(p.read_text(encoding='utf-8'))


def aplicar_correcoes_texto(text: str, termos: dict, values_set: set,
                            counts: dict) -> str:
    """Duas passadas:
       1. Case-sensitive: substitui \\bkey\\b literal pelo value
       2. Case-insensitive fallback: pega \\bkey\\b (CI) que NAO seja ja um value
          valido (case-fold), substitui pelo value
       Atualiza counts[key]['cs'/'ci'] in-place.
    """
    # Passada 1: case-sensitive
    for key, value in termos.items():
        if key == value:
            continue
        pattern = re.compile(rf'\b{re.escape(key)}\b')
        new, n = pattern.subn(value, text)
        if n:
            counts.setdefault(key, {'value': value, 'cs': 0, 'ci': 0})
            counts[key]['cs'] += n
            text = new

    # Passada 2: case-insensitive fallback
    # So substitui se o match (case-folded) NAO for ja um valor desejado
    for key, value in termos.items():
        if key == value:
            continue
        pattern = re.compile(rf'\b{re.escape(key)}\b', re.IGNORECASE)
        matches = pattern.findall(text)
        if not matches:
            continue
        n_changes = 0
        def replacer(m):
            nonlocal n_changes
            matched = m.group(0)
            if matched.casefold() in values_set:
                return matched
            if matched == value:
                return matched
            n_changes += 1
            return value
        text = pattern.sub(replacer, text)
        if n_changes:
            counts.setdefault(key, {'value': value, 'cs': 0, 'ci': 0})
            counts[key]['ci'] += n_changes

    return text


def aplicar_correcoes_segments(segments: list[dict],
                               correcoes: dict) -> tuple[list[dict], dict]:
    """Aplica correcoes a cada segment.text. Retorna (segments_modificados, counts)."""
    termos = correcoes.get('termos', {})
    values_set = {v.casefold() for v in termos.values()}
    counts: dict[str, dict] = {}
    for seg in segments:
        seg['text'] = aplicar_correcoes_texto(seg['text'], termos, values_set, counts)
    return segments, counts


def imprime_resumo_correcoes(counts: dict) -> None:
    if not counts:
        print("[correcoes] nenhuma substituicao aplicada.")
        return
    total_cs = sum(c['cs'] for c in counts.values())
    total_ci = sum(c['ci'] for c in counts.values())
    print(f"\n=== Correcoes aplicadas: {total_cs + total_ci} substituicoes "
          f"({total_cs} case-sensitive + {total_ci} fallback CI) ===")
    # ordena por total desc
    for key in sorted(counts.keys(), key=lambda k: -(counts[k]['cs'] + counts[k]['ci'])):
        c = counts[key]
        total = c['cs'] + c['ci']
        if total == 0:
            continue
        breakdown = []
        if c['cs']: breakdown.append(f"{c['cs']} CS")
        if c['ci']: breakdown.append(f"{c['ci']} CI")
        print(f"  '{key}' -> '{c['value']}': {total}x  ({', '.join(breakdown)})")


def infer_nicho_from_path(video: Path) -> str | None:
    parts = video.resolve().parts
    try:
        ix = parts.index('aulas-brutas')
        return parts[ix + 1]
    except (ValueError, IndexError):
        return None


def main() -> None:
    parser = argparse.ArgumentParser(
        description='Transcreve um video via watch-video skill (Whisper API, lang=pt)'
    )
    parser.add_argument('--input', '--video', dest='input', required=True,
                        help='Caminho do video (.mp4)')
    parser.add_argument('--nicho', help='Slug do nicho (define transcricoes/<nicho>/)')
    parser.add_argument('--output-dir',
                        help='Pasta de saida explicita (override de --nicho)')
    parser.add_argument('--slug',
                        help='Slug para nomes de arquivo (default: nome do video sem ext)')
    parser.add_argument('--backend', choices=['groq', 'openai'], default='groq',
                        help='Backend Whisper (default: groq, mais rapido)')
    args = parser.parse_args()

    video = Path(args.input)
    if not video.exists():
        print(f"ERRO: video nao existe: {video}")
        sys.exit(1)

    slug_ = args.slug or video.stem
    if args.output_dir:
        outdir = Path(args.output_dir)
    elif args.nicho:
        outdir = ROOT / 'transcricoes' / args.nicho
    else:
        nicho = infer_nicho_from_path(video)
        if not nicho:
            print("ERRO: nao consigo inferir nicho do path. Passa --nicho ou --output-dir.")
            sys.exit(1)
        outdir = ROOT / 'transcricoes' / nicho
    outdir.mkdir(parents=True, exist_ok=True)

    print(f"video:    {video}")
    video_mb = video.stat().st_size / (1024 * 1024)
    print(f"tamanho:  {video_mb:.1f} MB")
    print(f"output:   {outdir}/{slug_}.{{json,srt,txt}}")
    print()

    t0 = datetime.now()
    with tempfile.TemporaryDirectory() as tmp:
        audio_out = Path(tmp) / 'audio.mp3'
        segments, backend, raw = transcribe_pt(
            str(video), audio_out, backend_pref=args.backend
        )
        audio_kb = audio_out.stat().st_size / 1024 if audio_out.exists() else 0
    elapsed = (datetime.now() - t0).total_seconds()

    duration_s = segments[-1]['end'] if segments else 0
    print(f"\n[ok] {len(segments)} segments | "
          f"{duration_s/60:.1f} min audio | {elapsed:.1f}s wall-clock | {backend}")

    # Pos-processamento: aplica correcoes de termos tecnicos
    correcoes = carregar_correcoes()
    segments, counts = aplicar_correcoes_segments(segments, correcoes)
    imprime_resumo_correcoes(counts)

    n_words = count_words(segments)

    payload = {
        'video_path': str(video),
        'slug': slug_,
        'transcribed_at': datetime.now().isoformat(timespec='seconds'),
        'backend': backend,
        'whisper_model': 'whisper-large-v3' if backend == 'groq' else 'whisper-1',
        'language': 'pt',
        'duration_total_s': duration_s,
        'n_segments': len(segments),
        'n_words': n_words,
        'audio_kb': round(audio_kb, 1),
        'elapsed_s': round(elapsed, 1),
        'correcoes_aplicadas': counts,
        'segments': segments,
    }

    json_path = outdir / f"{slug_}.json"
    srt_path = outdir / f"{slug_}.srt"
    txt_path = outdir / f"{slug_}.txt"

    json_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding='utf-8'
    )
    srt_path.write_text(segments_to_srt(segments), encoding='utf-8')
    txt_path.write_text(segments_to_txt(segments), encoding='utf-8')

    print(f"-> {json_path}")
    print(f"-> {srt_path}")
    print(f"-> {txt_path}")


if __name__ == '__main__':
    main()
