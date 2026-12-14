import { useState } from 'react';
import { useLanguage } from '../helpers/language';
import { saveFan, useFan, type Fan } from '../helpers/fan';
import FanChoices from './FanChoices';

export default function FanSettings() {
  const fan = useFan(true);
  const { t } = useLanguage();
  const [patch, set] = useState<Partial<Fan>>({});
  const [status, show] = useState('');
  const update = (values: Partial<Fan>) => {
    set({ ...patch, ...values });
    show('');
  };
  if (!fan) return null;
  async function save() {
    show('Сохраняем настройки…');
    try {
      await saveFan({ ...patch, season: fan?.season });
      set({});
      show('Сохранено');
    } catch {
      show('Не удалось сохранить настройки. Попробуйте ещё раз.');
    }
  }
  return (
    <section className="settings-panel">
      <h2>{t('Персонализация')}</h2>
      <FanChoices draft={{ ...fan, ...patch }} update={update} settings />
      <div className="tt-panel">
        <details>
          <summary>{t('Имя и ник')}</summary>
          <FanChoices draft={{ ...fan, ...patch }} update={update} identity settings />
        </details>
        {Object.keys(patch).length > 0 && (
          <button className="tt-primary" disabled={status === 'Сохраняем настройки…'} onClick={() => void save()}>
            {t('Сохранить')}
          </button>
        )}
        {status && <span role="status">{t(status)}</span>}
      </div>
    </section>
  );
}
