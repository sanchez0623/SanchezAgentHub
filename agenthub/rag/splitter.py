"""语义分块：父子块（parent-child），检索子块、回填父块上下文。"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class Chunk:
    chunk_idx: int
    parent_idx: int
    content: str


def split_parent_child(text: str, *, parent_size: int = 360, child_size: int = 160) -> list[Chunk]:
    """先按句/段切父块，再对父块切子块，保留重叠避免语义截断。"""
    normalized = re.sub(r"\r\n", "\n", text).strip()
    paragraphs = [p.strip() for p in re.split(r"\n+", normalized) if p.strip()]
    sentences: list[str] = []
    for p in paragraphs:
        sentences.extend(s.strip() for s in re.split(r"(?<=[。；;！？!?])", p) if s.strip())

    parents: list[str] = []
    buf = ""
    for s in sentences:
        if buf and len(buf) + len(s) > parent_size:
            parents.append(buf)
            buf = s
        else:
            buf += s
    if buf:
        parents.append(buf)
    if not parents:
        parents = [normalized[:parent_size]]

    chunks: list[Chunk] = []
    idx = 0
    for p_idx, parent in enumerate(parents):
        if len(parent) <= child_size:
            chunks.append(Chunk(idx, p_idx, parent))
            idx += 1
            continue
        start = 0
        while start < len(parent):
            end = min(len(parent), start + child_size)
            piece = parent[start:end]
            chunks.append(Chunk(idx, p_idx, piece))
            idx += 1
            if end >= len(parent):
                break
            start = max(start + 1, end - 24)  # 24 字重叠
    return chunks
