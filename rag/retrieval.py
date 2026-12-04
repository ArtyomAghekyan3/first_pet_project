import os

from sqlalchemy import select, text
from sqlalchemy.orm import Session, contains_eager

from .embeddings import embed_texts
from moduls import ChunkModel, DocumentsModel

DEFAULT_MODE = os.getenv("SEARCH_MODE", "hybrid")  # vector | keyword | hybrid | rerank
CANDIDATES = 30
RERANK_POOL = 20  # сколько лучших после RRF отдаём реранкеру
RRF_K = 60

KEYWORD_SQL = text("""
    WITH q AS (
        SELECT CAST(
            replace(CAST(plainto_tsquery('russian', :query) AS text), '&', '|')
            AS tsquery
        ) AS tsq
    )
    SELECT c.id
    FROM chunks c
    JOIN documents d ON d.id = c.document_id
    CROSS JOIN q
    WHERE d.owner_id = :owner_id
      AND c.tsv @@ q.tsq
    ORDER BY ts_rank_cd(c.tsv, q.tsq) DESC, c.id
    LIMIT :n
""")


def search_vector(session: Session, query_embedding: list[float], owner_id: int, limit: int):
    distance = ChunkModel.embedding.cosine_distance(query_embedding)
    stmt = (
        select(ChunkModel, distance.label("distance"))
        .join(ChunkModel.document)
        .options(contains_eager(ChunkModel.document))
        .where(DocumentsModel.owner_id == owner_id)
        .order_by(distance.asc())
        .limit(limit)
    )
    return session.execute(stmt).all()


def search_keyword_ids(session: Session, query: str, owner_id: int, n: int) -> list[int]:
    rows = session.execute(KEYWORD_SQL, {"query": query, "owner_id": owner_id, "n": n})
    return [r[0] for r in rows]


def rrf(rankings: list[list[int]], k: int = RRF_K) -> list[tuple[int, float]]:
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1 / (k + rank)
    return sorted(scores.items(), key=lambda x: x[1], reverse=True)


def _load_chunks(session: Session, ids: list[int], query_embedding: list[float]):
    """id -> (chunk, cosine distance до запроса)."""
    if not ids:
        return {}
    distance = ChunkModel.embedding.cosine_distance(query_embedding)
    stmt = (
        select(ChunkModel, distance.label("distance"))
        .join(ChunkModel.document)
        .options(contains_eager(ChunkModel.document))
        .where(ChunkModel.id.in_(ids))
    )
    return {c.id: (c, d) for c, d in session.execute(stmt).all()}


def search_similar_chunks(session: Session, query: str, owner_id: int,
                          limit: int = 3, mode: str | None = None):
    """Возвращает [(chunk, cosine_distance)].
    vector: по расстоянию. keyword/hybrid: порядок по RRF.
    rerank: hybrid-кандидаты, переупорядоченные cross-encoder'ом.
    Число во втором элементе везде - cosine distance (не скор реранкера)."""
    mode = mode or DEFAULT_MODE
    query_embedding = embed_texts([query])[0]

    if mode == "vector":
        return search_vector(session, query_embedding, owner_id, limit)

    kw_ids = search_keyword_ids(session, query, owner_id, CANDIDATES)
    if mode == "keyword":
        fused = rrf([kw_ids])
    elif mode in ("hybrid", "rerank"):
        vec_ids = [c.id for c, _ in search_vector(session, query_embedding, owner_id, CANDIDATES)]
        fused = rrf([vec_ids, kw_ids])
    else:
        raise ValueError(f"unknown mode: {mode}")

    if mode == "rerank":
        from .reranker import rerank  

        pool_ids = [i for i, _ in fused[:RERANK_POOL]]
        loaded = _load_chunks(session, pool_ids, query_embedding)
        pool = [loaded[i] for i in pool_ids if i in loaded]
        return rerank(query, pool, limit)

    top_ids = [i for i, _ in fused[:limit]]
    loaded = _load_chunks(session, top_ids, query_embedding)
    return [loaded[i] for i in top_ids if i in loaded]