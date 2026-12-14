import { useEffect, useRef, useState } from 'react';
import { useLanguage } from '../helpers/language';
import type { DetailedCircuit } from '../assets/detailedCircuits';
import { apiRequest } from '../helpers/api';
import './hub.css';
import './track-viewer.css';

type Outline = { name: string; points: number[][] };
let outlines: Promise<Record<string, Outline>> | undefined;
function outline(location: string) {
  const key = location
    .toLowerCase()
    .normalize('NFD')
    .replace(/[^a-z0-9]/g, '');
  const aliases: Record<string, string> = {
    montecarlo: 'monaco',
    miamigardens: 'miami',
    marinabay: 'singapore',
    abudhabi: 'yasmarina',
    kualalumpur: 'sepang',
    spa: 'spafrancorchamps',
    catalunya: 'barcelona',
  };
  outlines ??= fetch('/static/circuit/outlines.json')
    .then((r) => r.json())
    .catch((e) => {
      outlines = undefined;
      throw e;
    });
  return outlines.then((data) => data[aliases[key] || key]);
}
export default function TrackViewer({
  data,
  location,
  initialOpen = false,
}: {
  initialOpen?: boolean;
  data: DetailedCircuit | null;
  location: string;
}) {
  const { t } = useLanguage();
  const [available, set] = useState(false);
  const [line, store] = useState<Outline>();
  const [open, toggle] = useState(initialOpen);
  const [error, fail] = useState(false);
  const [night, darken] = useState(true),
    [detail, expand] = useState(false);
  const [camera, choose] = useState('free');
  const [full, fullscreen] = useState(false);
  const [ready, show] = useState(false);
  const stage = useRef<HTMLDivElement>(null);
  const controls = useRef<ReturnType<typeof import('./trackScene').mount> | null>(null);
  useEffect(() => {
    let active = true;
    void apiRequest<{ tracks: boolean }>('/api/hub/features')
      .then(async (f) => {
        if (!f.tracks || !active || !window.WebGL2RenderingContext) return;
        const shape = data ? undefined : await outline(location);
        if (active) {
          store(shape);
          set(!!(data || shape));
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [data, location]);
  useEffect(() => {
    if (!available || !open) return;
    let active = true;
    const fallback = () => {
      if (active) {
        fail(true);
        toggle(false);
      }
    };
    void import('./trackScene')
      .then(({ mount }) => {
        if (!active || !stage.current) return;
        controls.current = mount(stage.current, data, line?.points ?? [], fallback);
        show(true);
      })
      .catch(fallback);
    return () => {
      active = false;
      controls.current?.dispose();
      controls.current = null;
      show(false);
    };
  }, [available, open, data, line]);
  useEffect(() => {
    if (ready) controls.current?.change(camera, night, detail);
  }, [camera, night, detail, ready]);
  if (!available) return null;
  return (
    <section className={'tt-panel tt-track' + (open && full ? ' tt-expanded' : '')}>
      <div className="tt-row">
        <button
          onClick={() => {
            fail(false);
            fullscreen(false);
            toggle(!open);
          }}
        >
          {t(open ? 'К схеме 2D' : 'Открыть в 3D')}
        </button>
        {open && (
          <>
            <button aria-pressed={detail} onClick={() => expand(!detail)}>
              {t('Детально')}
            </button>
            <button onClick={() => darken(!night)}>{t(night ? 'День' : 'Ночь')}</button>
          </>
        )}
      </div>
      {error && <p role="alert">{t('3D недоступно. Используйте схему 2D.')}</p>}
      {open && (
        <>
          <div className="tt-viewport" ref={stage}>
            {!ready && <small role="status">{t('Загрузка…')}</small>}
          </div>
          <div className="tt-row">
            <select aria-label={t('Камера')} value={camera} onChange={(e) => choose(e.target.value)}>
              <option value="free">{t('Свободная камера')}</option>
              <option value="orbit">{t('Облёт')}</option>
              <option value="top">{t('Сверху')}</option>
              <option value="lap">{t('Круг по трассе')}</option>
              {data && <option value="start">{t('Старт / финиш')}</option>}
              {data?.corners.map(([n]) => (
                <option key={n} value={'turn' + n}>
                  {t('Поворот')} {n}
                </option>
              ))}
            </select>
            {['−', '+'].map((s, i) => (
              <button
                key={s}
                aria-label={t(i ? 'Увеличить' : 'Уменьшить')}
                onClick={() => controls.current?.zoom(i ? 0.8 : 1.25)}
              >
                {s}
              </button>
            ))}
            <button onClick={() => fullscreen(!full)}>⛶ {t(full ? 'Свернуть' : 'На весь экран')}</button>
          </div>
          <small>
            {line?.name} {t('Схема без высот. Окружение условное, движение смоделировано без телеметрии.')}
            {line && (
              <>
                {' '}
                {t('Архивный контур может отличаться от конфигурации сезона.')}{' '}
                <a href="/static/circuit/outlines.LICENSE.txt" target="_blank" rel="noreferrer">
                  © Tomislav Bacinger · MIT
                </a>
              </>
            )}
          </small>
        </>
      )}
    </section>
  );
}
