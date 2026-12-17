import { useLanguage } from '../helpers/language';

export function DriverTitles({ years, season, compact }: { years?: number[]; season: number; compact?: boolean }) {
  const { t } = useLanguage();
  if (!years?.length) return null;
  const label = t('Титулов за карьеру — {{0}}. Первый титул — {{1}}.', [years.length, years[0]]);
  return <span className="driver-titles" title={label} role="img" aria-label={label}>
    <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round">
      <path d="M6 3h12v5c0 5-3 8-6 8S6 13 6 8zM6 5H2c0 5 2 7 5 7m11-7h4c0 5-2 7-5 7m-5 4v5m-5 0h10"/>
    </svg>
    {compact ? `×${years.length}` : t('Титулы — {{0}}', [years.length])}
    {years[0] === season && <span>· {t('Первый титул')}</span>}
  </span>;
}
