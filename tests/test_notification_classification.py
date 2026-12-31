"""Automatic posts must wait for an unambiguous classification in both channels."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from app.utils import notifications as n


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['race', 'sprint'])
@pytest.mark.parametrize('issue', ['live', 'no_points', 'missing', 'invalid', 'negative', 'all_zero', 'winner_zero',
                                   'duplicate', 'gap', 'duplicate_code', 'fractional', 'short'])
async def test_invalid_feed_retries_before_publication(monkeypatch, kind, issue):
    now = datetime.now(timezone.utc)
    event = {'round': 3, f'{kind}_start_utc': (now - timedelta(hours=4)).isoformat()}
    frame = pd.DataFrame([
        dict(Position=i, Abbreviation=code, FirstName='Test', LastName=code, Points=max(0, 9-i),
             DataComplete=True)
        for i, code in enumerate('VER NOR PIA LEC HAM RUS ALO SAI STR ANT'.split(), 1)
    ])
    broken = frame.astype(object)
    if issue == 'no_points':
        broken = broken.drop(columns='Points')
    elif issue == 'short':
        broken = broken.iloc[:-1]
    elif issue == 'winner_zero':
        broken.at[0, 'Points'] = 0
    elif issue == 'all_zero':
        broken['Points'] = 0
    else:
        column, value = {
            'live': ('DataComplete', False), 'missing': ('Points', None), 'invalid': ('Points', 'NaN'),
            'negative': ('Points', -1), 'duplicate': ('Position', 9), 'gap': ('Position', 11),
            'duplicate_code': ('Abbreviation', 'ver'), 'fractional': ('Position', 10.5),
        }[issue]
        broken.at[9, column] = value

    suffix = 'sprint_round' if kind == 'sprint' else 'round'
    send = n.check_and_notify_sprint if kind == 'sprint' else n.check_and_send_results
    mark, web, recipients = AsyncMock(), AsyncMock(), AsyncMock(return_value=[])
    for name, result in {
        'get_season_schedule_short_async': [event], 'get_last_notified_' + suffix: None,
        'get_all_group_chats': [], 'has_web_members': True, '_load_code_to_team': {},
        'get_driver_standings_async': pd.DataFrame(), 'get_constructor_standings_async': pd.DataFrame(),
    }.items():
        monkeypatch.setattr(n, name, AsyncMock(return_value=result))
    monkeypatch.setattr(n, 'set_last_notified_' + suffix, mark)
    monkeypatch.setattr(n, 'web_classification', web)
    monkeypatch.setattr(n, '_subscribers', recipients)
    monkeypatch.setattr(n, f'get_{kind}_results_async', AsyncMock(side_effect=[broken, frame.iloc[::-1]]))
    await send(AsyncMock())
    web.assert_not_awaited()
    recipients.assert_not_awaited()
    mark.assert_not_awaited()
    await send(AsyncMock())
    web.assert_awaited_once()
    assert [row['code'] for row in web.await_args.args[-1]] == frame.Abbreviation.tolist()
    mark.assert_awaited_once_with(now.year, 3)


@pytest.mark.parametrize('field,value', [('driver', 'ver'), ('position', 1), ('position', 2.5),
                                         ('position', 3), ('DataComplete', False)])
def test_qualifying_rejects_ambiguous_standings(field, value):
    rows = [dict(position=1, driver='VER', name='Max'), dict(position=2, driver='NOR', name='Lando')]
    assert len(n._normalize_qualifying_results(rows, {})) == 2
    rows[1][field] = value
    assert n._normalize_qualifying_results(rows, {}) == []
