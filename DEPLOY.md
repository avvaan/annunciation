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

Адрес сайта на mimi — **https://annon.citrustack.com** (поддомен citrustack.com).

### 1. Запуск на mimi

Всё одним заходом на mimi, примерно 10 минут. Сайт стартует с чистой базой
(`seed_parish` заполнит адрес, службы и стартовые тексты); данные с Render
переносятся потом — раздел 2.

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
   ```

   `ALLOWED_HOSTS` и `CSRF_TRUSTED_ORIGINS` в нём уже `annon.citrustack.com`.
   Для другого адреса — поменять оба (`nano deploy/.env.prod`).
   `TUNNEL_TOKEN` впишет следующий шаг.

3. **Туннель и DNS-запись** — прямо на mimi, токен никуда не копируется.
   citrustack.com должен быть в вашем аккаунте Cloudflare (DNS); если его там
   нет, страница входа ниже его не покажет — тогда сначала перенесите DNS
   citrustack.com в Cloudflare (и перенесите туда существующие записи сайта
   citrustack на Render) или возьмите поддомен домена, который уже там.

   cloudflared запускается из официального образа; его сертификат и ключи
   туннеля — в **отдельной** папке `~/.cloudflared-annunciation`. Отдельной —
   потому что сертификат привязан к одному домену: с сертификатом
   ethnicfestivals.com из `~/.cloudflared` команда `route dns` создала бы запись
   не в том домене.

   ```bash
   cd /home/deploy/annunciation
   mkdir -p ~/.cloudflared-annunciation
   cf() { docker run --rm -i --user "$(id -u):$(id -g)" -e HOME=/cf \
            -v "$HOME/.cloudflared-annunciation:/cf/.cloudflared" cloudflare/cloudflared:latest "$@"; }
   cf tunnel login                      # печатает ссылку: открыть, войти в Cloudflare, выбрать citrustack.com
   cf tunnel create annunciation        # создаёт туннель, печатает его ID
   cf tunnel route dns annunciation annon.citrustack.com
   sed -i "s|^TUNNEL_TOKEN=.*|TUNNEL_TOKEN=$(cf tunnel token annunciation)|" deploy/.env.prod
   grep -c '^TUNNEL_TOKEN=.' deploy/.env.prod     # 1 = токен на месте
   ```

   `route dns` создаёт CNAME `annon` → туннель; если запись `annon` уже есть,
   команда остановится и скажет об этом — удалите её в Cloudflare →
   citrustack.com → **DNS → Records** и повторите. Куда отправлять
   посетителей (`http://web:8000`), задано в `docker-compose.yml` (`--url`),
   Public hostnames в панели не нужны.

   (Вместо этого можно через панель: Cloudflare → **Zero Trust → Networks →
   Tunnels → Create a tunnel** → **Cloudflared** → имя `annunciation` →
   **Docker** → скопировать только токен после `--token` в `TUNNEL_TOKEN=`;
   затем **Public hostnames** (*Published application routes*) → `annon.citrustack.com`,
   тип **HTTP**, URL `web:8000`.)

4. **Запуск.** Первая сборка — несколько минут; `--wait` ждёт, пока база и
   сайт станут healthy (миграции, `seed_parish`), а туннель — running.

   ```bash
   docker compose up -d --build --wait
   docker compose ps                             # web, db и scheduler "healthy", cloudflared "running"
   docker compose exec web python manage.py createsuperuser
   docker compose exec web python manage.py create_secretary_group
   ```

   Через минуту открывается https://annon.citrustack.com и админка
   https://annon.citrustack.com/admin/.

5. **Бэкапы и автообновления:**

   ```bash
   crontab -e                     # добавить строки из deploy/crontab.example
   bash deploy/backup.sh          # первый бэкап сейчас
   ```

   Первый запуск `autodeploy.sh` запишет работающий коммит как последний
   удачный (`~/annunciation-deploy.ok`), когда `web` будет healthy. С этого
   момента коммит в `main` сам выкатывается на mimi.

6. **Мониторинг** (по желанию): внешний бесплатный монитор (UptimeRobot и
   т. п.) на `https://annon.citrustack.com/healthz/` раз в 5 минут — заметит,
   если упал mimi, домашний интернет или туннель.

### 2. Данные с Render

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

1. **База.** Она **заменит** базу на mimi целиком (вместе с пользователем из
   шага 1.4 — войти можно будет пользователями с Render). Адрес — Render →
   база → **Connect → External Database URL**; в её *Access Control* должен
   быть разрешён IP mimi (внешний IP mimi — `curl -s https://ifconfig.me`).

   ```bash
   cd /home/deploy/annunciation
   mkdir -p ~/backups/annunciation
   read -rs RENDER_DB_URL                    # вставить External Database URL, Enter (не видно, не в истории)
   docker compose exec -T -e RENDER_DB_URL="$RENDER_DB_URL" db sh -c \
     'pg_dump --format=custom --no-owner --no-acl --dbname="$RENDER_DB_URL"' \
     > ~/backups/annunciation/render-final.dump
   unset RENDER_DB_URL
   bash deploy/restore.sh ~/backups/annunciation/render-final.dump   # спросит yes, сначала сохранит текущую базу
   ```

   `render-final.dump` сохраните: это база ровно такой, какой она ушла с
   Render. Затем — `SECRET_KEY` с Render (Render → веб-сервис → Environment),
   чтобы сессии и ссылки сброса пароля остались рабочими:

   ```bash
   nano deploy/.env.prod                     # SECRET_KEY=<значение с Render>
   docker compose up -d --wait               # web перезапустится с новым ключом
   ```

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
   docker compose exec -T web tar -xzf - -C /data < ~/backups/annunciation/render-files.tar.gz
   ```

   (Если на диске нет `private_media`, уберите его из команды.) Затем снова
   **Suspend Web Service**.

3. **Каких файлов не хватает** — база их помнит, а на диске их нет (только
   печатает список):

   ```bash
   docker compose exec -T web python manage.py shell -c 'from django.apps import apps; from django.db.models import FileField; gone = [(m.__name__, o.pk, getattr(o, f.name).name) for m in apps.get_models() for f in m._meta.fields if isinstance(f, FileField) for o in m._default_manager.exclude(**{f.name: ""}).exclude(**{f.name + "__isnull": True}) if not getattr(o, f.name).storage.exists(getattr(o, f.name).name)]; print(len(gone), "files are listed in the database but missing on disk"); [print(" ", *g) for g in gone]'
   ```

   Их нужно будет загрузить в админке заново.

4. **Закрыть Render** после недели без проблем: удалить веб-сервис, базу и
   диск (они платные). `render-final.dump`, `render-files.tar.gz` и ночные
   бэкапы остаются на mimi. До этого Render можно в любой момент вернуть
   кнопкой **Resume Web Service** — при переезде там ничего не менялось.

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

### Регулярные задачи сайта (scheduler)

Задачи самого сайта — расшифровка записей совета и черновики протоколов,
напоминания совету, субботняя пачка записок и т. д. — запускает контейнер
`scheduler` (тот же образ, что `web`, команда `manage.py run_scheduler`).
Список и время — в `core/scheduler.py`, время по Нью-Йорку. Новая задача
приезжает с обычным обновлением: crontab на mimi править не нужно (в нём
остаются только `autodeploy.sh` и `backup.sh`). Задача без нужного ключа
(например, синхронизация ChMeetings без `CHMEETINGS_API_KEY`) пропускается.
Если контейнер перезапустился в момент задачи с `catch_up_hours`, она
выполнится сразу после старта.

```bash
docker compose logs --tail 50 scheduler                              # что запускалось и чем кончилось
docker compose exec scheduler python manage.py run_scheduler --list  # задачи и ближайший запуск
docker compose exec scheduler python manage.py run_scheduler --run send_council_reminders   # одну сейчас
```

Отключить задачу, не трогая код: `SCHEDULER_DISABLED_JOBS=имя1,имя2` в
`deploy/.env.prod`, затем `docker compose up -d`.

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

Открыть сайт с самого mimi, минуя туннель: создайте
`docker-compose.override.yml` (в git не попадает, compose читает его сам):

```yaml
services:
  web:
    ports:
      - "127.0.0.1:8050:8000"
```

```bash
docker compose up -d
curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: annon.citrustack.com' -H 'X-Forwarded-Proto: https' http://127.0.0.1:8050/   # 200
```

Без этих двух заголовков сайт ответит 400 или 301 — так и должно быть: он
ждёт запросов, пришедших через туннель.

Почта: пока в `deploy/.env.prod` нет `EMAIL_HOST`, письма не уходят, а
пишутся в лог контейнера (`docker compose logs web`). Как включить — ниже,
в разделе «Новые разделы: что включить».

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

## Новые разделы: что включить

С сайта St Nina перенесены механизмы (не содержимое): новости, события,
фотогалерея и видео, блог с проповедями и рассылкой, требы и карточка гостя,
счётчик посещений, совет прихода, онлайн-пожертвования и лавка, чат-помощник
и API для телефонного приложения. Всё работает и без ключей: чего нет — то
просто не показывается. Ключи кладутся в `deploy/.env.prod` на mimi (полный
список с пояснениями — `deploy/env.prod.example`), затем
`docker compose up -d` — сайт перезапустится с ними.

| Что | Что задать | Без этого |
|---|---|---|
| **Почта** (уведомления в офис, письма прихожанам, рассылка, напоминания совету) | `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`; адрес офиса — `OFFICE_EMAIL` (иначе e-mail из настроек сайта). Для Gmail — пароль приложения. | письма только в логе |
| **Онлайн-пожертвования, лавка** | `SQUARE_APPLICATION_ID`, `SQUARE_LOCATION_ID`, `SQUARE_ACCESS_TOKEN`. Регулярные пожертвования: один раз `docker compose exec web python manage.py setup_square_subscriptions` и три строки `SQUARE_PLAN_VARIATION_*`, которые она напечатает. | страница пожертвований как была (Realm), лавка без оплаты |
| **Чат-помощник, черновики рассылки, ИИ в лавке** | `ANTHROPIC_API_KEY` | чата на сайте нет, кнопок ИИ в админке нет |
| **Протоколы совета из записей** | `OPENAI_API_KEY` — черновик протокола и запасная расшифровка (Whisper); для точной расшифровки длинных русских записей — ещё `ASSEMBLYAI_API_KEY` или `MODULATE_API_KEY` | записи хранятся, но не расшифровываются |
| **Фото через ImageKit, видео через Bunny** | `IMAGEKIT_*`, `BUNNY_STREAM_*` | фото с диска mimi, видео — ссылки YouTube |
| **Записи с Mac (amanu)** | `AMANU_INGEST_TOKEN` (см. `AMANU.md`) | приём выключен |
| **API: публикация в блог, рассылки, документы совета, обещания, трапеза** | `BLOG_PUBLISH_TOKEN_SHA256`, `NEWSLETTER_API_TOKEN_SHA256`, `DOCUMENTS_API_TOKEN_SHA256`, `PLEDGES_API_TOKEN_SHA256`, `COFFEE_HOUR_API_TOKEN_SHA256` (SHA-256 токена) | API выключены |
| **ChMeetings** | `CHMEETINGS_API_KEY` | синхронизации нет |
| **Телефонное приложение** | `MOBILE_APP_KEY`; `EXPO_ACCESS_TOKEN` — только при «enhanced push security» | API открыт для чтения, запись без ключа |

**После обновления** — один раз дать секретарю права на новые разделы и,
по желанию, завести обычные служения прихода (хор, алтарники, трапеза…;
существующие не трогаются, всё можно переименовать в админке):

```bash
docker compose exec web python manage.py create_secretary_group
docker compose exec web python manage.py seed_ministries
```

**Портал служений** (`/ministries/`): регистрация прихожан с одобрением
(«Регистрации» в портале и карточка на первой странице админки), личный
кабинет «Мой портал», документы и обсуждения служений, расписание, очередь
дежурств трапезы с напоминаниями, посещаемость, оглашаемые, спонсоры.
Фотографии служения попадают в общую фотогалерею, только если в служении
отмечено «Делиться фотографиями в галерее сайта»; после включения —
`docker compose exec web python manage.py sync_ministry_gallery`.
Заявки в портал совета («Совет прихода» → заявки) — отдельная очередь.

**Что заполнить в админке:** разделы «Новости», «События», «Фотогалерея и
видео» (полки видео — `manage.py seed_video_categories`), «Блог и
проповеди», «Рассылка»; «Чат-помощник прихода» — факты для бота и
включение; «Лавка» — товары (ссылка в подвале появится с первым товаром);
«Совет прихода» — состав и заседания (`create_council_meetings` назначит
их на второе воскресенье месяца). Первая страница админки показывает, что
ждёт ответа: записки, требы, новички, фото на проверку, заказы, заявки.

Регулярные задачи (напоминания, протоколы, субботняя пачка записок)
запускает контейнер `scheduler` — см. «Регулярные задачи сайта».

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

