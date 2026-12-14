import type { Avatar } from '../pages/profile/avatar';
import type { Cosmetics } from './cosmetics';
import { lazy, Suspense, useState, useEffect } from 'react';
import { apiRequest } from '../helpers/api';
import { useLanguage } from '../helpers/language';
import { Token, CoinRules } from './CoinRules';
import { reasons, type Ledger } from './coins';
import './hub.css';

const Shop = lazy(() => import('./Shop'));
export default function Wallet({
  avatar,
  gear,
  onChange,
}: {
  avatar: Avatar;
  gear?: Cosmetics;
  onChange: (gear: Cosmetics) => void;
}) {
  const [open, toggle] = useState(false);
  const { t, locale } = useLanguage();
  const [data, set] = useState<Ledger | null>();
  const [error, fail] = useState(false);
  const [before, older] = useState(0);
  const [version, refresh] = useState(0);
  useEffect(() => {
    let active = true;
    void apiRequest<Ledger | null>('/api/hub/wallet', { before })
      .then((v) => {
        if (active) {
          set(v);
          fail(false);
        }
      })
      .catch(() => {
        if (active) fail(true);
      });
    return () => {
      active = false;
    };
  }, [before, version]);
  if (error)
    return (
      <section className="tt-panel">
        <button onClick={() => refresh(version + 1)}>{t('Не удалось загрузить баланс. Повторить')}</button>
      </section>
    );
  if (!data) return null;
  return (
    <section className="tt-panel">
      <div className="tt-row">
        <Token value={data.balance} />
        {data.shop && (
          <button aria-expanded={open} onClick={() => toggle(!open)}>
            {t(open ? 'Закрыть' : 'Магазин')}
          </button>
        )}
      </div>
      {data.debt > 0 && (
        <p>
          {t('Из будущих наград будет удержано')} {data.debt} TT Coins
        </p>
      )}
      {open && data.shop && (
        <Suspense fallback={<p role="status">{t('Загрузка…')}</p>}>
          <Shop
            avatar={avatar}
            gear={gear}
            onChange={(style) => {
              onChange(style);
              older(0);
              refresh(version + 1);
            }}
          />
        </Suspense>
      )}
      <details>
        <summary>{t('Как заработать TT Coins')}</summary>
        <p>
          {t('Знакомство')} +{data.rules.onboarding} · {t('Достижение')} +{data.rules.achievement}
        </p>
        <p>
          {t('Серия прогнозов')} · {data.rules.rounds} → +{data.rules.streak}
        </p>
        <p>
          {t('Игра')} +{data.rules.game} · {t('Лимит за день')} {data.rules.daily_limit} · {t('Лимит за неделю')}{' '}
          {data.rules.weekly_limit} (UTC)
        </p>
        <CoinRules rules={data.rules} />
      </details>
      <details>
        <summary>{t('История операций')}</summary>
        {data.history.map((row) => (
          <div key={row.id} className="tt-operation">
            <span>
              {t(reasons[row.kind] || row.kind)} · {row.reference}
              <small>
                #{row.id} · {new Date(row.created * 1000).toLocaleString(locale)}
              </small>
            </span>
            <b>
              {row.amount > 0 ? '+' : ''}
              {row.amount} TT
              <small>
                {t('Баланс')} {row.balance}
              </small>
            </b>
          </div>
        ))}
        {!data.history.length && <p>{t('Операций пока нет')}</p>}
        {data.more && <button onClick={() => older(data.history.at(-1)!.id)}>{t('Ранее')}</button>}
        {!!before && <button onClick={() => older(0)}>{t('В начало')}</button>}
        <CoinRules rules={data.rules} />
      </details>
    </section>
  );
}
