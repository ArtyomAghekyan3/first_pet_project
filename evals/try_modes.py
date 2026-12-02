import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from database import new_session
from rag.retrieval import search_similar_chunks

QUESTION = "До какого времени работает поддержка ДомСтор?"

with new_session() as session:
    for mode in ("vector", "keyword", "hybrid", "rerank"):
        print(f"\n== {mode} ==")
        for chunk, d in search_similar_chunks(session, QUESTION, owner_id=5, limit=5, mode=mode):
            print(f"{d:.3f} | {chunk.document.title} | {chunk.content[:60]!r}")