import { createContext, useCallback, useContext } from 'react';

export type Language = 'ru' | 'en';
export type TranslationCatalog = Readonly<Record<string, string>>;

export function translate<T>(language: Language, text: T, values?: readonly unknown[], catalog?: TranslationCatalog): T {
  if (typeof text !== 'string') return text;
  let message: string = text;
  if (language === 'en' && catalog && Object.hasOwn(catalog, text)) message = catalog[text];
  const localized = values ? message.replace(/\{\{(\d+)\}\}/g, (placeholder, index) => Number(index) < values.length ? String(values[Number(index)]) : placeholder) : message;
  return localized as T;
}

export const LanguageContext = createContext<{ language: Language; ready: boolean; catalog?: TranslationCatalog; changeLanguage: (language: Language) => Promise<void> }>({
  language: 'ru',
  ready: true,
  changeLanguage: () => Promise.resolve(),
});

export function useLanguage() {
  const { language, changeLanguage, ready, catalog } = useContext(LanguageContext);
  const t = useCallback(<T>(text: T, values?: readonly unknown[]) => translate(language, text, values, catalog), [language, catalog]);
  return { language, locale: language === 'en' ? 'en-GB' : 'ru-RU', changeLanguage, ready, t };
}
