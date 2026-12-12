"""
Тесты функций f1_data.
"""
from unittest.mock import AsyncMock, patch

import pandas as pd
import pytest
from fastf1.exceptions import DataNotLoadedError

from app.f1_data import (
    _extract_team_principal_from_html,
    _fill_drivers_headshots,
    _openf1_get_drivers_for_session,
    _parse_formula1_practice_table,
    _shorten_wiki_bio,
    formula1_get_practice_for_round,
    get_driver_details_async,
    get_practice_results,
    get_practice_results_async,
    get_season_schedule_short,
    get_sprint_quali_results_async,
    openf1_get_practice_for_round,
    sort_standings_zero_last,
)


@pytest.mark.asyncio
async def test_race_results_prefer_classification_to_live_positions():
    complete = pd.DataFrame([{"Position": 1, "Abbreviation": "VER", "Points": 25}])
    with patch("app.f1_data._get_race_results_fastf1_async", new_callable=AsyncMock, return_value=complete), \
         patch("app.f1_data.openf1_get_race_results_live", new_callable=AsyncMock) as live:
        from app.f1_data import get_race_results_async
        result = await get_race_results_async(2026, 15)
    assert result.equals(complete)
    live.assert_not_awaited()


@pytest.mark.asyncio
async def test_live_positions_are_explicitly_provisional():
    live_rows = pd.DataFrame([{"Position": 1, "Abbreviation": "VER", "Points": 0}])
    with patch("app.f1_data._get_race_results_fastf1_async", new_callable=AsyncMock, return_value=pd.DataFrame()), \
         patch("app.f1_data.formula1_get_race_for_round", new_callable=AsyncMock, return_value=pd.DataFrame()), \
         patch("app.f1_data.openf1_get_race_results_live", new_callable=AsyncMock, return_value=live_rows):
        from app.f1_data import get_race_results_async
        result = await get_race_results_async(2026, 15)
    assert result["DataComplete"].tolist() == [False]


def official_race_html():
    codes = ['VER', 'ANT', 'HAM', 'LEC', 'HAD', 'PIA', 'LAW', 'ALO', 'NOR', 'LIN', 'RUS', 'ALB']
    rows = ''.join(f'<tr><td>{index + 1 if index < 11 else "NC"}</td><td>{index + 1}</td>'
                   f'<td>Driver Name {code}</td><td>Team</td><td>{55 if index < 10 else 7}</td>'
                   f'<td>{"1:47:14.808" if index == 0 else "+2.307s" if index < 10 else "DNF"}</td>'
                   f'<td>{25 if index == 0 else 18 if index == 1 else 0}</td></tr>'
                   for index, code in enumerate(codes))
    return '<table><thead><tr>' + ''.join(f'<th>{name}</th>' for name in ['Pos.', 'No.', 'Driver', 'Team', 'Laps', 'Time / Retired', 'Pts.']) + '</tr></thead><tbody>' + rows + '</tbody></table>'


def test_official_race_table_preserves_points_gaps_and_unclassified_retirements():
    from app.f1_data import _parse_formula1_race_table
    result = _parse_formula1_race_table(official_race_html())
    assert len(result) == 12
    assert result.iloc[0]['Points'] == 25
    assert result.iloc[1]['Time'] == '+2.307s'
    assert result.iloc[-1]['Abbreviation'] == 'ALB'
    assert result.iloc[-1]['Position'] == 12
    assert result.iloc[-1]['Status'] == 'DNF'
    assert result.iloc[-1]['Points'] == 0


@pytest.mark.parametrize('page', ['', '<html>Coming soon</html>', official_race_html().replace('<td>25</td>', '<td>—</td>'),
    official_race_html().replace('<td>25</td>', '<td>0</td>'), official_race_html().replace('ANT', 'VER')],
    ids=['empty','unpublished','missing-points','provisional-zero-points','duplicate-driver'])
def test_official_race_table_rejects_partial_and_invalid_points(page):
    from app.f1_data import _parse_formula1_race_table
    assert _parse_formula1_race_table(page).empty


@pytest.mark.asyncio
async def test_incomplete_fastf1_uses_official_published_classification():
    from app.f1_data import get_race_results_async, _parse_formula1_race_table
    published = _parse_formula1_race_table(official_race_html())
    stale = pd.DataFrame([{'Position': 1, 'Abbreviation': 'VER', 'Points': 0}])
    with patch('app.f1_data._get_race_results_fastf1_async', new_callable=AsyncMock, return_value=stale), \
         patch('app.f1_data.formula1_get_race_for_round', new_callable=AsyncMock, return_value=published) as fallback, \
         patch('app.f1_data.openf1_get_race_results_live', new_callable=AsyncMock) as live:
        assert (await get_race_results_async(2026, 16)).equals(published)
        fallback.assert_awaited_once_with(2026, 16)
        live.assert_not_awaited()


@pytest.mark.asyncio
async def test_official_race_resolves_requested_round_and_never_uses_latest(tmp_path, monkeypatch):
    monkeypatch.setattr('app.f1_data._cache_dir', tmp_path)
    from app.f1_data import formula1_get_race_for_round
    # Calling the undecorated loader keeps this fixture isolated from disk/Redis.
    index = '<a href="/en/results/2098/races/1/australia/race-result">One</a><a href="/en/results/2098/races/2/bahrain/race-result">Two</a>'
    with patch('app.f1_data._formula1_get_text', new_callable=AsyncMock, side_effect=[index, official_race_html()]) as request:
        result = await formula1_get_race_for_round.__wrapped__(2098, 2)
        assert len(result) == 12
        assert request.await_args_list[-1].args[0] == 'https://www.formula1.com/en/results/2098/races/2/bahrain/race-result'


@pytest.mark.asyncio
async def test_published_snapshot_survives_provider_outage_and_validates_identity(tmp_path, monkeypatch):
    import json
    from app.f1_data import formula1_get_race_for_round
    monkeypatch.setattr('app.f1_data._cache_dir', tmp_path)
    folder = tmp_path / 'published_race_results'
    folder.mkdir()
    path = folder / '2026-16.json'
    snapshot = {'season': 2026, 'round': 16, 'source_url': 'https://www.formula1.com/en/results/2026/races/1308/bahrain/race-result', 'table_html': official_race_html()}
    path.write_text(json.dumps(snapshot), encoding='utf-8')
    with patch('app.f1_data._formula1_get_text', new_callable=AsyncMock, return_value=None):
        assert len(await formula1_get_race_for_round.__wrapped__(2026, 16)) == 12
        snapshot['round'] = 15
        path.write_text(json.dumps(snapshot), encoding='utf-8')
        assert (await formula1_get_race_for_round.__wrapped__(2026, 16)).empty
        snapshot['round'] = 16
        snapshot['source_url'] = 'https://example.test/results'
        path.write_text(json.dumps(snapshot), encoding='utf-8')
        assert (await formula1_get_race_for_round.__wrapped__(2026, 16)).empty


@pytest.mark.asyncio
async def test_openf1_driver_lookup_fills_session_placeholders_from_meeting():
    """Временный пустой /drivers для сессии не должен превращать всех пилотов в '?'."""
    with patch("app.f1_data._openf1_get", new_callable=AsyncMock) as request:
        request.side_effect = [
            [{"driver_number": 1, "name_acronym": "", "full_name": ""}],
            [{"driver_number": 1, "name_acronym": "VER", "full_name": "Max Verstappen"}],
            [],
        ]
        drivers = await _openf1_get_drivers_for_session(9001, meeting_key=42)

    assert drivers[1] == {"code": "VER", "name": "Max Verstappen"}
    assert request.await_args_list[1].kwargs == {"meeting_key": 42}


def test_shorten_wiki_bio_keeps_complete_sentences():
    text = "Первый факт. Второй факт. Третий факт. Четвертый факт. Пятый факт."
    assert _shorten_wiki_bio(text, max_chars=200, max_sentences=3) == (
        "Первый факт. Второй факт. Третий факт."
    )


def test_shorten_wiki_bio_removes_disambiguation_notice():
    text = (
        "Эта общая статья о выступлениях Mercedes. О старой команде см. другую статью. "
        "Mercedes участвует в Формуле-1 как заводская команда и поставщик двигателей."
    )
    assert _shorten_wiki_bio(text) == (
        "Mercedes участвует в Формуле-1 как заводская команда и поставщик двигателей."
    )


def test_extract_team_principal_from_infobox():
    parsed_html = """
      <table class="infobox vcard">
        <tr><th>Team principal(s)</th><td><a href="/wiki/Toto_Wolff">Toto Wolff</a></td></tr>
      </table>
    """
    assert _extract_team_principal_from_html(parsed_html) == {
        "name": "Toto Wolff",
        "page_title": "Toto_Wolff",
    }


def test_extract_team_principal_ignores_missing_infobox_row():
    assert _extract_team_principal_from_html("<table><tr><td>No principal</td></tr></table>") == {}


def test_sort_standings_zero_last_normal():
    """sort_standings_zero_last — обычная сортировка по позициям."""
    df = pd.DataFrame([
        {"position": 2, "points": 50},
        {"position": 1, "points": 100},
        {"position": 3, "points": 30},
    ])
    result = sort_standings_zero_last(df, "position")
    assert list(result["position"]) == [1, 2, 3]


def test_sort_standings_zero_last_zero_last():
    """sort_standings_zero_last — пилоты с 0/NaN в конце."""
    df = pd.DataFrame([
        {"position": 0, "points": 0},
        {"position": 1, "points": 100},
        {"position": float("nan"), "points": 0},
        {"position": 2, "points": 50},
    ])
    result = sort_standings_zero_last(df, "position")
    # 1 и 2 должны быть первыми
    first_positions = list(result["position"].head(2))
    assert 1 in first_positions
    assert 2 in first_positions
    # 0 и NaN в конце
    last_positions = list(result["position"].tail(2))
    assert 0 in last_positions or any(pd.isna(p) for p in last_positions)


def test_sort_standings_zero_last_empty():
    """sort_standings_zero_last — пустой DataFrame."""
    df = pd.DataFrame(columns=["position", "points"])
    result = sort_standings_zero_last(df)
    assert result.empty


def test_sort_standings_zero_last_none_handling():
    """sort_standings_zero_last — None/отсутствие колонки."""
    assert sort_standings_zero_last(None) is None
    df = pd.DataFrame([{"x": 1}])
    result = sort_standings_zero_last(df, "position")
    assert result is not None
    assert len(result) == 1


@pytest.mark.asyncio
async def test_get_driver_details_uses_wiki_thumbnail_when_openf1_unavailable():
    """Если OpenF1 недоступен, карточка пилота получает headshot из Wikipedia thumbnail."""
    with patch("app.f1_data._try_bases", new_callable=AsyncMock) as try_bases_mock, \
            patch("app.f1_data._fetch_driver_season_results", new_callable=AsyncMock) as season_results_mock, \
            patch("app.f1_data._fetch_driver_career_results", new_callable=AsyncMock) as career_results_mock, \
            patch("app.f1_data._fetch_entrant_biography", new_callable=AsyncMock) as wiki_bio_mock, \
            patch("app.f1_data._fetch_driver_headshot", new_callable=AsyncMock) as openf1_headshot_mock, \
            patch("app.f1_data._fetch_wiki_thumbnail", new_callable=AsyncMock) as wiki_thumb_mock, \
            patch("app.f1_data.get_driver_standings_async", new_callable=AsyncMock) as standings_mock, \
            patch("app.f1_data._count_driver_championships", new_callable=AsyncMock) as championships_mock:
        try_bases_mock.return_value = {
            "MRData": {
                "DriverTable": {
                    "Drivers": [{
                        "driverId": "verstappen",
                        "code": "VER",
                        "givenName": "Max",
                        "familyName": "Verstappen",
                        "url": "https://en.wikipedia.org/wiki/Max_Verstappen",
                    }]
                }
            }
        }
        season_results_mock.return_value = []
        career_results_mock.return_value = []
        wiki_bio_mock.return_value = {"text": "bio"}
        openf1_headshot_mock.return_value = ""
        wiki_thumb_mock.return_value = "https://upload.wikimedia.org/max.png"
        standings_mock.return_value = pd.DataFrame()
        championships_mock.return_value = 0

        details = await get_driver_details_async("verstappen", 2026)

    assert details is not None
    assert details["headshot_url"] == "https://upload.wikimedia.org/max.png"


@pytest.mark.asyncio
async def test_fill_drivers_headshots_uses_wiki_thumbnail_when_openf1_unavailable():
    """Для состава команды при пустом OpenF1 берется Wikipedia thumbnail."""
    season_drivers = [{
        "code": "VER",
        "givenName": "Max",
        "familyName": "Verstappen",
        "nationality": "",
        "url": "https://en.wikipedia.org/wiki/Max_Verstappen",
    }]

    class FakeSession:
        def get(self, *args, **kwargs):
            raise RuntimeError("OpenF1 unavailable in test")

    with patch("app.f1_data._fetch_wiki_thumbnail", new_callable=AsyncMock) as wiki_thumb_mock, \
            patch("app.f1_data._fetch_json", new_callable=AsyncMock) as fetch_json_mock:
        wiki_thumb_mock.return_value = "https://upload.wikimedia.org/max-team.png"
        fetch_json_mock.return_value = None

        await _fill_drivers_headshots(FakeSession(), season_drivers, 2026)

    assert season_drivers[0]["headshot_url"] == "https://upload.wikimedia.org/max-team.png"


@pytest.mark.asyncio
async def test_get_sprint_quali_results_async_falls_back_to_openf1_when_fastf1_empty():
    """Если FastF1 не дал SQ, используем OpenF1 fallback по дате sprint_quali."""
    fallback_results = [
        {"position": 1, "driver": "RUS", "name": "George Russell", "best": "1:31.0", "gap": "1:31.0"}
    ]
    with patch("app.f1_data._run_sync", new_callable=AsyncMock) as run_sync_mock, \
            patch("app.f1_data.openf1_get_sprint_quali_for_round", new_callable=AsyncMock) as openf1_sq_mock:
        run_sync_mock.return_value = []
        openf1_sq_mock.return_value = (2, fallback_results)

        res = await get_sprint_quali_results_async(2026, 99, limit=20)

    assert res == fallback_results


def test_get_season_schedule_short_marks_cancelled_event():
    """Если EventFormat содержит cancelled/canceled, этап помечается is_cancelled=True."""
    df = pd.DataFrame([
        {
            "RoundNumber": 3,
            "EventName": "Emilia Romagna Grand Prix",
            "OfficialEventName": "FORMULA 1 GRAN PREMIO DELL'EMILIA ROMAGNA 2026",
            "Country": "Italy",
            "Location": "Imola",
            "EventDate": pd.Timestamp("2026-05-17"),
            "EventFormat": "cancelled",
            "Session1": "Practice 1",
            "Session1DateUtc": pd.Timestamp("2026-05-15T11:30:00Z"),
            "Session2": "Qualifying",
            "Session2DateUtc": pd.Timestamp("2026-05-16T14:00:00Z"),
            "Session3": "Race",
            "Session3DateUtc": pd.Timestamp("2026-05-17T13:00:00Z"),
        }
    ])
    with patch("app.f1_data.fastf1.get_event_schedule") as sched_mock:
        sched_mock.return_value = df
        schedule = get_season_schedule_short(2026)

    assert len(schedule) == 1
    assert schedule[0]["round"] == 3
    assert schedule[0]["is_cancelled"] is True


def test_sprint_qualifying_does_not_fill_missing_grand_prix_qualifying():
    sprint_quali = pd.Timestamp("2026-05-01T20:30:00Z")
    schedule = pd.DataFrame([{
        "RoundNumber": 4, "EventName": "Miami Grand Prix", "EventFormat": "sprint_qualifying",
        "Session1": "Sprint Qualifying", "Session1DateUtc": sprint_quali,
        "Session2": "Qualifying", "Session2DateUtc": pd.NaT,
    }])
    with patch("app.f1_data.fastf1.get_event_schedule", return_value=schedule):
        event, = get_season_schedule_short(2026)
    assert event["quali_start_utc"] is None
    assert event["sprint_quali_start_utc"] == sprint_quali.isoformat()


@pytest.mark.parametrize("sprint", [False, True])
async def test_openf1_uses_named_published_qualifying_classification(monkeypatch, sprint):
    from app import f1_data as data

    event = {
        "round": 4, "quali_start_utc": "2026-05-02T20:00:00Z",
        "sprint_quali_start_utc": "2026-05-02T16:00:00Z",
    }
    sessions = [
        {"session_key": 23, "session_type": "Qualifying", "session_name": "Sprint Qualifying",
         "date_start": "2026-05-02T16:05:00Z"},
        {"session_key": 24, "session_type": "Qualifying", "session_name": "Qualifying",
         "date_start": "2026-05-02T20:05:00Z"},
    ]
    results = [{"position": 1, "driver_number": 63, "duration": [92.0, 91.0, 90.0],
                "gap_to_leader": [None, None, 0]}]
    api = AsyncMock(side_effect=[sessions, results])
    monkeypatch.setattr(data, "_openf1_get", api)
    monkeypatch.setattr(data, "get_season_schedule_short_async", AsyncMock(return_value=[event]))
    monkeypatch.setattr(data, "_openf1_get_drivers_for_session",
                        AsyncMock(return_value={63: {"code": "RUS", "name": "George Russell"}}))
    monkeypatch.setattr(data, "_get_driver_number_to_info_from_standings", AsyncMock(return_value={}))

    load = data.openf1_get_sprint_quali_for_round if sprint else data.openf1_get_quali_for_round
    round_num, rows = await load(2026, 4)
    assert round_num == 4
    assert rows == [{"position": 1, "driver": "RUS", "name": "George Russell",
                     "best": "1:30.000", "gap": "1:30.000"}]
    assert api.await_args_list[-1].args == ("session_result",)
    assert api.await_args_list[-1].kwargs == {"session_key": 23 if sprint else 24}


async def test_incomplete_fastf1_qualifying_uses_short_cache(monkeypatch):
    from app import f1_data as data

    incomplete = [{"position": 1, "driver": "RUS", "name": "George Russell"}]
    monkeypatch.setattr(data, "_run_sync", AsyncMock(return_value=incomplete))
    write = AsyncMock()
    monkeypatch.setattr(data, "_REDIS_CLIENT", type("Redis", (), {
        "get": AsyncMock(return_value=None), "setex": write,
    })())
    assert await data._get_quali_async(2026, 4) == incomplete
    assert write.await_args.args[1] == 60


def test_get_practice_results_returns_empty_when_laps_were_not_loaded():
    """Неполная сессия FastF1 не должна превращаться в HTTP 500."""

    class IncompleteSession:
        def load(self, **_kwargs):
            return None

        @property
        def laps(self):
            raise DataNotLoadedError("laps are unavailable")

    with patch("app.f1_data.fastf1.get_session", return_value=IncompleteSession()):
        results = get_practice_results(2026, 11, 1)

    assert results == []


def test_get_practice_results_includes_fastest_lap_sector_times():
    """FastF1-сектора быстрейшего круга безопасно попадают в API-классификацию."""

    class PracticeSession:
        def __init__(self):
            self.laps = pd.DataFrame([
                {
                    "Driver": "NOR",
                    "Team": "McLaren",
                    "LapTime": pd.Timedelta(minutes=1, seconds=30),
                    "Sector1Time": pd.Timedelta(seconds=29),
                    "Sector2Time": pd.Timedelta(seconds=31),
                    "Sector3Time": pd.Timedelta(seconds=30),
                },
                {
                    "Driver": "NOR",
                    "Team": "McLaren",
                    "LapTime": pd.Timedelta(minutes=1, seconds=31),
                    "Sector1Time": pd.Timedelta(seconds=30),
                    "Sector2Time": pd.Timedelta(seconds=31),
                    "Sector3Time": pd.Timedelta(seconds=30),
                },
            ])
            self.results = pd.DataFrame([
                {
                    "Abbreviation": "NOR",
                    "FirstName": "Lando",
                    "LastName": "Norris",
                    "TeamName": "McLaren",
                },
            ])

        def load(self, **_kwargs):
            return None

    with patch("app.f1_data.fastf1.get_session", return_value=PracticeSession()):
        results = get_practice_results(2026, 4, 1)

    assert results[0]["sector1"] == "0:29.000"
    assert results[0]["sector2"] == "0:31.000"
    assert results[0]["sector3"] == "0:30.000"


@pytest.mark.asyncio
async def test_openf1_practice_results_include_classification_details():
    """OpenF1 fallback builds the same practice payload as the FastF1 provider."""
    schedule = [{
        "round": 12,
        "date": "2026-08-23",
        "location": "Zandvoort",
        "practice1_start_utc": "2026-08-21T10:30:00+00:00",
    }]
    sessions = [{
        "session_key": 11343,
        "session_type": "Practice",
        "session_name": "Practice 1",
        "date_start": "2026-08-21T10:30:00+00:00",
        "location": "Zandvoort",
    }]
    laps = [
        {
            "driver_number": 4,
            "lap_number": 1,
            "lap_duration": 72.5,
            "duration_sector_1": 23.1,
            "duration_sector_2": 25.2,
            "duration_sector_3": 24.2,
            "is_pit_out_lap": False,
        },
        {
            "driver_number": 63,
            "lap_number": 1,
            "lap_duration": 73.0,
            "duration_sector_1": 23.2,
            "duration_sector_2": 25.3,
            "duration_sector_3": 24.5,
            "is_pit_out_lap": False,
        },
    ]
    drivers = [
        {"driver_number": 4, "name_acronym": "NOR", "full_name": "Lando Norris", "team_name": "McLaren"},
        {"driver_number": 63, "name_acronym": "RUS", "full_name": "George Russell", "team_name": "Mercedes"},
    ]

    with patch("app.f1_data.get_season_schedule_short_async", new_callable=AsyncMock, return_value=schedule), \
            patch("app.f1_data._openf1_get", new_callable=AsyncMock) as request:
        request.side_effect = [sessions, laps, drivers]
        results = await openf1_get_practice_for_round(2026, 12, 1)

    assert [row["driver"] for row in results] == ["NOR", "RUS"]
    assert results[0] == {
        "position": 1,
        "driver": "NOR",
        "name": "Lando Norris",
        "team": "McLaren",
        "best": "1:12.500",
        "gap": "1:12.500",
        "laps": 1,
        "sector1": "0:23.100",
        "sector2": "0:25.200",
        "sector3": "0:24.200",
    }
    assert results[1]["gap"] == "+0.500"


@pytest.mark.asyncio
async def test_practice_results_async_prefers_openf1_and_skips_fastf1():
    """A populated OpenF1 response avoids the slower FastF1 fallback."""
    openf1_rows = [{"position": 1, "driver": "NOR"}]
    with patch(
        "app.f1_data.openf1_get_practice_for_round",
        new_callable=AsyncMock,
        return_value=openf1_rows,
    ), patch("app.f1_data._run_sync", new_callable=AsyncMock) as run_sync:
        results = await get_practice_results_async.__wrapped__(2026, 12, 1)

    assert results == openf1_rows
    run_sync.assert_not_awaited()


def test_formula1_practice_parser_builds_shared_result_shape():
    page_html = """
        <table>
          <thead><tr><th>Pos.</th><th>No.</th><th>Driver</th><th>Team</th><th>Time / Gap</th><th>Laps</th></tr></thead>
          <tbody>
            <tr><td>1</td><td>3</td><td>Max VerstappenVER</td><td>Red Bull Racing</td><td>1:47.070</td><td>24</td></tr>
            <tr><td>2</td><td>44</td><td>Lewis HamiltonHAM</td><td>Ferrari</td><td>+0.145s</td><td>22</td></tr>
          </tbody>
        </table>
    """

    results = _parse_formula1_practice_table(page_html)

    assert results == [
        {
            "position": 1,
            "driver": "VER",
            "name": "Max Verstappen",
            "team": "Red Bull Racing",
            "best": "1:47.070",
            "gap": "—",
            "laps": 24,
            "sector1": "—",
            "sector2": "—",
            "sector3": "—",
        },
        {
            "position": 2,
            "driver": "HAM",
            "name": "Lewis Hamilton",
            "team": "Ferrari",
            "best": "—",
            "gap": "+0.145s",
            "laps": 22,
            "sector1": "—",
            "sector2": "—",
            "sector3": "—",
        },
    ]


@pytest.mark.asyncio
async def test_formula1_practice_fallback_uses_calendar_round_link():
    index_html = """
        <a href="/en/results/2026/races/1001/australia/race-result">Australia</a>
        <a href="/en/results/2026/races/1002/china/race-result">China</a>
    """
    results_html = """
        <table><thead><tr><th>Pos.</th><th>No.</th><th>Driver</th><th>Team</th><th>Time / Gap</th><th>Laps</th></tr></thead>
        <tbody><tr><td>1</td><td>12</td><td>Kimi AntonelliANT</td><td>Mercedes</td><td>1:31.001</td><td>20</td></tr></tbody></table>
    """
    with patch("app.f1_data._formula1_get_text", new_callable=AsyncMock) as request:
        request.side_effect = [index_html, results_html]

        results = await formula1_get_practice_for_round(2026, 2, 1)

    assert results[0]["driver"] == "ANT"
    assert request.await_args_list[1].args[0].endswith("/1002/china/practice/1")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["drivers", "teams"])
async def test_published_standings_keep_round_metadata_and_fractional_points(monkeypatch, kind):
    from app import f1_data

    driver = kind == "drivers"
    entries = [{"position": str(i + 1), "points": "12.5", "wins": "0",
                **({"Driver": {"driverId": f"driver_{i}", "code": f"D{i}", "familyName": f"Pilot {i}"}}
                   if driver else {"Constructor": {"constructorId": f"team_{i}", "name": f"Team {i}"}})}
               for i in range(5 if driver else 3)]
    payload = {"MRData": {"StandingsTable": {"StandingsLists": [
        {"round": "2", "DriverStandings" if driver else "ConstructorStandings": entries}]}}}
    urls = []

    class Response:
        status = 200
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def json(self):
            return payload

    class Session(Response):
        def get(self, url):
            urls.append(url)
            return Response()

    monkeypatch.setattr(f1_data, "_profile_http_session", Session)
    getter = f1_data.get_driver_standings_async if driver else f1_data.get_constructor_standings_async
    table = await getter.__wrapped__(2025, 2)
    assert table.attrs["round"] == 2
    assert sort_standings_zero_last(table).attrs["round"] == 2
    assert table["points"].tolist() == [12.5] * len(entries)
    assert urls[0].endswith(f"/2025/2/{'driver' if driver else 'constructor'}Standings.json?limit=100")


async def test_profile_titles_are_local_and_skip_current_year(tmp_path, monkeypatch):
    from app.services import standings_history as history
    from datetime import datetime, timezone
    year = datetime.now(timezone.utc).year
    monkeypatch.setattr(history, "_TITLE_FILE", tmp_path / "champions.json")
    history._publish_titles({f"drivers:{year-1}": "first", f"drivers:{year}": "first"})
    assert await history.count_titles("drivers", "FIRST", [year-1,year], {}) == 1
    assert await history.count_titles("drivers", "other", [year-1], {}) == 0
    assert await history.count_titles("drivers", "first", [year-2], {"first": 2}) == 2
