import { useLanguage } from '../../helpers/language';
import { useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from 'react';
import { Chart, type ChartConfiguration, registerables } from 'chart.js';
import { getTheme, subscribeTheme } from '../../helpers/theme';
import { rgbaFromHex } from './compareModel';

Chart.register(...registerables);

type Series = { code: string; name: string; color: string; history: (number | null)[] };
type ChartProps = {
  labels: string[];
  visibleSeries: Series[];
  heading: string;
  description: string;
  note: string;
  cumulative?: boolean;
  percent?: boolean;
  children?: ReactNode;
};

const patterns = [[], [8, 4], [2, 4], [7, 3, 2, 3], [4, 3]];
const dash = (index: number) => patterns[index % patterns.length];
const normalize = (text: string) => text.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase().trim();

export function ComparisonChart({ labels, visibleSeries, heading, description, note, children, cumulative = false, percent = false }: ChartProps) {
  const { t, locale } = useLanguage();
  const [picked, setPicked] = useState<string[]>([]);
  const [full, setFull] = useState(false);
  const [expanded, setExpanded] = useState<boolean>();
  const [search, setSearch] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  const legendButton = useRef<HTMLButtonElement>(null);
  const expandButton = useRef<HTMLButtonElement>(null);
  const [inlineHeight, setInlineHeight] = useState(0);
  const selected = useMemo(() => {
    const byCode = new Map(visibleSeries.map(series => [series.code, series]));
    return picked.flatMap(code => byCode.get(code) ?? []);
  }, [visibleSeries, picked]);
  const active = useMemo(() => new Map(selected.map((s, i) => [s.code, i])), [selected]);
  const many = visibleSeries.length > 6;
  const open = expanded ?? (!many && !full);
  const format = (value: number | null | undefined) => value == null ? '—' :
    value.toLocaleString(locale) + (percent ? '%' : '');
  const toggleLegend = () => {
    setExpanded(!open);
    setSearch('');
  };
  const pick = (code: string) => {
    setPicked(current => current.includes(code)
      ? current.filter(value => value !== code)
      : [...current.filter(value => active.has(value)), code]);
  };
  const finishPicking = () => {
    toggleLegend();
    legendButton.current?.focus({ preventScroll: true });
    if (!full) legendButton.current?.closest('.chart-view')?.scrollIntoView({ block: 'start', behavior: 'instant' });
  };

  const ownsScreen = useRef(false);
  const toggleScreen = () => {
    setExpanded(false);
    setSearch('');
    if (full) {
      dialog.current?.close();
      return;
    }
    const modal = dialog.current!;
    setInlineHeight(modal.previousElementSibling?.getBoundingClientRect().height ?? 0);
    setFull(true);
    modal.showModal();
    // iPhone browsers without the Fullscreen API still get a viewport-sized dialog.
    if (!document.fullscreenElement && document.fullscreenEnabled) {
      void document.documentElement.requestFullscreen().then(async () => {
        if (!modal.open) return document.exitFullscreen();
        ownsScreen.current = true;
        const orientation = screen.orientation as ScreenOrientation & { lock?: (mode: 'landscape') => Promise<void> };
        await orientation?.lock?.('landscape');
      }).catch(() => { /* The portrait layout rotates the plot when locking isn't supported. */ });
    }
  };

  useEffect(() => {
    if (!full) return;
    const modal = dialog.current!;
    const changed = () => {
      if (ownsScreen.current && !document.fullscreenElement) modal.close();
    };
    document.addEventListener('fullscreenchange', changed);
    return () => {
      document.removeEventListener('fullscreenchange', changed);
      if (ownsScreen.current) {
        ownsScreen.current = false;
        if (document.fullscreenElement === document.documentElement) void document.exitFullscreen().catch(() => {});
      }
    };
  }, [full]);

  const chartRef = useRef<HTMLCanvasElement>(null);

  const theme = useSyncExternalStore(subscribeTheme, getTheme);
  useEffect(() => {
    if (!chartRef.current || visibleSeries.length === 0 || labels.length === 0) return;
    const context = chartRef.current.getContext("2d");
    if (!context) return;

    const tokens = getComputedStyle(document.documentElement);
    const ink = tokens.getPropertyValue("--design-ink").trim();
    const muted = tokens.getPropertyValue("--design-muted").trim();
    const surface = tokens.getPropertyValue("--design-surface").trim();
    const grid = tokens.getPropertyValue("--design-line").trim();
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const participantsCount = visibleSeries.length;
    const lineWidth = participantsCount <= 4 ? 2.7 : participantsCount <= 10 ? 1.9 : 1.25;
    const pointRadius = participantsCount <= 5 ? 2.6 : participantsCount <= 10 ? 1.5 : 0;

    const markers = ['circle', 'rectRot', 'triangle', 'rect'] as const;
    const config: ChartConfiguration<"line"> = {
      type: "line",
      data: {
        labels,
        datasets: visibleSeries.map((series, index) => {
          const rank = active.get(series.code);
          const highlighted = rank !== undefined;
          const mutedLine = active.size > 0 && !highlighted;
          return {
            label: series.name,
            order: highlighted ? -1 : 0,
            data: series.history,
            spanGaps: false,
            stepped: cumulative ? "after" : false,
            borderColor: mutedLine ? rgbaFromHex(series.color, .16) : series.color,
            borderDash: highlighted ? [] : dash(index),
            backgroundColor: rgbaFromHex(series.color, 0.16),
            pointBackgroundColor: series.color,
            pointBorderColor: surface,
            pointBorderWidth: participantsCount <= 8 ? 1.5 : 0,
            pointStyle: highlighted ? markers[rank % markers.length] : 'circle',
            pointRadius: highlighted ? 3.5 : mutedLine ? 0 : pointRadius,
            pointHoverRadius: mutedLine ? 0 : 4.5,
            borderWidth: highlighted ? 3 : lineWidth,
            tension: participantsCount <= 8 ? 0.28 : 0.18,
            cubicInterpolationMode: "monotone",
            fill: false,
          };
        }),
      },
      options: {
        responsive: !full,
        // Mouse/click offsets are local to the canvas even when CSS rotates the dialog.
        events: full ? ['mousemove', 'mouseout', 'click'] : undefined,
        maintainAspectRatio: false,
        normalized: true,
        animation: { duration: reduceMotion || participantsCount > 10 ? 0 : 260 },
        interaction: { mode: !active.size && participantsCount > 6 ? "nearest" : "index", intersect: false },
        layout: { padding: { top: 8, right: 8, bottom: 4, left: 2 } },
        plugins: {
          legend: { display: false },
          tooltip: {
            filter: (item, index) => active.size ? active.has(visibleSeries[item.datasetIndex].code) && index < 6 : index < 6,
            backgroundColor: surface,
            borderColor: grid,
            borderWidth: 1,
            titleColor: ink,
            bodyColor: ink,
            padding: 12,
            boxPadding: 5,
            usePointStyle: true,
            itemSort: (left, right) => (right.parsed.y ?? 0) - (left.parsed.y ?? 0),
            callbacks: {
              label: (item) => `${item.dataset.label}: ${item.parsed.y?.toLocaleString(locale)}${percent ? '%' : ''}`,
              labelColor: (item) => {
                const color = String(item.dataset.borderColor || "#ffffff");
                return {
                  borderColor: color,
                  backgroundColor: color,
                  borderWidth: 2,
                  borderRadius: 4,
                };
              },
            },
          },
        },
        scales: {
          y: {
            beginAtZero: true,
            max: percent ? 100 : undefined,
            grace: percent ? 0 : 1,
            grid: { color: grid },
            ticks: {
              color: muted,
              padding: 8,
              precision: 0,
              callback: value => percent ? value + '%' : value,
            },
            border: { color: grid },
          },
          x: {
            grid: { color: grid },
            ticks: {
              color: muted,
              autoSkip: true,
              maxTicksLimit: 12,
              maxRotation: 0,
              minRotation: 0,
            },
            border: { color: grid },
          },
        },
      },
    };

    const chart = new Chart(context, config);
    // Chart.js measures the transformed bounding box in portrait. Use layout
    // dimensions so rotating the viewport does not swap the two axes.
    const host = context.canvas.parentElement!;
    const resize = () => chart.resize(host.clientWidth, host.clientHeight);
    const observer = full ? new ResizeObserver(resize) : null;
    if (observer) {
      resize();
      observer.observe(host);
    }
    return () => {
      observer?.disconnect();
      chart.destroy();
    };
  }, [labels, visibleSeries, theme, cumulative, active, percent, full, locale]);

  const controls = <div className="chart-toolbar">
    {!full && <h2>{heading}</h2>}
    {full && (children || <strong>{heading}</strong>)}
    {full && <button className="chart-full-legend" type="button" ref={legendButton} onClick={toggleLegend} aria-expanded={open}>
      {t('Легенда')} · {visibleSeries.length}
    </button>}
    <button className="chart-expand" ref={full ? undefined : expandButton} type="button" onClick={toggleScreen}
      aria-label={full ? t('Закрыть') : t('На весь экран')} title={full ? t('Закрыть') : t('На весь экран')}>
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d={full ? 'M6 6l12 12M6 18 18 6' : 'M3 9V3h6m6 0h6v6m0 6v6h-6m-6 0H3v-6'} />
      </svg>
    </button>
  </div>;
  const query = normalize(search);
  const matches = visibleSeries.map((series,index) => ({ series, index })).filter(({series}) => normalize(series.name).includes(query));
  const content = <div className="chart-view" data-full={full || undefined}>
    {controls}
    {!full && <>{children}<p className="comparison-note">{note}</p></>}
    {selected.length > 0 && <div className="chart-picked" aria-live="polite">
      {selected.map((series, index) => <button key={series.code} type="button"
        aria-label={t('Снять выделение с {{0}}', [series.name])}
        onClick={() => pick(series.code)}>
        <i aria-hidden="true" data-marker={index % 4} style={{ backgroundColor: series.color }} />
        <strong>{series.name}</strong>
        <b>{format(series.history.at(-1))}</b>
        <span aria-hidden="true">×</span>
      </button>)}
    </div>}
    <div className="comparison-chart-canvas"><canvas ref={chartRef} role="img" aria-label={[description, ...selected.map(series => series.name)].join(' · ')} /></div>
    {!full && <button type="button" className="chart-legend-toggle" ref={legendButton} aria-expanded={open} onClick={toggleLegend}>
      <svg width="20" height="20" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.7" fill="none" aria-hidden="true"><circle cx="10" cy="10" r="6.5"/><path d="m15 15 6 6"/></svg>
      {t('Легенда')} <span>{visibleSeries.length}</span>
      <svg width="18" height="18" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="2" fill="none" aria-hidden="true"><path d={open ? 'm6 15 6-6 6 6' : 'm6 9 6 6 6-6'} /></svg>
    </button>}
    {open && <div className="chart-key">
      <div className="chart-key-actions">
        <span role="status">{t('Выделено — {{0}}', [selected.length])}</span>
        {selected.length > 0 && <button type="button" onClick={() => setPicked([])}>{t('Снять все')}</button>}
        <button type="button" onClick={finishPicking}>{t('Готово')}</button>
      </div>
      {(many || full) && <input type="search" autoComplete="off" placeholder={t('Имя или сезон…')} aria-label={t('Поиск по легенде')}
        value={search} onChange={event => setSearch(event.target.value)} />}
      <div className="comparison-legend" role="group" aria-label={t('Легенда графика')}>
        {!matches.length && <p role="status">{t('Ничего не найдено. Измените поисковый запрос.')}</p>}
        {matches.map(({series,index}) => <button key={series.code} type="button" aria-pressed={active.has(series.code)} onClick={() => pick(series.code)}>
          <svg width="24" height="12" viewBox="0 0 24 12" aria-hidden="true"><path d="M0 6h24" stroke={series.color} strokeWidth="3" strokeDasharray={active.has(series.code) ? undefined : dash(index).join(' ') || undefined} /></svg>
          <strong>{series.name}</strong>
          {active.has(series.code) && <b aria-hidden="true">✓</b>}
          {cumulative && <span>{format(series.history.at(-1))}</span>}
        </button>)}
      </div>
    </div>}
  </div>;

  return <>
    {full ? <div aria-hidden="true" style={{ height: inlineHeight }} /> : content}
    <dialog className="chart-dialog" ref={dialog} aria-label={heading} onClose={() => {
      setFull(false);
      setExpanded(false);
      setSearch('');
      requestAnimationFrame(() => {
        expandButton.current?.focus({ preventScroll: true });
        expandButton.current?.closest('.comparison-chart')?.scrollIntoView({ block: 'start', behavior: 'instant' });
      });
    }}>{full && content}</dialog>
  </>;
}
