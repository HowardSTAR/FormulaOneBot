import pytest

from app.utils.bot_language import telegram_language


@pytest.mark.asyncio
async def test_website_language_is_saved_in_the_shared_account(api_client):
    response = await api_client.get("/api/account/language")
    assert response.json() == {"language": None}
    assert response.headers["cache-control"] == "private, no-store"

    response = await api_client.post("/api/account/language", json={"language": "en"})
    assert response.status_code == 200
    assert response.json() == {"language": "en"}
    assert await telegram_language(999888) == "en"

    invalid = await api_client.post("/api/account/language", json={"language": "de"})
    assert invalid.status_code == 422
    assert (await api_client.get("/api/account/language")).json() == {"language": "en"}


def test_session_reminder_uses_selected_language():
    from app.utils.notifications import get_notification_text

    race = {
        "event_name": "British Grand Prix", "location": "Silverstone",
        "quali_start_utc": "2026-07-04T14:00:00+00:00",
    }
    english = get_notification_text(race, "UTC", 30, event_kind="quali", language="en")
    russian = get_notification_text(race, "UTC", 30, event_kind="quali")
    assert "Qualifying starting soon" in english
    assert "Starts at" in english
    assert "In 30 min" in english
    assert "Скоро квалификация" in russian
    live = get_notification_text(race, "UTC", 0, event_kind="quali", phase="live", language="en")
    assert "Qualifying — LIVE" in live
