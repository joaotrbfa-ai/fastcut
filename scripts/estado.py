"""
Helpers para ler e atualizar batch/estado.json idempotentemente.

Funcoes principais:
    carregar() -> dict
    salvar(estado)
    get_aula(estado, nicho_slug, slug) -> dict
    marca_etapa(estado, nicho_slug, slug, etapa, status, **extra) -> dict
    log_event(text)
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
ESTADO_PATH = ROOT / 'batch' / 'estado.json'
LOG_PATH = ROOT / 'batch' / 'log.txt'


def carregar() -> dict:
    return json.loads(ESTADO_PATH.read_text(encoding='utf-8'))


def salvar(estado: dict) -> None:
    estado['atualizado_em'] = datetime.now().isoformat(timespec='seconds')
    ESTADO_PATH.parent.mkdir(exist_ok=True)
    ESTADO_PATH.write_text(
        json.dumps(estado, indent=2, ensure_ascii=False), encoding='utf-8'
    )


def get_aula(estado: dict, nicho_slug: str, slug: str) -> dict:
    for a in estado['aulas']:
        if a['nicho_slug'] == nicho_slug and a['slug'] == slug:
            return a
    raise ValueError(f"aula nao encontrada: {nicho_slug}/{slug}")


def marca_etapa(
    estado: dict,
    nicho_slug: str,
    slug: str,
    etapa: str,
    status: str,
    **extra: Any,
) -> dict:
    """Marca uma etapa com status e timestamp. **extra vira parte do dict da etapa.

    Etapas validas: download, transcrever, segmentar, gerar_ffmpeg.
    Status: pendente, em_andamento, concluida, falhou.
    """
    aula = get_aula(estado, nicho_slug, slug)
    aula['etapas'][etapa] = {
        'status': status,
        'ts': datetime.now().isoformat(timespec='seconds'),
        **extra,
    }
    return aula


def log_event(text: str) -> None:
    LOG_PATH.parent.mkdir(exist_ok=True)
    ts = datetime.now().isoformat(timespec='seconds')
    with open(LOG_PATH, 'a', encoding='utf-8') as f:
        f.write(f"[{ts}] {text}\n")
