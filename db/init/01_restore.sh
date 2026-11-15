#!/bin/bash
# Выполняется один раз — при создании пустого тома с данными PostgreSQL.
# Повторный старт контейнера этот скрипт не запускает и базу не перезаписывает.
backup=$(ls /backup/*.backup /backup/*.dump 2>/dev/null | head -n 1)
if [ -z "$backup" ]; then
  echo "!!! В смонтированном каталоге /backup нет файла *.backup. Локально это db/database."
  exit 0
fi
echo ">>> Восстанавливаю $backup в базу $POSTGRES_DB"
# pg_restore сообщает о некритичных предупреждениях ненулевым кодом (например, «schema public already exists»),
# поэтому результат проверяем по факту появления строк в Courses.
pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-privileges "$backup" || true
count=$(psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc 'SELECT count(*) FROM "Courses"' 2>/dev/null || echo 0)
count=$(printf '%s' "$count" | tr -d '[:space:]')
echo ">>> Курсов в базе: ${count:-0}"
if [ "${count:-0}" -eq 0 ]; then
  echo "!!! Архив найден, но таблица Courses пуста или недоступна. База не будет считаться готовой."
  exit 1
fi
