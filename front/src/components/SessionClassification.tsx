import { useLanguage as usePageLanguage } from '../helpers/language';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiRequest } from '../helpers/api';
import { resultStatus } from '../helpers/presentation';
import { classificationRows, finishTime, lapMilliseconds, practiceGap, type SessionResultKind, type SessionResultRow } from '../helpers/sessionClassification';
import { homeTeamIdentity } from '../pages/index/team-identity';
import '../pages/index/home-team-colors.css';
import './session-classification.css';
import { DriverPortrait } from './DriverPortrait';

type Driver = { code: string; constructorName?: string };

export function SessionClassification({ rows: source, kind, season, label }: { rows: SessionResultRow[]; kind: SessionResultKind; season: number; label: string }) {
  const { t: translatePage, language } = usePageLanguage();
  const rows = classificationRows(source, kind);
  const [teams, setTeams] = useState<{ season: number; drivers: Driver[] } | null>(null);
  useEffect(() => {
    let active = true;
    apiRequest<{ drivers?: Driver[] }>('/api/drivers', { season }).then(response => {
      if (active) setTeams({ season, drivers: response.drivers || [] });
    }).catch(() => { /* The classification remains usable without optional team metadata. */ });
    return () => { active = false; };
  }, [season]);
  const hasLaps = source.some(entry => entry.laps != null);
  const qualifying = kind === 'quali' || kind === 'sprint-quali';
  const race = kind === 'race' || kind === 'sprint';
  if (!rows.length) return <p className="weekend-empty" role="status">{translatePage("В этой сессии пока нет опубликованных кругов.")}</p>;
  const identity = (row: SessionResultRow) => {
      const rawCode = row.code || row.driver;
      const code = rawCode && !['?', '-', '—'].includes(rawCode) ? rawCode : undefined;
      const name = row.name || code || 'Пилот не указан';
      const driver = teams?.season === season ? teams.drivers.find(driver => driver.code.toUpperCase() === code?.toUpperCase()) : undefined;
      const team = row.team || driver?.constructorName;
      return { code, name, team };
  };
  if (race) return <table className="protocol-table">
    <caption className="protocol-caption">{translatePage("Классификация: {{0}}", [label])}</caption>
    <thead><tr><th scope="col">№</th><th scope="col">{translatePage('Пилот')}</th>
      <th scope="col">{translatePage('Итог')}</th>
      {hasLaps && <th className="protocol-laps" scope="col">{translatePage('Круги')}</th>}
      <th scope="col">{translatePage('Очки')}</th>
    </tr></thead>
    <tbody>{rows.map((row, index) => {
      const { name, code, team } = identity(row);
      const finish = finishTime(row, language);
      const person = <><span>{name}{row.is_favorite_driver && <span aria-label={translatePage('Избранный пилот')}> ★</span>}</span><small>{team || code}</small></>;
      return <tr key={(code || name) + index} data-cutoff={row.position === (kind === 'sprint' ? 8 : 10) || undefined}>
        <td>{row.position > 0 ? row.position : '—'}</td>
        <th scope="row">{code ? <Link to={'/driver-details?code=' + encodeURIComponent(code) + '&season=' + season}>{person}</Link> : person}</th>
        <td>{finish ?? (row.status && row.status !== '—' ? translatePage(resultStatus(row.status)) : translatePage('Уточняется'))}</td>
        {hasLaps && <td className="protocol-laps">{row.laps ?? '—'}</td>}
        <td>{row.points ?? <span aria-label={translatePage('Данные уточняются')}>—</span>}</td>
      </tr>;
    })}</tbody>
  </table>;
  return <ol className="session-classification" aria-label={translatePage("Классификация: {{0}}", [(label)])}>
    {rows.map((row, index) => {
      const { code, name, team } = identity(row);
      const position = kind === 'practice' && lapMilliseconds(row.best) !== null ? index + 1 : row.position;
      const metrics = kind === 'practice' ? [
        { label: 'Лучший круг', value: row.best || '—' },
        { label: 'От лидера', value: practiceGap(row, rows[0]) },
        { label: 'Круги', value: row.laps ?? '—' },
      ] : qualifying ? [
        { label: 'Лучший круг', value: row.best || '—' },
        { label: 'Сегмент', value: row.segment || '—', segment: true },
      ] : [];
      const content = <>
        <span className="session-result-position" aria-label={position > 0 ? translatePage("Позиция {{0}}", [(position)]) : translatePage("Без позиции")}>{position > 0 ? String(position).padStart(2, '0') : '—'}</span>
        <DriverPortrait compact code={code} name={row.name || ''} season={season} className="session-driver-portrait" />
        <div className="session-result-identity"><h2>{name}{row.is_favorite_driver && <span className="session-result-favorite" aria-label={translatePage("Избранный пилот")}>★</span>}</h2><p>{team || code || '—'}</p></div>
        <dl className="session-result-metrics">{metrics.map(metric => <div key={metric.label}><dt>{translatePage(metric.label)}</dt><dd>{'segment' in metric ? <span className="session-quali-segment" data-segment={row.segment}>{metric.value}</span> : metric.value}</dd></div>)}</dl>
        {code && <svg className="session-result-chevron" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><path d="m9 5 7 7-7 7" /></svg>}
      </>;
      const segmentStart = qualifying && row.segment !== rows[index - 1]?.segment;
      return <li key={`${code || name}:${index}`} data-team={homeTeamIdentity('', team || '')} data-segment-start={segmentStart || undefined}>
        {segmentStart && row.segment && <p className="session-segment-heading">{row.segment}<span>{translatePage("Последний сегмент")}</span></p>}
        {code ? <Link className="session-result-row entrant-highlight" to={`/driver-details?code=${encodeURIComponent(code)}&season=${season}`}>{content}</Link> : <div className="session-result-row entrant-highlight has-no-code">{content}</div>}
      </li>;
    })}
  </ol>;
}
