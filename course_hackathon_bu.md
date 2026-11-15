# Структура базы `courses_for_bu`

Анализируемый дамп `alfa_course_hackathon.backup` — custom-формат PostgreSQL (`PGDMP`), база **`courses_for_bu`**, сервер-источник PostgreSQL 16.15; версия формата архива 1.16, `pg_dump` 17.6. Схема одна — `public`. В ней **62 таблицы**, **70 внешних ключей**, **143 дополнительных индекса** (107 обычных и 36 уникальных; все btree), а также **62 индекса первичных ключей** и **1 представление**. Итого — 205 индексных структур с учётом индексов первичных ключей. Последовательностей, пользовательских функций, триггеров и enum в дампе нет. Дата создания текущего архива из его заголовка не определяется.

Расширения: `citext` (регистронезависимые строки), `pg_trgm`, `btree_gin`. Индексов по trigram и GIN в дампе нет. Служебная таблица EF Core — `__EFMigrationsHistory` (`MigrationId`, `ProductVersion`).

У большинства основных сущностей есть общий набор полей. Ниже он назван **аудит** и в списках колонок не повторяется; в отдельных таблицах некоторые поля отсутствуют или допускают `NULL`, поэтому для точной nullable-семантики следует сверяться с DDL:

- `Created`, `Modified` — обычно `timestamptz NOT NULL`
- `CreatedById`, `ModifiedById` — обычно `uuid NOT NULL` (пользователя в этой базе нет)
- `IsDeleted` — `boolean`, обязательный
- `Order` — `integer`, обычно необязательный
- `Title` — `citext`, обязательный, если сущность именованная

`UserId` и `GroupId` тоже `uuid` без внешнего ключа: пользователи живут в другой базе. Удаление по умолчанию `RESTRICT`, у дочерних строк контента часто `CASCADE`. Уникальность `Title` и `Url` почти везде частичная: только при `IsDeleted = false`.

По официальному разъяснению экспертов кейса, в таблице `Courses` значение `Cost = NULL` трактуется как **бесплатный курс**. Это правило относится именно к полю `Courses.Cost`; не следует автоматически переносить его на одноимённые поля тарифов и других сущностей.

## Состав текущей версии

По сравнению с исходным архивом в текущей версии отсутствуют 20 таблиц: `Acquirings`, `ArticleSubscriptions`, `ArticleUsers`, `CourseFiles`, `Erids`, `Pages`, `PodcastTariffs`, `PodcastUsers`, `PromoCodeCoursesBindings`, `PromoCodeSubscriptionsBindings`, `PromoCodes`, `Reviews`, `StreamAuthorBindings`, `StreamCourseBindings`, `StreamPrices`, `Streams`, `UserHomeWorks`, `WebinarEvents`, `WebinarSubscriptions`, `WebinarUsers`. Поэтому одноимённые поля, оставшиеся в таблицах (`Courses.AcquiringId`, `Banners.PromoCodeId`, `CourseUserBindings.StreamId`), сохранены как UUID без внешних ключей и не могут быть разрешены через удалённые таблицы. `CourseUserBindings.StreamId` продолжает участвовать в частичных уникальных индексах, но таблицы потоков для расшифровки этих идентификаторов в архиве нет.

В архиве присутствуют определения и секции данных для 62 таблиц; наличие секции `TABLE DATA` само по себе не означает, что таблица содержит хотя бы одну строку.

## Курсы и прохождение

**Courses** — карточка курса. Аудит. Ещё: `Description` citext, `StatusId` → `Statuses`, `Duration` varchar(255), `LessonQuantity` int, `HasLandingPage`, `IsCertified`, `TestId` text, `DescriptionAdditional`, `Url` citext (уникален среди живых), `ImageUrl` varchar(255), `DescriptionTag`, `TitleTag`, `BannerId` → `Banners`, `IsNew`, `Rating` real, `Target`, `VideoUrl`, `HasTrial`, `GroupId`, `Cost` int, `TitleNavigation` varchar(40), `ExternalCss` / `ExternalHtml` / `ExternalJs` text, `Published`, `TypeId` → `CourseTypes`, `NoIndex`, `Code`, `IsRetakeNotAllowed`, `IsClosed`, `ShowHeader`, `ShowFooter`, `IsPartner`, `AcquiringId` uuid без внешнего ключа (таблица `Acquirings` в этой версии отсутствует), `AutoOpenNextLesson`, `PassageMode` int.

**CourseTypes**, **CourseInfoTypes** — справочники названия. Аудит. У типов информации `Title` уникален среди живых.

**CourseAuthorBindings** — PK (`CourseId`, `AuthorId`), `Order`. Оба поля — внешние ключи.

**CourseInfoBindings** — PK `Id`. `CourseId` → `Courses`, `CourseInfoTypeId` → `CourseInfoTypes`, `CourseTariffId` → `CourseTariffBindings` (необязательный), `Title`, `Description`, `IsMain`, `Order`.

**CourseTariffBindings** — PK `Id` (`gen_random_uuid()`). `Title`, `CourseId` → `Courses`, `Cost` int, `Description`, `IsMain`, `Label`. Частичный индекс по `CourseId` где `IsMain = true`.

**CourseLessonBindings** — PK (`CourseId`, `LessonId`). Отдельный уникальный `Id` (`gen_random_uuid()`). `ParentGroupId`, `Order`, `IsTrial`, `ClosedUntil`, `IsClosed`, свой неполный аудит (`Created` / `Modified` необязательные, `Title` text).

**CourseQuestions** — PK `Id`. `CourseId` → `Courses`, `Question`, `Answer`, `Order`. Аудит.

**CourseSubscriptions** — PK (`CourseId`, `SubscriptionId`). Курс удаляется каскадом, подписка — нет.

**CourseUserBindings** — запись пользователя на курс. PK `Id`. `CourseId` → `Courses`, `UserId`, `StreamId` uuid без внешнего ключа (таблица `Streams` в этой версии отсутствует), `SubscriptionId` (без внешнего ключа), `IsCompleted`, `Completed`, `LessonsCompleted`, `IsPaid`, `ContentAccess` int, `BuyingDate`, `Status` smallint, `StudyingStartDate`, `IsDeleted`. Уникальность: (`CourseId`, `UserId`) если потока нет, и (`CourseId`, `UserId`, `StreamId`) если поток есть.

**CourseUserLessonBindings** — PK `Id`. `CourseUserId` → `CourseUserBindings` (каскад), `LessonId` → `Lessons`, `Completed`, `Created`, `ModifiedById`, `StudyingStartDate`.

## Подписки и тарифы

**Subscription** — продукт подписки. Аудит. `Description`, `Url` varchar(255) уникален среди живых, `TitleTag`, `DescriptionTag`, `TitleNavigation`, `ExternalCss` / `ExternalHtml` / `ExternalJs`, `GroupId`, `IsMain` (ровно одна живая основная), `ServiceCode` varchar(64) уникален среди живых непустых, `SuccessPaymentUrl`.

**SubscriptionTariffs** — PK `Id`. `Title`, `Description`, `SubscriptionId` (каскад), `Cost`, `DiscountCost`, `Recurrence`, `RecurrenceValue`, `IsMain`, `Url`. Пара (`SubscriptionId`, `Url`) уникальна. Частичный индекс основной тарифа.

**Banners** / **BannerTypes** — баннер и тип. У баннера аудит плюс `Description`, `UTM`, `ImageUrl` varchar(2000), `Color` varchar(7), `ButtonCaption`, `AdvCode`, `ProductCode`, `MetricTarget`, `VideoUrl`, `Catalog` / `Position` bigint, `Tag`, `TypeId` → `BannerTypes`, `InvertedFont`, `Code`, `DelaySeconds`, `PageUrls` text, `PopupAudience` / `PopupDeviceType` / `PopupPlacement` int, `PromoCodeId` uuid без внешнего ключа (таблица `PromoCodes` в этой версии отсутствует), `ShowEverywhereExcept`.

## Статьи

**Articles** — аудит. `StatusId` → `Statuses`, `Description`, `Duration`, `IsLesson`, `SubjectId` → `ArticleSubjects`, `AuthorId` → `Authors`, `Content`, `Published`, `IsPublic`, `Url` (уникален), `ImageUrl` / `ImageUrl2` / `ImageUrl3`, `IsOld`, `RatingGroupId` → `RatingGroups`, SEO-поля (`DescriptionTag`, `TitleTag`, `TitleNavigation`, `NoIndex`), `IsClosed`, `GroupId`, `TypeId` uuid без внешнего ключа, `InvertedFont`, `CardDescription`, `ContentHeadings`. `Title` и `Url` уникальны среди живых.

**ArticleSubjects** — рубрика. Аудит. `Description`, `IsPublic`, `Url`, `ArticlesCount`. `Title` и `Url` уникальны среди живых.

**ArticleAuthorBindings** — PK (`ArticleId`, `AuthorId`), `Order`. `ArticleId` → `Articles`, `AuthorId` → `Authors`.

**ArticleEmbedItems** — PK `Id`. `ArticleId` (каскад), `Type` int, `HtmlContent`, `Params`, `Order`.

## Подкасты

**Podcasts** — аудит. `Description`, `DescriptionExt`, `Duration`, `Url` (уникален среди живых), `ImageUrl`, `BannerId` → `Banners`, `StatusId` → `Statuses`, `GroupId`, `VideoId` (без внешнего ключа), `Published`, `Rating`, `NoIndex`, SEO-поля, `TypeId` без внешнего ключа, `Cost`, `IsClosed`.

**PodcastAuthorBindings** — PK (`PodcastId`, `AuthorId`), `Order`. `PodcastId` → `Podcasts`, `AuthorId` → `Authors`.

**PodcastDetails** — PK `Id`. `Title` text, `Description`, `IsMain`, `PodcastId` (каскад), `Order`.

**PodcastExperts** — PK `Id`. `Title`, `Position`, `Company`, `PhotoUrl`, `PodcastId` (каскад), `Order`.

**PodcastFiles** — PK (`PodcastId`, `FileId`), `Order`. Внешний ключ только на подкаст.

**PodcastSubscriptions** — PK (`PodcastId`, `SubscriptionId`). `PodcastId` → `Podcasts` (каскад), `SubscriptionId` → `Subscription` (RESTRICT).

## Вебинары

**Webinars** — аудит. `StatusId` (внешнего ключа нет), `Url` уникален среди живых, `Description`, `ImageUrl`, `BannerId` → `Banners`, `StartsAt`, `EndsAt`, `CompletedAt`, SEO-поля, `Rating`, `DescriptionExt`, `NoIndex`, `GroupId`, `TypeId` без внешнего ключа, `IsModerationRequired`, `IsPasswordRequired`, `IsRegistrationRequired`, `StartType` varchar(32), `StateId` uuid без внешнего ключа, `Duration`, `VideoId`, `AdditionalFields` text, `IsClosed`, `IsNotificationsEnabled`, `IsRegistrationEmailEnabled`.

**WebinarAuthorBindings** — PK (`WebinarId`, `AuthorId`), `Order`. `WebinarId` → `Webinars`, `AuthorId` → `Authors`.

**WebinarAuthorsLegacy** — старые авторы внутри вебинара. PK `Id`. `WebinarId` → `Webinars`, `Company`, `ImageUrl`, `Position`, `Title`, `Order`.

**WebinarFiles** — PK (`WebinarId`, `FileId`), `Order`. Каскад по вебинару, на `Files` внешнего ключа нет.

**WebinarInfoBindings** — PK `Id`. `WebinarId` → `Webinars`, `Order`, `Description`, `IsMain`, `Title`.

**WebinarReminderNotifications** — PK `Id`. `WebinarId` → `Webinars`, `Order`, `OffsetValue`, `OffsetUnit`, `IncludePersonalLink`.

## Документы и файлы

**Documents** — аудит. `TypeId` → `DocumentTypes`, `Description`, `Url` (уникален), `ImageUrl`, `FileId` → `Files`, `FileIdNew` без внешнего ключа, SEO-поля, `NoIndex`, `DownloadTargetIdentifier`, `SharingTargetIdentifier`, `Extension` varchar(7), `Size`, `Published`, `StatusId` → `Statuses`. `Title` тоже уникален среди живых.

**DocumentTypes** — аудит. `Description`, `Url`, `DocumentsCount`. `Title` и `Url` уникальны среди живых.

**DocumentBindings** — PK (`DocumentId`, `LinkedDocumentId`), `Order`. Оба поля ссылаются на `Documents`.

**DocumentEmbedItems** — PK `Id`. `DocumentId` (каскад), `Type`, `HtmlContent`, `Params`, `Order`.

**Files** — аудит. `Size` bigint, `Extension` text, `Url` text. Сюда внешним ключом ссылается только `Documents.FileId`.

## Глоссарий, калькуляторы и лендинги

**Glossary** — аудит. `StatusId` → `Statuses`, `Description`, `Duration`, `Url`, SEO-поля, `Letter`, `AuthorId` → `Authors`, `Published`, `NoIndex`. `Title` и `Url` уникальны среди живых.

**GlossaryEmbedItems** — PK `Id`. `GlossaryId` (каскад), `Type`, `HtmlContent`, `Params`, `Order`.

**Calculators** — аудит. `Url`, SEO-поля, `RatingGroupId` → `RatingGroups`, `NoIndex`, `ImageUrl`, `Description` text. `Title` уникален среди живых.

**CalculatorPages** — аудит. `StatusId` → `Statuses`, `RatingGroupId` → `RatingGroups`, `Description`, SEO-поля, `Url`, `Published`, `NoIndex`, `ImageUrl`. `Title` и `Url` уникальны среди живых.

**CalculatorPageEmbedItems** — PK `Id`. `CalculatorPageId` (каскад), `Type`, `HtmlContent`, `Params`, `Order`.

**Landings** — посадочная страница. Аудит. `StatusId` → `Statuses`, `Url` (уникален), `Description`, `ImageUrl`, SEO-поля, `VideoUrl`, `Code`, `NoIndex`, `Published`, `HideFromCatalog`, `Rating`, `Layout` int, `ShowHeader`, `ShowFooter`, внешние html/css/js, `InfoBindings` / `Questions` / `Reviews` jsonb, `VideoId`, `Duration`, `LandingImageUrl`, `LandingDescription`.

## Настройки витрины, темы, теги, отрасли

**ContentSettings** — настройки сущности витрины. Аудит. `EntityId` + `EntityTypeId` уникальны вместе (полиморфная ссылка, внешнего ключа нет), `StatusId` и `TypeId` тоже без внешнего ключа, `Published`. `Title` необязательный.

**ContentSettingsTopics** — PK (`ContentSettingsId`, `TopicId`), `Order`. Настройки — каскад, тема — нет.

**ContentSettingsTags** — PK (`ContentSettingsId`, `TagId`), `Order`.

**ContentSettingsIndustries** — PK (`ContentSettingsId`, `IndustryId`), `Order`.

**Topics** — тема (индексы исторически называются `IX_CourseSubjects_*`). Аудит. `Description`, `IsPublic`, `Color`, `Url`, `ImageUrl`, счётчики `PaidCount`, `PrivateCount`, `PublicCount`, `SubscriptionCount`. `Title` и `Url` уникальны среди живых.

**Tags** — тег контента (уникальный индекс названия называется `IX_CourseSkills_Title`). Аудит. `Color` varchar(7), `Icon` text, `Url` уникален среди живых.

**Industries** — отрасль (индекс названия называется `IX_Stages_Title`). Аудит. `Url` уникален среди живых, `Title` тоже.

**Authors** — автор. Аудит. `Description`, `ImageUrl`, `ImageVerticalUrl`, `DescriptionTag`, `TitleTag`, `VideoUrl`, `TitleNavigation`, `DescriptionExt`, `Url` varchar(64), `NoIndex`, `ShowOnMainPage`, `Label1` / `Label2` / `Label3`.

## Рейтинги и отзывы

**RatingGroups** — аудит. `Question` varchar(255). `Title` уникален среди живых. На группу ссылаются статьи, уроки, калькуляторы и страницы калькуляторов.

**Ratings** — шкала внутри группы. Аудит. `Value` smallint, `Question`, `RatingGroupId` → `RatingGroups`.

**RatingTags** — теги оценки (индекс `IX_Tags_Title`). Аудит. `IsSystem`.

**RatingTagBindings** — PK (`RatingId`, `TagId`), `Order`. `RatingId` → `Ratings`, `TagId` → `RatingTags`.

**UserRatings** — оценка пользователя. PK `Id`. `Value` smallint, `UserId`, полиморфные `EntityId` + `EntityTypeId` (без внешнего ключа), `IP`, `EntityUrl`, неполный аудит.

**UserRatingTagsBindings** — PK (`UserRatingId`, `TagId`), `Text` varchar(500). `UserRatingId` → `UserRatings`, `TagId` → `RatingTags` (это `RatingTags`, не `Tags`).

**RecommendedItems** — рекомендация. PK (`Id`, `ItemId`, `ItemTypeId`). `CreatedAtUtc`, `Order`, `CourseId` без внешнего ключа.

## Уроки

**Lessons** — PK `Id`. `Title`, `Description`, `IsGroup`, `Content`, `RatingGroupId` → `RatingGroups`, `TypeId` → `LessonTypes`, `TitleNavigation`, `Duration`. Аудит с дефолтами `-infinity` и нулевым uuid.

**LessonTypes** — аудит. `Title` уникален среди живых.

**LessonEmbedItems** — PK `Id`. `LessonId` (каскад), `Type` int, `HtmlContent`, `Params`, `Order`.

## Справочник статусов и представление

**Statuses** — только `Id` uuid и `Title` citext. Внешние ключи на неё есть у `Courses`, `Articles`, `Documents`, `Glossary`, `Landings`, `CalculatorPages` и `Podcasts`. У `Webinars` и `ContentSettings` поле `StatusId` есть, но внешнего ключа нет. Таблицы `Pages` и `PromoCodes` в этой версии отсутствуют; `Calculators` на `Statuses` не ссылается.

**vw_SubscriptionCatalog** — объединение трёх веток опубликованного контента. Колонки одни: `Id`, `EntityTypeId`, `EntityType`, `Title`, `ImageUrl`, `Description`, `Duration`, `Url`, `TypeId`, `Type`, `SubjectId`, `Subject`, `StageId`, `Stage`, `IsDeleted`, `Date`, `xmin` (в представлении всегда 0).

| Ветка | Откуда строки | `EntityType` | Тема | «Стадия» |
| --- | --- | --- | --- | --- |
| 1 | `Landings` + `ContentSettings` того же id и типа `c8f3a1d4-7e2b-4c9f-a618-5d3e9b0f2a47` + `CourseTypes` | Курс | первый `ContentSettingsTopics` | первая `ContentSettingsIndustries` |
| 2 | `Podcasts` | Подкаст | первый топик настроек | `Statuses.Title` по статусу подкаста |
| 3 | `Articles` | Статья | `ArticleSubjects` | первая отрасль из настроек |

Во всех ветках остаются строки с `IsDeleted = false` и `StatusId = 61f12dbc-3cd4-4c14-b64b-1709548b904e`. У лендингов дополнительно `HideFromCatalog = false`.

Типы сущностей в представлении:

| `EntityTypeId` | Подпись |
| --- | --- |
| `c8f3a1d4-7e2b-4c9f-a618-5d3e9b0f2a47` | Курс (строки берутся из `Landings`) |
| `142c23e2-bf71-4a73-b12e-6b1b5e4d47cc` | Подкаст |
| `8ede4179-0faf-407d-a4fc-1d94f9a63089` | Статья |
