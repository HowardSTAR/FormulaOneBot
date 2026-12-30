import type { LatestResult } from './latestResult';
import { HomeSpotlight } from './HomeSpotlight';
import { HomeSectionHero } from './HomeSections';
import type { HomeSection } from './home-section-model';
import './home-showcase.css';

export function HomeShowcase({ recent, season, section }: { recent: LatestResult | null; season: number; section: HomeSection }) {
  return <div className="home-showcase">
    {section === 'season' ? <HomeSpotlight recent={recent} season={season} /> : <HomeSectionHero section={section} />}
  </div>;
}
