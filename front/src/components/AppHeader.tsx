import { useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { useLanguage } from '../helpers/language';
import { useAuthState } from '../helpers/auth';
import { homeSectionPath } from '../helpers/homeSections';
import { navigationFor, navigationActive, type NavigationGroup, type NavigationItem } from '../helpers/navigation';
import { startOnboarding } from '../helpers/onboarding';
import { HomeIcon, type HomeIconName } from '../pages/index/HomeIcon';

function NavigationIcon({ name }: { name: HomeIconName }) {
  return <HomeIcon name={name} />;
}

function SidebarLink({ item, pathname, search }: { item: NavigationItem; pathname: string; search: string }) {
  const { t } = useLanguage();
  const active = navigationActive(item, pathname, search);
  const to = item.homeView ? homeSectionPath(item.homeView, pathname === '/' ? search : '') : item.to;
  return <Link to={to} className={`app-header-link${active ? ' active' : ''}`} aria-current={active ? 'page' : undefined}>
    <span className="app-header-link-icon"><NavigationIcon name={item.icon} /></span><span className="app-header-link-label">{t(item.label)}</span>
  </Link>;
}

function SidebarAccordion({ group, pathname, search }: { group: NavigationGroup; pathname: string; search: string }) {
  const { t } = useLanguage();
  const active = group.items.some(item => navigationActive(item, pathname, search));
  const [choice, setChoice] = useState<{ pathname: string; open: boolean } | null>(null);
  const expanded = choice?.pathname === pathname ? choice.open : active;
  const id = `app-header-${group.id}-menu`;
  return <div className={`app-header-menu${expanded ? ' is-open' : ''}${active ? ' active' : ''}`}>
    <button type="button" className={`app-header-link app-header-menu-trigger${active ? ' active' : ''}`} aria-expanded={expanded} aria-controls={id} onClick={() => setChoice({ pathname, open: !expanded })}>
      <span className="app-header-link-icon"><NavigationIcon name={group.icon} /></span><span className="app-header-link-label">{t(group.label)}</span><span className="app-header-link-arrow" aria-hidden><HomeIcon name="chevronRight" /></span>
    </button>
    <div id={id} className="app-header-submenu" aria-hidden={!expanded}>
      {expanded && group.actions?.map(action => <button key={action.id} type="button" className="app-header-submenu-link" onClick={startOnboarding}>
        <span className="app-header-submenu-icon" aria-hidden><NavigationIcon name={action.icon} /></span>{t(action.label)}
      </button>)}
      {expanded && group.items.map(item => { const selected = navigationActive(item, pathname, search); return <Link key={item.to} to={item.to} className={`app-header-submenu-link${selected ? ' active' : ''}`} aria-current={selected ? 'page' : undefined}>
        <span className="app-header-submenu-icon" aria-hidden><NavigationIcon name={item.icon} /></span>{t(item.label)}
      </Link>; })}
    </div>
  </div>;
}

export function AppHeader() {
  const { t } = useLanguage();
  const auth = useAuthState();
  const { pathname, search } = useLocation();
  const nav = navigationFor(auth);
  return <header className="app-header">
    <div className="app-header-brand-wrap"><Link to="/" className="app-header-brand" aria-label={t('TurboTears — главная')}><span className="app-header-brand-accent">Turbo</span><span>Tears</span></Link><span className="app-header-brand-caption">Race intelligence</span></div>
    <nav className="app-header-nav" aria-label={t('Главное меню')}>
      {nav.sections.map(section => <section key={section.id} className="app-header-section" aria-labelledby={section.id === 'community' ? undefined : `app-header-section-${section.id}`} aria-label={section.id === 'community' ? t(section.label) : undefined}>
        {section.id !== 'community' && <h2 id={`app-header-section-${section.id}`} className="app-header-section-label">{t(section.label)}</h2>}
        {section.items.map(entry => 'to' in entry ? <SidebarLink key={entry.to} item={entry} pathname={pathname} search={search} /> : <SidebarAccordion key={entry.id} group={entry} pathname={pathname} search={search} />)}
      </section>)}
      {nav.management && <section className="app-header-section" aria-label={t(nav.management.label)}><SidebarAccordion group={nav.management} pathname={pathname} search={search} /></section>}
    </nav>
    <div className="app-header-bottom">
      <SidebarLink item={{ to: "/menu", label: "Меню", icon: "menu", activePaths: ["/menu"] }} pathname={pathname} search={search} />
      {auth.loaded && !auth.signedIn && <div className="app-header-guest"><HomeIcon name="account" /><span>{t('Гостевой режим')}</span></div>}
      <div className="app-header-status"><small>{t('Неофициальные данные автоспорта')}</small></div>
    </div>
  </header>;
}
