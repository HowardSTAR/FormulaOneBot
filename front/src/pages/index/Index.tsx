import { useLanguage } from '../../helpers/language';
import { useEffect } from 'react';
import { useHeroData } from '../../context/useHeroData';
import { useAuthState } from '../../helpers/auth';
import { useMediaQuery } from '../../helpers/useMediaQuery';
import { useHomeSection } from './home-section-model';
import { HomeShowcase } from './HomeShowcase';
import { HomeSectionContent } from './HomeSections';
import { WeekendBoard } from './WeekendBoard';
import { AnalyticsChoice } from '../../components/AnalyticsChoice';
import { HomeStandings } from './HomeStandings';
import { HomeShortcuts } from './HomeShortcuts';
import { PersonalHome } from './PersonalHome';
import './home.css';
import './home-controls.css';
import './home-team-colors.css';
import './home-desktop.css';

export type { NextRaceResponse, SessionItem } from '../../context/HeroDataContext';

export default function IndexPage() {
  const { t } = useLanguage();
  const { nextRace, schedule, userTz, loaded, load } = useHeroData();
  const auth = useAuthState();
  const overview = useMediaQuery('(min-width: 1200px)');
  const section = useHomeSection();
  const season = nextRace?.standings_season ?? nextRace?.season ?? new Date().getUTCFullYear();
  const finalStandings = nextRace?.status === 'season_finished' || Boolean(nextRace?.season && nextRace.season > season);
  useEffect(() => { if (!loaded) void load(); }, [loaded, load]);

  return <main className="home-screen" data-overview={overview || undefined} data-section={section} data-account={auth.signedIn ? 'member' : 'guest'} id="home-content" tabIndex={-1}>
    <h1 className="home-sr-only">{t(section === 'season' ? 'Формула-1' : section === 'games' ? 'Игры' : section === 'guide' ? 'Справка и отзывы' : 'Подписка')}</h1>
    <HomeShowcase season={season} section={section} />
    {section === 'season' ? <>
    <div className="home-season-column">
      <div className="home-weekend">
        <WeekendBoard race={nextRace} sessions={schedule} timezone={userTz} loaded={loaded} onRetry={() => void load()} />
      </div>
      <AnalyticsChoice />
      <HomeStandings season={season} final={finalStandings} />
    </div>
    <div className="home-personal-column">
      {auth.signedIn && <PersonalHome auth={auth} timezone={userTz} />}
      <HomeShortcuts season={season} />
    </div>
    </> : <HomeSectionContent section={section} />}
  </main>;
}
