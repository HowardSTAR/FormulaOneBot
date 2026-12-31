import { useState, useEffect } from 'react';
import { useLanguage } from '../../helpers/language';
import { apiRequest } from '../../helpers/api';
import { marketNames } from '../predictions/betting';

const limits = {
  minimum: ['Минимум TT Coins', 1, 10000],
  maximum: ['Максимум TT Coins', 1, 10000],
  per_round: ['Лимит на этап', 1, 120000],
  max_odds: ['Макс. коэффициент', 2, 500],
  margin: ['Маржа, %', 0, 30],
  refund_hours: ['Возврат без результата, ч', 12, 336],
  trials: ['Симуляций за расчёт', 1000, 50000],
  refresh_minutes: ['Обновление, мин', 5, 180],
  safety_prior: ['Базовый шанс SC, %', 1, 99],
  safety_history: ['Гонок для оценки SC', 1, 200],
  sprint_distance: ['Дистанция спринта, % ГП', 1, 100],
  rating_seasons: ['Сезонов в рейтинге', 1, 10],
  recent_stages: ['Этапов для формы', 1, 30],
  newcomer: ['Рейтинг новичка', 0, 100],
  smoothing: ['Вес новичка в этапах', 1, 50],
  sensitivity: ['Влияние рейтинга', 1, 10],
} as const;
const factors: Record<string, string> = {
  long: 'Долгосрочная форма',
  recent: 'Последние гонки',
  team: 'Команда',
  qualifying: 'Квалификация',
  circuit: 'Трасса',
  teammate: 'Напарник',
  gains: 'Отвоёванные позиции',
  form: 'Текущая форма',
  accuracy: 'Доля набранных очков',
  top10: 'Топ-10',
  podium: 'Подиумы',
  wins: 'Победы',
  consistency: 'Стабильность',
};
const groups = ['race_weights', 'qualifying_weights', 'rating_weights'] as const;
type Rules = Record<keyof typeof limits, number> &
  Record<(typeof groups)[number], Record<string, number>> & {
    markets: string[];
    enabled: boolean;
    allow_self: boolean;
  };
type Config = { version: number; rules: Rules };
const path = '/api/hub/betting';

export default function BettingSettings() {
  const { t } = useLanguage();
  const [config, setConfig] = useState<Config>();
  const [status, show] = useState('');
  const [busy, lock] = useState(false);
  const [attempt, retry] = useState(0);
  useEffect(() => {
    let active = true;
    void apiRequest<Config>(path)
      .then((value) => {
        if (active) {
          setConfig(value);
          show('');
        }
      })
      .catch(() => {
        if (active) show('Ошибка загрузки');
      });
    return () => {
      active = false;
    };
  }, [attempt]);
  async function save(form: HTMLFormElement) {
    if (!config || busy) return;
    const data = new FormData(form);
    const rules = {
      ...config.rules,
      enabled: data.has('enabled'),
      allow_self: data.has('allow_self'),
      markets: data.getAll('markets').map(String),
    };
    for (const k of Object.keys(limits) as Array<keyof typeof limits>) rules[k] = Number(data.get(k));
    if (rules.minimum > rules.maximum || rules.maximum > rules.per_round)
      return show('Проверьте лимиты ставок');
    for (const group of groups) {
      rules[group] = Object.fromEntries(
        Object.keys(rules[group]).map((k) => [k, Number(data.get(group + '.' + k))]),
      );
      if (Object.values(rules[group]).reduce((a, b) => a + b, 0) !== 100)
        return show('Сумма весов каждой модели должна быть 100%');
    }
    lock(true);
    show('');
    try {
      setConfig(await apiRequest<Config>(path, { version: config.version, rules }, 'PATCH'));
      show('Сохранено');
    } catch (e) {
      show(e instanceof Error ? e.message : 'Не удалось сохранить. Обновите данные.');
    } finally {
      lock(false);
    }
  }
  const rules = config?.rules;
  return (
    <details className="tt-bet-settings">
      <summary>
        {t('Ставки на прогнозы')} · {rules ? t(rules.enabled ? 'Включены' : 'Выключены') : '…'}
      </summary>
      {rules && (
        <form
          key={config?.version}
          onSubmit={(e) => {
            e.preventDefault();
            void save(e.currentTarget);
          }}
        >
          <label className="tt-row">
            <input type="checkbox" name="enabled" defaultChecked={rules.enabled} />
            {t('Принимать ставки в боте и на сайте')}
          </label>
          <label className="tt-row">
            <input type="checkbox" name="allow_self" defaultChecked={rules.allow_self} />
            {t('Разрешить ставку на собственную победу')}
          </label>
          <small>
            {t('Изменения действуют для новых ставок. Коэффициенты пилотов обновятся после пересчёта.')}
          </small>
          <h3>{t('Доступные исходы')}</h3>
          <div className="tt-policy">
            {Object.entries(marketNames).map(([field, name]) => (
              <label key={field} className="tt-row">
                <input
                  type="checkbox"
                  name="markets"
                  value={field}
                  defaultChecked={rules.markets.includes(field)}
                />
                {t(name)}
              </label>
            ))}
          </div>
          <h3>{t('Лимиты и расчёт')}</h3>
          <div className="tt-policy">
            {(Object.keys(limits) as Array<keyof typeof limits>).map((k) => {
              const [label, min, max] = limits[k];
              return (
                <label key={k}>
                  {t(label)}
                  <input type="number" name={k} required min={min} max={max} defaultValue={rules[k]} />
                </label>
              );
            })}
          </div>
          {groups.map((group) => (
            <div key={group}>
              <h3>
                {t(
                  group === 'race_weights'
                    ? 'Веса симуляции гонки, %'
                    : group === 'qualifying_weights'
                      ? 'Веса квалификации, %'
                      : 'Веса рейтинга участников, %',
                )}
              </h3>
              <small>{t('Сумма весов каждой модели должна быть 100%')}</small>
              <div className="tt-policy">
                {Object.entries(rules[group]).map(([k, value]) => (
                  <label key={k}>
                    {t(factors[k])}
                    <input
                      type="number"
                      required
                      min={0}
                      max={100}
                      name={group + '.' + k}
                      defaultValue={value}
                    />
                  </label>
                ))}
              </div>
            </div>
          ))}
          <button className="tt-primary" type="submit" disabled={busy}>
            {t('Сохранить настройки ставок')}
          </button>
        </form>
      )}
      {status && (
        <div role="status">
          {t(status)}{' '}
          {status !== 'Сохранено' && (
            <button type="button" onClick={() => retry(attempt + 1)}>
              {t('Обновить данные')}
            </button>
          )}
        </div>
      )}
    </details>
  );
}
