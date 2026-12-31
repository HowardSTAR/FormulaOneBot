import BettingSettings from './BettingSettings';
import { useEffect, useState } from 'react';
import { useLanguage } from '../../helpers/language';
import { apiRequest } from '../../helpers/api';
import CatalogEditor from './CatalogEditor';
import type { Policy } from '../../components/coins';
import '../../components/hub.css';
import '../../components/coins.css';

const fields = {
  early: 'Быстрый старт',
  onboarding: 'Знакомство',
  game: 'Игра',
  daily_limit: 'Лимит за день',
  weekly_limit: 'Лимит за неделю',
  streak: 'Серия прогнозов',
  rounds: 'Этапов подряд',
  achievement: 'Достижение',
  daily: 'Задание',
  event: 'Событие',
};
export default function Economy({ superadmin }: { superadmin: boolean }) {
  const { t } = useLanguage();
  const [policy, set] = useState<Policy | null>();
  const [busy, lock] = useState(false);
  const [status, show] = useState('');
  const [attempt, retry] = useState(0);
  useEffect(() => {
    void apiRequest<Policy | null>('/api/hub/rules')
      .then(set)
      .catch(() => show('Ошибка загрузки'));
  }, [attempt]);
  async function apply(form: HTMLFormElement, reverse = false) {
    if (!policy || busy) return;
    const data = new FormData(form);
    lock(true);
    show('');
    try {
      if (reverse) {
        const result = await apiRequest<{ changed: boolean }>(
          '/api/hub/reverse',
          { transaction: Number(data.get('transaction')), reason: data.get('reason') },
          'POST',
        );
        show(result.changed ? 'Сохранено' : 'Уже отменено');
        form.reset();
      } else {
        const values = Object.fromEntries(Object.keys(fields).map((k) => [k, Number(data.get(k))]));
        set(
          await apiRequest<Policy>(
            '/api/hub/rules',
            { ...values, places: data.getAll('place').map(Number), version: policy.version },
            'PATCH',
          ),
        );
        show('Сохранено');
      }
    } catch {
      show('Не удалось сохранить. Обновите данные.');
    } finally {
      lock(false);
    }
  }
  return (
    <section className="tt-panel">
      {policy ? (
        <>
          <BettingSettings />
          {policy.shop && <CatalogEditor />}
          <form
            key={policy.version}
            onSubmit={(e) => {
              e.preventDefault();
              void apply(e.currentTarget);
            }}
          >
            <h3>{t('Награды за места')}</h3>
            <div className="tt-policy">
              {policy.places.map((v, i) => (
                <label key={i}>
                  P{i + 1}
                  <input required name="place" type="number" min={0} max={10000} defaultValue={v} />
                </label>
              ))}
            </div>
            <div className="tt-policy">
              {Object.entries(fields).map(([k, label]) => (
                <label key={k}>
                  {t(label)}
                  <input
                    name={k}
                    required
                    type="number"
                    min={k === 'rounds' ? 2 : 0}
                    max={k === 'rounds' ? 50 : 10000}
                    defaultValue={policy[k as keyof typeof fields]}
                  />
                </label>
              ))}
            </div>
            <button className="tt-primary" disabled={busy}>
              {t('Сохранить')}
            </button>
          </form>
          {superadmin && (
            <details>
              <summary>{t('Отменить операцию')}</summary>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (confirm(t('Создать корректирующую операцию?'))) void apply(e.currentTarget, true);
                }}
              >
                <label>
                  {t('Номер операции')}
                  <input type="number" name="transaction" min="1" required />
                </label>
                <label>
                  {t('Причина')}
                  <input required name="reason" minLength={4} maxLength={180} />
                </label>
                <button disabled={busy}>{t('Отменить операцию')}</button>
              </form>
            </details>
          )}
        </>
      ) : (
        <small>{t(policy === null ? 'TT Coins временно недоступны' : 'Загрузка…')}</small>
      )}
      {status && (
        <p role="status">
          {t(status)} <button onClick={() => retry(attempt + 1)}>{t('Обновить')}</button>
        </p>
      )}
    </section>
  );
}
