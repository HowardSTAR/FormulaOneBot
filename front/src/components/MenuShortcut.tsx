import { useLanguage as usePageLanguage } from '../helpers/language';
import { Link, useLocation } from 'react-router-dom';
import { HomeIcon } from '../pages/index/HomeIcon';
import './menu-shortcut.css';

export function MenuShortcut() {
  const { t: translatePage } = usePageLanguage();
  const { pathname, search } = useLocation();
  if (pathname === '/menu') return null;
  return <Link to="/menu" state={{ menuFrom: pathname + search }} className="menu-shortcut">
    <HomeIcon name="menu" /><span>{translatePage("Меню")}</span>
  </Link>;
}
