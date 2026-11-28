import { useLanguage as usePageLanguage } from '../helpers/language';
import { useState } from 'react';
import { useLanguage, type Language } from '../helpers/language';
import './language-switch.css';

export function LanguageSwitch() {
  const { t: translatePage } = usePageLanguage();
  const { t, language, changeLanguage, ready } = useLanguage();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(false);

  const choose = async (next: Language) => {
    if (next === language || pending) return;
    setPending(true);
    setError(false);
    try { await changeLanguage(next); }
    catch { setError(true); }
    finally { setPending(false); }
  };

  return <div className="language-switch">
    <div className="language-switch-options" role="group" aria-label={t('Язык')} aria-busy={pending}>
      <button type="button" lang="ru" aria-label={translatePage("Русский")} aria-pressed={language === 'ru'} aria-disabled={pending || !ready} onClick={() => ready && void choose('ru')}>RU</button>
      <button type="button" lang="en" aria-label="English" aria-pressed={language === 'en'} aria-disabled={pending || !ready} onClick={() => ready && void choose('en')}>EN</button>
    </div>
    {error && <span className="language-switch-error" role="alert">{t('Не удалось сохранить язык. Попробуйте ещё раз.')}</span>}
  </div>;
}
