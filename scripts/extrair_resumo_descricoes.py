#!/usr/bin/env python3
"""Extrai resumo de cada aula (slug, nicho, duração, intro, títulos dos cortes)."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRANSC_DIR = ROOT / "transcricoes"
CORTES_DIR = ROOT / "cortes-sugeridos"
OUT_PATH = ROOT / "batch" / "resumo-pra-descricoes.txt"


def fmt_dur(seconds: float) -> str:
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h:02d}:{m:02d}:{sec:02d}"
    return f"{m:02d}:{sec:02d}"


def intro_from_json(json_path: Path, n: int = 150) -> str:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    # tenta vários formatos
    text = ""
    if isinstance(data, dict):
        if isinstance(data.get("text"), str):
            text = data["text"]
        elif isinstance(data.get("segments"), list):
            text = " ".join(seg.get("text", "") for seg in data["segments"])
    if not text:
        text = json_path.read_text(encoding="utf-8")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:n].rstrip()


def duration_from_json(json_path: Path) -> float:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        if isinstance(data.get("duration"), (int, float)):
            return float(data["duration"])
        segs = data.get("segments")
        if isinstance(segs, list) and segs:
            last = segs[-1]
            for key in ("end", "end_time", "endTime"):
                if key in last and isinstance(last[key], (int, float)):
                    return float(last[key])
    return 0.0


HEADER_RE = re.compile(
    r"^###\s+#(?P<num>\d+)\s*[·•\-–—]\s*`?(?P<cat>[^`\s]+)`?\s*[—–\-]\s*(?P<title>.+?)\s*$"
)


def titulos_from_md(md_path: Path) -> list[str]:
    """Extrai títulos da seção 'Lista completa' no formato `### #NN · `cat` — Título`."""
    titles: list[str] = []
    in_lista = False
    for line in md_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            in_lista = stripped.lower().startswith("## lista")
            continue
        if not in_lista:
            continue
        m = HEADER_RE.match(stripped)
        if m:
            num = m.group("num").lstrip("0") or "0"
            cat = m.group("cat")
            title = m.group("title").rstrip("⭐ ").strip()
            titles.append(f"#{int(num):02d} · {cat} — {title}")
    return titles


def find_files(transc_dir: Path, cortes_dir: Path) -> list[tuple[str, str, Path, Path]]:
    """Retorna lista de (nicho, slug, json_path, md_path)."""
    found: list[tuple[str, str, Path, Path]] = []
    for nicho_dir in sorted(transc_dir.iterdir()):
        if not nicho_dir.is_dir():
            continue
        nicho = nicho_dir.name
        for json_path in sorted(nicho_dir.glob("*.json")):
            slug = json_path.stem
            md_candidates = [
                cortes_dir / nicho / f"{slug}-cortes.md",
            ]
            md_path = next((p for p in md_candidates if p.exists()), None)
            if md_path is None:
                # busca aproximada
                folder = cortes_dir / nicho
                if folder.exists():
                    mds = list(folder.glob(f"{slug}*-cortes.md"))
                    if mds:
                        md_path = mds[0]
            if md_path is None:
                print(f"[skip] sem md para {nicho}/{slug}")
                continue
            found.append((nicho, slug, json_path, md_path))
    return found


def main() -> None:
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    items = find_files(TRANSC_DIR, CORTES_DIR)

    blocks: list[str] = []
    blocks.append(f"# Resumo de aulas para descrições — {len(items)} aulas\n")

    for nicho, slug, json_path, md_path in items:
        dur = duration_from_json(json_path)
        intro = intro_from_json(json_path, 150)
        titulos = titulos_from_md(md_path)

        block = [
            f"## {slug}",
            f"- nicho: {nicho}",
            f"- arquivo: {json_path.relative_to(ROOT).as_posix()}",
            f"- duração: {fmt_dur(dur)} ({dur:.0f}s)",
            f"- intro: {intro}",
            f"- cortes ({len(titulos)}):",
        ]
        if titulos:
            for t in titulos:
                block.append(f"  - {t}")
        else:
            block.append("  - (sem títulos extraídos)")
        blocks.append("\n".join(block))

    OUT_PATH.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    print(f"Escrito: {OUT_PATH}")


if __name__ == "__main__":
    main()
