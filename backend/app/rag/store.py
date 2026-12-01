"""Hybrid retrieval over the policy knowledge base.

Pipeline: dense (bge-small) + sparse (BM25) prefetch in Qdrant -> Reciprocal Rank
Fusion -> cross-encoder rerank -> calibrated confidence. The cross-encoder score
is what the guardrail thresholds are applied to: unlike cosine similarity it is
comparable across queries, so "0.2" means the same thing for every question.
"""

from __future__ import annotations

import logging
import math
import threading
import time
import uuid
from dataclasses import dataclass

from qdrant_client import QdrantClient, models

from app.config import Settings
from app.rag.chunking import Chunk, kb_fingerprint, load_kb

log = logging.getLogger(__name__)

TIERS = ("free", "pro", "enterprise")


@dataclass
class Hit:
    chunk_id: str
    doc_id: str
    title: str
    section: str
    body: str
    tiers: list[str]
    score: float  # calibrated P(answerable) from the cross-encoder logit
    fused_rank: int

    def to_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "title": self.title,
            "section": self.section,
            "text": self.body,
            "tiers": self.tiers,
            "score": round(self.score, 3),
        }


@dataclass
class RetrievalResult:
    hits: list[Hit]
    confidence: float
    label: str  # high | medium | low
    timings_ms: dict
    mode: str


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


def calibrate(logit: float, a: float, b: float) -> float:
    """Platt scaling of the raw cross-encoder logit into P(answerable).

    The raw MS-MARCO logit separates in-scope from out-of-scope questions well
    (AUROC 0.98 on eval/questions.jsonl) but a plain sigmoid of it is bimodal and
    useless as a threshold knob. a, b are fit by eval/retrieval_eval.py.
    """
    return _sigmoid(a * logit + b)


class PolicyStore:
    def __init__(self, settings: Settings, strategy: str = "heading", collection: str | None = None):
        self.s = settings
        self.strategy = strategy
        self.collection = collection or settings.collection
        self._lock = threading.Lock()
        self._ready = False
        self.chunks: list[Chunk] = []
        if settings.qdrant_url:
            self.client = QdrantClient(url=settings.qdrant_url, api_key=settings.qdrant_api_key, timeout=10)
        elif settings.qdrant_path:
            self.client = QdrantClient(path=settings.qdrant_path)
        else:
            self.client = QdrantClient(location=":memory:")

    # ------------------------------------------------------------------ models
    def _load_models(self) -> None:
        from fastembed import SparseTextEmbedding, TextEmbedding
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        t = time.perf_counter()
        self.dense = TextEmbedding(self.s.dense_model)
        self.sparse = SparseTextEmbedding(self.s.sparse_model)
        self.reranker = TextCrossEncoder(self.s.rerank_model)
        log.info("retrieval models loaded in %.1fs", time.perf_counter() - t)

    def ensure_ready(self) -> None:
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            self._load_models()
            self._index()
            self._ready = True

    # ---------------------------------------------------------------- indexing
    def _index(self) -> None:
        self.chunks = load_kb(self.s.kb_dir, self.strategy)
        fp = f"{kb_fingerprint(self.s.kb_dir)}-{self.strategy}"
        if self.client.collection_exists(self.collection):
            info = self.client.get_collection(self.collection)
            existing_fp = (info.config.metadata or {}).get("fingerprint") if hasattr(info.config, "metadata") else None
            count = self.client.count(self.collection).count
            if existing_fp == fp and count == len(self.chunks):
                log.info("collection %s up to date (%d chunks)", self.collection, count)
                return
            self.client.delete_collection(self.collection)

        dim = len(next(iter(self.dense.embed(["probe"]))))
        create_kwargs = dict(
            collection_name=self.collection,
            vectors_config={"dense": models.VectorParams(size=dim, distance=models.Distance.COSINE)},
            sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
        )
        try:
            self.client.create_collection(**create_kwargs, metadata={"fingerprint": fp})
        except TypeError:  # older servers / clients without collection metadata
            self.client.create_collection(**create_kwargs)
        if self.s.qdrant_url:  # payload indexes are a no-op in local mode
            self.client.create_payload_index(self.collection, "tiers", models.PayloadSchemaType.KEYWORD)

        texts = [c.text for c in self.chunks]
        dense_vecs = list(self.dense.embed(texts))
        sparse_vecs = list(self.sparse.embed(texts))
        points = []
        for c, dv, sv in zip(self.chunks, dense_vecs, sparse_vecs):
            points.append(
                models.PointStruct(
                    id=str(uuid.uuid5(uuid.NAMESPACE_URL, c.chunk_id)),
                    vector={
                        "dense": dv.tolist(),
                        "bm25": models.SparseVector(indices=sv.indices.tolist(), values=sv.values.tolist()),
                    },
                    payload={
                        "chunk_id": c.chunk_id,
                        "doc_id": c.doc_id,
                        "title": c.title,
                        "section": c.section,
                        "body": c.body,
                        "text": c.text,
                        "tiers": c.tiers,
                        "category": c.category,
                        "updated": c.updated,
                    },
                )
            )
        self.client.upsert(self.collection, points=points, wait=True)
        log.info("indexed %d chunks into %s", len(points), self.collection)

    # --------------------------------------------------------------- retrieval
    def search(self, query: str, tier: str | None = None, top_k: int | None = None,
               mode: str = "hybrid_rerank") -> RetrievalResult:
        """mode: dense | hybrid | hybrid_rerank (default; others exist for the eval)."""
        self.ensure_ready()
        top_k = top_k or self.s.retrieval_top_k
        timings: dict[str, float] = {}
        flt = None
        if tier and tier.lower() in TIERS:
            flt = models.Filter(must=[models.FieldCondition(key="tiers", match=models.MatchAny(any=[tier.lower()]))])

        t = time.perf_counter()
        qd = next(iter(self.dense.query_embed(query))).tolist()
        qs = next(iter(self.sparse.query_embed(query)))
        timings["embed"] = (time.perf_counter() - t) * 1000

        t = time.perf_counter()
        n = self.s.retrieval_prefetch
        if mode == "dense":
            res = self.client.query_points(self.collection, query=qd, using="dense", limit=n,
                                           query_filter=flt, with_payload=True)
        else:
            res = self.client.query_points(
                self.collection,
                prefetch=[
                    models.Prefetch(query=qd, using="dense", limit=n, filter=flt),
                    models.Prefetch(
                        query=models.SparseVector(indices=qs.indices.tolist(), values=qs.values.tolist()),
                        using="bm25", limit=n, filter=flt,
                    ),
                ],
                query=models.FusionQuery(fusion=models.Fusion.RRF),
                limit=n,
                with_payload=True,
            )
        timings["search"] = (time.perf_counter() - t) * 1000
        candidates = res.points

        if mode == "hybrid_rerank" and candidates:
            t = time.perf_counter()
            raw = list(self.reranker.rerank(query, [p.payload["text"] for p in candidates]))
            timings["rerank"] = (time.perf_counter() - t) * 1000
            scored = sorted(
                ((p, calibrate(float(s), self.s.platt_a, self.s.platt_b), i)
                 for i, (p, s) in enumerate(zip(candidates, raw))),
                key=lambda x: x[1], reverse=True,
            )
        else:
            # Without a reranker there is no calibrated score; expose the raw one.
            scored = [(p, float(p.score), i) for i, p in enumerate(candidates)]

        hits = [
            Hit(p.payload["chunk_id"], p.payload["doc_id"], p.payload["title"], p.payload["section"],
                p.payload["body"], p.payload["tiers"], s, rank)
            for p, s, rank in scored[:top_k]
        ]
        conf = hits[0].score if hits else 0.0
        label = "high" if conf >= self.s.confidence_high else "low" if conf < self.s.confidence_low else "medium"
        return RetrievalResult(hits, conf, label, {k: round(v, 1) for k, v in timings.items()}, mode)


_store: PolicyStore | None = None


def get_store(settings: Settings) -> PolicyStore:
    global _store
    if _store is None:
        _store = PolicyStore(settings)
    return _store
