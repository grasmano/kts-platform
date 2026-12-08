# Сторонние компоненты

Реестр по `SECURITY_BASELINE.md` §10. CDN не используется: браузерные библиотеки хранятся в
проекте файлами. Тест `tests/unit/test_third_party.py` сверяет контрольные суммы ниже с файлами в
репозитории, поэтому замена файла без обновления реестра роняет тесты.

## Браузерные библиотеки (файлами в проекте)

| Компонент | Версия | Лицензия | Источник | Файл | SHA-256 |
|---|---|---|---|---|---|
| Bootstrap | 5.3.8 | MIT | перенесён из `kts-logistics-auditor` (`a6955ac`), официальная сборка getbootstrap.com | `app/core/web/static/vendor/bootstrap/css/bootstrap.min.css` | `d85327d99c7a3ee1f9b5d0500d1370acea3ad2db39c163c2f51f232baedbdede` |
| Bootstrap | 5.3.8 | MIT | то же | `app/core/web/static/vendor/bootstrap/js/bootstrap.bundle.min.js` | `e4fd49181388c48ec5040bd3fe66f57c29c8e67fcd8502b3354b96ec7ab47cc7` |
| Bootstrap | 5.3.8 | MIT | то же, текст лицензии | `app/core/web/static/vendor/bootstrap/LICENSE` | `4620c84ad5ce8602ff65640ed6b7c8b78ebb9e036584f0ebc1ccc88206a4bb51` |
| Tabler | 1.8.2 | MIT | npm `@tabler/core@1.8.2`, `dist/css/tabler.min.css` без изменений; целостность пакета сверена с реестром (sha512-81QEqbxAVnUX…Zip0juA==) | `app/core/web/static/vendor/tabler/css/tabler.min.css` | `aaaf6f11efd416b738da380f6f2239ff51185c4fb9244318b6352f8192b9e023` |
| Tabler | 1.8.2 | MIT | текст лицензии (в пакете npm файла нет; авторы — из заголовка файлов пакета) | `app/core/web/static/vendor/tabler/LICENSE` | `6666323b30fe3e4d9883ba54a3ab42dd21693d42ffc35b2815aa6049b4c47d88` |

Tabler — оформление интерфейса поверх Bootstrap 5.3 (владелец, UAT Gate 5): стили темы заменяют
`bootstrap.min.css`; JavaScript остаётся от Bootstrap (`bootstrap.bundle.min.js`), скрипт Tabler не
используется. Иконки — несколько контуров Tabler Icons 3.56.0 (MIT, Paweł Kuna; npm
`@tabler/icons@3.56.0`, целостность сверена с реестром), встроены в шаблон
`app/core/web/templates/_icons.html`, отдельных файлов нет.

Проверка версии на известные уязвимости — при каждом выпуске (§10). Chart.js добавляется сюда,
только если выбран бонус BON-02 (D-03).

## Данные

| Компонент | Версия | Лицензия | Источник | Файл | SHA-256 |
|---|---|---|---|---|---|
| SecLists, «10k most common passwords» | срез 25.11.2026 | MIT | github.com/danielmiessler/SecLists, `Passwords/Common-Credentials/10k-most-common.txt` | `app/core/security/common-passwords.txt` | `68782d6a4a19a4768d5f15dd66bd534e7a33055cc755411e33f16d18c50fdcce` |

Список проверяет, что пароль не из распространённых (`SECURITY_BASELINE.md` §3).

## Пакеты Python

Прямые зависимости закреплены точно в `pyproject.toml`. Полный состав с хешами — в
`requirements.lock` (приложение) и `requirements-dev.lock` (разработка). Lock-файлы генерирует
`pip-compile --generate-hashes` (pip-tools). Установка — с `--require-hashes`. Уязвимости
проверяет `pip-audit` по базам PyPI и OSV: на каждый push и еженедельно
(`.github/workflows/ci.yml`).

## Образы контейнеров

Закреплены по digest в `Dockerfile` и `compose.yml`:
- `python:3.12.16-slim`;
- `postgres:16.16`;
- `zricethezav/gitleaks:v8.30.1` — только для проверки секретов.
