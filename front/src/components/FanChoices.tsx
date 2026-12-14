import { useEffect, useState } from 'react';
import { useLanguage } from '../helpers/language';
import type { Fan } from '../helpers/fan';
import { apiRequest } from '../helpers/api';
import { avatarUrl } from '../pages/profile/avatar';
import { favoriteTeamName } from '../pages/index/team-identity';
import './hub.css';

type Driver = { code: string; name: string; constructorName: string };
export default function FanChoices({
  draft,
  update,
  identity = false,
  settings = false,
}: {
  draft: Fan;
  update: (d: Partial<Fan>) => void;
  identity?: boolean;
  settings?: boolean;
}) {
  const { t } = useLanguage();
  const [drivers, set] = useState<Driver[]>();
  const [attempt, retry] = useState(0);
  useEffect(() => {
    if (identity) return;
    let active = true;
    void apiRequest<{ drivers: Driver[] }>('/api/drivers', { season: draft.season })
      .then((d) => {
        if (active) set(d.drivers);
      })
      .catch(() => {
        if (active) set([]);
      });
    return () => {
      active = false;
    };
  }, [draft.season, identity, attempt]);
  const teams = [...new Set(drivers?.map((d) => favoriteTeamName(d.constructorName || '')).filter(Boolean))];
  return (
    <div className="tt-panel tt-fan">
      {identity ? (
        <>
          <label>
            {t('Имя')}
            <input
              autoComplete="given-name"
              maxLength={32}
              value={draft.name}
              onChange={(e) => update({ name: e.target.value })}
            />
          </label>
          <label>
            {t('Ник в рейтинге')}
            <input
              autoComplete="nickname"
              maxLength={40}
              value={draft.nickname}
              onChange={(e) => update({ nickname: e.target.value })}
            />
          </label>
          {!settings && (
            <div className="tt-row">
              {['scarlet', 'cobalt', 'mint'].map((helmet, i) => {
                const avatar = { ...draft.avatar, helmet, suit: helmet };
                return (
                  <button
                    key={helmet}
                    aria-pressed={draft.avatar.helmet === helmet}
                    onClick={() => update({ avatar })}
                  >
                    <img width="58" height="58" alt={t(['Алый', 'Кобальт', 'Мята'][i])} src={avatarUrl(avatar)} />
                  </button>
                );
              })}
            </div>
          )}
        </>
      ) : (
        <>
          {!drivers ? (
            <p role="status">{t('Загрузка…')}</p>
          ) : !drivers.length ? (
            <button onClick={() => retry(attempt + 1)}>{t('Состав недоступен. Повторить')}</button>
          ) : (
            <>
              {!settings &&
                [0, 1].map((i) => (
                  <label key={i}>
                    {t('Пилот')} {i + 1}
                    <select
                      value={draft.drivers[i] || ''}
                      onChange={(e) => {
                        const selected = [...draft.drivers];
                        selected[i] = e.target.value;
                        update({ drivers: selected.filter(Boolean) });
                      }}
                    >
                      <option value="">—</option>
                      {drivers.map((d) => (
                        <option disabled={draft.drivers[1 - i] === d.code} key={d.code} value={d.code}>
                          {d.name}
                        </option>
                      ))}
                    </select>
                  </label>
                ))}
              <label>
                {t('Любимая команда')} · {draft.season}
                <select
                  value={draft.team || ''}
                  onChange={(e) => update({ team: e.target.value, team_colors: !!e.target.value })}
                >
                  <option value="">—</option>
                  {teams.map((name) => (
                    <option key={name}>{name}</option>
                  ))}
                </select>
              </label>
            </>
          )}
          {draft.colors && draft.team && (
            <label className="tt-row">
              <input
                type="checkbox"
                checked={draft.team_colors}
                onChange={(e) => update({ team_colors: e.target.checked })}
              />
              {t('Использовать цвета любимой команды')}
            </label>
          )}
          <label>
            {t('Как давно смотрите Формулу-1?')}
            <select value={draft.experience || ''} onChange={(e) => update({ experience: e.target.value })}>
              <option value="">—</option>
              <option value="new">{t('Только начинаю')}</option>
              <option value="regular">{t('Несколько сезонов')}</option>
              <option value="expert">{t('Много лет')}</option>
            </select>
          </label>
          {settings && (
            <label className="tt-row">
              <input
                type="checkbox"
                checked={draft.publish_results}
                onChange={(e) => update({ publish_results: e.target.checked })}
              />
              {t('Показывать участникам рейтинга команду и мои ответы за завершённые этапы всех сезонов')}
            </label>
          )}
        </>
      )}
    </div>
  );
}
