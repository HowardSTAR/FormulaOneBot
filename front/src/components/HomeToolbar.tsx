import { Link } from 'react-router-dom';
import { AccountShortcut } from './AccountShortcut';
import { LanguageSwitch } from './LanguageSwitch';
import { useLanguage } from '../helpers/language';
import { ThemeToggle } from './ThemeToggle';
import { NotificationShortcut } from './NotificationShortcut';

export function HomeToolbar({ desktop }: { desktop: boolean }) {
  const { t } = useLanguage();
  return <div className="home-toolbar">
    <Link to="/" className="home-toolbar-brand" aria-label={t('TurboTears — главная')}><span>Turbo</span><span>Tears</span></Link>
    <div className="home-toolbar-actions"><ThemeToggle /><NotificationShortcut showReminder={desktop} /><AccountShortcut />{desktop && <LanguageSwitch />}</div>
  </div>;
}
