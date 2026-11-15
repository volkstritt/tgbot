"""Сборка поискового индекса бота из базы «Альфа-Курса».

Из исходных таблиц (схема public) строятся две плоские таблицы в схеме bot:
  * bot.materials  — единый каталог материалов (курсы, статьи, вебинары, подкасты, документы, термины, калькуляторы);
  * bot.kb_chunks  — база знаний: тексты материалов, нарезанные на фрагменты с полнотекстовым индексом.

В индекс попадают только опубликованные и не удалённые материалы. Тексты уроков платных курсов,
курсов по подписке и закрытых материалов НЕ индексируются: о них бот знает только то, что есть
на публичной карточке (название, описание, цена, условия доступа).
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from typing import Any, Iterable

import asyncpg

from .config import Settings
from .db import SQL_DIR, Database
from .textutil import clean, embed_block_to_text, fix_homoglyphs, split_chunks, strip_html

log = logging.getLogger(__name__)

INDEX_VERSION = "4"
PUBLISHED = "61f12dbc-3cd4-4c14-b64b-1709548b904e"  # Statuses.Title = «Опубликовано»
_ANON_AUTHOR = re.compile(r"^(Автор материала|Эксперт подкаста)\s*\d+$", re.I)

URL_PREFIX = {
    "course": "courses",
    "article": "articles",
    "webinar": "webinars",
    "podcast": "podcasts",
    "document": "documents",
    "glossary": "vocabulary",
    "calculator": "calculators",
}

_FINGERPRINT_SQL = """
SELECT concat_ws('|',
  (SELECT count(*)::text || ':' || coalesce(max("Modified")::text, '') FROM "Courses"),
  (SELECT count(*)::text || ':' || coalesce(max("Modified")::text, '') FROM "Articles"),
  (SELECT count(*)::text || ':' || coalesce(max("Modified")::text, '') FROM "Documents"),
  (SELECT count(*)::text || ':' || coalesce(max("Modified")::text, '') FROM "Glossary"),
  (SELECT count(*)::text || ':' || coalesce(max("Modified")::text, '') FROM "Webinars"),
  (SELECT count(*)::text || ':' || coalesce(max("Modified")::text, '') FROM "Podcasts"),
  (SELECT count(*)::text || ':' || coalesce(max("Modified")::text, '') FROM "Calculators"),
  (SELECT count(*)::text || ':' || coalesce(max("Modified")::text, '') FROM "Lessons"),
  (SELECT count(*)::text FROM "ArticleEmbedItems"),
  (SELECT count(*)::text FROM "LessonEmbedItems"),
  (SELECT count(*)::text FROM "GlossaryEmbedItems"),
  (SELECT count(*)::text FROM "DocumentEmbedItems"),
  (SELECT count(*)::text FROM "ContentSettings"))
"""

_MATERIAL_COLUMNS = (
    "id", "kind", "title", "description", "url", "duration", "access", "cost", "is_partner", "is_closed",
    "is_certified", "level", "audience", "benefits", "authors", "topics", "tags", "industries", "lessons",
    "starts_at", "published", "popularity", "extra",
)


def _authors(raw: str | None) -> str | None:
    """Имена в выгрузке обезличены («Автор материала 001») — такие заглушки не показываем."""
    names = [n.strip() for n in (raw or "").split("|") if n.strip() and not _ANON_AUTHOR.match(n.strip())]
    return ", ".join(dict.fromkeys(names)) or None


def _material(**kw: Any) -> tuple[Any, ...]:
    kw.setdefault("access", "free")
    kw.setdefault("is_partner", False)
    kw.setdefault("is_closed", False)
    kw.setdefault("is_certified", False)
    kw.setdefault("popularity", 0)
    for key in ("topics", "tags", "industries"):
        kw[key] = [fix_homoglyphs(t.strip()) for t in (kw.get(key) or []) if t and t.strip()]
    kw["title"] = clean(kw.get("title")) or "Без названия"
    return tuple(kw.get(col) for col in _MATERIAL_COLUMNS)


class _Builder:
    def __init__(self, src: asyncpg.Connection, base_url: str) -> None:
        self.src = src
        self.base_url = base_url
        self.materials: list[tuple[Any, ...]] = []
        self.chunks: list[tuple[Any, ...]] = []
        self.settings: dict[Any, dict[str, list[str]]] = {}
        self.ratings: dict[Any, int] = {}

    def url(self, kind: str, slug: str | None) -> str | None:
        slug = (slug or "").strip().strip("/")
        return f"{self.base_url}/{URL_PREFIX[kind]}/{slug}/" if slug else None

    def add_chunks(self, material_id: Any, kind: str, title: str, text: str, section: str | None = None) -> None:
        for ord_, (sec, body) in enumerate(split_chunks(text)):
            self.chunks.append((material_id, kind, clean(title), sec or section, body, ord_))

    def meta(self, entity_id: Any, key: str) -> list[str]:
        return self.settings.get(entity_id, {}).get(key, [])

    async def load_settings(self) -> None:
        """Темы, теги (навыки) и отрасли привязаны к материалам через ContentSettings."""
        rows = await self.src.fetch(
            """
            SELECT cs."EntityId" AS id,
              ARRAY(SELECT t."Title"::text FROM "ContentSettingsTopics" x JOIN "Topics" t ON t."Id" = x."TopicId"
                    WHERE x."ContentSettingsId" = cs."Id" AND NOT t."IsDeleted" ORDER BY x."Order") AS topics,
              ARRAY(SELECT t."Title"::text FROM "ContentSettingsTags" x JOIN "Tags" t ON t."Id" = x."TagId"
                    WHERE x."ContentSettingsId" = cs."Id" AND NOT t."IsDeleted" ORDER BY x."Order") AS tags,
              ARRAY(SELECT t."Title"::text FROM "ContentSettingsIndustries" x JOIN "Industries" t ON t."Id" = x."IndustryId"
                    WHERE x."ContentSettingsId" = cs."Id" AND NOT t."IsDeleted" ORDER BY x."Order") AS industries
            FROM "ContentSettings" cs WHERE NOT cs."IsDeleted"
            """
        )
        self.settings = {r["id"]: {"topics": r["topics"], "tags": r["tags"], "industries": r["industries"]} for r in rows}

    async def blocks(self, table: str, fk: str, ids: Iterable[Any]) -> dict[Any, str]:
        """Склеивает блоки контента (*EmbedItems) в текст по каждому материалу."""
        rows = await self.src.fetch(
            f'SELECT "{fk}" AS pid, "Type" AS t, "HtmlContent" AS h, "Params" AS p FROM "{table}" '
            f'WHERE "{fk}" = ANY($1::uuid[]) ORDER BY "{fk}", "Order" NULLS LAST',
            list(ids),
        )
        texts: dict[Any, list[str]] = defaultdict(list)
        for r in rows:
            piece = embed_block_to_text(r["t"], r["h"], r["p"])
            if piece:
                texts[r["pid"]].append(piece)
        return {pid: "\n".join(parts) for pid, parts in texts.items()}

    # ------------------------------------------------------------------ курсы
    async def courses(self) -> None:
        rows = await self.src.fetch(
            """
            SELECT c."Id" AS id, c."Title"::text AS title, c."Description"::text AS description,
                   c."DescriptionAdditional" AS extra, c."Target" AS target, c."Url"::text AS slug,
                   c."Duration" AS duration, c."LessonQuantity" AS lessons, c."Cost" AS cost,
                   c."IsCertified" AS is_certified, c."IsPartner" AS is_partner, c."IsClosed" AS is_closed,
                   c."Published" AS published, ct."Title"::text AS type_title,
                   EXISTS (SELECT 1 FROM "CourseSubscriptions" s WHERE s."CourseId" = c."Id") AS by_subscription,
                   (SELECT min(tb."Cost") FROM "CourseTariffBindings" tb WHERE tb."CourseId" = c."Id") AS tariff_cost,
                   (SELECT count(*) FROM "CourseUserBindings" u WHERE u."CourseId" = c."Id" AND NOT u."IsDeleted") AS popularity,
                   (SELECT string_agg(a."Title"::text, '|' ORDER BY b."Order") FROM "CourseAuthorBindings" b
                      JOIN "Authors" a ON a."Id" = b."AuthorId" WHERE b."CourseId" = c."Id" AND NOT a."IsDeleted") AS authors
            FROM "Courses" c LEFT JOIN "CourseTypes" ct ON ct."Id" = c."TypeId"
            WHERE NOT c."IsDeleted" AND c."StatusId" = $1 AND (c."Published" IS NULL OR c."Published" <= now())
            """,
            PUBLISHED,
        )
        info = defaultdict(lambda: defaultdict(list))
        for r in await self.src.fetch(
            """
            SELECT i."CourseId" AS cid, t."Title"::text AS kind, i."Title"::text AS title, i."Description"::text AS body
            FROM "CourseInfoBindings" i JOIN "CourseInfoTypes" t ON t."Id" = i."CourseInfoTypeId"
            ORDER BY i."CourseId", i."Order" NULLS LAST
            """
        ):
            line = " — ".join(x for x in (clean(r["title"]), clean(r["body"])) if x)
            if line:
                info[r["cid"]][r["kind"]].append(line)
        faq = defaultdict(list)
        for r in await self.src.fetch(
            'SELECT "CourseId" AS cid, "Question" AS q, "Answer" AS a FROM "CourseQuestions" WHERE NOT "IsDeleted" ORDER BY "Order" NULLS LAST'
        ):
            faq[r["cid"]].append(f"Вопрос: {clean(r['q'])}\nОтвет: {clean(r['a'])}")

        open_courses: dict[Any, str] = {}
        for r in rows:
            cost = r["cost"] if r["cost"] is not None else r["tariff_cost"]
            type_title = (r["type_title"] or "").lower()
            if cost or "платн" in type_title:
                access = "paid"
            elif r["by_subscription"] or "подписк" in type_title:
                access = "subscription"
            else:
                access = "free"  # по разъяснению организаторов Courses.Cost = NULL — бесплатный курс
            is_closed = bool(r["is_closed"]) or "закрыт" in type_title
            industries = self.meta(r["id"], "industries")
            level = "advanced" if "С опытом" in industries else "beginner" if "Без опыта" in industries else None
            audience = "; ".join(info[r["id"]].get("Кому подойдет", [])) or clean(r["target"]) or None
            benefits = "; ".join(info[r["id"]].get("Что вы получите от обучения", [])) or None
            title = clean(r["title"])
            self.materials.append(_material(
                id=r["id"], kind="course", title=title, description=clean(r["description"]),
                url=self.url("course", r["slug"]), duration=clean(r["duration"]) or None, access=access,
                cost=cost or None, is_partner=bool(r["is_partner"]), is_closed=is_closed,
                is_certified=bool(r["is_certified"]), level=level, audience=audience, benefits=benefits,
                authors=_authors(r["authors"]), topics=self.meta(r["id"], "topics"), tags=self.meta(r["id"], "tags"),
                industries=[i for i in industries if i not in ("С опытом", "Без опыта")],
                lessons=r["lessons"], published=r["published"], popularity=r["popularity"], extra=clean(r["extra"]) or None,
            ))
            # Публичная карточка курса — в базу знаний (для любого типа доступа).
            card = "\n".join(x for x in (
                clean(r["description"]), clean(r["extra"]),
                f"Кому подойдёт: {audience}" if audience else "",
                f"Что даёт курс: {benefits}" if benefits else "",
                "\n".join(faq[r["id"]]),
            ) if x)
            self.add_chunks(r["id"], "course", title, card, section="О курсе")
            if access == "free" and not is_closed:
                open_courses[r["id"]] = title

        # Тексты уроков — только для открытых бесплатных курсов.
        if open_courses:
            lessons = await self.src.fetch(
                """
                SELECT b."CourseId" AS cid, l."Id" AS lid, l."Title"::text AS title, l."Description" AS description
                FROM "CourseLessonBindings" b JOIN "Lessons" l ON l."Id" = b."LessonId"
                WHERE b."CourseId" = ANY($1::uuid[]) AND NOT l."IsGroup" AND NOT l."IsDeleted"
                  AND NOT coalesce(b."IsDeleted", false) AND NOT coalesce(b."IsClosed", false)
                ORDER BY b."CourseId", b."Order" NULLS LAST
                """,
                list(open_courses),
            )
            texts = await self.blocks("LessonEmbedItems", "LessonId", {r["lid"] for r in lessons})
            for r in lessons:
                body = "\n".join(x for x in (strip_html(r["description"]), texts.get(r["lid"], "")) if x)
                if body:
                    self.add_chunks(r["cid"], "course", open_courses[r["cid"]], body, section=f"Урок «{clean(r['title'])}»")

    # ----------------------------------------------------------------- статьи
    async def articles(self) -> None:
        rows = await self.src.fetch(
            """
            SELECT a."Id" AS id, a."Title"::text AS title, a."Description"::text AS description,
                   a."CardDescription" AS card, a."Url"::text AS slug, a."Duration" AS duration,
                   a."Published" AS published, a."IsClosed" AS is_closed, s."Title"::text AS subject,
                   coalesce(
                     (SELECT string_agg(au."Title"::text, '|' ORDER BY b."Order") FROM "ArticleAuthorBindings" b
                        JOIN "Authors" au ON au."Id" = b."AuthorId" WHERE b."ArticleId" = a."Id" AND NOT au."IsDeleted"),
                     (SELECT au."Title"::text FROM "Authors" au WHERE au."Id" = a."AuthorId" AND NOT au."IsDeleted")) AS authors,
                   (SELECT count(*) FROM "RecommendedItems" ri WHERE ri."ItemId" = a."Id") AS popularity
            FROM "Articles" a LEFT JOIN "ArticleSubjects" s ON s."Id" = a."SubjectId" AND NOT s."IsDeleted"
            WHERE NOT a."IsDeleted" AND a."StatusId" = $1 AND a."IsPublic"
              AND (a."Published" IS NULL OR a."Published" <= now())
            """,
            PUBLISHED,
        )
        texts = await self.blocks("ArticleEmbedItems", "ArticleId", [r["id"] for r in rows if not r["is_closed"]])
        for r in rows:
            title = clean(r["title"])
            description = clean(r["description"]) or clean(r["card"])
            topics = ([r["subject"]] if r["subject"] else []) + self.meta(r["id"], "topics")
            self.materials.append(_material(
                id=r["id"], kind="article", title=title, description=description, url=self.url("article", r["slug"]),
                duration=clean(r["duration"]) or None, is_closed=bool(r["is_closed"]), authors=_authors(r["authors"]),
                topics=list(dict.fromkeys(topics)), tags=self.meta(r["id"], "tags"),
                industries=self.meta(r["id"], "industries"), published=r["published"], popularity=r["popularity"],
            ))
            if r["is_closed"]:
                continue  # закрытые статьи во внешнюю LLM не передаём
            body = "\n".join(x for x in (description, texts.get(r["id"], "")) if x)
            if body:
                self.add_chunks(r["id"], "article", title, body)

    # --------------------------------------------------------------- вебинары
    async def webinars(self) -> None:
        rows = await self.src.fetch(
            """
            SELECT w."Id" AS id, w."Title"::text AS title, w."Description"::text AS description,
                   w."DescriptionExt" AS extra, w."Url"::text AS slug, w."Duration" AS duration,
                   w."StartsAt" AS starts_at, w."IsClosed" AS is_closed,
                   (SELECT string_agg(a."Title"::text, '|' ORDER BY b."Order") FROM "WebinarAuthorBindings" b
                      JOIN "Authors" a ON a."Id" = b."AuthorId" WHERE b."WebinarId" = w."Id" AND NOT a."IsDeleted") AS authors,
                   (SELECT string_agg(i."Title"::text, '; ' ORDER BY i."Order") FROM "WebinarInfoBindings" i
                      WHERE i."WebinarId" = w."Id") AS program
            FROM "Webinars" w WHERE NOT w."IsDeleted" AND w."StatusId" = $1
            """,
            PUBLISHED,
        )
        for r in rows:
            title, program = clean(r["title"]), clean(r["program"])
            self.materials.append(_material(
                id=r["id"], kind="webinar", title=title, description=clean(r["description"]),
                url=self.url("webinar", r["slug"]), duration=clean(r["duration"]) or None,
                is_closed=bool(r["is_closed"]), authors=_authors(r["authors"]), benefits=program or None,
                topics=self.meta(r["id"], "topics"), tags=self.meta(r["id"], "tags"),
                industries=self.meta(r["id"], "industries"), starts_at=r["starts_at"], published=r["starts_at"],
                extra=clean(r["extra"]) or None,
            ))
            card = "\n".join(x for x in (clean(r["description"]), clean(r["extra"]), f"Темы вебинара: {program}" if program else "") if x)
            self.add_chunks(r["id"], "webinar", title, card, section="О вебинаре")

    # --------------------------------------------------------------- подкасты
    async def podcasts(self) -> None:
        rows = await self.src.fetch(
            """
            SELECT p."Id" AS id, p."Title"::text AS title, p."Description"::text AS description,
                   p."DescriptionExt" AS extra, p."Url"::text AS slug, p."Duration" AS duration, p."Cost" AS cost,
                   p."Published" AS published, p."IsClosed" AS is_closed,
                   EXISTS (SELECT 1 FROM "PodcastSubscriptions" s WHERE s."PodcastId" = p."Id") AS by_subscription,
                   (SELECT string_agg(x.name, '|') FROM (
                        SELECT a."Title"::text AS name FROM "PodcastAuthorBindings" b JOIN "Authors" a ON a."Id" = b."AuthorId"
                         WHERE b."PodcastId" = p."Id" AND NOT a."IsDeleted"
                        UNION ALL SELECT e."Title"::text FROM "PodcastExperts" e WHERE e."PodcastId" = p."Id") x) AS authors,
                   (SELECT string_agg(concat_ws(' — ', d."Title", d."Description"), '; ' ORDER BY d."Order")
                      FROM "PodcastDetails" d WHERE d."PodcastId" = p."Id") AS program
            FROM "Podcasts" p WHERE NOT p."IsDeleted" AND p."StatusId" = $1
            """,
            PUBLISHED,
        )
        for r in rows:
            title, program = clean(r["title"]), clean(r["program"])
            access = "paid" if r["cost"] else "subscription" if r["by_subscription"] else "free"
            self.materials.append(_material(
                id=r["id"], kind="podcast", title=title, description=clean(r["description"]),
                url=self.url("podcast", r["slug"]), duration=clean(r["duration"]) or None, access=access,
                cost=r["cost"] or None, is_closed=bool(r["is_closed"]), authors=_authors(r["authors"]),
                benefits=program or None, topics=self.meta(r["id"], "topics"), tags=self.meta(r["id"], "tags"),
                industries=self.meta(r["id"], "industries"), published=r["published"], extra=clean(r["extra"]) or None,
            ))
            card = "\n".join(x for x in (clean(r["description"]), clean(r["extra"]), f"О чём выпуск: {program}" if program else "") if x)
            self.add_chunks(r["id"], "podcast", title, card, section="О подкасте")

    # -------------------------------------------------------------- документы
    async def documents(self) -> None:
        rows = await self.src.fetch(
            """
            SELECT d."Id" AS id, d."Title"::text AS title, d."Description"::text AS description, d."Url"::text AS slug,
                   d."Extension" AS ext, d."Published" AS published, t."Title"::text AS type_title,
                   (SELECT count(*) FROM "RecommendedItems" ri WHERE ri."ItemId" = d."Id") AS popularity
            FROM "Documents" d LEFT JOIN "DocumentTypes" t ON t."Id" = d."TypeId" AND NOT t."IsDeleted"
            WHERE NOT d."IsDeleted" AND d."StatusId" = $1
            """,
            PUBLISHED,
        )
        texts = await self.blocks("DocumentEmbedItems", "DocumentId", [r["id"] for r in rows])
        for r in rows:
            title, description = clean(r["title"]), strip_html(r["description"])
            self.materials.append(_material(
                id=r["id"], kind="document", title=title, description=clean(r["description"]),
                url=self.url("document", r["slug"]), duration=(r["ext"] or "").strip(". ").lower() or None,
                topics=([r["type_title"]] if r["type_title"] else []) + self.meta(r["id"], "topics"),
                tags=self.meta(r["id"], "tags"), published=r["published"], popularity=r["popularity"],
            ))
            body = "\n".join(x for x in (description, texts.get(r["id"], "")) if x)
            if body:
                self.add_chunks(r["id"], "document", f"Шаблон документа: {title}", body)

    # ---------------------------------------------------------------- словарь
    async def glossary(self) -> None:
        rows = await self.src.fetch(
            """
            SELECT g."Id" AS id, g."Title"::text AS title, g."Description"::text AS description,
                   g."Url"::text AS slug, g."Duration" AS duration, g."Published" AS published
            FROM "Glossary" g WHERE NOT g."IsDeleted" AND g."StatusId" = $1
            """,
            PUBLISHED,
        )
        texts = await self.blocks("GlossaryEmbedItems", "GlossaryId", [r["id"] for r in rows])
        for r in rows:
            title, description = clean(r["title"]), clean(r["description"])
            self.materials.append(_material(
                id=r["id"], kind="glossary", title=title, description=description, url=self.url("glossary", r["slug"]),
                duration=clean(r["duration"]) or None, published=r["published"], topics=["Словарь"],
            ))
            body = "\n".join(x for x in (description, texts.get(r["id"], "")) if x)
            if body:
                self.add_chunks(r["id"], "glossary", f"Термин «{title}»", body)

    # ----------------------------------------------------------- калькуляторы
    async def calculators(self) -> None:
        rows = await self.src.fetch(
            'SELECT "Id" AS id, "Title"::text AS title, "Description" AS description, "Url" AS slug '
            'FROM "Calculators" WHERE NOT "IsDeleted" ORDER BY "Order" NULLS LAST'
        )
        for r in rows:
            title = clean(r["title"])
            self.materials.append(_material(
                id=r["id"], kind="calculator", title=title, description=clean(r["description"]),
                url=self.url("calculator", r["slug"]), topics=["Калькуляторы"],
            ))
            if clean(r["description"]):
                self.add_chunks(r["id"], "calculator", title, clean(r["description"]), section="Онлайн-калькулятор")

    async def links(self) -> list[tuple[Any, Any, int]]:
        """«Похожие материалы», размеченные редакцией платформы (RecommendedItems)."""
        rows = await self.src.fetch('SELECT "Id" AS src, "ItemId" AS dst, coalesce("Order", 0) AS ord FROM "RecommendedItems"')
        known = {m[0] for m in self.materials}
        seen: set[tuple[Any, Any]] = set()
        result = []
        for r in rows:
            key = (r["src"], r["dst"])
            if r["src"] in known and r["dst"] in known and r["src"] != r["dst"] and key not in seen:
                seen.add(key)
                result.append((r["src"], r["dst"], r["ord"]))
        return result


async def build_index(db: Database, cfg: Settings, force: bool = False) -> bool:
    """Пересобирает индекс, если данные платформы изменились. Возвращает True, если была пересборка."""
    async with db.catalog.acquire() as src:
        fingerprint = f"v{INDEX_VERSION}|{cfg.site_base_url}|" + (await src.fetchval(_FINGERPRINT_SQL) or "")
        ready = await db.store.fetchval("SELECT to_regclass('bot.kb_chunks') IS NOT NULL AND to_regclass('bot.materials') IS NOT NULL")
        current = await db.store.fetchval("SELECT value FROM bot.meta WHERE key = 'index_fingerprint'")
        if ready and current == fingerprint and not force:
            log.info("Индекс актуален, пересборка не нужна")
            return False

        log.info("Собираю поисковый индекс из базы «Альфа-Курса»…")
        builder = _Builder(src, cfg.site_base_url)
        await builder.load_settings()
        await builder.courses()
        await builder.articles()
        await builder.webinars()
        await builder.podcasts()
        await builder.documents()
        await builder.glossary()
        await builder.calculators()
        links = await builder.links()
        subscription = await src.fetchrow(
            """
            SELECT s."Title"::text AS title, s."Url" AS slug,
                   (SELECT min(coalesce(nullif(t."DiscountCost", 0), t."Cost")) FROM "SubscriptionTariffs" t
                     WHERE t."SubscriptionId" = s."Id") AS price
            FROM "Subscription" s WHERE NOT s."IsDeleted" ORDER BY s."IsMain" DESC LIMIT 1
            """
        )

    async with db.store.acquire() as dst:
        await dst.execute((SQL_DIR / "index.sql").read_text(encoding="utf-8"))
        await dst.copy_records_to_table("materials_new", schema_name="bot", records=builder.materials, columns=_MATERIAL_COLUMNS)
        await dst.copy_records_to_table(
            "kb_chunks_new", schema_name="bot", records=builder.chunks,
            columns=("material_id", "kind", "title", "section", "content", "ord"),
        )
        await dst.copy_records_to_table("material_links_new", schema_name="bot", records=links, columns=("src_id", "dst_id", "ord"))
        await dst.execute(
            """
            UPDATE bot.materials_new SET tsv =
                setweight(to_tsvector('russian', coalesce(title, '')), 'A') ||
                setweight(to_tsvector('russian', array_to_string(topics || tags || industries, ' ')), 'B') ||
                setweight(to_tsvector('russian', concat_ws(' ', description, audience, benefits, extra)), 'C');
            UPDATE bot.kb_chunks_new SET tsv =
                setweight(to_tsvector('russian', concat_ws(' ', title, section)), 'A') ||
                setweight(to_tsvector('russian', content), 'C');
            """
        )
        # Частоты лексем нужны для оценки, насколько найденные фрагменты покрывают вопрос.
        await dst.execute(
            "INSERT INTO bot.kb_lexemes_new (word, ndoc) SELECT word, ndoc FROM ts_stat('SELECT tsv FROM bot.kb_chunks_new')"
        )
        async with dst.transaction():
            await dst.execute(
                """
                DROP TABLE IF EXISTS bot.materials, bot.kb_chunks, bot.material_links, bot.kb_lexemes CASCADE;
                ALTER TABLE bot.materials_new RENAME TO materials;
                ALTER TABLE bot.kb_chunks_new RENAME TO kb_chunks;
                ALTER TABLE bot.material_links_new RENAME TO material_links;
                ALTER TABLE bot.kb_lexemes_new RENAME TO kb_lexemes;
                CREATE INDEX ix_materials_tsv ON bot.materials USING gin (tsv);
                CREATE INDEX ix_materials_id ON bot.materials (id);
                CREATE INDEX ix_kb_chunks_tsv ON bot.kb_chunks USING gin (tsv);
                CREATE INDEX ix_kb_chunks_material ON bot.kb_chunks (material_id);
                """
            )
            await dst.execute(
                "INSERT INTO bot.meta (key, value) VALUES ('index_fingerprint', $1), ('index_built_at', now()::text), "
                "('subscription_title', $2), ('subscription_price', $3) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                fingerprint, clean(subscription["title"]) if subscription else None,
                str(subscription["price"]) if subscription and subscription["price"] else None,
            )
        await dst.execute("ANALYZE bot.materials; ANALYZE bot.kb_chunks; ANALYZE bot.kb_lexemes")
    log.info("Индекс собран: материалов %s, фрагментов базы знаний %s", len(builder.materials), len(builder.chunks))
    return True
