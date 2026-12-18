import { useLanguage as usePageLanguage } from '../../helpers/language';
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { AnalyticsChoice } from '../../components/AnalyticsChoice';
import { BackButton } from "../../components/BackButton";
import { legalConfig } from "./legalConfig";
import "./legal.css";

function ContactChannel() {
  const { t: translatePage } = usePageLanguage();
  if (legalConfig.contactEmail) {
    return <a href={`mailto:${legalConfig.contactEmail}`}>{legalConfig.contactEmail}</a>;
  }
  return <Link to="/contact-admin">{translatePage("форма связи с администратором")}</Link>;
}

function LegalPage({ title, summary, children }: {
  title: string;
  summary: string;
  children: ReactNode;
}) {
  const { t: translatePage } = usePageLanguage();
  return (
    <main className="legal-page">
      <BackButton>← <span>{translatePage("Назад")}</span></BackButton>
      <header className="legal-page-hero">
        <h1>{translatePage(title)}</h1>
        <p>{translatePage(summary)}</p>
        <small>{translatePage("Редакция от ")}{translatePage(legalConfig.effectiveDate)}</small>
      </header>
      <div className="legal-page-content">{children}</div>
    </main>
  );
}

function OperatorDetails() {
  const { t } = usePageLanguage();
  return <>
    {legalConfig.operatorName && <p>{t("Оператор: ")}{legalConfig.operatorName}</p>}
    {legalConfig.operatorAddress && <p>{t("Адрес для обращений: ")}{legalConfig.operatorAddress}</p>}
    {!legalConfig.operatorAddress && <p role="note">{t("Адрес для юридических обращений не опубликован.")}</p>}
    <p>{t("По вопросам обработки данных: ")}<ContactChannel />.</p>
  </>;
}

export function PrivacyPage() {
  const { t: translatePage, locale } = usePageLanguage();
  return <LegalPage title={translatePage("Обработка персональных данных")}
    summary={translatePage("Какие данные нужны сайту, боту и Mini App TurboTears и как управлять их использованием.")}>
    <section>
      <h2>{translatePage("Оператор и связь")}</h2>
      <OperatorDetails />
    </section>
    <section>
      <h2>{translatePage("Данные и цели обработки")}</h2>
      <ul>
        <li>{translatePage("Email, его подтверждение и хэш пароля — для регистрации, входа и восстановления доступа.")}</li>
        <li>{locale === 'en-GB'
          ? 'We look up the country of your IP address locally to offer sign-in options. Selecting Yandex, VK ID, Telegram, Apple or Google opens that service. We store the provider name and a hash of the account identifier or the Telegram ID for future sign-ins. We do not store provider tokens.'
          : 'Мы определяем страну по IP локально для выбора способов входа. При выборе Яндекса, VK ID, Telegram, Apple или Google вы переходите на сайт сервиса. Для повторного входа мы храним название сервиса и хэш идентификатора либо Telegram ID. Токены этих сервисов не сохраняем.'}</li>
        <li>{translatePage("Telegram ID, имя и username — для работы бота, привязки аккаунта и выбранных уведомлений.")}</li>
        <li>{translatePage("Ник, аватар, избранное, часовой пояс, настройки, голоса, прогнозы и игровые результаты — для функций профиля и соревнований.")}</li>
        <li>{translatePage("Подтверждённый email сопоставляется с данными подписчиков Boosty. Идентификатор подписчика, уровень, активность и срок подписки используются для проверки преимуществ.")}</li>
        <li>{translatePage("Имя, контакт и сообщение из формы связи — для ответа на обращение. Они сохраняются в сервисе и передаются администратору через Telegram.")}</li>
        <li>{translatePage("Данные сессий, браузера, обращений к серверу и журналы доставки — для безопасности и диагностики. В технических журналах сервера может сохраняться IP-адрес.")}</li>
      </ul>
      <p>{translatePage("Обработка, необходимая для запрошенных функций, связана с исполнением условий использования. Отдельное согласие применяется к публикации личных карточек. Обработка для защиты сервиса и исполнения требований закона ограничивается соответствующими целями.")}</p>
      <p>{translatePage("Пароли не хранятся в открытом виде. Банковские реквизиты и данные карт сайт не запрашивает; оплату обрабатывает Boosty.")}</p>
    </section>
    <section>
      <h2>{translatePage("Что видят другие пользователи")}</h2>
      <p>{translatePage("Профиль и избранное по умолчанию приватны. В настройках можно открыть участникам рейтинга любимую команду и ответы за завершённые этапы. Для публичной ссылки нужно отдельное подтверждение.")}</p>
      <p>{translatePage("Для профиля публикуются ник, аватар, оформление, статус поддержки, история баллов, разрешённые игровые результаты и награды. Для карточки прогноза — ник, баллы и угаданные категории; для заезда — ник, результат и выбранная траектория. Избранное и ответы прогнозов в публичный профиль не включаются. Участие в рейтингах и лигах регулируется настройками соответствующей функции.")}</p>
      <p>{translatePage("Ссылка действует 30 дней. Отозвать её можно в разделе «Сообщество»; публичный профиль закрывается после отзыва или окончания всех ссылок на него. Изображения и сообщения, сохранённые получателями, могут остаться у них.")}</p>
    </section>
    <section id="statistics">
      <h2>{translatePage("Cookies и статистика")}</h2>
      <AnalyticsChoice settings />
      <p>{translatePage("Cookies входа и защиты запросов необходимы для работы аккаунта. Локальное хранилище запоминает тему, язык и состояние интерфейса. Шрифты загружаются с сайта, без обращения к Google Fonts.")}</p>
      <p>{translatePage("Статистика посещений и действий в браузере отключена до вашего согласия. Выбор сохраняется на год в этом браузере. Здесь его можно изменить в любой момент. Отказ не ограничивает доступ к сайту.")}</p>
      <p>{locale === 'en-GB'
        ? 'To monitor sign-in reliability, the server keeps aggregate counts of accepted authentication requests by provider, action and five-minute interval for up to 366 days. These counters contain no account identifier, IP address, browser identifier, cookie, or provider token and are not sent to analytics providers.'
        : 'Для контроля работы входа сервер хранит суммарное количество принятых запросов по сервису, действию и пятиминутному интервалу до 366 дней. Счётчики не содержат идентификаторов аккаунта, IP-адресов, идентификаторов браузера, cookies или токенов и не передаются сервисам аналитики.'}</p>
      <p>{translatePage("Включённая статистика использует случайный идентификатор браузера сроком до года, пути разделов без параметров и коды действий. После входа события могут связываться с аккаунтом. Тексты полей и запись экрана не собираются. Локальная история ограничена 366 днями, очередь передачи — 30 днями.")}</p>
    </section>
    <section>
      <h2>{translatePage("Получатели и хранение")}</h2>
      <p>{translatePage("Для работы используются хостинг, почтовый сервис, Telegram и Boosty. При включении push-уведомлений их доставку обеспечивает поставщик браузера или устройства. Эти сервисы получают данные в объёме соответствующей функции и применяют собственные правила обработки.")}</p>
      {legalConfig.dataStorageLocation && <p>{translatePage("Размещение основной базы данных: ")}{legalConfig.dataStorageLocation}.</p>}
      <p>{translatePage("Резервные копии могут содержать данные аккаунта. Настроено зашифрованное копирование в iCloud Drive и на устройства владельца. Зарубежное хранение и передача требуют отдельной проверки оператором; размещение основной базы в РФ не заменяет эту проверку.")}</p>
      <p>{translatePage("Данные профиля хранятся до удаления аккаунта или прекращения соответствующей цели обработки. Код подтверждения email действует 10 минут, ссылка восстановления — 30 минут, сессия — до 30 дней. Для технических журналов, обращений и резервных копий оператору необходимо установить и опубликовать конкретные сроки хранения.")}</p>
    </section>
    <section>
      <h2>{translatePage("Ваши права")}</h2>
      <p>{translatePage("Можно запросить сведения о своих данных, их исправление, прекращение обработки или удаление и отозвать согласие на публикацию. Для запроса используйте ")}<ContactChannel />{translatePage(". Для защиты данных может потребоваться подтверждение личности. Если закон требует сохранить часть сведений, оператор должен объяснить основание и срок.")}</p>
      <p><Link to="/account/delete">{translatePage("Как удалить аккаунт")}</Link></p>
    </section>
    <section>
      <h2>{translatePage("Защита данных")}</h2>
      <p>{translatePage("Сервис использует хэширование паролей, ограничение попыток входа, защиту запросов, проверку Telegram-авторизации и разграничение доступа. Существенные изменения обработки отражаются в новой редакции этой страницы.")}</p>
    </section>
  </LegalPage>;
}

export function TermsPage() {
  const { t: translatePage } = usePageLanguage();
  return (
    <LegalPage
      title={translatePage("Условия использования")}
      summary={translatePage("Аккаунт, доступ к функциям и поддержка проекта через Boosty.")}
    >
      <section>
        <h2>{translatePage("1. Статус сервиса")}</h2>
        <p>{translatePage("TurboTears — независимый информационный и развлекательный сервис. Основные разделы доступны бесплатно; преимущества поддержки проекта оформляются через Boosty. Сервис не связан с Formula One Group, FIA, командами, гонщиками или организаторами этапов.")}</p>
      </section>
      <section>
        <h2>{translatePage("2. Данные и доступность")}</h2>
        <p>{translatePage("Сервис предоставляется «как есть». Не гарантируются полнота, точность, актуальность, доступность в реальном времени, правильность тайминга, расписаний или результатов. Данные могут запаздывать, меняться и содержать ошибки; для критичных решений проверяйте первичный источник.")}</p>
      </section>
      <section>
        <h2>{translatePage("3. Аккаунт")}</h2>
        <p>{translatePage("Пользователь отвечает за безопасность своих средств доступа и достоверность передаваемых данных. Нельзя выдавать себя за другое лицо, обходить ограничения или использовать чужой аккаунт без разрешения. Удаление аккаунта описано на ")}<Link to="/account/delete">{translatePage("отдельной странице")}</Link>.
        </p>
      </section>
      <section>
        <h2>{translatePage("4. Допустимое использование")}</h2>
        <p>{translatePage("Запрещено:")}</p>
        <ul>
          <li>{translatePage("массово извлекать, перепубликовывать или продавать данные сервиса;")}</li>
          <li>{translatePage("скрейпить API, обходить rate limits или средства авторизации;")}</li>
          <li>{translatePage("мешать работе сервиса, внедрять вредоносный код или атаковать инфраструктуру;")}</li>
          <li>{translatePage("нарушать права третьих лиц или создавать впечатление официальной связи с ними.")}</li>
        </ul>
        <p>{translatePage("Доступ может быть ограничен при злоупотреблении, угрозе безопасности или требовании закона.")}</p>
      </section>
      <section>
        <h2>{translatePage("5. Интеллектуальная собственность")}</h2>
        <p>{translatePage("Права на код TurboTears и на сторонние материалы регулируются отдельно. Товарные знаки, имена, гоночные данные и иные материалы третьих лиц не передаются пользователю. Подробности — в разделе ")}<Link to="/legal/ip">{translatePage("«Интеллектуальная собственность»")}</Link>.
        </p>
      </section>
      <section>
        <h2>{translatePage("6. Ответственность и изменения")}</h2>
        <p>{translatePage("В пределах, допускаемых законом, оператор не отвечает за решения, принятые на основе данных сервиса, перебои у внешних поставщиков или потерю пользовательских настроек. Функции и условия могут изменяться; актуальная редакция публикуется здесь. Условия не ограничивают обязательные права пользователя, предусмотренные применимым законом.")}</p>
      </section>
      <section>
        <h2>{translatePage("Подписка через Boosty")}</h2>
        <p>{translatePage("Состав и стоимость уровня, период оплаты и продление проверяйте на странице TurboTears в Boosty до оплаты. Подписка может давать значок поддержки, оформление профиля и участие в клубном зачёте. Уровни и доступные преимущества показаны в разделе подписки.")}</p>
        <p>{translatePage("Для автоматической проверки нужен одинаковый подтверждённый email на сайте и Boosty. После окончания оплаченного периода преимущества прекращаются. Ошибка проверки не означает, что платёж отменён.")}</p>
        <p>{translatePage("Отключение продления и вопросы платёжной операции решаются через Boosty. Если оплаченные преимущества не появились или возник вопрос о возврате, обратитесь к владельцу проекта и в поддержку Boosty, указав дату, уровень и номер операции без данных карты. Удаление аккаунта сайта не отменяет подписку в Boosty.")}</p>
      </section>
      <section>
        <h2>{translatePage("Владелец и контакт")}</h2>
        <OperatorDetails />
        <p>{translatePage("Сообщения о нарушениях, безопасности и условиях использования принимаются через ")}<ContactChannel />.</p>
      </section>
    </LegalPage>
  );
}

export function IntellectualPropertyPage() {
  const { t: translatePage } = usePageLanguage();
  return (
    <LegalPage
      title={translatePage("Интеллектуальная собственность")}
      summary={translatePage("Разделение собственного кода TurboTears и прав третьих лиц.")}
    >
      <section>
        <h2>{translatePage("Независимый проект")}</h2>
        <p>{translatePage("TurboTears — независимый неофициальный фан-проект. Упоминания чемпионата, этапов, команд и гонщиков используются только для идентификации предмета статистики и редакционного информирования.")}</p>
      </section>
      <section>
        <h2>{translatePage("Товарные знаки")}</h2>
        <p>{translatePage("F1, FORMULA ONE, FORMULA 1, FIA FORMULA ONE WORLD CHAMPIONSHIP, GRAND PRIX и связанные обозначения являются товарными знаками Formula One Licensing B.V. Названия и обозначения FIA, команд, гонщиков, организаторов и трасс принадлежат соответствующим правообладателям. Их упоминание не означает аффилированность, одобрение, спонсорство или лицензию.")}</p>
      </section>
      <section>
        <h2>{translatePage("Код, данные и материалы")}</h2>
        <p>{translatePage("Лицензия репозитория распространяется только на исходный код, прямо охваченный файлом LICENSE. Она не распространяется на товарные знаки, гоночные данные, фотографии, шрифты, графику и иные сторонние материалы без отдельного указания. Открыть ")}<Link to="/legal/notices">{translatePage("реестр сторонних компонентов")}</Link>{translatePage(" и ")}<Link to="/legal/assets">{translatePage("реестр материалов")}</Link>{translatePage(". Источники гоночных данных описаны на странице ")}<Link to="/about/data">{translatePage("«Источники данных»")}</Link>.
        </p>
      </section>
      <section>
        <h2>{translatePage("Обращение правообладателя")}</h2>
        <p>{translatePage("Правообладатель может направить уведомление через ")}<ContactChannel />{translatePage(". Укажите свои контактные данные, описание права, точный URL или материал, подтверждение полномочий и требуемое действие. Оператор проверит обращение и может оперативно ограничить доступ к спорному материалу на время проверки. Эта процедура не является признанием нарушения и не ограничивает предусмотренные законом права сторон.")}</p>
      </section>
    </LegalPage>
  );
}

export function DataSourcesPage() {
  const { t: translatePage } = usePageLanguage();
  return (
    <LegalPage
      title={translatePage("Источники данных")}
      summary={translatePage("Откуда сервис получает сведения об автоспорте и какие ограничения у этих данных.")}
    >
      <section>
        <h2>{translatePage("Агрегирование данных")}</h2>
        <p>{translatePage("TurboTears агрегирует сведения через независимые сторонние интеграции, включая OpenF1, библиотеку FastF1 и совместимые с Ergast API сервисы Jolpica. Наличие технической интеграции не означает, что данные являются «официальными» или что Formula 1 лицензировала TurboTears.")}</p>
      </section>
      <section>
        <h2>{translatePage("Ограничения")}</h2>
        <ul>
          <li>{translatePage("данные могут быть неполными, задержанными, исправленными позднее или ошибочными;")}</li>
          <li>{translatePage("MIT-лицензия FastF1 относится к коду библиотеки, а не автоматически к гоночным данным;")}</li>
          <li>{translatePage("OpenF1 позиционирует доступ для образования, исследований, личного обучения и некоммерческого фан-использования;")}</li>
          <li>{translatePage("TurboTears не предоставляет выгрузку сырого массива и не разрешает его массовое копирование через свой API.")}</li>
        </ul>
      </section>
      <section>
        <h2>{translatePage("Ссылки")}</h2>
        <ul>
          <li><a href="https://openf1.org/" target="_blank" rel="noreferrer">OpenF1</a></li>
          <li><a href="https://github.com/theOehrly/Fast-F1" target="_blank" rel="noreferrer">FastF1</a></li>
          <li><a href="https://api.jolpi.ca/ergast/" target="_blank" rel="noreferrer">Jolpica F1 API</a></li>
          <li><a href="https://www.formula1.com/en/information/guidelines.4EOKE9RRqevL4niTK9kWyt" target="_blank" rel="noreferrer">Formula 1 Guidelines</a></li>
        </ul>
      </section>
      <section>
        <h2>{translatePage("Исправление и удаление")}</h2>
        <p>{translatePage("Сообщить об ошибке в данных или заявить права на материал можно через ")}<ContactChannel />.</p>
      </section>
    </LegalPage>
  );
}

export function DataDeletionPage() {
  const { t: translatePage } = usePageLanguage();
  return (
    <LegalPage
      title={translatePage("Удаление аккаунта и данных")}
      summary={translatePage("Самостоятельное удаление профиля либо запрос оператору, если вход недоступен.")}
    >
      <section>
        <h2>{translatePage("Удаление в аккаунте")}</h2>
        <ol>
          <li>{translatePage("Откройте ")}<Link to="/account">{translatePage("раздел «Аккаунт»")}</Link>{translatePage(" и войдите.")}</li>
          <li>{translatePage("В блоке «Удаление данных» подтвердите пароль и введите контрольное слово.")}</li>
          <li>{translatePage("После подтверждения активные сессии закрываются, профиль и связанные записи в основной базе удаляются.")}</li>
        </ol>
      </section>
      <section>
        <h2>{translatePage("Что удаляется")}</h2>
        <ul>
          <li>{translatePage("email, хэш пароля, Telegram ID, username и отображаемое имя;")}</li>
          <li>{translatePage("web-сессии, коды привязки и восстановления;")}</li>
          <li>{translatePage("избранное, настройки, уведомления, голоса и прогнозы;")}</li>
          <li>{translatePage("игровой профиль, результаты и персональная история активности;")}</li>
          <li>{translatePage("привязанные к профилю обращения и журналы администрирования.")}</li>
        </ul>
        <p>{translatePage("Удаление аккаунта не отменяет подписку в Boosty и не удаляет копии сообщений у получателей. Резервные копии и данные внешних сервисов требуют отдельной обработки оператором. Восстановление из архива не должно возвращать удалённый профиль в работу.")}</p>
      </section>
      <section>
        <h2>{translatePage("Если войти невозможно")}</h2>
        <p>{translatePage("Направьте запрос через ")}<ContactChannel />{translatePage(" и укажите email или Telegram username, использованный в сервисе. Для защиты аккаунта оператор может запросить дополнительное подтверждение личности.")}</p>
      </section>
    </LegalPage>
  );
}
