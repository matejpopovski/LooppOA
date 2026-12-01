"""Markdown chunking for policy documents.

Strategy (see README "Chunking"):
  * Parse YAML-ish front matter for doc metadata (id, title, tiers, category).
  * Split on H2 headings: each H2 section of a policy is one self-contained rule
    ("Pro monthly plans", "Enterprise contracts"), which is exactly the unit a
    support question targets.
  * Prepend a breadcrumb header "<Doc title> > <Section>" to every chunk so the
    chunk is still meaningful out of context (helps both BM25 and the embedder,
    and lets the LLM cite it).
  * Only split a section further when it exceeds ``max_chars``; then split on
    paragraph boundaries, never inside a table or list, with one paragraph of
    overlap.

A naive fixed-window chunker is kept alongside for the retrieval eval.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Chunk:
    chunk_id: str
    doc_id: str
    title: str
    section: str
    text: str  # text that gets embedded (with breadcrumb)
    body: str  # section body without breadcrumb, for display
    tiers: list[str]
    category: str
    updated: str
    meta: dict = field(default_factory=dict)


def parse_front_matter(raw: str) -> tuple[dict, str]:
    if not raw.startswith("---"):
        return {}, raw
    _, fm, body = raw.split("---", 2)
    meta: dict = {}
    for line in fm.strip().splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    tiers = [t.strip().lower() for t in meta.get("tiers", "all").split(",") if t.strip()]
    meta["tiers"] = ["free", "pro", "enterprise"] if tiers == ["all"] else tiers
    return meta, body.strip()


def _blocks(text: str) -> list[str]:
    """Split into paragraph blocks, keeping tables and lists intact."""
    blocks, cur = [], []
    for line in text.splitlines():
        if not line.strip():
            if cur:
                blocks.append("\n".join(cur))
                cur = []
            continue
        cur.append(line)
    if cur:
        blocks.append("\n".join(cur))
    return blocks


def linearize_tables(text: str) -> str:
    """Rewrite markdown tables as one sentence per row ("Pro: Requests per minute 600; ...").

    Embedders and BM25 handle pipe-delimited tables poorly: the header that gives a
    cell its meaning is lines away from the value. The original table is kept for
    display; only the embedded/indexed text is linearized.
    """
    lines, out, i = text.splitlines(), [], 0
    while i < len(lines):
        if lines[i].strip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            header = [h.strip() for h in lines[i].strip().strip("|").split("|")]
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                pairs = "; ".join(f"{h} {c}" for h, c in zip(header[1:], cells[1:]))
                out.append(f"{cells[0]}: {pairs}.")
                i += 1
            continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def _chunk_id(doc_id: str, section: str, i: int) -> str:
    h = hashlib.sha1(f"{doc_id}|{section}|{i}".encode()).hexdigest()[:12]
    return f"{doc_id}:{h}"


def chunk_markdown(raw: str, max_chars: int = 1400) -> list[Chunk]:
    meta, body = parse_front_matter(raw)
    doc_id, title = meta.get("id", "doc"), meta.get("title", "Untitled")
    # Drop the H1 (it duplicates the title) and keep any intro text as its own section.
    body = re.sub(r"^# .*\n", "", body, count=1)
    parts = re.split(r"^## +(.+)$", body, flags=re.M)
    sections: list[tuple[str, str]] = []
    intro = parts[0].strip()
    if intro:
        sections.append(("Overview", intro))
    for i in range(1, len(parts), 2):
        sections.append((parts[i].strip(), parts[i + 1].strip()))

    chunks: list[Chunk] = []
    for section, text in sections:
        pieces: list[str] = []
        if len(text) <= max_chars:
            pieces = [text]
        else:
            cur: list[str] = []
            for block in _blocks(text):
                if cur and sum(len(b) for b in cur) + len(block) > max_chars:
                    pieces.append("\n\n".join(cur))
                    cur = [cur[-1]]  # one-paragraph overlap
                cur.append(block)
            if cur:
                pieces.append("\n\n".join(cur))
        for i, piece in enumerate(pieces):
            crumb = f"{title} > {section}"
            chunks.append(
                Chunk(
                    chunk_id=_chunk_id(doc_id, section, i),
                    doc_id=doc_id,
                    title=title,
                    section=section,
                    text=f"{crumb}\n{linearize_tables(piece)}",
                    body=piece,
                    tiers=meta["tiers"],
                    category=meta.get("category", ""),
                    updated=meta.get("updated", ""),
                )
            )
    return chunks


def chunk_fixed(raw: str, size: int = 500, overlap: int = 100) -> list[Chunk]:
    """Baseline: fixed character windows, no structure. Used only by the eval."""
    meta, body = parse_front_matter(raw)
    doc_id, title = meta.get("id", "doc"), meta.get("title", "Untitled")
    out, start, i = [], 0, 0
    while start < len(body):
        piece = body[start : start + size]
        # Attribute the window to the last heading that started before its midpoint.
        heads = [m for m in re.finditer(r"^## +(.+)$", body, flags=re.M) if m.start() <= start + size // 2]
        section = heads[-1].group(1).strip() if heads else "Overview"
        out.append(
            Chunk(_chunk_id(doc_id, f"fixed{i}", i), doc_id, title, section, piece, piece,
                  meta["tiers"], meta.get("category", ""), meta.get("updated", ""))
        )
        start += size - overlap
        i += 1
    return out


def load_kb(kb_dir: Path, strategy: str = "heading") -> list[Chunk]:
    fn = chunk_markdown if strategy == "heading" else chunk_fixed
    chunks: list[Chunk] = []
    for path in sorted(kb_dir.glob("*.md")):
        chunks.extend(fn(path.read_text()))
    return chunks


def kb_fingerprint(kb_dir: Path) -> str:
    h = hashlib.sha1()
    for path in sorted(kb_dir.glob("*.md")):
        h.update(path.name.encode())
        h.update(path.read_bytes())
    return h.hexdigest()[:16]
