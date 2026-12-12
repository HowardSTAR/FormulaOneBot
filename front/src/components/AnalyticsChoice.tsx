import { useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { analyticsAvailable, apiRequest, readCookie } from '../helpers/api';
import { trackScreen } from '../helpers/analytics';
import { screenContext } from '../helpers/analyticsContext';
import { useLanguage } from '../helpers/language';
import './analytics-choice.css';

export function AnalyticsChoice({ settings = false }: { settings?: boolean }) {
  const { t } = useLanguage();
  const { pathname, search } = useLocation();
  const [available, setAvailable] = useState(false);
  const [choice, setChoice] = useState(() => readCookie('f1hub_stats'));
  useEffect(() => {
    void analyticsAvailable().then(setAvailable);
  }, []);
  if (!available || (!settings && choice)) return null;

  function choose(value: 'v1-yes' | 'v1-no') {
    document.cookie = 'f1hub_stats=' + value + '; Path=/; Max-Age=31536000; SameSite=Lax'
      + (location.protocol === 'https:' ? '; Secure' : '');
    const saved = readCookie('f1hub_stats');
    setChoice(saved);
    if (saved === 'v1-yes') trackScreen(pathname, screenContext(pathname, search).action);
    else void apiRequest('/api/analytics/config').catch(() => {});
  }

  return <aside className="analytics-choice" aria-label={t('Статистика посещений')}>
    <p>{t('Разрешить TurboTears передавать в PostHog (ЕС) случайный код браузера, разделы, действия, площадку и тип устройства для улучшения сайта?')}{' '}
      {!settings && <Link to="/privacy#statistics">{t('Подробнее')}</Link>}
    </p>
    <div>
      <button type="button" disabled={choice === 'v1-yes'} onClick={() => choose('v1-yes')}>{t('Разрешить')}</button>
      <button type="button" disabled={choice === 'v1-no'} onClick={() => choose('v1-no')}>{t('Отказаться')}</button>
    </div>
    {settings && choice && <p role="status">{t(choice === 'v1-yes' ? 'Статистика включена' : 'Статистика выключена')}</p>}
  </aside>;
}
