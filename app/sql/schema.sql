-- Служебная схема бота. Таблицы «Альфа-Курса» (public) бот только читает.
CREATE SCHEMA IF NOT EXISTS bot;

-- Идентификатор пользователя хранится отдельно от сведений о бизнесе:
-- во внешнюю LLM уходят только поля user_profiles (без telegram_id).
CREATE TABLE IF NOT EXISTS bot.users (
    id                    bigserial PRIMARY KEY,
    telegram_id           bigint NOT NULL UNIQUE,
    notifications_enabled boolean NOT NULL DEFAULT true,
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS bot.user_profiles (
    id                 bigserial PRIMARY KEY,
    user_id            bigint NOT NULL UNIQUE REFERENCES bot.users (id) ON DELETE CASCADE,
    city               text,
    timezone           text,
    business_area      text,
    business_stage     text,
    team_size          text,
    business_tasks     text[] NOT NULL DEFAULT '{}',
    learning_interests text[] NOT NULL DEFAULT '{}',
    tax_regime         text,
    onboarding_step    smallint NOT NULL DEFAULT 0,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS bot.dialog_history (
    id            bigserial PRIMARY KEY,
    user_id       bigint NOT NULL REFERENCES bot.users (id) ON DELETE CASCADE,
    scenario      text NOT NULL DEFAULT 'qa',
    message_text  text NOT NULL,
    response_text text,
    created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_dialog_history_user ON bot.dialog_history (user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS bot.notifications (
    id                         bigserial PRIMARY KEY,
    user_id                    bigint NOT NULL REFERENCES bot.users (id) ON DELETE CASCADE,
    title                      text NOT NULL,
    category                   text,
    material_url               text,
    notification_datetime      timestamptz NOT NULL,          -- первый запуск
    repeat_type                text NOT NULL DEFAULT 'once',  -- once|daily|weekdays|weekly|monthly|yearly|custom
    repeat_interval            integer,                       -- для custom: раз в N дней
    status                     text NOT NULL DEFAULT 'active',-- active|sending|paused|sent|done|missed|deleted
    created_at                 timestamptz NOT NULL DEFAULT now(),
    updated_at                 timestamptz NOT NULL DEFAULT now(),
    last_sent_at               timestamptz,
    next_notification_datetime timestamptz
);
CREATE INDEX IF NOT EXISTS ix_notifications_due ON bot.notifications (next_notification_datetime) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS ix_notifications_sending ON bot.notifications (updated_at) WHERE status = 'sending';
CREATE INDEX IF NOT EXISTS ix_notifications_user ON bot.notifications (user_id);

CREATE TABLE IF NOT EXISTS bot.answer_feedback (
    id         bigserial PRIMARY KEY,
    user_id    bigint NOT NULL REFERENCES bot.users (id) ON DELETE CASCADE,
    dialog_id  bigint REFERENCES bot.dialog_history (id) ON DELETE CASCADE,
    rating     smallint NOT NULL,       -- 1 помогло, -1 не помогло
    comment    text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, dialog_id)
);

-- Журнал показанных ссылок: основа для воронки «показ в боте → переход (UTM) → целевое действие».
CREATE TABLE IF NOT EXISTS bot.link_events (
    id          bigserial PRIMARY KEY,
    user_id     bigint REFERENCES bot.users (id) ON DELETE SET NULL,
    material_id uuid,
    kind        text,
    source      text NOT NULL,          -- search|recommendation|consultation|reminder
    url         text,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_link_events_material ON bot.link_events (material_id, created_at);

-- Шаги незавершённого диалога для вебхука. Локальный polling эту таблицу не использует.
CREATE TABLE IF NOT EXISTS bot.dialog_state (
    bot_id                   bigint NOT NULL,
    chat_id                  bigint NOT NULL,
    user_id                  bigint NOT NULL,
    thread_id                bigint NOT NULL DEFAULT 0,
    business_connection_id   text NOT NULL DEFAULT '',
    destiny                  text NOT NULL DEFAULT 'default',
    state                    text,
    data                     jsonb NOT NULL DEFAULT '{}',
    updated_at               timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (bot_id, chat_id, user_id, thread_id, business_connection_id, destiny)
);

-- Уже принятые update_id. Повторный вебхук Telegram не обрабатывается второй раз.
CREATE TABLE IF NOT EXISTS bot.telegram_updates (
    update_id  bigint PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS bot.meta (
    key   text PRIMARY KEY,
    value text
);
