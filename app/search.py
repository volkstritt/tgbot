"""Поиск по каталогу и базе знаний на полнотекстовом индексе PostgreSQL (русская морфология).

Запрос разбирается на лексемы, кандидаты ищутся по «ИЛИ», а затем ранжируются по тому, какую долю
«информативности» вопроса (сумма IDF лексем) они покрывают. Эта же доля (coverage) используется,
чтобы честно сказать «в базе знаний ответа нет», а не выдумывать его.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

import asyncpg

_LEXEME_OK = re.compile(r"^[\w\-]+$")
# Служебные слова вопросов, которые русский словарь PostgreSQL не считает стоп-словами.
_FILLER = frozenset(
    "как так котор эт мо сво нужн можн над дела сдела правильн лучш хоч хотел подскаж расскаж объясн пожалуйст "
    "вообщ очен быва прост привет здравств скаж помог интерес вопрос сто могут быт ест нет ил "
    "все улучш помоч совет дальш тепер мен телефон email почт".split()
)
# Как пользователи пишут названия площадок → как они записаны в материалах.
_ALIASES = {
    r"\bвайлдбер\w*|\bвб\b": "Wildberries",
    r"\bозон\w*": "Ozon",
    r"\bавито\b": "Avito Авито",
    r"\bцрм\b|\bсрм\b": "CRM",
    r"\bмаркетплейс\w*": "маркетплейсы Wildberries Ozon",
    r"\bсамозанят\w*": "самозанятый НПД",
    r"\bупрощ[её]нк\w*": "УСН",
    r"\bпатент\w*": "патент ПСН",
    r"\bии\b|\bнейросет\w*": "ИИ нейросети искусственный интеллект",
}


def expand_aliases(text: str) -> str:
    for pattern, value in _ALIASES.items():
        text = re.sub(pattern, value, text, count=1, flags=re.I)
    return text


KINDS = ("course", "article", "webinar", "podcast", "document", "glossary", "calculator")


@dataclass
class Query:
    lexemes: list[str]
    idf: dict[str, float]
    total: float
    unknown: frozenset[str] = frozenset()  # слова, которых в базе знаний нет вообще

    @property
    def tsquery(self) -> str:
        return " | ".join("'" + lex.replace("'", "''") + "'" for lex in self.lexemes)

    def weight(self, matched: Iterable[str]) -> float:
        return sum(self.idf.get(m, 0.0) for m in set(matched))

    def coverage(self, matched: Iterable[str]) -> float:
        return self.weight(matched) / self.total if self.total else 0.0


@dataclass
class Chunk:
    id: int
    material_id: Any
    kind: str
    title: str
    section: str | None
    content: str
    coverage: float
    score: float
    matched: set[str] = field(default_factory=set)


async def make_query(pool: asyncpg.Pool, text: str) -> Query:
    """Лексемы запроса и их веса (редкое слово важнее частого; слово, которого нет в базе, — самое «дорогое»)."""
    raw = await pool.fetchval("SELECT tsvector_to_array(to_tsvector('russian', $1))", expand_aliases(text[:2000])) or []
    lexemes = [lex for lex in raw if _LEXEME_OK.match(lex) and len(lex) > 1 and lex not in _FILLER][:40]
    if not lexemes:
        return Query([], {}, 0.0)
    total_docs = await pool.fetchval("SELECT greatest(reltuples, 1)::bigint FROM pg_class WHERE oid = 'bot.kb_chunks'::regclass") or 1
    freq = {r["word"]: r["ndoc"] for r in await pool.fetch("SELECT word, ndoc FROM bot.kb_lexemes WHERE word = ANY($1::text[])", lexemes)}
    idf = {lex: math.log(1 + total_docs / (freq.get(lex, 0) + 1)) for lex in lexemes}
    # Составные слова («юнит-экономика») дают ещё и части («юнит», «экономика») — не считаем их дважды.
    for lex in lexemes:
        if "-" in lex:
            for part in lex.split("-"):
                if part in idf:
                    idf[part] *= 0.3
    return Query(lexemes, idf, sum(idf.values()), frozenset(lex for lex in lexemes if lex not in freq))


async def search_chunks(
    pool: asyncpg.Pool, text: str, limit: int = 6, kinds: Sequence[str] | None = None, query: Query | None = None
) -> tuple[list[Chunk], float, Query]:
    """Фрагменты базы знаний по запросу. Возвращает (фрагменты, покрытие вопроса лучшими фрагментами, запрос)."""
    q = query or await make_query(pool, text)
    if not q.lexemes:
        return [], 0.0, q
    rows = await pool.fetch(
        """
        WITH q AS (SELECT $1::tsquery AS query),
        cand AS (
            SELECT c.id, c.material_id, c.kind, c.title, c.section, c.content, c.tsv,
                   ts_rank_cd('{0.05, 0.1, 0.4, 1.0}', c.tsv, q.query, 1) AS rank
            FROM bot.kb_chunks c, q
            WHERE c.tsv @@ q.query AND ($3::text[] IS NULL OR c.kind = ANY($3))
            ORDER BY rank DESC LIMIT 250
        )
        SELECT id, material_id, kind, title, section, content, rank,
               ARRAY(SELECT unnest(tsvector_to_array(tsv)) INTERSECT SELECT unnest($2::text[])) AS matched
        FROM cand
        """,
        q.tsquery, q.lexemes, list(kinds) if kinds else None,
    )
    chunks = []
    for r in rows:
        matched = set(r["matched"])
        cov = q.coverage(matched)
        chunks.append(Chunk(r["id"], r["material_id"], r["kind"], r["title"], r["section"], r["content"],
                            cov, cov * (1 + min(float(r["rank"]), 1.0)), matched))
    chunks.sort(key=lambda c: c.score, reverse=True)
    # Не больше двух фрагментов из одного материала — ответу нужны разные источники.
    picked: list[Chunk] = []
    per_material: dict[Any, int] = {}
    for c in chunks:
        if per_material.get(c.material_id, 0) >= 2:
            continue
        per_material[c.material_id] = per_material.get(c.material_id, 0) + 1
        picked.append(c)
        if len(picked) >= limit:
            break
    covered: set[str] = set()
    for c in picked[:3]:
        covered |= c.matched
    best = picked[0].coverage if picked else 0.0
    # Ответ должен опираться на конкретный фрагмент, поэтому вес лучшего фрагмента выше, чем суммарного покрытия.
    coverage = 0.6 * best + 0.4 * q.coverage(covered)
    # Совпало единственное слово из нескольких («погода в Москве» → нашлась только «Москва») — это не ответ.
    if picked and len(q.lexemes) >= 2 and len(picked[0].matched) < 2:
        coverage = min(coverage, 0.4)
    return picked, coverage, q


def _access_sql(access: str | None) -> str:
    return {
        "free": "AND m.access = 'free'",
        "paid": "AND m.access = 'paid'",
        "subscription": "AND m.access = 'subscription'",
        "partner": "AND m.is_partner",
    }.get(access or "", "")


async def search_materials(
    pool: asyncpg.Pool,
    text: str,
    kinds: Sequence[str] | None = None,
    access: str | None = None,
    limit: int = 5,
    exclude: Iterable[Any] = (),
    boost_text: str | None = None,
    level: str | None = None,
    min_coverage: float = 0.0,
) -> list[dict[str, Any]]:
    """Материалы каталога по запросу: учитываются и карточка материала, и его содержимое (фрагменты)."""
    q = await make_query(pool, text)
    if not q.lexemes:
        return []
    kinds_arg = list(kinds) if kinds else None
    own = await pool.fetch(
        """
        WITH q AS (SELECT $1::tsquery AS query)
        SELECT m.id, ts_rank('{0.05, 0.2, 0.5, 1.0}', m.tsv, q.query, 1) AS rank,
               ARRAY(SELECT unnest(tsvector_to_array(m.tsv)) INTERSECT SELECT unnest($2::text[])) AS matched
        FROM bot.materials m, q
        WHERE m.tsv @@ q.query AND ($3::text[] IS NULL OR m.kind = ANY($3))
        ORDER BY rank DESC LIMIT 400
        """,
        q.tsquery, q.lexemes, kinds_arg,
    )
    scores: dict[Any, dict[str, Any]] = {}
    for r in own:
        scores[r["id"]] = {"matched": set(r["matched"]), "rank": float(r["rank"])}
    chunks, _, _ = await search_chunks(pool, text, limit=60, kinds=kinds, query=q)
    for c in chunks:
        entry = scores.setdefault(c.material_id, {"matched": set(), "rank": 0.0})
        entry.setdefault("chunk", set())
        if len(c.matched) > len(entry["chunk"]):
            entry["chunk"] = c.matched
    excluded = {str(i) for i in exclude}
    ids = [i for i in scores if str(i) not in excluded]
    if not ids:
        return []
    boost = await make_query(pool, boost_text) if boost_text else None
    rows = await pool.fetch(
        f"""
        SELECT m.*, ARRAY(SELECT unnest(tsvector_to_array(m.tsv)) INTERSECT SELECT unnest($3::text[])) AS boost_matched
        FROM bot.materials m
        WHERE m.id = ANY($1::uuid[]) AND ($2::text[] IS NULL OR m.kind = ANY($2)) {_access_sql(access)}
        """,
        ids, kinds_arg, boost.lexemes if boost else [],
    )
    now = datetime.now(timezone.utc)
    results = []
    for row in rows:
        s = scores[row["id"]]
        cov = max(q.coverage(s["matched"]), 0.85 * q.coverage(s["matched"] | s.get("chunk", set())))
        if cov < min_coverage:
            continue
        score = cov + 0.3 * min(s["rank"], 1.0)
        item = dict(row)
        if boost and boost.lexemes:  # персонализация: совпадение с задачами и интересами из профиля
            score += 0.25 * boost.coverage(row["boost_matched"])
        if level and row["level"]:
            score += 0.12 if row["level"] == level else -0.08
        if row["published"]:
            age_days = max((now - row["published"]).days, 0)
            score += 0.05 * max(0.0, 1 - age_days / 730)
        score += 0.04 * min(math.log1p(row["popularity"] or 0) / 8, 1.0)
        item["score"], item["coverage"] = score, cov
        results.append(item)
    results.sort(key=lambda m: m["score"], reverse=True)
    if kinds and len(kinds) > 1 and len(results) > limit:
        # Выбрано несколько форматов: сначала лучший материал каждого формата, остальное — по релевантности.
        best_of_kind: dict[str, dict[str, Any]] = {}
        for item in results:
            best_of_kind.setdefault(item["kind"], item)
        top = sorted(best_of_kind.values(), key=lambda m: m["score"], reverse=True)[:limit]
        chosen = {id(m) for m in top}
        top += [m for m in results if id(m) not in chosen][: limit - len(top)]
        return sorted(top, key=lambda m: m["score"], reverse=True)
    return results[:limit]


async def list_materials(
    pool: asyncpg.Pool, kinds: Sequence[str], access: str | None = None, limit: int = 5, exclude: Iterable[Any] = ()
) -> list[dict[str, Any]]:
    """Подборка без текстового запроса: популярное и свежее (холодный старт)."""
    rows = await pool.fetch(
        f"""
        SELECT m.* FROM bot.materials m
        WHERE m.kind = ANY($1::text[]) AND NOT (m.id = ANY($2::uuid[])) {_access_sql(access)}
        ORDER BY (m.kind = 'course') DESC, m.popularity DESC, m.published DESC NULLS LAST, m.title
        LIMIT $3
        """,
        list(kinds), [str(i) for i in exclude], limit,
    )
    return [dict(r) for r in rows]


async def get_material(pool: asyncpg.Pool, material_id: Any) -> dict[str, Any] | None:
    row = await pool.fetchrow("SELECT * FROM bot.materials WHERE id = $1::uuid LIMIT 1", str(material_id))
    return dict(row) if row else None


async def get_materials(pool: asyncpg.Pool, ids: Sequence[Any]) -> list[dict[str, Any]]:
    rows = await pool.fetch("SELECT * FROM bot.materials WHERE id = ANY($1::uuid[])", [str(i) for i in ids])
    by_id = {str(r["id"]): dict(r) for r in rows}
    return [by_id[str(i)] for i in ids if str(i) in by_id]


async def similar_materials(pool: asyncpg.Pool, material: dict[str, Any], limit: int = 4) -> list[dict[str, Any]]:
    """Похожие материалы: сначала связи, заданные редакцией платформы, затем близкие по теме."""
    rows = await pool.fetch(
        """
        SELECT m.* FROM bot.material_links l JOIN bot.materials m ON m.id = l.dst_id
        WHERE l.src_id = $1 ORDER BY l.ord LIMIT $2
        """,
        material["id"], limit,
    )
    result = [dict(r) for r in rows]
    if len(result) < limit:
        text = " ".join([material["title"], *material.get("topics", []), *material.get("tags", [])])
        seen = [material["id"], *[r["id"] for r in result]]
        result += await search_materials(pool, text, limit=limit - len(result), exclude=seen)
    return result
