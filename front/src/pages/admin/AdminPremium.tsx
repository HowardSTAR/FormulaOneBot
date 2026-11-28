import { useLanguage as usePageLanguage } from '../../helpers/language';
import { useEffect, useState } from 'react';
import { apiRequest } from '../../helpers/api';

type Mode = 'enabled' | 'disabled' | 'boosty';
type PremiumStatus = { active: boolean; premium_active: boolean; premium_override: boolean | null };

export function AdminPremium() {
  const { t: translatePage } = usePageLanguage();
  const [status, setStatus] = useState<PremiumStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  useEffect(() => {
    let active = true;
    void apiRequest<PremiumStatus>('/api/admin/me/premium').then(value => {
      if (active) setStatus(value);
    }).catch(reason => {
      if (active) setError(reason instanceof Error ? reason.message : 'Не удалось загрузить премиум');
    });
    return () => { active = false; };
  }, []);

  const change = async (mode: Mode) => {
    setBusy(true); setError(''); setMessage('');
    try {
      const value = await apiRequest<PremiumStatus>('/api/admin/me/premium', { mode }, 'PATCH');
      setStatus(value);
      setMessage(mode === 'boosty' ? 'Премиум снова зависит от подписки Boosty.' : `Премиум ${value.premium_active ? 'включён' : 'отключён'} вручную.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Не удалось изменить премиум');
    } finally { setBusy(false); }
  };
  const mode = !status || status.premium_override === null ? 'boosty' : status.premium_override ? 'enabled' : 'disabled';

  return <section className="admin-users-card admin-premium" aria-labelledby="own-premium-title" aria-busy={busy}>
    <h3 id="own-premium-title">{translatePage("Мой премиум")}</h3>
    <p>{translatePage("Ручной выбор действует только для вашего аккаунта и сохраняется независимо от проверок Boosty.")}</p>
    <p role="status">{!status ? translatePage("Загружаем статус…") : translatePage("Премиум {{0}} · {{1}}", [(status.premium_active ? 'включён' : 'отключён'), (mode === 'boosty' ? 'по подписке Boosty' : 'вручную')])}</p>
    <div className="admin-premium-actions">
      <button type="button" disabled={busy || !status || mode === 'enabled'} onClick={() => void change('enabled')}>{translatePage("Включить премиум")}</button>
      <button type="button" disabled={busy || !status || mode === 'disabled'} onClick={() => void change('disabled')}>{translatePage("Отключить премиум")}</button>
      <button type="button" disabled={busy || !status || mode === 'boosty'} onClick={() => void change('boosty')}>{translatePage("По подписке Boosty")}</button>
    </div>
    {busy && <p role="status">{translatePage("Сохраняем…")}</p>}
    {message && <p role="status">{translatePage(message)}</p>}
    {error && <p role="alert">{translatePage(error)}</p>}
  </section>;
}
