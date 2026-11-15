-- Поисковый индекс: пересобирается из базы «Альфа-Курса» (см. app/indexer.py).
DROP TABLE IF EXISTS bot.materials_new, bot.kb_chunks_new, bot.material_links_new, bot.kb_lexemes_new CASCADE;

CREATE TABLE bot.materials_new (
    id           uuid NOT NULL,
    kind         text NOT NULL,           -- course|article|webinar|podcast|document|glossary|calculator
    title        text NOT NULL,
    description  text,
    url          text,
    duration     text,
    access       text NOT NULL DEFAULT 'free',  -- free|paid|subscription
    cost         integer,
    is_partner   boolean NOT NULL DEFAULT false,
    is_closed    boolean NOT NULL DEFAULT false,
    is_certified boolean NOT NULL DEFAULT false,
    level        text,                    -- beginner|advanced
    audience     text,
    benefits     text,
    authors      text,
    topics       text[] NOT NULL DEFAULT '{}',
    tags         text[] NOT NULL DEFAULT '{}',
    industries   text[] NOT NULL DEFAULT '{}',
    lessons      integer,
    starts_at    timestamptz,
    published    timestamptz,
    popularity   integer NOT NULL DEFAULT 0,
    extra        text,
    tsv          tsvector,
    PRIMARY KEY (kind, id)
);

CREATE TABLE bot.kb_chunks_new (
    id          bigserial PRIMARY KEY,
    material_id uuid NOT NULL,
    kind        text NOT NULL,
    title       text NOT NULL,
    section     text,
    content     text NOT NULL,
    ord         integer NOT NULL DEFAULT 0,
    tsv          tsvector
);

CREATE TABLE bot.material_links_new (
    src_id   uuid NOT NULL,
    dst_id   uuid NOT NULL,
    ord      integer NOT NULL DEFAULT 0,
    PRIMARY KEY (src_id, dst_id)
);

CREATE TABLE bot.kb_lexemes_new (
    word text PRIMARY KEY,
    ndoc integer NOT NULL
);
