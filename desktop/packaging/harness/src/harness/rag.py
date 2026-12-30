"""Retrieval over folders: a small BM25 index, plus embeddings when configured.

The tools `rag_index` and `rag_search` (harness/tools.py) expose it. An index
is a gzip JSON file in $HARNESS_HOME/rag/<name>.json.gz named after the
folder's absolute path; text files are split into ~1400-character chunks with
line numbers and tokenised (words, snake_case and camelCase parts).

Ranking is BM25 over the chunks. If the configuration names an embedding
model (`rag_embed_model` or HARNESS_EMBED_MODEL, endpoint `rag_embed_base_url`
or HARNESS_EMBED_BASE_URL, default the chat endpoint and key), the index also
stores chunk embeddings and queries blend both rankings (reciprocal rank
fusion). Embedding failures leave a plain BM25 index in place.

Only reads the folder; the only file written is the index in the harness home.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.request import Request, urlopen

from .config import Config, home_dir

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".gradle",
    ".idea",
    ".vscode",
    "target",
    "vendor",
    "dist",
    "build",
    "out",
    ".next",
    ".nuxt",
    "site-packages",
    ".tox",
}
BINARY_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".svgz", ".pdf", ".zip", ".gz", ".bz2",
    ".xz", ".7z", ".rar", ".tar", ".exe", ".dll", ".so", ".dylib", ".bin", ".o", ".a", ".class",
    ".jar", ".wasm", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp3", ".mp4", ".mov", ".avi",
    ".mkv", ".wav", ".ogg", ".flac", ".pyc", ".pyo", ".db", ".sqlite", ".sqlite3", ".lock",
}
MAX_FILE_BYTES = 400_000
MAX_FILES = 4000
MAX_CHUNKS = 40_000
CHUNK_CHARS = 1400
CHUNK_OVERLAP_LINES = 2
BM25_K1 = 1.5
BM25_B = 0.75
RRF_K = 60
EMBED_BATCH = 32

_WORD = re.compile(r"[A-Za-z0-9_]+")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[0-9]+|[A-Z]+")
_STOP = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "not", "you", "your",
    "have", "has", "had", "but", "can", "will", "would", "should", "into", "than", "then", "when",
    "what", "which", "who", "how", "why", "where", "its", "it's", "der", "die", "das", "und", "ist",
    "ein", "eine", "einen", "dem", "den", "nicht", "mit", "von", "zu", "auf", "für", "oder", "auch",
    "als", "bei", "aus", "dass", "werden", "wird", "sind", "war", "wie", "ich", "du", "es",
}

EmbedFn = Callable[[list[str]], list[list[float]]]


# ---------------------------------------------------------------- tokenising


def tokenize(text: str) -> list[str]:
    """Words lowercased, plus the parts of snake_case and camelCase tokens."""
    out: list[str] = []
    for m in _WORD.finditer(text):
        raw = m.group(0)
        low = raw.lower()
        if len(low) >= 2 and low not in _STOP:
            out.append(low)
        if "_" in raw or any(c.isupper() for c in raw[1:]):
            for part in raw.split("_"):
                if not part:
                    continue
                pl = part.lower()
                if len(pl) >= 2 and pl not in _STOP and pl != low:
                    out.append(pl)
                parts = _CAMEL.findall(part)
                if len(parts) > 1:
                    for c in parts:
                        t = c.lower()
                        if len(t) >= 2 and t not in _STOP and t not in (low, pl):
                            out.append(t)
    return out


def chunk_text(text: str, size: int = CHUNK_CHARS, overlap_lines: int = CHUNK_OVERLAP_LINES) -> list[tuple[int, str]]:
    """(first line number, chunk) pairs; lines stay whole, a few repeat."""
    lines = text.splitlines()
    n = len(lines)
    chunks: list[tuple[int, str]] = []
    i = 0
    while i < n:
        buf: list[str] = []
        length = 0
        j = i
        while j < n and (not buf or length + len(lines[j]) + 1 <= size):
            buf.append(lines[j])
            length += len(lines[j]) + 1
            j += 1
        chunks.append((i + 1, "\n".join(buf)))
        if j >= n:
            break
        i = max(j - overlap_lines, i + 1)
    return chunks


# ---------------------------------------------------------------- index files


def _index_dir() -> Path:
    d = home_dir() / "rag"
    d.mkdir(parents=True, exist_ok=True)
    return d


def index_name(root: Path) -> str:
    r = root.resolve()
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", r.name or "root")[:32] or "root"
    digest = hashlib.sha1(str(r).encode("utf-8")).hexdigest()[:8]
    return f"{base}-{digest}"


def _index_file(name: str) -> Path:
    return _index_dir() / f"{name}.json.gz"


def save_index(name: str, data: dict[str, Any]) -> Path:
    path = _index_file(name)
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, path)
    return path


def load_index(name: str) -> dict[str, Any] | None:
    path = _index_file(name)
    if not path.is_file():
        return None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- reading files


def _iter_files(root: Path) -> Iterable[Path]:
    if root.is_file():
        yield root
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            yield Path(dirpath) / name


def _read_text(path: Path) -> str | None:
    if path.suffix.lower() in BINARY_EXT:
        return None
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:8192]:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


# ---------------------------------------------------------------- embeddings


def _embed_model_name(cfg: Config) -> str:
    return (getattr(cfg, "rag_embed_model", "") or "").strip()


def _embed_endpoint(cfg: Config) -> tuple[str, str, str]:
    base = (getattr(cfg, "rag_embed_base_url", "") or cfg.base_url or "").strip()
    return base, cfg.api_key, _embed_model_name(cfg)


def _embed_texts(texts: list[str], model: str, base: str, key: str) -> list[list[float]]:
    body = json.dumps({"model": model, "input": texts}).encode("utf-8")
    req = Request(
        base.rstrip("/") + "/embeddings",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    with urlopen(req, timeout=120) as r:
        data = json.loads(r.read().decode("utf-8"))
    items = sorted(data.get("data", []), key=lambda x: x.get("index", 0))
    return [[round(float(v), 6) for v in item["embedding"]] for item in items]


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


# ---------------------------------------------------------------- building


def index_path(
    path: Path | str,
    cfg: Config | None = None,
    force: bool = False,
    embed: EmbedFn | None = None,
) -> dict[str, Any]:
    """Builds (or updates) the index for `path`; returns a small summary."""
    root = Path(path).expanduser()
    if not root.is_absolute():
        root = Path.cwd() / root
    root = root.resolve()
    if not root.exists():
        raise FileNotFoundError(f"no such path: {root}")
    cfg = cfg or Config.load()
    name = index_name(root)
    model = _embed_model_name(cfg)
    embed_key = model or ("custom" if embed else "")

    files_meta: dict[str, list[float]] = {}
    texts: dict[str, str] = {}
    for f in _iter_files(root):
        if len(files_meta) >= MAX_FILES:
            break
        rel = f.name if root.is_file() else f.relative_to(root).as_posix()
        try:
            st = f.stat()
        except OSError:
            continue
        text = _read_text(f)
        if text is None:
            continue
        files_meta[rel] = [st.st_mtime, st.st_size]
        texts[rel] = text

    old = load_index(name)
    if (
        old is not None
        and not force
        and old.get("root") == str(root)
        and old.get("files") == files_meta
        and (old.get("embed_model", "") == embed_key)
    ):
        return {
            "name": name,
            "root": str(root),
            "files": len(old.get("files", {})),
            "chunks": len(old.get("chunks", [])),
            "embedded": bool(old.get("embeddings")),
            "reused": True,
        }

    chunks: list[dict[str, Any]] = []
    for rel, text in texts.items():
        for line, body in chunk_text(text):
            toks = tokenize(body)
            if not toks:
                continue
            chunks.append({"f": rel, "l": line, "t": body, "tk": " ".join(toks), "n": len(toks)})
            if len(chunks) >= MAX_CHUNKS:
                break
        if len(chunks) >= MAX_CHUNKS:
            break

    df: Counter[str] = Counter()
    total_len = 0
    for c in chunks:
        total_len += c["n"]
        for term in set(c["tk"].split()):
            df[term] += 1
    avg_len = (total_len / len(chunks)) if chunks else 0.0

    embeddings: list[list[float]] | None = None
    embed_error = ""
    if chunks and (embed is not None or model):
        try:
            vectors: list[list[float]] = []
            if embed is not None:
                vectors = embed([c["t"] for c in chunks])
            else:
                base, key, m = _embed_endpoint(cfg)
                for i in range(0, len(chunks), EMBED_BATCH):
                    batch = [c["t"] for c in chunks[i : i + EMBED_BATCH]]
                    vectors.extend(_embed_texts(batch, m, base, key))
            if len(vectors) != len(chunks):
                raise ValueError(f"got {len(vectors)} vectors for {len(chunks)} chunks")
            embeddings = vectors
        except Exception as e:  # noqa: BLE001 - the index stays usable without
            embed_error = str(e)[:200]
            embeddings = None

    data: dict[str, Any] = {
        "version": 1,
        "name": name,
        "root": str(root),
        "built": time.time(),
        "embed_model": embed_key if embeddings else "",
        "embed_error": embed_error,
        "files": files_meta,
        "chunks": chunks,
        "df": dict(df),
        "avg": avg_len,
        "embeddings": embeddings,
    }
    save_index(name, data)
    return {
        "name": name,
        "root": str(root),
        "files": len(files_meta),
        "chunks": len(chunks),
        "embedded": embeddings is not None,
        "embed_error": embed_error,
        "reused": False,
    }


# ---------------------------------------------------------------- searching


def search(
    path: Path | str,
    query: str,
    cfg: Config | None = None,
    k: int = 6,
    embed: EmbedFn | None = None,
) -> list[dict[str, Any]]:
    """Top-k chunks: BM25, blended with embeddings when the index has them."""
    root = Path(path).expanduser()
    if not root.is_absolute():
        root = Path.cwd() / root
    root = root.resolve()
    cfg = cfg or Config.load()
    name = index_name(root)
    idx = load_index(name)
    if idx is None or not idx.get("chunks"):
        index_path(root, cfg=cfg, embed=embed)
        idx = load_index(name)
    if not idx or not idx.get("chunks"):
        return []
    chunks: list[dict[str, Any]] = idx["chunks"]
    df: dict[str, int] = idx.get("df", {})
    n = len(chunks)
    avg = float(idx.get("avg") or 1.0)

    qterms = Counter(tokenize(query))
    qlist = list(qterms)
    scores: dict[int, float] = {}
    if qlist:
        for i, c in enumerate(chunks):
            tk = c.get("tk") or ""
            if not any(t in tk for t in qlist):
                continue
            parts = tk.split()
            counts = Counter(parts)
            dl = len(parts) or 1
            s = 0.0
            for t in qlist:
                f = counts.get(t, 0)
                if not f:
                    continue
                d = df.get(t, 0)
                idf = math.log(1.0 + (n - d + 0.5) / (d + 0.5))
                s += idf * (f * (BM25_K1 + 1)) / (f + BM25_K1 * (1 - BM25_B + BM25_B * dl / avg))
            if s > 0:
                scores[i] = s

    vec_rank: list[int] = []
    vectors = idx.get("embeddings")
    if vectors:
        try:
            if embed is not None:
                qvec = embed([query])[0]
            else:
                model = idx.get("embed_model") or _embed_model_name(cfg)
                base, key, _ = _embed_endpoint(cfg)
                qvec = _embed_texts([query], model, base, key)[0]
            sims = [(_cosine(qvec, v), j) for j, v in enumerate(vectors) if v]
            sims.sort(key=lambda x: (-x[0], x[1]))
            vec_rank = [j for s, j in sims if s > 0.0][: k * 4]
        except Exception:  # noqa: BLE001 - BM25 still answers
            vec_rank = []

    bm_rank = [i for i, _ in sorted(scores.items(), key=lambda x: (-x[1], x[0]))][: k * 4]
    fused: dict[int, float] = {}
    for rank, i in enumerate(bm_rank):
        fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)
    for rank, i in enumerate(vec_rank):
        fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)

    out: list[dict[str, Any]] = []
    for i, _ in sorted(fused.items(), key=lambda x: (-x[1], x[0]))[:k]:
        c = chunks[i]
        out.append(
            {
                "file": c["f"],
                "line": c["l"],
                "score": round(fused[i], 4),
                "bm25": round(scores.get(i, 0.0), 3),
                "text": c["t"],
            }
        )
    return out
