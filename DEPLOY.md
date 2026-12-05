# Развёртывание

**Сейчас** сайт живёт на домашнем сервере **mimi** (Beelink) в Docker Compose
за **Cloudflare Tunnel** — так же, как ethnicfestivals, luckyladybloom и
Keleynik. **Render** — прежний дом, приостановлен; его настройки описаны в
конце как запасной вариант. Код один и тот же для обоих.

## mimi (домашний сервер) — сейчас

`docker-compose.yml` (проект `annunciation`) запускает три сервиса, каждый
перезапускается сам (`restart: unless-stopped`), в том числе после
перезагрузки:

- `web` — сайт, собранный из `Dockerfile`: Python 3.11 (как на Render),
  gunicorn 2 воркера × 4 потока, статика собрана в образ (WhiteNoise). При
  каждом старте делает то же, что Build Command на Render: `migrate`, затем
  `seed_parish` (он трогает только пустые поля — правки секретаря остаются).
  Проверка здоровья — `/healthz/` (без базы данных).
  Загруженные файлы — в томе `annunciation_data`, смонтированном в `/data`:
  `/data/media` (фото, PDF расписаний и публикаций) и `/data/private_media`
  (документы служений, PDF поминовений — отдаются только через проверку
  доступа).
- `db` — PostgreSQL 18, данные в томе `annunciation_pgdata`.
- `cloudflared` — туннель. Он сам подключается *наружу* к Cloudflare: порт на
  роутере не открывается, домашний IP не виден. Cloudflare даёт посетителям
  HTTPS и передаёт запросы на `web:8000` с `X-Forwarded-Proto: https` — сайт
  этому заголовку доверяет (`SECURE_PROXY_SSL_HEADER`), петли редиректов нет.

Наружу на mimi не опубликован ни один порт. Настройки и секреты — в
`deploy/.env.prod` (в git не попадает; список ключей — `deploy/env.prod.example`).

Команды ниже выполняются на mimi от пользователя `deploy` (в группе
`docker`), в папке **`/home/deploy/annunciation`**. Имена `annunciation*` и
порт 8050 на mimi больше никем не заняты (8020 — ethnicfestivals,
8030 — luckyladybloom, 8040 — keleinik-web, 8787 — консоль флота).

### 1. Подготовка (для посетителей пока ничего не меняется)

1. **Код.** Репозиторий публичный, ключ не нужен:

   ```bash
   git clone https://github.com/avvaan/annunciation.git /home/deploy/annunciation
   cd /home/deploy/annunciation
   ```

   (Если репозиторий когда-нибудь станет приватным — read-only deploy key и
   алиас в `~/.ssh/config`, как у ethnicfestivals, и `git remote set-url origin
   git@github-annunciation:avvaan/annunciation.git`.)

2. **Настройки.**

   ```bash
   bash deploy/init-env.sh      # создаёт deploy/.env.prod с новым SECRET_KEY и паролем базы
   nano deploy/.env.prod
   ```

   - **`SECRET_KEY` — замените на значение с Render** (Render → веб-сервис →
     Environment). С новым ключом все выйдут из админки и портала служений, а
     уже отправленные ссылки сброса пароля перестанут работать.
   - **`ALLOWED_HOSTS` и `CSRF_TRUSTED_ORIGINS`** — домен сайта (в примере
     `annunciationjax.org` и `www`; проверьте, что это он).
   - `DATABASE_URL`, `PYTHON_VERSION`, `RENDER_*` с Render **не** копировать.
   - `TUNNEL_TOKEN` — на следующем шаге.

3. **Туннель.** Домен должен быть в Cloudflare (DNS). Если он ещё у
   регистратора — сначала добавьте его в Cloudflare (бесплатный план) и
   поменяйте NS у регистратора.

   Cloudflare → **Zero Trust → Networks → Tunnels → Create a tunnel** →
   **Cloudflared** → имя `annunciation` → на странице установки выбрать
   **Docker** и скопировать только токен (длинная строка после `--token`) в
   `TUNNEL_TOKEN=` в `deploy/.env.prod`. Показанную команду не запускать —
   cloudflared запускает compose. Public hostnames пока не добавлять, если
   домен ещё указывает на Render (это шаг 2.5). (Cloudflare время от времени
   переименовывает меню: в новых версиях туннели в **Networks → Connectors**,
   а Public hostnames называются *Published application routes*.)

4. **Собрать образ заранее**, чтобы сам переезд был быстрым:

   ```bash
   docker compose build
   docker compose pull db cloudflared
   ```

### 2. Переезд с Render (тихий час, ~15 минут)

Что на Render (посмотреть в панели):

- **база PostgreSQL** (сервис подключён к ней через `DATABASE_URL`). Она
  работает и при приостановленном веб-сервисе. Бесплатную базу Render удаляет
  через 30 дней после создания — проверьте, что она ещё есть. Версия (Info) —
  не выше 18: `pg_dump` из `postgres:18` читает 16, 17 и 18; если там новее,
  сначала поднимите образ `db` в `docker-compose.yml`;
- **диск** (Settings → Disks, переменная `RENDER_DISK_MOUNT_PATH`, например
  `/var/data`) — если он был, на нём загруженные файлы. Если диска не было,
  файлы лежали на временной файловой системе Render и пропадали при каждом
  деплое — копировать нечего (шаг 2.3 покажет, каких файлов не хватает).

1. **База.** Адрес — Render → база → **Connect → External Database URL**; в
   её *Access Control* должен быть разрешён IP mimi (Render предлагает «Add
   your IP», если открыть панель с mimi; иначе внешний IP mimi —
   `curl -s https://ifconfig.me`).

   ```bash
   cd /home/deploy/annunciation
   mkdir -p ~/backups/annunciation
   docker compose up -d --wait db            # только база, пустая; --wait ждёт, пока она будет готова
   read -rs RENDER_DB_URL                    # вставить External Database URL, Enter (не видно, не в истории)
   docker compose exec -T -e RENDER_DB_URL="$RENDER_DB_URL" db sh -c \
     'pg_dump --format=custom --no-owner --no-acl --dbname="$RENDER_DB_URL"' \
     > ~/backups/annunciation/render-final.dump
   unset RENDER_DB_URL
   docker compose exec -T db pg_restore --list < ~/backups/annunciation/render-final.dump | head -5   # читается
   docker compose exec -T db sh -c \
     'pg_restore --username="$POSTGRES_USER" --dbname="$POSTGRES_DB" --no-owner --no-acl --exit-on-error' \
     < ~/backups/annunciation/render-final.dump && echo RESTORED
   ```

   `render-final.dump` сохраните: это база ровно такой, какой она ушла с Render.

2. **Файлы с диска Render** (только если диск был). Диск доступен, только
   пока сервис работает, поэтому: Render → веб-сервис → **Resume Web Service**
   (на несколько минут). Ключ для SSH с mimi:

   ```bash
   ssh-keygen -t ed25519 -N '' -f ~/.ssh/render_annunciation -C annunciation@mimi
   cat ~/.ssh/render_annunciation.pub    # Render → Account Settings → SSH Public Keys → Add
   ```

   Адрес — Render → веб-сервис → **Connect → SSH** (вида
   `srv-…@ssh.oregon.render.com`). Путь `/var/data` замените на значение
   `RENDER_DISK_MOUNT_PATH`:

   ```bash
   ssh -i ~/.ssh/render_annunciation srv-XXXX@ssh.oregon.render.com \
     'tar -czf - -C /var/data media private_media' > ~/backups/annunciation/render-files.tar.gz
   gzip -t ~/backups/annunciation/render-files.tar.gz && tar -tzf ~/backups/annunciation/render-files.tar.gz | head
   ```

   (Если на диске нет `private_media`, уберите его из команды.) Затем снова
   **Suspend Web Service**.

3. **Запустить сайт и положить файлы.**

   ```bash
   docker compose up -d --wait web                 # миграции, seed_parish, healthy
   docker compose exec -T web tar -xzf - -C /data < ~/backups/annunciation/render-files.tar.gz   # если был диск
   docker compose ps                               # web и db "healthy"
   ```

   Какие файлы база помнит, а на диске их нет (только печатает список):

   ```bash
   docker compose exec -T web python manage.py shell -c 'from django.apps import apps; from django.db.models import FileField; gone = [(m.__name__, o.pk, getattr(o, f.name).name) for m in apps.get_models() for f in m._meta.fields if isinstance(f, FileField) for o in m._default_manager.exclude(**{f.name: ""}).exclude(**{f.name + "__isnull": True}) if not getattr(o, f.name).storage.exists(getattr(o, f.name).name)]; print(len(gone), "files are listed in the database but missing on disk"); [print(" ", *g) for g in gone]'
   ```

   Их нужно будет загрузить в админке заново.

4. **Посмотреть на сайт с самого mimi** (по желанию, до переключения
   домена). Создайте `docker-compose.override.yml` (в git не попадает, compose
   читает его сам):

   ```yaml
   services:
     web:
       ports:
         - "127.0.0.1:8050:8000"
   ```

   ```bash
   docker compose up -d
   curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: annunciationjax.org' -H 'X-Forwarded-Proto: https' http://127.0.0.1:8050/   # 200
   ```

   Без этих двух заголовков сайт ответит 400 или 301 — так и должно быть: он
   ждёт запросов, пришедших через туннель.

5. **Переключить домен на туннель.**
   1. Cloudflare → домен → **DNS → Records**: удалить записи, которые
      указывают на Render (`@` и `www`, CNAME на `….onrender.com` или A).
      Остальное (MX, SPF/DKIM, TXT-проверки) не трогать.
   2. Zero Trust → Tunnels → `annunciation` → **Public hostnames** → добавить
      два, оба тип **HTTP**, URL `web:8000`: `annunciationjax.org` и
      `www.annunciationjax.org`. Cloudflare сам создаст DNS-записи.
   3. Через минуту сайт открывается с mimi. Войти в админку, открыть
      расписание, публикации, страницу духовенства с фото.
   4. По желанию: Cloudflare → **SSL/TLS → Edge Certificates → Always Use
      HTTPS** (сайт и сам переводит http на https).

6. **Бэкапы и автообновления:**

   ```bash
   crontab -e                     # добавить строки из deploy/crontab.example
   bash deploy/backup.sh          # первый бэкап сейчас
   ```

   Первый запуск `autodeploy.sh` запишет работающий коммит как последний
   удачный (`~/annunciation-deploy.ok`), когда `web` будет healthy.

7. **Мониторинг** (по желанию): внешний бесплатный монитор (UptimeRobot и
   т. п.) на `https://annunciationjax.org/healthz/` раз в 5 минут — заметит,
   если упал mimi, домашний интернет или туннель.

8. **Закрыть Render** после недели без проблем: удалить веб-сервис, базу и
   диск (они платные). `render-final.dump`, `render-files.tar.gz` и ночные
   бэкапы остаются на mimi.

**Откат на Render**, если переезд не удался: Render → **Resume Web Service**,
удалить Public hostnames туннеля, вернуть DNS-записи Render из шага 5.1. База
Render при переезде не менялась.

### Automatic updates

Как на Render: коммит в `main` через несколько минут оказывается на сайте.
cron каждые 5 минут запускает `deploy/autodeploy.sh` (строка в
`deploy/crontab.example`). Запуск забирает `origin/main`; если коммит новый —
`git reset --hard` на него, `docker compose up -d --build` (`web` при старте
делает `migrate` и `seed_parish`), ждёт до 5 минут, пока `web` станет
healthy. Успех → коммит становится последним удачным. Неудача → возврат к
последнему удачному коммиту, пересборка и запуск; неудачный коммит больше не
пробуется, следующий коммит в `main` — пробуется. Одновременно работает только
один запуск (`flock`). `deploy/.env.prod` и `docker-compose.override.yml` (в
git не попадают) никогда не трогаются; правки на mimi в отслеживаемых файлах
выбрасываются при следующем обновлении (журнал их называет) — всё, что нужно
только mimi, кладите в `docker-compose.override.yml`.

Откат возвращает код, но не базу: миграции неудачного коммита остаются.
Коммит с миграциями сначала проверяйте локально.

```bash
tail -n 20 ~/annunciation-deploy.log                # что было в последнее время
less ~/annunciation-deploy-build.log                # вывод git и docker последнего обновления
cat ~/annunciation-deploy.ok                        # последний удачный коммит: он и работает
bash /home/deploy/annunciation/deploy/autodeploy.sh # один запуск сейчас
touch ~/annunciation-deploy.paused                  # пауза обновлений
rm ~/annunciation-deploy.paused                     # снять паузу
rm ~/annunciation-deploy.failed                     # попробовать неудачный коммит ещё раз
```

**Откатиться на конкретный коммит** — лучше `git revert` в `main`. Срочно:

```bash
touch ~/annunciation-deploy.paused
cd /home/deploy/annunciation
git log --oneline -15 origin/main
git reset --hard <commit> && docker compose up -d --build && docker compose ps
git rev-parse HEAD > ~/annunciation-deploy.ok       # теперь это последний удачный
```

Паузу держите, пока в `main` не будет исправления. **Если не удался сам
откат** (в журнале `… failed too …`): найти причину (`df -h /`,
`docker compose logs --tail 50 web`), затем
`git reset --hard "$(cat ~/annunciation-deploy.ok)" && docker compose up -d --build`.

Время от времени обновляйте Postgres 18 и cloudflared:
`docker compose pull db cloudflared && docker compose up -d`.

### Бэкапы и восстановление

`deploy/backup.sh` (cron, 04:30) пишет в `~/backups/annunciation/` базу
(`annunciation-ГГГГ-ММ-ДД_ЧЧММ.dump`) и загруженные файлы
(`files-….tar.gz`, весь `/data`), по 14 последних каждого вида. Журнал —
`~/annunciation-backup.log`. Копия вне дома: `sudo apt install rclone`,
`rclone config` (например, Google Drive как `gdrive`), затем
`RCLONE_REMOTE=gdrive:annunciation-backups` в строке crontab.

```bash
bash deploy/restore.sh ~/backups/annunciation/annunciation-2027-01-15_0430.dump   # спросит, сначала сохранит текущую базу
docker compose exec -T web tar -xzf - -C /data < ~/backups/annunciation/files-2027-01-15_0430.tar.gz
```

### Осмотреться на mimi

```bash
docker compose ps                                          # здоровье сервисов
docker compose logs --tail 100 web                         # последние ошибки
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py create_secretary_group
docker compose exec web python manage.py seed_parish --force   # перезаписать стартовые тексты принудительно
```

Почта, как и на Render, не настроена (console backend): письма уходят в лог
контейнера (`docker compose logs web`).

## Двуязычность

Английский каталог переводов лежит в `locale/en/LC_MESSAGES/` — и `.po`,
и **скомпилированный `.mo`**. `.mo` намеренно закоммичен: на образе сборки
может не быть `gettext`, и тогда `compilemessages` не отработает, а английская
версия молча уедет в русский текст. Поэтому ни в Build Command на Render, ни
в `Dockerfile` его нет.

Если правите интерфейсные строки, локально нужен `gettext`:

```
apt-get install -y gettext
python manage.py makemessages -l en --no-location --no-wrap
# перевести пустые msgstr в locale/en/LC_MESSAGES/django.po
python manage.py compilemessages -l en
```

Содержимое (тексты страниц, названия служб, праздники) переводится **не
здесь, а в админке**: у каждого такого поля есть вкладки RU и EN. Пустое
английское поле молча показывает русский текст — это штатный фолбэк
modeltranslation, а не ошибка.

## Что заполнить в админке после запуска

- **Настройки сайта** → фото на первый экран, ссылки Realm.
- **Духовенство** → карточки с портретами.
- **Расписание богослужений** → правила повторяющихся служб, затем действие
  «сгенерировать на 4/8 недель вперёд» и точечная правка под праздники.
- **История прихода**, **Строительный проект**, **Русская школа** → тексты и фото.

## Render — запасной вариант

Так сайт работал до переезда на mimi (сервис сейчас приостановлен). Render не
использует `Dockerfile` и `docker-compose.yml` — только настройки ниже.

### Настройки веб-сервиса

| Поле | Значение |
|---|---|
| Language | Python 3 |
| Branch | `main` |
| Root Directory | оставить пустым |
| Build Command | `pip install -r requirements.txt && python manage.py collectstatic --no-input && python manage.py migrate && python manage.py seed_parish` |
| Start Command | `gunicorn annunciation.wsgi:application` |
| Instance Type | Free — для проверки; на рабочем сайте платный (Free засыпает) |

`collectstatic`, `migrate` и `seed_parish` стоят в Build Command: у Render нет
отдельной фазы release, для Django это стандартный приём.

`seed_parish` заполняет свежую установку данными прихода — адрес, телефон,
почта, типы служб, стартовые тексты «Впервые здесь?» и пожертвований,
**сразу на двух языках**.
Команда **идемпотентна**: при повторном запуске она трогает только пустые поля,
поэтому всё, что секретарь уже поправила в админке, остаётся как есть.
Перезаписать принудительно — `python manage.py seed_parish --force`.

### Переменные окружения

| Ключ | Значение |
|---|---|
| `SECRET_KEY` | случайный (в Render есть кнопка Generate) |
| `DJANGO_DEBUG` | `0` |
| `PYTHON_VERSION` | `3.11.15` |
| `ALLOWED_HOSTS` | можно не задавать — хост `*.onrender.com` подхватывается сам через `RENDER_EXTERNAL_HOSTNAME` |
| `RENDER_DISK_MOUNT_PATH` | путь монтирования диска, например `/var/data` — см. ниже |

### Обязательно после создания сервиса

1. **PostgreSQL.** Без `DATABASE_URL` сайт пишет в SQLite на эфемерный диск, и
   база стирается при каждом деплое. Создать на Render PostgreSQL и подключить
   к сервису — Render сам пропишет `DATABASE_URL`.
2. **Диск для загруженных файлов.** PDF расписаний, документы служений и фото
   тоже лежат на эфемерном диске. Добавить Render Disk (Settings → Disks) и
   задать `RENDER_DISK_MOUNT_PATH` — `MEDIA_ROOT` и `PRIVATE_MEDIA_ROOT`
   переедут туда автоматически. Без диска сайт работает, но загруженные файлы
   пропадают при передеплое.
3. **Суперпользователь.** Через вкладку Shell у сервиса:
   `python manage.py createsuperuser`
4. **Группа «Секретарь»** — для повседневного редактирования без полного
   доступа к админке: `python manage.py create_secretary_group`

