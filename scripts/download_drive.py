"""
Download de aulas do Google Drive.

Uso:
    python scripts/download_drive.py --file-id <FILE_ID>
    python scripts/download_drive.py --file-id <FILE_ID> --output aulas-brutas/nome-da-aula.mp4
    python scripts/download_drive.py --folder-id <FOLDER_ID>          # baixa pasta inteira

Primeira execução:
    Abre navegador para autenticar (OAuth). Salva token.json na raiz.
    Próximas execuções usam o token salvo.

Setup uma vez (ver SETUP-DRIVE.md):
    1. Cria projeto no Google Cloud Console
    2. Ativa Google Drive API
    3. Cria OAuth Client (Desktop app)
    4. Baixa credentials.json e coloca na raiz do projeto
    5. Adiciona seu email como Test User no OAuth consent screen
"""

import argparse
import os
import re
import sys
from pathlib import Path

try:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaIoBaseDownload
    from tqdm import tqdm
except ImportError:
    print("Faltam dependências. Instala com:")
    print("  pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib tqdm")
    sys.exit(1)


SCOPES = ['https://www.googleapis.com/auth/drive.readonly']
ROOT = Path(__file__).parent.parent
CREDENTIALS_PATH = ROOT / 'credentials.json'
TOKEN_PATH = ROOT / 'token.json'
DEFAULT_OUTPUT_DIR = ROOT / 'aulas-brutas'


def auth():
    """Autentica via OAuth. Reutiliza token salvo, refresca quando necessário."""
    creds = None
    if TOKEN_PATH.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not CREDENTIALS_PATH.exists():
                print(f"ERRO: {CREDENTIALS_PATH} não existe.")
                print("Lê SETUP-DRIVE.md pra criar as credenciais do Google Cloud.")
                sys.exit(1)
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_PATH), SCOPES)
            creds = flow.run_local_server(port=0)

        with open(TOKEN_PATH, 'w') as f:
            f.write(creds.to_json())

    return creds


def slug(name):
    """Converte 'Nome Da Aula!.mp4' em 'nome-da-aula.mp4'."""
    import re, unicodedata
    name = unicodedata.normalize('NFD', name)
    name = ''.join(c for c in name if unicodedata.category(c) != 'Mn')
    name = re.sub(r'[^\w\s.-]', '', name).strip().lower()
    name = re.sub(r'[\s_]+', '-', name)
    return name


# --- Classificacao aula vs live ---
#
# Keywords compiladas com word-boundary pra evitar falso positivo
# (ex: "deLIVEry" contem "live" como substring, NAO queremos pegar).
LIVE_KEYWORD_PATTERNS = [
    re.compile(r'\blive\b', re.IGNORECASE),
    re.compile(r'\bao\s+vivo\b', re.IGNORECASE),
    re.compile(r'(?<!\w)q\s*&\s*a(?!\w)', re.IGNORECASE),
    re.compile(r'\bencontro\b', re.IGNORECASE),
    re.compile(r'\bmentoria\b', re.IGNORECASE),
]
LIVE_SIZE_THRESHOLD = 2.5 * 1024 * 1024 * 1024  # 2.5 GB (safety net, nao 1.5 — aula longa em bitrate alto nao e live)
LIVE_DURATION_THRESHOLD = 90 * 60  # 90 min


def format_size(size_bytes):
    mb = (size_bytes or 0) / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


def format_duration(seconds):
    if not seconds or seconds <= 0:
        return ""
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, ss = divmod(rem, 60)
    if h > 0:
        return f"{h}h{m:02d}m{ss:02d}s"
    return f"{m}m{ss:02d}s"


def extract_duration_seconds(file_meta):
    """Pega videoMediaMetadata.durationMillis (em ms) e converte pra segundos."""
    vm = file_meta.get('videoMediaMetadata') or {}
    dms = vm.get('durationMillis')
    if dms is None:
        return None
    try:
        return int(dms) / 1000.0
    except (TypeError, ValueError):
        return None


def classify_video(name, size_bytes, duration_seconds):
    """Retorna (tipo, motivo). tipo='live' se bater regra, senao 'aula'."""
    for pattern in LIVE_KEYWORD_PATTERNS:
        if pattern.search(name):
            return 'live', f'nome casa /{pattern.pattern}/'
    if size_bytes and size_bytes > LIVE_SIZE_THRESHOLD:
        return 'live', 'tamanho > 2.5 GB'
    if duration_seconds and duration_seconds > LIVE_DURATION_THRESHOLD:
        return 'live', 'duracao > 90 min'
    return 'aula', ''


def print_classification_table(files):
    """Tabela classificada agrupada por nicho + resumo. Retorna (aulas, lives)."""
    from collections import defaultdict

    rows = []
    for f in files:
        size = int(f.get('size', 0) or 0)
        dur = extract_duration_seconds(f)
        tipo, motivo = classify_video(f['name'], size, dur)
        rows.append({
            'nicho': f.get('_nicho') or '(sem nicho)',
            'name': f['name'],
            'size': size,
            'duration': dur,
            'tipo': tipo,
            'motivo': motivo,
            'id': f['id'],
        })

    grouped = defaultdict(list)
    for r in rows:
        grouped[r['nicho']].append(r)

    nichos_ord = sorted(grouped.keys(), key=lambda x: x.lower())
    total_videos = total_size = 0
    total_dur = 0.0
    total_aulas = total_lives = 0
    aulas_size = 0
    aulas_dur = 0.0

    print()
    for nicho in nichos_ord:
        items = sorted(grouped[nicho], key=lambda r: r['name'].lower())
        sz = sum(r['size'] for r in items)
        dr = sum(r['duration'] or 0 for r in items)
        print(f"=== {nicho}  |  {len(items)} video(s)  |  {format_size(sz)}  |  {format_duration(dr) or '?'} ===")
        for i, r in enumerate(items, 1):
            dur_s = format_duration(r['duration']) or '?'
            tag = f"[{r['tipo']}]"
            print(f"  {i:>2}. {format_size(r['size']):>9}  {dur_s:>10}  {tag:7}  {r['name']}")
            if r['motivo']:
                print(f"        -> classificado live: {r['motivo']}")
        print()

        total_videos += len(items)
        total_size += sz
        total_dur += dr
        for r in items:
            if r['tipo'] == 'aula':
                total_aulas += 1
                aulas_size += r['size']
                aulas_dur += (r['duration'] or 0)
            else:
                total_lives += 1

    print('=' * 60)
    print('RESUMO')
    print(f"  Nichos:                   {len(nichos_ord)}")
    print(f"  Total de videos:          {total_videos}")
    print(f"    aulas estruturadas:     {total_aulas}")
    print(f"    lives:                  {total_lives}")
    print(f"  Tamanho total:            {format_size(total_size)}")
    print(f"  Duracao total:            {format_duration(total_dur)}")
    print(f"  Tamanho aulas (sem live): {format_size(aulas_size)}")
    print(f"  Duracao aulas (sem live): {format_duration(aulas_dur)}")

    aulas = [r for r in rows if r['tipo'] == 'aula']
    lives = [r for r in rows if r['tipo'] == 'live']
    return aulas, lives


def download_file(service, file_id, output_path):
    """Baixa um arquivo do Drive com barra de progresso."""
    meta = service.files().get(fileId=file_id, fields='name,size,mimeType').execute()
    name = meta['name']
    size = int(meta.get('size', 0))

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    print(f"Baixando: {name}")
    print(f"Para:     {output_path}")
    print(f"Tamanho:  {size / (1024*1024):.1f} MB")

    request = service.files().get_media(fileId=file_id)
    with open(output_path, 'wb') as f:
        downloader = MediaIoBaseDownload(f, request, chunksize=10 * 1024 * 1024)
        with tqdm(total=size, unit='B', unit_scale=True, desc=name[:40]) as pbar:
            done = False
            last = 0
            while not done:
                status, done = downloader.next_chunk()
                if status:
                    cur = int(status.resumable_progress)
                    pbar.update(cur - last)
                    last = cur

    print(f"[ok] Salvo em {output_path}")
    return output_path


def _get_folder_name(service, folder_id):
    meta = service.files().get(fileId=folder_id, fields='name', supportsAllDrives=True).execute()
    return meta.get('name', '')


def _list_children(service, folder_id):
    """Filhos diretos de uma pasta (qualquer mime type). Paginado, all drives."""
    query = f"'{folder_id}' in parents and trashed=false"
    fields = ('nextPageToken, files(id,name,mimeType,size,createdTime,'
              'videoMediaMetadata(durationMillis,width,height))')
    files, tok = [], None
    while True:
        params = {'q': query, 'fields': fields, 'pageSize': 200,
                  'includeItemsFromAllDrives': True, 'supportsAllDrives': True}
        if tok:
            params['pageToken'] = tok
        r = service.files().list(**params).execute()
        files.extend(r.get('files', []))
        tok = r.get('nextPageToken')
        if not tok:
            break
    return files


def list_folder(service, folder_id, parent_name=None):
    """Walk recursivo: lista flat de videos descendentes, cada um com _nicho setado
    (= nome da pasta-pai imediata do video no Drive)."""
    if parent_name is None:
        parent_name = _get_folder_name(service, folder_id)
    out = []
    for child in _list_children(service, folder_id):
        mt = child.get('mimeType', '')
        if mt == 'application/vnd.google-apps.folder':
            out.extend(list_folder(service, child['id'], parent_name=child['name']))
        elif mt.startswith('video/'):
            child['_nicho'] = parent_name
            out.append(child)
    return out


def main():
    parser = argparse.ArgumentParser(description='Download de aulas do Google Drive')
    parser.add_argument('--file-id', help='ID do arquivo no Drive')
    parser.add_argument('--folder-id', help='ID da pasta do Drive (baixa todos vídeos)')
    parser.add_argument('--output', help='Caminho de saída (default: aulas-brutas/<nome-original>)')
    parser.add_argument('--output-dir', help='Pasta de saída se baixar a folder inteira', default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument('--list-only', action='store_true',
                        help='Lista e classifica videos (aula vs live) sem baixar')
    parser.add_argument('--root-nicho-name',
                        help='Nome a usar como nicho para videos no root da pasta-mae '
                             '(default: nome da pasta-mae do Drive)')
    args = parser.parse_args()

    if not args.file_id and not args.folder_id:
        parser.error('Passa --file-id ou --folder-id')

    creds = auth()
    service = build('drive', 'v3', credentials=creds)

    if args.list_only:
        if args.folder_id:
            files = list_folder(service, args.folder_id, parent_name=args.root_nicho_name)
            if not files:
                print("Nenhum video encontrado na pasta.")
                return
        else:
            meta = service.files().get(
                fileId=args.file_id,
                fields=('id,name,size,mimeType,createdTime,'
                        'videoMediaMetadata(durationMillis,width,height)')
            ).execute()
            files = [meta]
        print_classification_table(files)
        return

    if args.folder_id:
        files = list_folder(service, args.folder_id, parent_name=args.root_nicho_name)
        if not files:
            print("Nenhum video encontrado na pasta.")
            return
        print(f"Encontrados {len(files)} video(s) (walk recursivo).\n")
        for f in files:
            nicho_slug = slug(f.get('_nicho') or 'sem-nicho')
            out = Path(args.output_dir) / nicho_slug / slug(f['name'])
            if out.exists():
                print(f"-- Pulando (ja existe): {out}")
                continue
            download_file(service, f['id'], out)
    else:
        if args.output:
            out = args.output
        else:
            meta = service.files().get(fileId=args.file_id, fields='name').execute()
            out = DEFAULT_OUTPUT_DIR / slug(meta['name'])
        download_file(service, args.file_id, out)


if __name__ == '__main__':
    main()
