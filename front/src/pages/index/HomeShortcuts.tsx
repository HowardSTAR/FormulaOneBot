import { useLanguage } from '../../helpers/language';
import { Link } from 'react-router-dom';
import { HomeIcon } from './HomeIcon';

export function HomeShortcuts({ season }: { season: number }) {
  const { t } = useLanguage();
  return <nav className="home-explore" aria-label={t('Подробнее о чемпионате')}>
    <Link to={`/season?year=${season}&filter=past`} data-analytics-action="results_open"><HomeIcon name="results" /><span>{t('Результаты сессий')}</span><HomeIcon name="chevronRight" /></Link>
    <Link to="/wiki" data-analytics-action="wiki_open"><HomeIcon name="help" /><span>{t('Как устроен чемпионат')}</span><HomeIcon name="chevronRight" /></Link>
  </nav>;
}
