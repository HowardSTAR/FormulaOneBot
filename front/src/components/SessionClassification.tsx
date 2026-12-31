import { Fragment, useEffect, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { apiRequest } from '../helpers/api';
import { useLanguage } from '../helpers/language';
import { resultStatus } from '../helpers/presentation';
import { classificationRows, finishTime, lapMilliseconds, practiceGap, type SessionResultKind, type SessionResultRow } from '../helpers/sessionClassification';
import { HomeIcon } from '../pages/index/HomeIcon';
import { homeTeamIdentity } from '../pages/index/team-identity';
import { DriverPortrait } from './DriverPortrait';
import { TablePosition } from './TablePosition';
import './session-classification.css';

type Driver = { code: string; constructorName?: string };
type Column = { label: string; render: (row: SessionResultRow) => ReactNode };

export function SessionClassification({ rows: source, kind, season, label }: { rows: SessionResultRow[]; kind: SessionResultKind; season: number; label: string }) {
  const { t, language } = useLanguage();
  const rows = classificationRows(source, kind);
  const [teams, setTeams] = useState<{ season: number; drivers: Driver[] } | null>(null);
  useEffect(() => {
    let active = true;
    apiRequest<{ drivers?: Driver[] }>('/api/drivers', { season }).then(response => {
      if (active) setTeams({ season, drivers: response.drivers || [] });
    }).catch(() => { /* The classification remains usable without optional team metadata. */ });
    return () => { active = false; };
  }, [season]);

  if (!rows.length) return <p className="weekend-empty" role="status">{t('В этой сессии пока нет опубликованных кругов.')}</p>;
  const qualifying = kind === 'quali' || kind === 'sprint-quali';
  const race = kind === 'race' || kind === 'sprint';
  const best: Column = { label: t('Лучший круг'), render: row => row.best || '—' };
  const laps: Column = { label: t('Круги'), render: row => row.laps ?? '—' };
  const columns: Column[] = [];
  if (race) {
    columns.push({
      label: t('Итог'),
      render: row => finishTime(row, language) ?? (row.status && row.status !== '—' ? t(resultStatus(row.status)) : t('Уточняется')),
    });
    if (rows.some(row => row.laps != null)) columns.push(laps);
    columns.push({
      label: t('Очки'),
      render: row => row.points == null
        ? <span aria-label={t('Данные уточняются')}>—</span>
        : <strong className="session-points" data-scored={row.points > 0 || undefined}>{row.points}</strong>,
    });
  } else if (qualifying) {
    columns.push(best, {
      label: t('Сегмент'),
      render: row => row.segment ? <span className="session-quali-segment" data-segment={row.segment}>{row.segment}</span> : '—',
    });
  } else {
    columns.push(best, { label: t('От лидера'), render: row => practiceGap(row, rows[0]) }, laps);
  }

  return <table className="session-classification" role="table" data-metrics={columns.length}>
    <caption className="session-caption">{t('Классификация: {{0}}', [label])}</caption>
    <thead role="rowgroup">
      <tr role="row">
        <th role="columnheader" scope="col" aria-label={t('Место')}>№</th>
        <th role="columnheader" scope="col">{t('Пилот')}</th>
        {columns.map(column => <th role="columnheader" scope="col" key={column.label}>{column.label}</th>)}
      </tr>
    </thead>
    <tbody role="rowgroup">
      {rows.map((row, index) => {
        const rawCode = row.code || row.driver;
        const code = rawCode && !['?', '-', '—'].includes(rawCode) ? rawCode : undefined;
        const name = row.name || code || t('Пилот не указан');
        const driver = teams?.season === season ? teams.drivers.find(driver => driver.code.toUpperCase() === code?.toUpperCase()) : undefined;
        const team = row.team || driver?.constructorName;
        const subtitle = team || (row.name ? code : undefined);
        const position = kind === 'practice' && lapMilliseconds(row.best) !== null ? index + 1 : row.position;
        const identity = <>
          {code || row.name
            ? <DriverPortrait compact code={code} name={row.name || ''} season={season} className="session-driver-portrait" />
            : <span className="entrant-portrait session-driver-portrait"><HomeIcon name="drivers" /></span>}
          <span className="session-result-identity">
            <span>{name}{row.is_favorite_driver && <span className="session-result-favorite" role="img" aria-label={t('Избранный пилот')}>★</span>}</span>
            {subtitle && <small>{subtitle}</small>}
          </span>
        </>;
        return <Fragment key={`${code || name}:${index}`}>
          {qualifying && row.segment && row.segment !== rows[index - 1]?.segment && <tr role="row" className="session-segment-heading">
            <th role="rowheader" colSpan={columns.length + 2}>{row.segment} <span>{t('Последний сегмент')}</span></th>
          </tr>}
          <tr role="row" className="session-result-row entrant-highlight" data-team={homeTeamIdentity('', team || '')}
            data-cutoff={(race && row.position === (kind === 'sprint' ? 8 : 10)) || undefined}>
            <td role="cell" aria-label={position > 0 ? t('Позиция {{0}}', [position]) : t('Без позиции')}>
              <TablePosition place={position} />
            </td>
            <th role="rowheader" scope="row">
              {code ? <Link className="session-driver" to={`/driver-details?code=${encodeURIComponent(code)}&season=${season}`}>{identity}</Link>
                : <span className="session-driver">{identity}</span>}
            </th>
            {columns.map(column => <td role="cell" className="session-metric" key={column.label}>
              <small aria-hidden="true">{column.label}</small>
              <span>{column.render(row)}</span>
            </td>)}
          </tr>
        </Fragment>;
      })}
    </tbody>
  </table>;
}
