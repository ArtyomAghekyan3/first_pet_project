"""
Оценка RAG-сервиса.

Запуск из корня проекта:
    python evals/eval_rag.py                                   # questions.json
    python evals/eval_rag.py --questions evals/holdout.json --output evals/results_holdout.json
    python evals/eval_rag.py --limit 5 --concurrency 2 --output evals/results_baseline.json

Что измеряется (отдельно, чтобы понимать, ЧТО именно сломалось):
  1. ПОИСК    - нашёл ли retrieval нужные документы в топ-k (Hit@1, Hit@k, MRR по документам,
                для multi-hop: все ли нужные документы в топ-k).
  2. ЦИТИРОВАНИЕ - сослалась ли модель на нужные документы.
  3. ОТВЕТ    - верен ли ответ по смыслу (LLM-судья сравнивает с reference_answer).
                Для unanswerable "верно" = модель честно сказала, что в документах ответа нет.
  4. Стоимость и скорость: токены, среднее время и p95.

Chunk-level проверка (есть ли цитата в чанке) остаётся в evals/check_similarity.py.
"""
import argparse
import asyncio
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # чтобы работало `python evals/eval_rag.py`

from sqlalchemy import delete  

from database import new_session  
from llm import client, stream_response_from_llm  
from moduls import ChatMessageModel  
from rag.retrieval import search_similar_chunks  
import rag.retrieval as retrieval    

JUDGE_MODEL = "deepseek-flash"

JUDGE_PROMPT = """You grade answers of a RAG system that answers questions about a store's documents.
Compare the ACTUAL answer with the REFERENCE answer.
Reply with JSON only: {"correct": true or false, "reason": "<one short sentence>"}

Rules:
- correct=true if the actual answer states the same key facts as the reference (numbers, terms, deadlines, yes/no).
- Extra harmless details do not make an answer wrong. A contradicting or invented fact does.
- If the reference says the information is NOT in the documents, the actual answer is correct only if it also says
  that the information is missing and does not invent a specific answer.
- If the reference contains a definite answer but the actual answer says the information is missing, it is incorrect."""


# ---------------------------------------------------------------- helpers

def as_list(value: Any) -> list[str]:
    """doc_title бывает None, строкой или списком (multi-hop)."""
    if not value:
        return []
    return [value] if isinstance(value, str) else [str(v) for v in value]


def rank_of(doc: str, retrieved_docs: list[str]) -> int | None:
    """Позиция первого чанка из документа doc в выдаче поиска (с 1), либо None."""
    for i, title in enumerate(retrieved_docs, start=1):
        if title == doc:
            return i
    return None


async def judge(question: str, reference: str, actual: str) -> dict[str, Any]:
    messages = [
        {"role": "system", "content": JUDGE_PROMPT},
        {"role": "user", "content": f"QUESTION: {question}\nREFERENCE: {reference}\nACTUAL: {actual}"},
    ]
    kwargs = dict(
        model=JUDGE_MODEL,
        max_tokens=300,
        response_format={"type": "json_object"},
        messages=messages,
    )
    try:
        try:
            resp = await client.chat.completions.create(
                extra_body={"thinking": {"type": "disabled"}}, **kwargs
            )
        except Exception:
            # если API не принял параметр thinking - пробуем без него
            resp = await client.chat.completions.create(**kwargs)
        data = json.loads(resp.choices[0].message.content)
        return {"correct": bool(data["correct"]), "reason": str(data.get("reason", ""))}
    except Exception as exc:
        # None, а не False: сбой судьи не должен выглядеть как неверный ответ
        return {"correct": None, "reason": f"judge_failed: {exc}"}


def retrieval_metrics(item: dict[str, Any], retrieved_docs: list[str], cited_docs: list[str]) -> dict[str, Any]:
    expected = as_list(item.get("doc_title"))
    if not expected:  # unanswerable: нужных документов нет
        return {"expected_docs": [], "ranks": None, "retrieval_all": None,
                "retrieval_any": None, "best_rank": None, "cited_all": None}

    ranks = {d: rank_of(d, retrieved_docs) for d in expected}
    found = [r for r in ranks.values() if r is not None]
    return {
        "expected_docs": expected,
        "ranks": ranks,
        "retrieval_all": len(found) == len(expected),
        "retrieval_any": bool(found),
        "best_rank": min(found) if found else None,
        "cited_all": all(d in cited_docs for d in expected),
    }


# ---------------------------------------------------------------- one question

async def run_single_question(
    item: dict[str, Any],
    owner_id: int,
    limit: int,
    semaphore: asyncio.Semaphore,
) -> dict[str, Any]:
    q_id = item["id"]
    question = item["question"]
    session_id = f"eval_q{q_id}_{uuid4().hex[:8]}"  # отдельная сессия: истории между вопросами нет

    content_parts: list[str] = []
    sources: list[dict[str, Any]] = []
    usage: dict[str, Any] = {}
    retrieved_docs: list[str] = []

    base = {
        "id": q_id,
        "type": item.get("type"),
        "question": question,
        "doc_title": item.get("doc_title"),
        "evidence": item.get("evidence"),
        "reference_answer": item.get("reference_answer"),
    }

    start = time.perf_counter()
    async with semaphore:
        try:
            with new_session() as session:
                # 1) что вернул поиск - ровно с теми же параметрами, что и в продакшене
                retrieved = await asyncio.to_thread(
                    search_similar_chunks, session, question, owner_id, limit
                )
                retrieved_docs = [chunk.document.title for chunk, _ in retrieved]

                # 2) полный ответ модели
                async for kind, data in stream_response_from_llm(
                    session_id=session_id,
                    content=question,
                    session=session,
                    owner_id=owner_id,
                    limit=limit,
                ):
                    if kind == "content":
                        content_parts.append(data)
                    elif kind == "sources":
                        sources = data or []
                    elif kind == "usage":
                        usage = data or {}

            latency = round(time.perf_counter() - start, 3)
            actual = "".join(content_parts).strip()
            cited_docs = [str(s.get("document", "")) for s in sources]

            verdict = await judge(question, item.get("reference_answer", ""), actual)

            return {
                **base,
                "actual_answer": actual,
                "retrieved_docs": retrieved_docs,
                "cited_docs": cited_docs,
                "sources": sources,
                "usage": usage,
                "latency_sec": latency,
                "judge_correct": verdict["correct"],
                "judge_reason": verdict["reason"],
                **retrieval_metrics(item, retrieved_docs, cited_docs),
                "status": "ok",
                "error": None,
            }
        except Exception as exc:
            return {
                **base,
                "actual_answer": "".join(content_parts).strip(),
                "retrieved_docs": retrieved_docs,
                "cited_docs": [str(s.get("document", "")) for s in sources],
                "sources": sources,
                "usage": usage,
                "latency_sec": round(time.perf_counter() - start, 3),
                "judge_correct": None,
                "judge_reason": None,
                "status": "error",
                "error": f"{type(exc).__name__}: {exc}",
            }


# ---------------------------------------------------------------- report

def pct(a: int, b: int) -> str:
    return f"{a}/{b} ({a / b:.0%})" if b else "n/a"


def p95(values: list[float]) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    return values[min(len(values) - 1, int(0.95 * len(values)))]


def summarize(rows: list[dict[str, Any]], limit: int) -> dict[str, Any]:
    ok = [r for r in rows if r["status"] == "ok"]
    summary: dict[str, Any] = {
        "total": len(rows),
        "ok": len(ok),
        "errors": len(rows) - len(ok),
        "judge_failed": sum(r["judge_correct"] is None for r in ok),
        "k": limit,
    }

    # ответ (по типам)
    by_type: dict[str, list[dict]] = defaultdict(list)
    for r in ok:
        by_type[r["type"]].append(r)
    summary["answer_correct"] = {}
    for t, rs in by_type.items():
        judged = [r for r in rs if r["judge_correct"] is not None]
        summary["answer_correct"][t] = {
            "correct": sum(r["judge_correct"] for r in judged),
            "judged": len(judged),
        }
    all_judged = [r for r in ok if r["judge_correct"] is not None]
    summary["answer_correct_total"] = {
        "correct": sum(r["judge_correct"] for r in all_judged),
        "judged": len(all_judged),
    }

    # поиск: одиночные и multi-hop отдельно
    single = [r for r in ok if len(r.get("expected_docs") or []) == 1]
    multi = [r for r in ok if len(r.get("expected_docs") or []) > 1]
    summary["retrieval_single"] = {
        "n": len(single),
        "hit@1": sum(r["best_rank"] == 1 for r in single),
        f"hit@{limit}": sum(r["best_rank"] is not None for r in single),
        "mrr": round(sum(1 / r["best_rank"] for r in single if r["best_rank"]) / len(single), 3) if single else None,
    }
    summary["retrieval_multi"] = {
        "n": len(multi),
        f"all_docs_in_top{limit}": sum(bool(r["retrieval_all"]) for r in multi),
        "any_doc": sum(bool(r["retrieval_any"]) for r in multi),
    }

    # цитирование
    with_docs = [r for r in ok if r.get("expected_docs")]
    summary["cited_expected_docs"] = {
        "hit": sum(bool(r["cited_all"]) for r in with_docs),
        "n": len(with_docs),
    }

    # unanswerable: сколько раз модель всё же поставила цитаты (промпт требует их не ставить)
    unans = [r for r in ok if not r.get("expected_docs")]
    summary["unanswerable_with_citations"] = {
        "with_citations": sum(bool(r["cited_docs"]) for r in unans),
        "n": len(unans),
    }

    # стоимость и скорость
    lat = [r["latency_sec"] for r in ok]
    summary["latency_avg_sec"] = round(sum(lat) / len(lat), 2) if lat else 0.0
    summary["latency_p95_sec"] = round(p95(lat), 2)
    summary["tokens_total"] = sum((r.get("usage") or {}).get("total_tokens", 0) for r in ok)
    return summary


def print_report(s: dict[str, Any]) -> None:
    k = s["k"]
    print("\n================ Итоги оценки RAG ================")
    print(f"Выполнено без ошибок: {pct(s['ok'], s['total'])}; сбоев судьи: {s['judge_failed']}")

    print("\n-- Ответ (LLM-судья) --")
    for t, v in s["answer_correct"].items():
        print(f"  {t:12} {pct(v['correct'], v['judged'])}")
    tot = s["answer_correct_total"]
    print(f"  {'ВСЕГО':12} {pct(tot['correct'], tot['judged'])}")

    print(f"\n-- Поиск (по документам, k={k}) --")
    rs = s["retrieval_single"]
    if rs["n"]:
        print(f"  обычные вопросы ({rs['n']}): Hit@1 {pct(rs['hit@1'], rs['n'])}, "
              f"Hit@{k} {pct(rs[f'hit@{k}'], rs['n'])}, MRR {rs['mrr']}")
    rm = s["retrieval_multi"]
    if rm["n"]:
        print(f"  multi-hop ({rm['n']}): все документы в топ-{k} {pct(rm[f'all_docs_in_top{k}'], rm['n'])}, "
              f"хотя бы один {pct(rm['any_doc'], rm['n'])}")

    c = s["cited_expected_docs"]
    print(f"\n-- Цитирование --\n  модель сослалась на нужные документы: {pct(c['hit'], c['n'])}")

    u = s["unanswerable_with_citations"]
    if u["n"]:
        print(f"  unanswerable с цитатами (должно быть 0): {u['with_citations']}/{u['n']}")

    print(f"\n-- Скорость и стоимость --\n  среднее {s['latency_avg_sec']} с, p95 {s['latency_p95_sec']} с, "
          f"токенов всего {s['tokens_total']}")
    print("==================================================\n")


# ---------------------------------------------------------------- main

def load_previous_rows(path: Path) -> dict[Any, dict[str, Any]]:
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    rows = raw["rows"] if isinstance(raw, dict) else raw  # поддержка старого формата-списка
    return {
        r["id"]: r for r in rows
        if r.get("status") == "ok" and r.get("judge_correct") is not None
    }


def cleanup_eval_history(owner_id: int) -> None:
    """Удаляет сообщения, которые eval наплодил в chat_messages."""
    with new_session() as db:
        db.execute(
            delete(ChatMessageModel).where(
                ChatMessageModel.owner_id == owner_id,
                ChatMessageModel.session_id.like("eval\\_q%", escape="\\"),
            )
        )
        db.commit()


async def main(args: argparse.Namespace) -> None:
    retrieval.DEFAULT_MODE = args.mode

    questions_path = ROOT / args.questions
    out_path = ROOT / args.output

    raw = json.loads(questions_path.read_text(encoding="utf-8"))
    questions = raw if isinstance(raw, list) else [raw]

    results: dict[Any, dict[str, Any]] = load_previous_rows(out_path) if args.resume else {}
    pending = [q for q in questions if q["id"] not in results]

    print(f"Файл: {args.questions}. Вопросов: {len(questions)}, к запуску: {len(pending)} "
          f"(k={args.limit}, concurrency={args.concurrency}, resume={args.resume})")

    semaphore = asyncio.Semaphore(args.concurrency)
    tasks = [
        asyncio.create_task(run_single_question(q, args.owner_id, args.limit, semaphore))
        for q in pending
    ]

    def dump() -> list[dict[str, Any]]:
        rows = [results[q["id"]] for q in questions if q["id"] in results]
        out_path.write_text(
            json.dumps(
                {
                    "meta": {"questions_file": args.questions, "k": args.limit,
                             "owner_id": args.owner_id, "judge_model": JUDGE_MODEL},
                             "mode": args.mode,
                    "summary": summarize(rows, args.limit),
                    "rows": rows,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return rows

    for coro in asyncio.as_completed(tasks):
        record = await coro
        results[record["id"]] = record
        dump()  # сохраняем после каждого вопроса, чтобы не терять прогресс
        print(f"[id={record['id']:>3}] {record['type']:12} status={record['status']:5} "
              f"correct={record['judge_correct']} best_rank={record.get('best_rank')} "
              f"time={record['latency_sec']}s"
              + (f" ERROR={record['error']}" if record["error"] else ""))

    rows = dump()
    print_report(summarize(rows, args.limit))
    print(f"Результаты: {out_path}")

    if not args.keep_history:
        cleanup_eval_history(args.owner_id)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Оценка RAG")
    parser.add_argument("--questions", default="evals/questions.json")
    parser.add_argument("--output", default="evals/results.json")
    parser.add_argument("--owner-id", type=int, default=5)
    parser.add_argument("--limit", type=int, default=5, help="сколько чанков берём из поиска (k)")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--resume", action="store_true",
                        help="пропустить уже успешно оценённые вопросы из output-файла")
    parser.add_argument("--mode", choices=["vector", "keyword", "hybrid", "rerank"], default="vector")
    parser.add_argument("--keep-history", action="store_true",
                        help="не удалять eval-сообщения из chat_messages")
    asyncio.run(main(parser.parse_args()))