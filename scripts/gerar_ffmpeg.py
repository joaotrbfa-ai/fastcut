"""
Gera dois artefatos a partir do JSON de blocos validado:

1. cortes-sugeridos/[nicho]/[slug]-cortes.md  — versao humana legivel
2. cortes-sugeridos/[nicho]/[slug]-cortar.sh  — script ffmpeg pronto pra rodar

Inputs:
- cortes-sugeridos/[nicho]/[slug]-blocos.json (de segmentar.py, validado)
- aulas-brutas/[nicho]/[slug].mp4 (referenciado no .sh por path relativo)

Estrategia ffmpeg:
- `-ss <start>` ANTES do `-i` (fast input-seek). Pode comecar em keyframe anterior; aceito.
- `-t <duracao_s>` pra duracao explicita (mais robusto que `-to`).
- `-c copy` (sem reencode — rapido, preserva qualidade).
- `-avoid_negative_ts make_zero` pra zerar timestamps relativos no output.
- Aspect ratio original preservado (sem filter).

Uso:
    python scripts/gerar_ffmpeg.py --input cortes-sugeridos/fundamentos/criando-do-zero-blocos.json
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).parent.parent


def fmt_ts_hhmmss(seconds: float) -> str:
    """01:23:45 (com horas) ou 23:45 (so mm:ss se < 1h)."""
    s = int(round(seconds))
    h, r = divmod(s, 3600)
    m, ss = divmod(r, 60)
    if h:
        return f'{h:02d}:{m:02d}:{ss:02d}'
    return f'{m:02d}:{ss:02d}'


def fmt_ts_ffmpeg(seconds: float) -> str:
    """HH:MM:SS.mmm pra ffmpeg."""
    s = float(seconds)
    h = int(s // 3600)
    rem = s - h * 3600
    m = int(rem // 60)
    ss = rem - m * 60
    return f'{h:02d}:{m:02d}:{ss:06.3f}'


def fmt_dur(seconds: float) -> str:
    s = int(round(seconds))
    m, ss = divmod(s, 60)
    return f'{m}m{ss:02d}s'


def render_md(d: dict, video_relpath: str, sh_relpath: str) -> str:
    blocos = d['blocos']
    ignorados = d.get('ignorados', [])
    dur_total = d['duracao_total_s']
    dur_cortavel = sum(b['duracao_s'] for b in blocos)
    aproveit = (dur_cortavel / dur_total * 100) if dur_total else 0
    nicho = d['nicho']
    slug = d['video_slug']
    titulo = d.get('titulo_aula', slug)

    cats = Counter(b['categoria'] for b in blocos)
    cats_str = ' / '.join(f'{n} {cat}' for cat, n in cats.most_common())

    tops = [b for b in blocos if b.get('top_recommended')]

    L = []
    L.append(f'# Cortes — {titulo}')
    L.append('')
    L.append(f'- **Nicho:** `{nicho}`')
    L.append(f'- **Source:** `{video_relpath}`')
    L.append(f'- **Duração total:** {fmt_dur(dur_total)}')
    L.append(f'- **Duração cortável:** {fmt_dur(dur_cortavel)} '
             f'({aproveit:.1f}% de aproveitamento)')
    L.append(f'- **Cortes sugeridos:** {len(blocos)}')
    L.append(f'- **Backend:** {d.get("backend","?")} / `{d.get("modelo","?")}`')
    L.append(f'- **Gerado em:** {d.get("gerado_em","?")}')
    L.append('')
    L.append(f'**Distribuição:** {cats_str}')
    L.append('')

    if tops:
        L.append(f'## Top {len(tops)} recomendados')
        L.append('')
        for b in tops:
            idx = blocos.index(b) + 1
            ts = f'{fmt_ts_hhmmss(b["start_time"])}–{fmt_ts_hhmmss(b["end_time"])}'
            L.append(f'- **#{idx:02d} · `{b["categoria"]}` · {ts} '
                     f'({fmt_dur(b["duracao_s"])})** — {b["titulo"]}')
            L.append(f'  _{b["motivo_pra_cortar"]}_')
        L.append('')

    L.append('## Lista completa')
    L.append('')
    for i, b in enumerate(blocos, 1):
        ts = f'{fmt_ts_hhmmss(b["start_time"])} → {fmt_ts_hhmmss(b["end_time"])}'
        top_mark = ' ⭐' if b.get('top_recommended') else ''
        L.append(f'### #{i:02d} · `{b["categoria"]}` — {b["titulo"]}{top_mark}')
        L.append('')
        L.append(f'- **Timestamp:** {ts} ({fmt_dur(b["duracao_s"])})')
        L.append(f'- **Slug:** `{b["slug"]}`')
        L.append(f'- **Descrição:** {b["descricao"]}')
        L.append(f'- **Por que cortar:** {b["motivo_pra_cortar"]}')
        L.append('')

    if ignorados:
        L.append('## Trechos ignorados')
        L.append('')
        for ig in ignorados:
            r = ig.get('segment_idx_range', [])
            if len(r) == 2:
                L.append(f'- Segments {r[0]}–{r[1]}: _{ig.get("razao","?")}_')
            else:
                L.append(f'- Segments {r}: _{ig.get("razao","?")}_')
        L.append('')

    L.append('## Como gerar os cortes')
    L.append('')
    L.append('```bash')
    L.append(f'bash {sh_relpath}')
    L.append('```')
    L.append('')
    L.append(f'Output em `cortes-prontos/{nicho}/{slug}/` (criado pelo script).')
    L.append('')

    return '\n'.join(L)


def render_sh(d: dict, video_relpath: str, outdir_rel: str) -> str:
    blocos = d['blocos']
    nicho = d['nicho']
    slug = d['video_slug']
    titulo = d.get('titulo_aula', slug)

    L = []
    L.append('#!/bin/bash')
    L.append('set -e')
    L.append('')
    L.append(f'# Cortes da aula: {titulo}')
    L.append(f'# Nicho:          {nicho}')
    L.append(f'# Source:         {video_relpath}')
    L.append(f'# Total cortes:   {len(blocos)}')
    L.append(f'# Gerado em:      {d.get("gerado_em","?")}')
    L.append(f'# Backend:        {d.get("backend","?")} / {d.get("modelo","?")}')
    L.append('')
    L.append(f'SRC="{video_relpath}"')
    L.append(f'OUTDIR="{outdir_rel}"')
    L.append('mkdir -p "$OUTDIR"')
    L.append('')
    L.append(f'echo "Gerando {len(blocos)} cortes em $OUTDIR..."')
    L.append('')

    for i, b in enumerate(blocos, 1):
        start = fmt_ts_ffmpeg(b['start_time'])
        dur = b['duracao_s']
        cat = b['categoria']
        bslug = b['slug']
        out_name = f'{i:02d}-{cat}-{bslug}.mp4'
        titulo_corte = b['titulo'].replace('"', '\\"')

        L.append(f'# [{i}/{len(blocos)}] {cat} · {b["titulo"][:80]}')
        L.append(f'echo "[{i}/{len(blocos)}] Cortando: {titulo_corte}"')
        L.append('ffmpeg -hide_banner -loglevel warning -y \\')
        L.append(f'  -ss {start} \\')
        L.append('  -i "$SRC" \\')
        L.append(f'  -t {dur:.3f} \\')
        L.append('  -c copy \\')
        L.append('  -avoid_negative_ts make_zero \\')
        L.append(f'  "$OUTDIR/{out_name}"')
        L.append('')

    L.append(f'echo "✅ {len(blocos)} cortes gerados em $OUTDIR"')
    L.append('')

    return '\n'.join(L)


def main() -> None:
    parser = argparse.ArgumentParser(description='Gera .md humano + .sh ffmpeg a partir do JSON de blocos')
    parser.add_argument('--input', required=True, help='Path do *-blocos.json')
    args = parser.parse_args()

    blocos_path = Path(args.input)
    if not blocos_path.exists():
        raise SystemExit(f'ERRO: input nao existe: {blocos_path}')

    d = json.loads(blocos_path.read_text(encoding='utf-8'))

    if not d.get('validacao', {}).get('ok'):
        print(f'AVISO: validacao do JSON falhou: {d.get("validacao",{}).get("erros")}')

    # Filtra blocos invalidos (null em titulo/slug/descricao ou categoria fora do set).
    # LLM as vezes infiltra "ignorados" como bloco. Move pra lista de ignorados.
    VALID_CATS = {'intro','contexto','conceito','passo-a-passo','exemplo','demo',
                  'dica','alerta','cta','historia'}
    blocos_validos = []
    for b in d.get('blocos', []):
        if not b.get('titulo') or not b.get('slug') or not b.get('descricao'):
            print(f'AVISO: bloco invalido descartado (campo null) cat={b.get("categoria")} '
                  f'dur={b.get("duracao_s")}s')
            d.setdefault('ignorados', []).append({
                'segment_idx_range': [b.get('start_seg_idx'), b.get('end_seg_idx')],
                'razao': f'invalido-campos-null ({b.get("motivo_pra_cortar","?")})',
            })
            continue
        if b.get('categoria') not in VALID_CATS:
            print(f'AVISO: bloco com categoria invalida descartado: {b.get("categoria")}')
            d.setdefault('ignorados', []).append({
                'segment_idx_range': [b.get('start_seg_idx'), b.get('end_seg_idx')],
                'razao': f'categoria-invalida-{b.get("categoria")}',
            })
            continue
        blocos_validos.append(b)
    d['blocos'] = blocos_validos

    nicho = d['nicho']
    slug = d['video_slug']

    video_rel = f'aulas-brutas/{nicho}/{slug}.mp4'
    video_abs = ROOT / video_rel
    if not video_abs.exists():
        print(f'AVISO: source nao existe em {video_abs} — .sh vai usar este path assumindo.')

    outdir_rel = f'cortes-prontos/{nicho}/{slug}'
    md_path = ROOT / 'cortes-sugeridos' / nicho / f'{slug}-cortes.md'
    sh_path = ROOT / 'cortes-sugeridos' / nicho / f'{slug}-cortar.sh'
    md_path.parent.mkdir(parents=True, exist_ok=True)

    sh_rel = sh_path.relative_to(ROOT).as_posix()
    md = render_md(d, video_rel, sh_rel)
    sh = render_sh(d, video_rel, outdir_rel)

    md_path.write_text(md, encoding='utf-8', newline='\n')
    sh_path.write_text(sh, encoding='utf-8', newline='\n')

    print(f'-> {md_path.relative_to(ROOT).as_posix()}')
    print(f'-> {sh_path.relative_to(ROOT).as_posix()}')
    print(f'{len(d["blocos"])} blocos | {len(d.get("ignorados",[]))} ignorados | '
          f'{sum(1 for b in d["blocos"] if b.get("top_recommended"))} tops')


if __name__ == '__main__':
    main()
