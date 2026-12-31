import { Suspense, useRef, useCallback, useEffect } from "react";
import { Outlet, useNavigate, useLocation } from "react-router-dom";
import { bindTelegramBack, hapticImpact } from "../helpers/telegram";
import { AppHeader } from "./AppHeader";
import { LegalFooter } from "./LegalFooter";
import { screenContext } from '../helpers/analyticsContext';
import { trackScreen } from '../helpers/analytics';
import { EngagementEntry } from './EngagementEntry';
import { NotificationEntry } from './NotificationEntry';
import { RouteContext } from './RouteContext';
import { DataReceipt } from './DataReceipt';
import { AnalyticsChoice } from './AnalyticsChoice';
import { FirstVisitGuide } from './FirstVisitGuide';
import { PageMotion } from './PageMotion';
import { HomeDock } from './HomeDock';
import { LanguageSwitch } from './LanguageSwitch';
import { useLanguage } from '../helpers/language';
import { HomeToolbar } from './HomeToolbar';
import { useMediaQuery } from '../helpers/useMediaQuery';
import '../assets/home-glass.css';

const EDGE_THRESHOLD = 30;
const SWIPE_THRESHOLD = 60;

export function SwipeBackLayout() {
  const { t } = useLanguage();
  const navigate = useNavigate();
  const location = useLocation();
  const goBack = useCallback(() => {
    if (!document.dispatchEvent(new Event('turbotears-back', {cancelable: true}))) return;
    if (Number(window.history.state?.idx) > 0) navigate(-1); else navigate('/');
  }, [navigate]);
  useEffect(() => bindTelegramBack(location.pathname !== '/' || !!location.search, goBack),
    [goBack, location.pathname, location.search]);
  const startX = useRef(0);
  const startY = useRef(0);
  const tracking = useRef(false);
  const previousPathRef = useRef<string | null>(null);
  const lastScreen = useRef<string | null>(null);
  useEffect(() => {
    const { action, key } = screenContext(location.pathname, location.search);
    if (lastScreen.current === key) return;
    lastScreen.current = key;
    trackScreen(location.pathname, action);
  }, [location.pathname, location.search]);

  const handleTouchStart = useCallback(
    (e: React.TouchEvent) => {
      const touch = e.touches[0];
      if (!touch) return;
      if (touch.clientX <= EDGE_THRESHOLD) {
        tracking.current = true;
        startX.current = touch.clientX;
        startY.current = touch.clientY;
      }
    },
    []
  );

  const handleTouchMove = useCallback((e: React.TouchEvent) => {
    if (!tracking.current) return;
    const touch = e.touches[0];
    if (!touch) return;
    const deltaX = touch.clientX - startX.current;
    const deltaY = Math.abs(touch.clientY - startY.current);
    if (deltaX < 0 || deltaY > deltaX * 1.5) {
      tracking.current = false;
    }
  }, []);

  const handleTouchEnd = useCallback(
    (e: React.TouchEvent) => {
      if (!tracking.current) return;
      const touch = e.changedTouches[0];
      if (!touch) {
        tracking.current = false;
        return;
      }
      const deltaX = touch.clientX - startX.current;
      tracking.current = false;
      if (deltaX >= SWIPE_THRESHOLD && location.pathname !== "/") {
        hapticImpact("light");
        goBack();
      }
    },
    [goBack, location.pathname]
  );

  const routeKey =
    location.pathname === "/"
      ? "home"
      : location.pathname
          .replace(/^\/+/, "")
          .replace(/\/+/g, "-")
          .replace(/[^a-z0-9-_]/gi, "")
          .toLowerCase() || "page";

  const mobile = useMediaQuery('(max-width: 899px)');
  const showFooter = ![
    'home', 'menu', 'season', 'next-race', 'practice-results', 'sprint-quali-results',
    'sprint-results', 'quali-results', 'race-results', 'reaction-game', 'reflex-grid-game',
    'driver-details', 'constructor-details', 'admin', 'prediction-analytics', 'contact-admin',
    'account', 'settings', 'drivers', 'constructors', 'predictions', 'compare', 'history',
  ].includes(routeKey) && !/^profile(?:-\d+)?$/.test(routeKey);
  return (
    <div onTouchStart={handleTouchStart} onTouchMove={handleTouchMove} onTouchEnd={handleTouchEnd} className="app-shell design-shell glass-home">
      <EngagementEntry />
      <NotificationEntry />
      <RouteContext />
      <a className="design-skip" href="#page-content">{t('Перейти к содержимому')}</a>
      {!mobile && <AppHeader />}
      <div className="app-content">
        {(!mobile || routeKey === 'menu') && <HomeToolbar desktop={!mobile} />}
        <section className={`app-page-main route-${routeKey}`} id="page-content" tabIndex={-1}>
          {mobile && routeKey === 'home' && <div className="home-language"><LanguageSwitch /></div>}
          <Suspense fallback={<div className="route-loading" role="status">{t('Загрузка раздела…')}</div>}>
            <PageMotion key={location.pathname} pathname={location.pathname} previousPathRef={previousPathRef} />
            <Outlet />
          </Suspense>
          <DataReceipt />
          {['season', 'predictions', 'next-race', 'menu'].includes(routeKey) && <AnalyticsChoice />}
        </section>
        {showFooter && <LegalFooter />}
        <HomeDock />
      </div>
      <FirstVisitGuide />
    </div>
  );
}
