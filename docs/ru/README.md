<p align="right"><sub><a href="../../README.md">English</a></sub></p>

<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="../assets/presentation/casework-hero-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="../assets/presentation/casework-hero-static.svg">
  <source media="(max-width: 640px)" srcset="../assets/presentation/casework-hero-mobile.svg">
  <img src="../assets/presentation/casework-hero.svg" width="1200" alt="TgWitness — Сообщения меняются. Сохраняйте доказательства.">
</picture>

<h3 align="center">Экспорт Telegram, который хранит правки, отмечает удаления и подписывает запись.</h3>

<p align="center"><a href="#quick-start"><strong>Установить</strong></a> · <a href="https://phishdestroy.github.io/TgWitness/demo/?lang=ru"><strong>Открыть демо</strong></a> · <a href="https://github.com/phishdestroy/TgWitness/wiki"><strong>Руководство</strong></a></p>

<p align="center">
  <a href="../CHANGELOG.md"><img src="../assets/presentation/identity-meta-version.svg" width="72" height="30" alt="v1.2.2"></a>
  <a href="VERIFICATION.md"><img src="../assets/presentation/identity-meta-verification.svg" width="158" height="30" alt="Проверенные среды"></a>
  <img src="../assets/presentation/identity-meta-languages.svg" width="281" height="30" alt="25 языков интерфейса · 26 языков руководств">
  <a href="../../LICENSE"><img src="../assets/presentation/identity-meta-license.svg" width="60" height="30" alt="MIT"></a>
</p>

<a name="screenshots"></a>

<a href="https://phishdestroy.github.io/TgWitness/demo/?lang=ru">
<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="../assets/presentation/readme-workspace-mobile-dark-still.webp">
  <source media="(prefers-reduced-motion: reduce)" srcset="../assets/presentation/readme-workspace-dark-still.webp">
  <source media="(max-width: 640px)" srcset="../assets/presentation/readme-workspace-mobile-dark.webp">
  <img src="../assets/presentation/readme-workspace-dark.webp" width="1440" alt="Демо TgWitness в действии: зафиксированные сообщения, сохранённые версии и содержимое, оставшееся после удаления. Вымышленные демонстрационные записи.">
</picture>
</a>

<a name="highlights"></a>
<a name="what-tgwitness-does"></a>

## Возможности

- **Экспорт** чатов и медиа в HTML в стиле Telegram и в JSON, совместимый с Telegram Desktop.
- **Наблюдение**: новые сообщения, сохранённые версии каждой правки, отметки об удалении.
- **[Публичные каналы](PUBLIC-CHANNELS.md)** без аккаунта и API-ключа, с несколькими свидетелями на один канал.
- **[Расследование](INVESTIGATION-MODE.md)**: поиск по тексту, локальное распознавание картинок и речи, кошельки и контакты во всех чатах сразу.
- **[Отчёт](CASE_REPORTS.md)** в PDF, HTML или JSON с обложкой, графиками и хронологией.
- **[Доказательства](EVIDENCE.md)**: подписанный журнал с цепочкой хешей, внешние метки времени и верификатор в каждом доказательном архиве.
- **То, что обычный экспорт пропускает**: [исчезающие медиа](EPHEMERAL-MEDIA.md) и [секретные чаты](PSEUDO-SECRET.md).

Всё работает у вас: сессии зашифрованы, панель по умолчанию открыта только на localhost, телеметрии нет. TgWitness хранит только то, что видел: правку или удаление до начала наблюдения восстановить нельзя.

<a name="quick-start"></a>

## Установка

**Linux и macOS**

```sh
curl -fsSL https://get.destroy.tools/install.sh | bash
```

**Windows**

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "irm https://get.destroy.tools/install.ps1 | iex"
```

Python входит в комплект, подписи проверяются. На сервере Ubuntu запускайте от root, на своём компьютере от обычного пользователя. Чтобы обновиться, повторите команду и выполните `tgwitness restart`.
[Проверить перед запуском](INSTALLATION.md) · [Docker](DEPLOYMENT.md) · [Из исходников](QUICKSTART.md) · [Релизы](https://github.com/phishdestroy/TgWitness/releases)

<a name="see-it-in-action"></a>

## Как это выглядит

<table>
<tr>
<td width="50%" valign="top">
<a href="PUBLIC-CHANNELS.md"><img src="../assets/presentation/readme-shot-channels.webp" width="100%" alt="Страница публичных каналов: наблюдайте за любым каналом без аккаунта."></a>
<br><a href="PUBLIC-CHANNELS.md"><strong>Публичные каналы</strong></a> · по ссылке, без входа
</td>
<td width="50%" valign="top">
<a href="COLLECTION.md"><img src="../assets/presentation/readme-shot-changes.webp" width="100%" alt="Раздел отчёта: исходный и изменённый текст вымышленного сообщения рядом, с временем и записью каждой версии."></a>
<br><a href="COLLECTION.md"><strong>Правки</strong></a> · до и после рядом
</td>
</tr>
<tr>
<td width="50%" valign="top">
<a href="CASE_REPORTS.md"><img src="../assets/presentation/readme-shot-report.webp" width="100%" alt="Обложка подписанного досье с вымышленными данными дела."></a>
<br><a href="CASE_REPORTS.md"><strong>Отчёты</strong></a> · досье, которое удобно читать
</td>
<td width="50%" valign="top">
<a href="SYSTEM-MAP.md"><img src="../assets/presentation/readme-shot-network.webp" width="100%" alt="Карта сети вымышленного рабочего места: аккаунты, прокси и дата-центры Telegram."></a>
<br><a href="SYSTEM-MAP.md"><strong>Карта системы</strong></a> · куда идёт каждое соединение
</td>
</tr>
</table>

<a href="OPERATOR-INCOMPATIBILITY.md">
<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="../assets/presentation/readme-gdpr-impunity-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="../assets/presentation/readme-gdpr-impunity-static.svg">
  <source media="(max-width: 640px)" srcset="../assets/presentation/readme-gdpr-impunity-mobile.svg">
  <img src="../assets/presentation/readme-gdpr-impunity.svg" width="1200" alt="GDPR нарушен, доктора не наказаны. Уведомление для операторов.">
</picture>
</a>

[Уведомление для операторов →](OPERATOR-INCOMPATIBILITY.md) · [Первоисточник](https://phishdestroy.io/steam_dossier/taylor_wessing)

<a name="how-it-works"></a>

## Проверить может каждый

<a href="EVIDENCE.md">
<picture>
  <source media="(max-width: 640px) and (prefers-reduced-motion: reduce)" srcset="../assets/presentation/readme-proof-mobile-static.svg">
  <source media="(prefers-reduced-motion: reduce)" srcset="../assets/presentation/readme-proof-static.svg">
  <source media="(max-width: 640px)" srcset="../assets/presentation/readme-proof-mobile.svg">
  <img src="../assets/presentation/readme-proof.svg" width="1200" alt="Три проверки: изменённая запись не проходит проверку; веб-страница и два аккаунта записали один канал; верификатор из архива проверяет всё без сети. Значения вымышлены.">
</picture>
</a>

Проверено на 3 598 381 публичной записи в 48 архивах. [Замеры](../EXPORT-BENCHMARK-2026-11-06.md) · [Как устроены доказательства](EVIDENCE.md) · [Вопросы и проверки](QUESTIONS-AND-CHECKS.md) · [Разбор подписанного ответа по GDPR](https://phishdestroy.github.io/TgWitness/ru/docs/signed-export/)

<details>
<summary><strong>Проверьте архив-образец сами</strong></summary>

Нужен Python 3.11+ с пакетом `cryptography`:

```sh
curl -LO https://phishdestroy.github.io/TgWitness/demo/downloads/tgwitness-demo.zip
unzip -o tgwitness-demo.zip verify.py
python verify.py tgwitness-demo.zip
```

Верная подпись означает, что байты не менялись после подписания. Последняя строка начинается с `EVIDENCE: minimum not met`, пока вы не передадите в `--fingerprint` отпечаток ключа, полученный по отдельному каналу. [Порядок проверки](../wiki/Exports-and-Verification.md)

</details>

<a name="repository-map"></a>

## Документация

<table>
<tr><td><strong>Начать</strong></td><td><a href="QUICKSTART.md">Первые шаги</a> · <a href="SETTINGS.md">Настройки</a> · <a href="ACCOUNTS.md">Аккаунты</a> · <a href="https://github.com/phishdestroy/TgWitness/wiki">Руководство</a></td></tr>
<tr><td><strong>Собрать</strong></td><td><a href="COLLECTION.md">Чаты</a> · <a href="ACCOUNT-EXPORT.md">Весь аккаунт</a> · <a href="OPTIONAL-CAPTURE.md">Официальные клиенты</a> <em>(предварительно)</em></td></tr>
<tr><td><strong>Расследовать</strong></td><td><a href="SEARCH.md">Поиск</a> · <a href="INVESTIGATION.md">Скам-боты и каналы</a> · <a href="MEDIA-ANALYSIS.md">Распознавание текста и речи</a> · <a href="ANALYSIS.md">Анализ с ИИ</a></td></tr>
<tr><td><strong>Доказать</strong></td><td><a href="TIMESTAMP.md">Метки времени</a> · <a href="WITNESS.md">Независимый свидетель</a> · <a href="SEALED-ACTIONS.md">Сбор на GitHub</a> <em>(предварительно)</em> · <a href="PHALA.md">Intel TDX</a></td></tr>
<tr><td><strong>Поддерживать</strong></td><td><a href="OPERATIONS.md">Эксплуатация</a> · <a href="SECURITY-MODEL.md">Модель безопасности</a> · <a href="CONNECTION-SECURITY.md">Прокси и WARP</a> · <a href="ACCESS.md">Общий доступ</a></td></tr>
<tr><td><strong>Встроить</strong></td><td><a href="CLI.md">CLI</a> · <a href="MCP.md">MCP</a> · <a href="WEBHOOKS.md">Веб-хуки</a> · <a href="CODE-MAP.md">Карта кода</a> · <a href="../../.github/CONTRIBUTING.md">Участие в разработке</a></td></tr>
</table>

<details>
<summary><strong>Другие языки</strong></summary>

[English](../../README.md) · [Українська](../uk/README.md) · [Español](../es/README.md) · [Português (Brasil)](../pt/README.md) · [Türkçe](../tr/README.md) · [العربية](../ar/README.md) · [فارسی](../fa/README.md) · [اردو](../ur/README.md) · [हिन्दी](../hi/README.md) · [Bahasa Indonesia](../id/README.md) · [Tiếng Việt](../vi/README.md) · [简体中文](../zh/README.md) · [繁體中文](../zh-Hant/README.md) · [Français](../fr/README.md) · [Deutsch](../de/README.md) · [Italiano](../it/README.md) · [Polski](../pl/README.md) · [O‘zbekcha](../uz/README.md) · [한국어](../ko/README.md) · [日本語](../ja/README.md) · [Bahasa Melayu](../ms/README.md) · [ไทย](../th/README.md) · [עברית](../he/README.md) · [বাংলা](../bn/README.md) · [አማርኛ](../am/README.md) · **Русский**

</details>

<p align="center">
  <a href="../README.md">Вся документация</a> ·
  <a href="https://tgwitness-demo.destroy.tools/">Живой сбор</a> ·
  <a href="STATUS.md">Состояние</a> ·
  <a href="../../.github/SUPPORT.md">Получить помощь</a> ·
  <a href="../../.github/SECURITY.md">Сообщить об уязвимости</a> ·
  <a href="../../llms.txt">llms.txt</a>
</p>
