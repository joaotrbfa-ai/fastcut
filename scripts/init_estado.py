"""
Gera batch/estado.json a partir da pasta de aulas no Drive.

- Walk recursivo na pasta
- Aplica classificacao aula/live (regex word-boundary, threshold 2.5 GB)
- Aplica blocklist (clipes derivados que nao processamos)
- Salva schema completo em batch/estado.json
- Append no batch/log.txt

Uso:
    python scripts/init_estado.py --folder-id <ID>
    python scripts/init_estado.py --folder-id <ID> --root-nicho "Geral"
    python scripts/init_estado.py --folder-id <ID> --dry-run     # so mostra contagem
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from download_drive import (
    auth, list_folder, classify_video,
    extract_duration_seconds, slug, format_size, format_duration,
)
from googleapiclient.discovery import build


ROOT_NICHO_NAME_DEFAULT = 'Geral'

# Override de nicho — remapeia subpastas pra um nicho diferente do nome
# da pasta no Drive. Util quando voce tem subpastas que conceitualmente
# pertencem ao mesmo nicho mas nao no Drive.
# Chave = nicho_slug detectado (slug do nome da pasta), valor = novo nome do nicho.
# Exemplo: {'01---introducao': 'Fundamentos'}
NICHO_OVERRIDES: dict[str, str] = {}

# Blocklist — slugs de arquivo (com extensao) que NAO entram no batch.
# Util pra ignorar clipes derivados, teasers, duplicatas em outro formato, etc.
# Chave = nicho_slug. Valor = set de nomes de arquivo a pular.
# Exemplo:
#     BLOCKLIST = {
#         'meu-nicho': {'clipe-derivado-1.mp4', 'teaser.mp4'},
#     }
BLOCKLIST: dict[str, set[str]] = {}


def build_aulas(svc, folder_id: str, root_nicho_name: str) -> list[dict]:
    files = list_folder(svc, folder_id, parent_name=root_nicho_name)
    aulas = []
    for f in files:
        size = int(f.get('size', 0) or 0)
        dur = extract_duration_seconds(f)
        tipo, motivo_class = classify_video(f['name'], size, dur)
        nicho = f.get('_nicho') or '(sem nicho)'
        nicho_slug_detected = slug(nicho)
        # Aplica override (ex: 'criando-do-zero' -> 'Fundamentos')
        if nicho_slug_detected in NICHO_OVERRIDES:
            nicho = NICHO_OVERRIDES[nicho_slug_detected]
        nicho_slug = slug(nicho)
        file_slug_full = slug(f['name'])
        file_slug = os.path.splitext(file_slug_full)[0]

        processar, motivo_skip = True, None
        if tipo == 'live':
            processar = False
            motivo_skip = f'tipo=live ({motivo_class})'
        elif nicho_slug in BLOCKLIST and file_slug_full in BLOCKLIST[nicho_slug]:
            processar = False
            motivo_skip = 'derivado (blocklist)'

        aulas.append({
            'id_drive': f['id'],
            'nicho': nicho,
            'nicho_slug': nicho_slug,
            'nome_drive': f['name'],
            'slug': file_slug,
            'tamanho_bytes': size,
            'duracao_s': int(dur) if dur else None,
            'tipo': tipo,
            'processar': processar,
            'motivo_skip': motivo_skip,
            'etapas': {
                'download':     {'status': 'pendente'},
                'transcrever':  {'status': 'pendente'},
                'segmentar':    {'status': 'pendente'},
                'gerar_ffmpeg': {'status': 'pendente'},
            },
            'cortes_gerados': 0,
            'erros': [],
        })

    aulas.sort(key=lambda a: (a['nicho_slug'], a['nome_drive'].lower()))
    return aulas


def imprime_resumo(aulas: list[dict]) -> None:
    n_total = len(aulas)
    n_proc = sum(1 for a in aulas if a['processar'])
    n_live = sum(1 for a in aulas if a['tipo'] == 'live')
    n_derivado = sum(1 for a in aulas if a['motivo_skip'] == 'derivado (blocklist)')
    dur_proc = sum((a['duracao_s'] or 0) for a in aulas if a['processar'])
    size_proc = sum(a['tamanho_bytes'] for a in aulas if a['processar'])

    print()
    print(f"Total de videos:           {n_total}")
    print(f"Processaveis:              {n_proc}")
    print(f"  Excluidos:")
    print(f"    classificados live:    {n_live}")
    print(f"    derivados (blocklist): {n_derivado}")
    print()
    print(f"Tamanho a processar:       {format_size(size_proc)}")
    print(f"Duracao a processar:       {format_duration(dur_proc)}")
    print()
    print("=== Aulas processaveis ===")
    for a in aulas:
        if not a['processar']:
            continue
        dur_s = format_duration(a['duracao_s']) or '?'
        sz = format_size(a['tamanho_bytes'])
        print(f"  {a['nicho_slug']:30} / {a['slug']:55} | {sz:>9} | {dur_s:>10}")

    print()
    print("=== Aulas NAO processaveis ===")
    for a in aulas:
        if a['processar']:
            continue
        print(f"  {a['nicho_slug']}/{a['slug']}.mp4  -- {a['motivo_skip']}")


def main() -> None:
    parser = argparse.ArgumentParser(description='Gera batch/estado.json')
    parser.add_argument('--folder-id', required=True,
                        help='ID da pasta-mae no Google Drive')
    parser.add_argument('--root-nicho', default=ROOT_NICHO_NAME_DEFAULT,
                        help='Nicho para videos no root da pasta-mae (default: Geral)')
    parser.add_argument('--dry-run', action='store_true',
                        help='So mostra resumo, nao escreve estado.json')
    args = parser.parse_args()

    creds = auth()
    svc = build('drive', 'v3', credentials=creds)

    folder_meta = svc.files().get(
        fileId=args.folder_id, fields='name,id', supportsAllDrives=True
    ).execute()

    aulas = build_aulas(svc, args.folder_id, args.root_nicho)

    imprime_resumo(aulas)

    if args.dry_run:
        print("\n[dry-run] estado.json NAO foi escrito.")
        return

    root = Path(__file__).parent.parent
    batch_dir = root / 'batch'
    batch_dir.mkdir(exist_ok=True)

    estado = {
        'atualizado_em': datetime.now().isoformat(timespec='seconds'),
        'drive_folder_id': args.folder_id,
        'drive_folder_name': folder_meta.get('name', ''),
        'root_nicho_name': args.root_nicho,
        'aulas': aulas,
    }
    estado_path = batch_dir / 'estado.json'
    estado_path.write_text(json.dumps(estado, indent=2, ensure_ascii=False),
                           encoding='utf-8')
    print(f"\n-> {estado_path} ({len(aulas)} aulas, {sum(1 for a in aulas if a['processar'])} processaveis)")

    log_path = batch_dir / 'log.txt'
    with open(log_path, 'a', encoding='utf-8') as log:
        log.write(
            f"[{estado['atualizado_em']}] init_estado: {len(aulas)} videos, "
            f"{sum(1 for a in aulas if a['processar'])} processaveis\n"
        )


if __name__ == '__main__':
    main()
