import { useLanguage } from '../helpers/language';

/** Use the actual place so filtered boards and tied scores keep their colours. */
export function TablePosition({ place, standalone = false }: { place?: number | null; standalone?: boolean }) {
  const { t } = useLanguage();
  return <span className="table-position" data-place={place}>
    {standalone && <span className="table-position-label">{t('Место ')}</span>}
    {place && place > 0 ? place : '—'}
  </span>;
}
