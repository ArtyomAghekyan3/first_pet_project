"""
Проверка поиска по чанкам (без LLM, быстро и бесплатно).

Запуск из корня проекта:
    python evals/check_similarity.py
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # чтобы работало из папки evals

from sqlalchemy import select

from database import new_session
from moduls import ChunkModel, DocumentsModel
from rag.embeddings import _model
from rag.retrieval import search_similar_chunks

QUOTES = str.maketrans({"«": '"', "»": '"', "“": '"', "”": '"', "„": '"',
                        "–": "-", "—": "-", "−": "-"})


def norm(s: str) -> str:
    s = s.casefold().replace("ё", "е").translate(QUOTES)
    return " ".join(s.split())


def norm_quote(s: str) -> str:
    return norm(s).rstrip(".,;: ")  # финальная пунктуация часто расходится


def requirements(q) -> list[tuple[str, str]]:
    """Список (документ, цитата). Пустой список = в документах ответа нет."""
    ev = q["evidence"]
    if not ev or not q["doc_title"]:
        return []
    if isinstance(ev, str):
        return [(q["doc_title"], norm_quote(ev))]
    return [(x["doc_title"], norm_quote(x["quote"])) for x in ev]


def load_chunks(session, owner_id) -> dict[str, list[str]]:
    stmt = (
        select(DocumentsModel.title, ChunkModel.content)
        .join(ChunkModel.document)
        .where(DocumentsModel.owner_id == owner_id)
    )
    by_title = defaultdict(list)
    for title, content in session.execute(stmt):
        by_title[title].append(content)
    return by_title


def n_tokens(text: str) -> int:
    return len(_model.tokenizer(text)["input_ids"])


def median(values: list[float]) -> float:
    return sorted(values)[len(values) // 2]


def run_eval(owner_id: int = 1, path: str = "evals/questions.json", k: int = 5, deep: int = 50):
    questions = json.load(open(path, encoding="utf-8-sig"))
    max_seq = _model.max_seq_length

    single, multi = [], []                    # single: (ранг, цитата_за_окном), multi: список рангов
    chunking_fail, retrieval_fail = [], []
    gold_dist, unanswerable_dist = [], []     # для подбора порога

    with new_session() as session:
        chunks_by_title = load_chunks(session, owner_id)
        all_chunks = [c for chunks in chunks_by_title.values() for c in chunks]
        too_long = sum(n_tokens(c) > max_seq for c in all_chunks)

        for q in questions:
            reqs = requirements(q)
            result = search_similar_chunks(session, q["question"], owner_id, limit=deep)

            # вопрос без ответа: запоминаем расстояние до лучшего чанка
            if not reqs:
                unanswerable_dist.append(result[0][1])
                continue

            # 1) лежит ли каждая цитата целиком в одном чанке
            missing = [t for t, quote in reqs
                       if not any(quote in norm(c) for c in chunks_by_title.get(t, []))]
            if missing:
                chunking_fail.append((q["id"], missing))
                continue

            # 2) на каком месте выдачи стоит каждая цитата, и видит ли её модель эмбеддингов
            ranks, outside = [], False
            for title, quote in reqs:
                rank = next(
                    (i for i, (chunk, _) in enumerate(result, 1)
                     if chunk.document.title == title and quote in norm(chunk.content)),
                    None,
                )
                ranks.append(rank)
                if rank:
                    gold_dist.append(result[rank - 1][1])

                holder = norm(next(c for c in chunks_by_title[title] if quote in norm(c)))
                end = holder.find(quote) + len(quote)
                if n_tokens(holder[:end]) > max_seq:
                    outside = True  # конец цитаты за пределами окна эмбеддинга

            if any(r is None or r > k for r in ranks):
                top3 = [(chunk.document.title, round(d, 3), chunk.content[:80].replace("\n", " "))
                        for chunk, d in result[:3]]
                retrieval_fail.append((q["id"], q["question"], ranks, top3))

            if len(reqs) == 1:
                single.append((ranks[0], outside))
            else:
                multi.append(ranks)

    # ------------------------------------------------------------ отчёт
    print(f"\nЧанков в БД: {len(all_chunks)}. Окно модели эмбеддингов: {max_seq} токенов.")
    print(f"Чанков длиннее окна (хвост не попадает в эмбеддинг): {too_long}/{len(all_chunks)}")

    print(f"\n== Этап 1. Чанкинг: цитата не лежит целиком ни в одном чанке: {len(chunking_fail)} ==")
    for q_id, docs in chunking_fail:
        print(f"  вопрос {q_id}: {docs}")

    if single:
        ranks = [r for r, _ in single]
        n = len(ranks)
        print(f"\n== Этап 2. Поиск, обычные вопросы: {n} (k={k}) ==")
        print(f"Hit@1:  {sum(r == 1 for r in ranks) / n:.0%}")
        print(f"Hit@{k}:  {sum(r is not None and r <= k for r in ranks) / n:.0%}")
        print(f"MRR:    {sum(1 / r for r in ranks if r) / n:.2f}")
        print(f"Нет даже в топ-{deep}: {sum(r is None for r in ranks)}")

        for name, flag in (("цитата внутри окна", False), ("цитата за окном", True)):
            group = [r for r, outside in single if outside == flag]
            if group:
                hit = sum(r is not None and r <= k for r in group)
                print(f"  {name}: {len(group)} вопросов, Hit@{k} {hit / len(group):.0%}")

    if multi:
        n = len(multi)
        print(f"\n== Multi-hop: {n} ==")
        print(f"Все куски в топ-{k}: {sum(all(r is not None and r <= k for r in rs) for rs in multi) / n:.0%}")
        print(f"Хотя бы один кусок на 1-м месте: {sum(1 in rs for rs in multi) / n:.0%}")

    print(f"\n== Промахи (нужного чанка нет в топ-{k}): {len(retrieval_fail)} ==")
    for q_id, question, ranks, top3 in retrieval_fail:
        print(f"[{q_id}] {question}")
        print(f"   ранги нужных кусков: {ranks}")
        for title, d, preview in top3:
            print(f"   нашёл: {title} d={d} {preview!r}")

    if gold_dist and unanswerable_dist:
        print("\n== Этап 3. Порог релевантности (cosine distance, меньше = ближе) ==")
        print(f"Нужные чанки:      min {min(gold_dist):.2f}, медиана {median(gold_dist):.2f}, max {max(gold_dist):.2f}")
        print(f"Вопросы без ответа (лучший чанк): min {min(unanswerable_dist):.2f}, "
              f"медиана {median(unanswerable_dist):.2f}, max {max(unanswerable_dist):.2f}")
        print("Если max у нужных меньше min у вопросов без ответа, порог можно поставить между ними.")
        print("Если диапазоны пересекаются, одним порогом вопрос не решить.")


if __name__ == "__main__":
    run_eval(owner_id=4,k=5)