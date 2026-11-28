import { useEffect, useRef, useState, type ReactNode } from 'react';
import { apiRequest } from '../helpers/api';
import { AUTH_CHANGED_EVENT, useAuthState } from '../helpers/auth';
import { LanguageContext, type Language, type TranslationCatalog } from '../helpers/language';

const storageKey = 'turbotears-language';
type Preference = { language: Language | null };
const loadEnglish = async (): Promise<TranslationCatalog> => (await import('../locales/en.json')).default;

function browserLanguage(): Language {
  try { return localStorage.getItem(storageKey) === 'en' ? 'en' : 'ru'; }
  catch { return 'ru'; }
}

export function LanguageProvider({ children }: { children: ReactNode }) {
  const [language, setLanguage] = useState(browserLanguage);
  const [catalog, setCatalog] = useState<TranslationCatalog>();
  const auth = useAuthState();
  const guestLanguage = useRef(language);
  const revision = useRef(0);
  const writing = useRef(false);

  useEffect(() => {
    document.documentElement.lang = language;
  }, [language]);

  useEffect(() => {
    if (language !== 'en' || catalog) return;
    let active = true;
    void loadEnglish().then(messages => { if (active) setCatalog(messages); }).catch(() => {});
    return () => { active = false; };
  }, [language, catalog]);

  useEffect(() => {
    if (!auth.loaded) return;
    if (!auth.signedIn) {
      setLanguage(guestLanguage.current);
      return;
    }
    let active = true;
    const refresh = async () => {
      const current = ++revision.current;
      if (writing.current) return;
      try {
        const preference = await apiRequest<Preference>('/api/account/language');
        const next = preference.language ?? guestLanguage.current;
        const messages = next === 'en' ? await loadEnglish() : undefined;
        if (active && current === revision.current) {
          if (messages) setCatalog(messages);
          setLanguage(next);
        }
      } catch { /* Keep the current language when the account cannot be reached. */ }
    };
    void refresh();
    window.addEventListener(AUTH_CHANGED_EVENT, refresh);
    window.addEventListener('focus', refresh);
    return () => {
      active = false;
      window.removeEventListener(AUTH_CHANGED_EVENT, refresh);
      window.removeEventListener('focus', refresh);
    };
  }, [auth.loaded, auth.signedIn]);

  const changeLanguage = async (next: Language) => {
    if (writing.current) throw new Error("Another language change is in progress");
    revision.current++;
    writing.current = true;
    try {
      if (next === 'en' && !catalog) setCatalog(await loadEnglish());
      if (auth.signedIn) await apiRequest<Preference>('/api/account/language', { language: next }, 'POST');
      else {
        guestLanguage.current = next;
        try { localStorage.setItem(storageKey, next); } catch { /* Apply for this session. */ }
      }
      setLanguage(next);
    } finally {
      writing.current = false;
    }
  };

  return <LanguageContext.Provider value={{ language, changeLanguage, catalog, ready: auth.loaded }}>{children}</LanguageContext.Provider>;
}
