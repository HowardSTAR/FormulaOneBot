import { useEffect, useRef, useState, type ReactNode } from 'react';
import { mapForEvent } from '../../assets/courseMaps';
import { DetailedTrackMap } from '../../components/DetailedTrackMap';
import { apiRequest } from '../../helpers/api';
import { useLanguage } from '../../helpers/language';

export default function HomeCircuit({
  eventName,
  season,
  location,
  children,
}: {
  eventName: string;
  season: number;
  location?: string;
  children: ReactNode;
}) {
  const { t } = useLanguage();
  const data = mapForEvent(eventName, season, location);
  const host = useRef<HTMLSpanElement>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const node = host.current;
    const connection = (navigator as Navigator & { connection?: { saveData?: boolean } }).connection;
    if (!node || !data || !window.WebGL2RenderingContext || connection?.saveData) return;
    let live = true;
    let scene: ReturnType<typeof import('../../components/trackScene').mount> | undefined;
    function fallback() {
      scene?.dispose();
      scene = undefined;
      if (live) setReady(false);
    }
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting || !live) return;
      observer.disconnect();
      void apiRequest<{ tracks: boolean }>('/api/hub/features')
        .then(async (flags) => {
          if (!live || !flags.tracks) return;
          const { mount } = await import('../../components/trackScene');
          if (!live) return;
          scene = mount(node, data, [], fallback, true);
          scene.change('free', true, false);
          setReady(true);
        })
        .catch(fallback);
    });
    observer.observe(node);
    return () => {
      live = false;
      observer.disconnect();
      scene?.dispose();
    };
  }, [data]);
  if (!data) return children;
  const stamp = season === data.season ? data.season : t('Архив {{0}}', [data.season]);
  return (
    <DetailedTrackMap
      eventName={eventName}
      season={season}
      location={location}
      prefer3D={ready}
      triggerLabel={[ready ? '3D' : '2D', stamp].join(' · ') + ' ↗'}
      preview={
        <>
          <span className="home-track-scene" ref={host} aria-hidden="true" />
          {!ready && children}
        </>
      }
    />
  );
}
