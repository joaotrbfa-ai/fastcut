"""
Orquestrador do batch: processa todas as aulas pendentes do estado.json.

Aplica 5 regras criticas:

  1. THROTTLE: sleep configuravel antes de cada chamada de segmentacao
     (Gemini free tier limita ~10 RPM). Default 7s.

  2. ORDEM: aulas processadas por duracao CRESCENTE (curtas primeiro,
     pra detectar quebra cedo em vez de queimar 1h numa aula longa).

  3. CIRCUIT BREAKER: se N (default 3) aulas consecutivas falharem na
     MESMA fase, para o batch e reporta padrao.

  4. FALHA NAO-FATAL: erro em uma aula marca status=erro e continua.

  5. PROGRESSO VISIVEL: print conciso por aula, resumo parcial a cada 5.

Modo --plan: apenas imprime ordem e estimativas, nao dispara nada.
Sem flag: roda batch completo.

Uso:
    python scripts/batch.py --plan
    python scripts/batch.py                   # roda tudo
    python scripts/batch.py --only download   # so baixar
    python scripts/batch.py --throttle-s 7    # ajustar throttle Gemini
    python scripts/batch.py --max-falhas 3    # circuit breaker
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import estado as st  # noqa: E402

ROOT = Path(__file__).parent.parent
PY = sys.executable

ETAPAS_ORDEM = ['download', 'transcrever', 'segmentar', 'gerar_ffmpeg']


# ---------------- helpers ----------------

def fmt_dur(s: float) -> str:
    s = int(round(s))
    h, rem = divmod(s, 3600)
    m, ss = divmod(rem, 60)
    if h:
        return f'{h}h{m:02d}m'
    return f'{m}m{ss:02d}s'


def fmt_size(b: int) -> str:
    mb = b / (1024 * 1024)
    if mb >= 1024:
        return f'{mb/1024:.2f} GB'
    return f'{mb:.0f} MB'


def aulas_pendentes(estado: dict) -> list[dict]:
    out = []
    for a in estado['aulas']:
        if not a.get('processar'):
            continue
        if any(a['etapas'].get(e, {}).get('status') != 'concluida' for e in ETAPAS_ORDEM):
            out.append(a)
    return out


def primeira_pendente(aula: dict) -> str | None:
    for e in ETAPAS_ORDEM:
        if aula['etapas'].get(e, {}).get('status') != 'concluida':
            return e
    return None


# ---------------- runners (subprocess) ----------------

def run_step(cmd: list[str], label: str) -> tuple[bool, str]:
    """Roda um script. Retorna (ok, msg). Captura stdout+stderr; em sucesso retorna
    apenas a ultima linha do stdout; em erro retorna ultimas ~600 chars de stderr.

    Forca PYTHONUTF8=1 no subprocess pra que prints com unicode (✓, —, etc) nao
    crashem em cp1252 — Windows herda code page legacy no stdout do subprocess.
    """
    import os as _os
    env = dict(_os.environ)
    env['PYTHONUTF8'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    try:
        r = subprocess.run(
            cmd,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=1800,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return False, f'{label}: timeout >30min'
    except Exception as e:
        return False, f'{label}: exception {e}'
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or '').strip()[-600:]
        return False, f'{label}: exit {r.returncode} | {tail}'
    # Sucesso: retorna ultima linha util do stdout
    last = next((ln for ln in reversed((r.stdout or '').splitlines()) if ln.strip()), '')
    return True, last[:200]


def step_download(aula: dict) -> tuple[bool, str, dict]:
    out = f'aulas-brutas/{aula["nicho_slug"]}/{aula["slug"]}.mp4'
    abs_out = ROOT / out
    if abs_out.exists() and abs_out.stat().st_size > 0:
        return True, 'ja existe local', {'caminho': out, 'tamanho_bytes': abs_out.stat().st_size}
    cmd = [PY, 'scripts/download_drive.py', '--file-id', aula['id_drive'], '--output', out]
    ok, msg = run_step(cmd, 'download')
    if not ok:
        return ok, msg, {}
    sz = abs_out.stat().st_size if abs_out.exists() else 0
    return True, msg, {'caminho': out, 'tamanho_bytes': sz}


def step_transcrever(aula: dict) -> tuple[bool, str, dict]:
    video = f'aulas-brutas/{aula["nicho_slug"]}/{aula["slug"]}.mp4'
    out_json = ROOT / 'transcricoes' / aula['nicho_slug'] / f'{aula["slug"]}.json'
    if out_json.exists() and out_json.stat().st_size > 1000:
        return True, 'ja existe local', {
            'caminho_json': str(out_json.relative_to(ROOT).as_posix()),
            'caminho_srt': str(out_json.with_suffix('.srt').relative_to(ROOT).as_posix()),
            'caminho_txt': str(out_json.with_suffix('.txt').relative_to(ROOT).as_posix()),
        }
    cmd = [PY, 'scripts/transcrever.py', '--input', video, '--nicho', aula['nicho_slug'],
           '--slug', aula['slug']]
    ok, msg = run_step(cmd, 'transcrever')
    if not ok:
        return ok, msg, {}
    return True, msg, {
        'caminho_json': str(out_json.relative_to(ROOT).as_posix()),
        'caminho_srt': str(out_json.with_suffix('.srt').relative_to(ROOT).as_posix()),
        'caminho_txt': str(out_json.with_suffix('.txt').relative_to(ROOT).as_posix()),
    }


def step_segmentar(aula: dict, throttle_s: float) -> tuple[bool, str, dict]:
    trans = f'transcricoes/{aula["nicho_slug"]}/{aula["slug"]}.json'
    out_blocos = ROOT / 'cortes-sugeridos' / aula['nicho_slug'] / f'{aula["slug"]}-blocos.json'
    if out_blocos.exists() and out_blocos.stat().st_size > 100:
        return True, 'ja existe local', {
            'caminho': str(out_blocos.relative_to(ROOT).as_posix()),
        }
    if throttle_s > 0:
        print(f'      [throttle Gemini] sleep {throttle_s:.0f}s...', flush=True)
        time.sleep(throttle_s)
    cmd = [PY, 'scripts/segmentar.py', '--input', trans,
           '--max-output-tokens', '32768']
    ok, msg = run_step(cmd, 'segmentar')
    if not ok:
        return ok, msg, {}
    return True, msg, {'caminho': str(out_blocos.relative_to(ROOT).as_posix())}


def step_gerar_ffmpeg(aula: dict) -> tuple[bool, str, dict]:
    blocos = f'cortes-sugeridos/{aula["nicho_slug"]}/{aula["slug"]}-blocos.json'
    out_md = ROOT / 'cortes-sugeridos' / aula['nicho_slug'] / f'{aula["slug"]}-cortes.md'
    out_sh = ROOT / 'cortes-sugeridos' / aula['nicho_slug'] / f'{aula["slug"]}-cortar.sh'
    cmd = [PY, 'scripts/gerar_ffmpeg.py', '--input', blocos]
    ok, msg = run_step(cmd, 'gerar_ffmpeg')
    if not ok:
        return ok, msg, {}
    # Conta cortes pelo blocos.json (rapido)
    import json as _j
    n = 0
    try:
        d = _j.loads((ROOT / blocos).read_text(encoding='utf-8'))
        n = len(d.get('blocos', []))
    except Exception:
        pass
    return True, msg, {
        'caminho_md': str(out_md.relative_to(ROOT).as_posix()),
        'caminho_sh': str(out_sh.relative_to(ROOT).as_posix()),
        'n_cortes': n,
    }


# ---------------- plano (--plan) ----------------

def imprime_plano(pendentes: list[dict], throttle_s: float) -> None:
    total_dur_s = sum(a['duracao_s'] for a in pendentes)
    total_bytes_pendente = sum(
        a['tamanho_bytes'] for a in pendentes
        if a['etapas'].get('download', {}).get('status') != 'concluida'
    )

    print()
    print('=' * 72)
    print(f'PLANO DE BATCH — {len(pendentes)} aula(s) pendente(s)')
    print('=' * 72)
    print()
    print('Ordem (duracao crescente — curtas primeiro):')
    print()
    print(f'  {"#":>3}  {"nicho":<32} {"slug":<48} {"dur":>9}  {"tam":>9}')
    print(f'  {"-"*3}  {"-"*32} {"-"*48} {"-"*9}  {"-"*9}')
    for i, a in enumerate(pendentes, 1):
        nicho = a['nicho_slug'][:32]
        slug = a['slug'][:48]
        dur = fmt_dur(a['duracao_s'])
        tam = fmt_size(a['tamanho_bytes'])
        # Indicar etapa atual pra aulas parcialmente processadas
        prox = primeira_pendente(a) or 'completa'
        if any(a['etapas'].get(e, {}).get('status') == 'concluida' for e in ETAPAS_ORDEM):
            slug += f'  [retomar:{prox}]'
        print(f'  {i:>3}  {nicho:<32} {slug:<48} {dur:>9}  {tam:>9}')

    print()
    print('Estimativa de tempo:')
    # heuristicas baseadas na cobaia (criando-do-zero 18.7 min):
    #   download: ~30 MB/s  -> total_bytes / 30 MB/s
    #   transcricao: ~99x realtime (audio_s / 99)
    #   segmentacao: ~30s/aula + throttle
    #   gerar ffmpeg: ~1s/aula
    download_s = total_bytes_pendente / (30 * 1024 * 1024)
    transcr_s = total_dur_s / 99.0
    seg_s = len(pendentes) * 30 + max(0, len(pendentes) - 1) * throttle_s
    ffmpeg_s = len(pendentes) * 1.0
    total_s = download_s + transcr_s + seg_s + ffmpeg_s
    print(f'  download:        ~{fmt_dur(download_s)}  '
          f'({fmt_size(total_bytes_pendente)} @ ~30 MB/s)')
    print(f'  transcricao:     ~{fmt_dur(transcr_s)}  '
          f'({fmt_dur(total_dur_s)} audio @ 99x realtime via Groq)')
    print(f'  segmentacao:     ~{fmt_dur(seg_s)}  '
          f'({len(pendentes)} chamadas Gemini + throttle {throttle_s:.0f}s entre cada)')
    print(f'  gerar ffmpeg:    ~{fmt_dur(ffmpeg_s)}  '
          f'({len(pendentes)} renderizacoes locais)')
    print(f'  ---')
    eta = datetime.now() + timedelta(seconds=total_s)
    print(f'  TOTAL estimado:  ~{fmt_dur(total_s)}  '
          f'(termino previsto: {eta.strftime("%H:%M:%S")})')
    print()
    print('Espaco em disco necessario:')
    print(f'  videos brutos:   {fmt_size(total_bytes_pendente)} (downloads novos)')
    print(f'  transcricoes:    ~{len(pendentes)*2} MB (JSON+SRT+TXT, ~2MB/aula)')
    print(f'  cortes-sugeridos: <1 MB total (.md + .sh)')
    print()
    print('Modo dry-run. Pra disparar de fato:')
    print('  python scripts/batch.py')
    print()


# ---------------- batch real ----------------

def processa_aula(estado: dict, aula: dict, idx: int, total: int,
                  only: str | None, throttle_s: float) -> tuple[bool, str | None]:
    """Roda as 4 etapas idempotentemente. Retorna (ok, etapa_falhada or None)."""
    label = f'[{idx}/{total}] {aula["nicho_slug"]}/{aula["slug"]}'
    t0 = time.time()
    print(f'\n=== {label}  ({fmt_dur(aula["duracao_s"])} de aula, '
          f'{fmt_size(aula["tamanho_bytes"])}) ===', flush=True)

    runners = {
        'download': step_download,
        'transcrever': step_transcrever,
        'segmentar': lambda a: step_segmentar(a, throttle_s),
        'gerar_ffmpeg': step_gerar_ffmpeg,
    }

    for etapa in ETAPAS_ORDEM:
        if only and etapa != only:
            continue
        cur = aula['etapas'].get(etapa, {}).get('status')
        if cur == 'concluida':
            print(f'  -> {etapa:<14}: ja concluida (skip)', flush=True)
            continue
        t_etapa = time.time()
        print(f'  -> {etapa:<14}: rodando...', flush=True)
        ok, msg, extra = runners[etapa](aula)
        dt = time.time() - t_etapa
        if not ok:
            st.marca_etapa(estado, aula['nicho_slug'], aula['slug'], etapa,
                           'falhou', erro=msg, elapsed_s=round(dt, 1))
            aula.setdefault('erros', []).append({
                'etapa': etapa, 'msg': msg, 'ts': datetime.now().isoformat(timespec='seconds'),
            })
            st.salvar(estado)
            print(f'     X FALHOU em {dt:.1f}s — {msg}', flush=True)
            st.log_event(f'FALHA {label} {etapa}: {msg}')
            return False, etapa
        st.marca_etapa(estado, aula['nicho_slug'], aula['slug'], etapa,
                       'concluida', elapsed_s=round(dt, 1), **extra)
        st.salvar(estado)
        print(f'     OK em {fmt_dur(dt)} — {msg}', flush=True)

    total_dt = time.time() - t0
    print(f'  >> AULA OK em {fmt_dur(total_dt)}', flush=True)
    st.log_event(f'OK {label} em {fmt_dur(total_dt)}')
    return True, None


def imprime_resumo_parcial(processadas: list[dict], falhadas: list[dict],
                            t_inicio: float, total: int) -> None:
    n = len(processadas) + len(falhadas)
    if n == 0:
        return
    elapsed = time.time() - t_inicio
    media = elapsed / n
    restantes = total - n
    eta_s = restantes * media
    print(f'\n--- Resumo parcial: {n}/{total} | OK {len(processadas)} | '
          f'falhas {len(falhadas)} | media {fmt_dur(media)}/aula | '
          f'ETA ~{fmt_dur(eta_s)} ---', flush=True)


def imprime_resumo_final(processadas: list[dict], falhadas: list[dict],
                         t_inicio: float, parou_circuit_breaker: bool,
                         etapa_circuit_breaker: str | None) -> None:
    elapsed = time.time() - t_inicio
    # ANSI verde/vermelho — Win Terminal renderiza
    GREEN = '\033[92m'
    RED = '\033[91m'
    YEL = '\033[93m'
    RESET = '\033[0m'
    BOLD = '\033[1m'

    print()
    print(f'{BOLD}{"=" * 72}{RESET}')
    cor = RED if (falhadas or parou_circuit_breaker) else GREEN
    print(f'{cor}{BOLD}BATCH ENCERRADO{RESET}')
    print(f'{BOLD}{"=" * 72}{RESET}')
    print(f'  Tempo total:       {fmt_dur(elapsed)}')
    print(f'  Aulas processadas: {GREEN}{len(processadas)} OK{RESET}')
    print(f'  Aulas falhadas:    {RED if falhadas else ""}{len(falhadas)}{RESET}')
    if parou_circuit_breaker:
        print(f'  {YEL}>> PARADO por circuit breaker na fase: {etapa_circuit_breaker}{RESET}')
    if falhadas:
        print()
        print(f'  {RED}Falhas (retry manual):{RESET}')
        for a, etapa in falhadas:
            print(f'    - {a["nicho_slug"]}/{a["slug"]}  ::  {etapa}')
    print()


# ---------------- SUMARIO.md (Fase 5) ----------------

def fmt_ts_hhmmss(seconds: float) -> str:
    s = int(round(seconds))
    h, r = divmod(s, 3600)
    m, ss = divmod(r, 60)
    if h:
        return f'{h:02d}:{m:02d}:{ss:02d}'
    return f'{m:02d}:{ss:02d}'


def cap_pra_duracao(dur_s: float) -> tuple[int, int, str]:
    """Retorna (lo, hi, label) de blocos esperados pra essa duracao."""
    if dur_s < 8*60: return (3, 5, '<8min')
    if dur_s < 15*60: return (4, 7, '8-15min')
    if dur_s < 30*60: return (5, 9, '15-30min')
    if dur_s < 60*60: return (6, 14, '30-60min')
    return (8, 16, '>60min')


def avaliar_qualidade(d: dict) -> tuple[list[str], bool]:
    """Retorna (motivos_revisar, precisa_revisar). Motivos do user:
      - used_lite_fallback=True
      - blocos > cap_hi + 2
      - aproveitamento > 75%
    """
    motivos = []
    if d.get('used_lite_fallback'):
        motivos.append('processada com modelo LITE (sem thinking)')
    blocos = d.get('blocos', [])
    n = len(blocos)
    dur = d.get('duracao_total_s', 0)
    if dur:
        lo, hi, label = cap_pra_duracao(dur)
        if n > hi + 2:
            motivos.append(f'EXCEDE-CAP+2: {n} blocos > {hi}+2 (faixa {label})')
        cortavel = sum(b['duracao_s'] for b in blocos)
        ap = cortavel / dur * 100
        if ap > 75:
            motivos.append(f'aproveitamento {ap:.0f}% > 75% (suspeita super-seg)')
    return motivos, len(motivos) > 0


def gerar_sumario(estado: dict, elapsed_s: float) -> Path:
    """Le todos os *-blocos.json validos e agrega num SUMARIO.md global."""
    aulas_processadas: list[dict] = []  # cada item: dict do estado + blocos carregados
    aulas_falhadas: list[dict] = []
    aulas_revisar: list[dict] = []  # cada: {aula, motivos}

    for a in estado['aulas']:
        if not a.get('processar'):
            continue
        seg = a['etapas'].get('segmentar', {})
        if seg.get('status') == 'concluida':
            blocos_path = ROOT / seg.get('caminho', '')
            if blocos_path.exists():
                try:
                    d = json.loads(blocos_path.read_text(encoding='utf-8'))
                    a_meta = dict(a)
                    a_meta['_blocos'] = d
                    aulas_processadas.append(a_meta)
                    motivos, precisa = avaliar_qualidade(d)
                    if precisa:
                        aulas_revisar.append({'aula': a, 'motivos': motivos})
                except Exception:
                    pass
        for etapa in ETAPAS_ORDEM:
            if a['etapas'].get(etapa, {}).get('status') == 'falhou':
                aulas_falhadas.append({
                    'aula': a, 'etapa': etapa,
                    'erro': a['etapas'][etapa].get('erro', '?'),
                })

    # Metricas globais
    dur_total = sum(a['_blocos']['duracao_total_s'] for a in aulas_processadas
                    if 'duracao_total_s' in a['_blocos'])
    n_blocos_total = sum(len(a['_blocos'].get('blocos', [])) for a in aulas_processadas)
    dur_cortavel = sum(sum(b['duracao_s'] for b in a['_blocos'].get('blocos', []))
                       for a in aulas_processadas)
    aprov = (dur_cortavel / dur_total * 100) if dur_total else 0

    # Distribuicao por categoria (agregado)
    cats: Counter = Counter()
    for a in aulas_processadas:
        for b in a['_blocos'].get('blocos', []):
            cats[b['categoria']] += 1

    # Top 10 cortes (globais): top_recommended:true, ordenar por duracao desc
    # como proxy de "valor" — corte sustentado pesa mais que dica curta. Mas
    # vamos preferir variedade: pega 1 top por aula primeiro, depois preenche.
    tops_por_aula = []
    for a in aulas_processadas:
        for b in a['_blocos'].get('blocos', []):
            if b.get('top_recommended'):
                tops_por_aula.append({
                    'nicho': a['nicho_slug'], 'aula_slug': a['slug'],
                    'aula_titulo': a['_blocos'].get('titulo_aula', a['slug']),
                    'bloco': b,
                })
    # Ordena por duracao decrescente
    tops_por_aula.sort(key=lambda t: -t['bloco']['duracao_s'])
    top_10 = tops_por_aula[:10]

    L = []
    L.append('# SUMARIO — Batch de Cortes')
    L.append('')
    L.append(f'- **Gerado em:** {datetime.now().isoformat(timespec="seconds")}')
    L.append(f'- **Tempo de batch:** {fmt_dur(elapsed_s)}')
    L.append(f'- **Aulas processadas com sucesso:** {len(aulas_processadas)}')
    L.append(f'- **Aulas com falha:** {len(aulas_falhadas)}')
    L.append(f'- **Aulas com [REVISAR]:** {len(aulas_revisar)}')
    L.append('')
    L.append('## Metricas globais')
    L.append('')
    L.append(f'- **Duracao total das aulas:** {fmt_dur(dur_total)} ({dur_total/60:.0f} min)')
    L.append(f'- **Duracao total cortavel:** {fmt_dur(dur_cortavel)} ({dur_cortavel/60:.0f} min)')
    L.append(f'- **Taxa de aproveitamento global:** {aprov:.1f}%')
    L.append(f'- **Cortes totais sugeridos:** {n_blocos_total}')
    if aulas_processadas:
        L.append(f'- **Media de cortes por aula:** {n_blocos_total / len(aulas_processadas):.1f}')
    L.append('')

    if cats:
        L.append('## Distribuicao por categoria (agregada)')
        L.append('')
        L.append('| Categoria | Cortes | % |')
        L.append('|---|---:|---:|')
        for cat, n in cats.most_common():
            pct = n / n_blocos_total * 100 if n_blocos_total else 0
            L.append(f'| `{cat}` | {n} | {pct:.1f}% |')
        L.append('')

    if top_10:
        L.append('## Top 10 cortes recomendados (cross-aula)')
        L.append('')
        for i, t in enumerate(top_10, 1):
            b = t['bloco']
            ts = f'{fmt_ts_hhmmss(b["start_time"])}-{fmt_ts_hhmmss(b["end_time"])}'
            L.append(f'{i}. **`{b["categoria"]}` · {fmt_dur(b["duracao_s"])} · {ts}** — '
                     f'{b["titulo"]}')
            L.append(f'   _{t["nicho"]}/{t["aula_slug"]}_')
            L.append(f'   {b["motivo_pra_cortar"]}')
            L.append('')

    L.append('## Aulas processadas')
    L.append('')
    L.append('| Aula | Nicho | Duracao | Blocos | Cortavel | % | Cap faixa | Dentro cap? | Modelo | Revisar? |')
    L.append('|---|---|---:|---:|---:|---:|---|:---:|---|:---:|')
    revisar_set = {(r['aula']['nicho_slug'], r['aula']['slug']) for r in aulas_revisar}
    for a in sorted(aulas_processadas, key=lambda x: x['nicho_slug']):
        d = a['_blocos']
        dur = d.get('duracao_total_s', 0)
        blocos = d.get('blocos', [])
        cortavel = sum(b['duracao_s'] for b in blocos)
        ap = (cortavel / dur * 100) if dur else 0
        n_b = len(blocos)
        lo, hi, faixa_label = cap_pra_duracao(dur)
        dentro = 'OK' if lo <= n_b <= hi else ('+' if n_b > hi else '-')
        modelo = d.get('modelo', '?')
        revisar = 'SIM' if (a['nicho_slug'], a['slug']) in revisar_set else 'nao'
        L.append(f'| {a["slug"]} | `{a["nicho_slug"]}` | {fmt_dur(dur)} | {n_b} | '
                 f'{fmt_dur(cortavel)} | {ap:.0f}% | {lo}-{hi} ({faixa_label}) | '
                 f'{dentro} | `{modelo}` | {revisar} |')
    L.append('')

    if aulas_falhadas:
        L.append('## Aulas com falha (retry manual)')
        L.append('')
        for f in aulas_falhadas:
            a = f['aula']
            L.append(f'- **{a["nicho_slug"]}/{a["slug"]}** ({f["etapa"]}): '
                     f'`{str(f["erro"])[:200]}`')
        L.append('')

    # Notas curadas pras 3 aulas residuais (diagnostico 2026-05-14)
    NOTAS_CURADAS = {
        ('aula-barbearia', 'sistema-criado-ajustes-erros-e-novas-funcoes'): (
            '[REVISAR — sobre-descarte residual do modelo gemini-2.5-flash] '
            'Fundir ou descartar ~30-40%; processo de digitacao repetitivo. '
            'Reprocessar com gemini-3-flash-preview apos RPD reset '
            '(ver batch/reprocessar-quando-gemini3-resetar.md).'
        ),
        ('aula-deliverymercado', 'aula-deliverymercado'): (
            '[REVISAR — sobre-descarte residual do modelo gemini-2.5-flash] '
            'Descarte conservador; aproveitamento alto. Reprocessar com '
            'gemini-3-flash-preview apos RPD reset.'
        ),
        ('aula-e-commerce', 'aula-ecommerce'): (
            '[REVISAR — sobre-descarte residual do modelo gemini-2.5-flash] '
            'Menos grave; 1-2 cortes a fundir. Reprocessar com '
            'gemini-3-flash-preview apos RPD reset.'
        ),
    }

    if aulas_revisar:
        L.append('## Aulas com [REVISAR] — qualidade duvidosa')
        L.append('')
        L.append('Auto-deteccao: used_lite_fallback, blocos > cap+2, ou aproveitamento > 75%.')
        L.append('')
        for r in aulas_revisar:
            a = r['aula']
            L.append(f'- **{a["nicho_slug"]}/{a["slug"]}**')
            for m in r['motivos']:
                L.append(f'  - {m}')
            nota = NOTAS_CURADAS.get((a['nicho_slug'], a['slug']))
            if nota:
                L.append(f'  - **Nota curada:** {nota}')
        L.append('')

    L.append('## Como rodar todos os cortes')
    L.append('')
    L.append('```bash')
    for a in sorted(aulas_processadas, key=lambda x: x['nicho_slug']):
        L.append(f'bash cortes-sugeridos/{a["nicho_slug"]}/{a["slug"]}-cortar.sh')
    L.append('```')
    L.append('')

    out = ROOT / 'batch' / 'SUMARIO.md'
    out.parent.mkdir(exist_ok=True)
    out.write_text('\n'.join(L), encoding='utf-8', newline='\n')
    return out


def beep_fim(falhou: bool) -> None:
    """3 beeps no Windows pra notificacao audivel. Silently no-op em outras plataformas."""
    try:
        import winsound
        freq = 440 if falhou else 880
        for _ in range(3):
            winsound.Beep(freq, 200)
            time.sleep(0.05)
    except Exception:
        # tentar bell ascii
        sys.stdout.write('\a\a\a')
        sys.stdout.flush()


# ---------------- main ----------------

def main() -> None:
    parser = argparse.ArgumentParser(description='Batch das aulas pendentes')
    parser.add_argument('--plan', action='store_true',
                        help='Mostra plano sem disparar nada')
    parser.add_argument('--only', choices=ETAPAS_ORDEM,
                        help='Roda apenas uma etapa especifica em todas as aulas')
    parser.add_argument('--throttle-s', type=float, default=7.0,
                        help='Sleep antes de cada segmentacao (Gemini ~10 RPM). Default 7s.')
    parser.add_argument('--max-falhas', type=int, default=3,
                        help='Circuit breaker: N falhas consecutivas mesma fase paralisam batch.')
    parser.add_argument('--max-aulas', type=int,
                        help='Limita a N aulas (debug)')
    args = parser.parse_args()

    estado = st.carregar()
    pendentes = aulas_pendentes(estado)
    pendentes.sort(key=lambda a: a['duracao_s'])
    if args.max_aulas:
        pendentes = pendentes[:args.max_aulas]

    if not pendentes:
        print('Nada pendente. Batch ja completo.')
        return

    if args.plan:
        imprime_plano(pendentes, args.throttle_s)
        return

    # ---- BATCH REAL ----
    total = len(pendentes)
    t_inicio = time.time()
    processadas: list[dict] = []
    falhadas: list[tuple[dict, str]] = []
    falhas_consec: dict[str, int] = {e: 0 for e in ETAPAS_ORDEM}
    parou_cb = False
    etapa_cb = None

    print(f'\nDisparando batch: {total} aula(s), throttle {args.throttle_s:.0f}s, '
          f'max_falhas={args.max_falhas}\n', flush=True)
    st.log_event(f'BATCH START: {total} aulas')

    for i, aula in enumerate(pendentes, 1):
        ok, etapa_falha = processa_aula(estado, aula, i, total, args.only, args.throttle_s)
        if ok:
            processadas.append(aula)
            for e in ETAPAS_ORDEM:
                falhas_consec[e] = 0
        else:
            falhadas.append((aula, etapa_falha))
            falhas_consec[etapa_falha] += 1
            # zera contadores de outras fases (3 consecutivas tem que ser na MESMA fase)
            for e in ETAPAS_ORDEM:
                if e != etapa_falha:
                    falhas_consec[e] = 0
            if falhas_consec[etapa_falha] >= args.max_falhas:
                parou_cb = True
                etapa_cb = etapa_falha
                print(f'\n!! CIRCUIT BREAKER: {args.max_falhas} falhas consecutivas em '
                      f'{etapa_falha}. Parando batch.', flush=True)
                st.log_event(f'CIRCUIT BREAKER {etapa_falha}')
                break

        if i % 5 == 0 and i < total:
            imprime_resumo_parcial(processadas, falhadas, t_inicio, total)

    elapsed_total = time.time() - t_inicio
    imprime_resumo_final(processadas, falhadas, t_inicio, parou_cb, etapa_cb)
    st.log_event(f'BATCH END: ok={len(processadas)} fail={len(falhadas)} '
                 f'parou_cb={parou_cb}')

    # Fase 5 — sumario agregado
    print('Gerando SUMARIO.md...')
    estado_atual = st.carregar()
    sumario_path = gerar_sumario(estado_atual, elapsed_total)
    print(f'-> {sumario_path.relative_to(ROOT).as_posix()}')

    # Notificacao audivel
    beep_fim(falhou=(bool(falhadas) or parou_cb))


if __name__ == '__main__':
    main()
