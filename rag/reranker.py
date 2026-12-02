import os
from functools import lru_cache

from sentence_transformers import CrossEncoder

RERANKER_MODEL = os.getenv("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3")


import threading

_lock = threading.Lock()
_model: CrossEncoder | None = None


def _get_model() -> CrossEncoder:
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                _model = CrossEncoder(RERANKER_MODEL, max_length=512)
    return _model


def rerank(query: str, items: list, top_k: int) -> list:
    """items: [(chunk, cosine_distance)]. Возвращает top_k в порядке убывания релевантности.

    Cross-encoder читает пару (запрос, чанк) целиком, поэтому точнее, чем сравнение
    эмбеддингов, но дороже - гоняем его только по небольшому пулу кандидатов.
    """
    if not items:
        return []
    scores = _get_model().predict(
        [(query, chunk.content) for chunk, _ in items],
        batch_size=16,
    )
    ranked = sorted(zip(items, scores), key=lambda x: float(x[1]), reverse=True)
    return [item for item, _ in ranked[:top_k]]