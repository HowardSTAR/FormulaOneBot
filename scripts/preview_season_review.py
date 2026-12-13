"""Render a self-contained example. No database, channel or Telegram request."""
import asyncio
import base64
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from zipfile import ZipFile

from app.services.season_review import Section, _post_actions

DEST = Path("artifacts/season-review")
NAMES = ["Алиса Север", "Apex Hunter", "Макс Ветров", "Лера", "Роман К.",
         "Марта", "Onboard", "Кирилл", "Соня Рэй", "Pit Lane"]


def examples():
    forecasts = []
    for i, name in enumerate(NAMES):
        scores = [30 - i - (n * 7 + i) % 12 for n in range(22)]
        start = i // 3
        forecasts.append(dict(name=name, place=i + 1, count=22 - start, value=str(sum(scores[start:])),
                              detail=f"{start + 1}–22", events=", ".join(
                                  f"R{n + 1} {scores[n]}" for n in range(start, 22))))
    yield Section("predictions", "Прогнозы", "Участников — 148   /   Этапов — 22", forecasts)
    yield Section("reaction", "Тест реакции", "Время реакции на старте", [
        dict(place=i+1, name=name, detail="", value=f"{142 + 4*i} мс")
        for i, name in enumerate(reversed(NAMES))])
    for mode, title in [("timed", "Максимум очков за 10 секунд"), ("endless", "Время на 10 попаданий")]:
        yield Section(f"reflex-{mode}", "Reflex Grid", title, [
            dict(place=i%3 + 1, name=NAMES[(i+2) % 10], detail=["3×3", "4×4", "5×5"][i//3],
                 value=str(38-i) if mode == "timed" else f"{2.417 + .163*i:.3f} с")
            for i in range(9)])
    yield Section("emerald", "Emerald Loop", "Лучшее время за три круга", [
        dict(place=i+1, name=NAMES[(i+4) % 10], detail="", value=f"00:{49.713 + .258*i:.3f}")
        for i in range(10)])
    yield Section("stages", "Рейтинг этапов", "Средняя оценка гонки из 5", [
        dict(place=i+1, name=name, detail=str(224 - 3*i), value=f"{4.94 - i*.14:.2f}/5")
        for i, name in enumerate(("Гран-при Италии", "Гран-при Японии", "Гран-при Бразилии",
                                  "Гран-при Канады", "Гран-при Монако", "Гран-при Китая"))])
    yield Section("drivers", "Рейтинг пилотов", "Голоса за пилота дня", [
        dict(place=i+1, name=name, detail="", value=str(649 - 74*i))
        for i, name in enumerate(("Оскар Пиастри", "Шарль Леклер", "Ландо Норрис",
                                  "Макс Ферстаппен", "Джордж Расселл", "Фернандо Алонсо"))])


async def main():
    DEST.mkdir(parents=True, exist_ok=True)
    date = datetime(2026, 12, 13, 0, 20, tzinfo=timezone.utc)
    actions = await _post_actions(2026, list(examples()), date, demo=True)
    blocks = actions[0]["kwargs"]["rich_message"]["blocks"]
    page = ['''<!doctype html><html lang="ru"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>TurboTears · Итоги сезона 2026</title>
    <style>body{font:17px/1.5 system-ui;color:#101521;max-width:560px;margin:40px auto;padding:0 16px}
    img{display:block;width:100%;height:auto}p{white-space:pre-line}h1,h2,h3{line-height:1.15}
    h2{margin-top:2em}summary{cursor:pointer;color:#285293;padding:10px 0}
    </style><body><small>Демонстрационный выпуск · Все результаты вымышлены</small>''']
    photos = []
    for block in blocks:
        if block["type"] == "photo":
            photo = block["photo"]["media"]
            path = DEST / photo["filename"]
            path.write_bytes(base64.b64decode(photo["_file"]))
            photos.append(path)
            page.append(f'<img alt="{photo["filename"]}" src="data:image/png;base64,{photo["_file"]}">')
        elif block["type"] == "details":
            page.append(f'<details><summary>{escape(block["summary"])}</summary>')
            page.extend(f'<p>{escape(item["text"])}</p>' for item in block["blocks"])
            page.append("</details>")
        else:
            tag = "p" if block["type"] == "paragraph" else f'h{block["size"] - 1}'
            page.append(f'<{tag}>{escape(block["text"])}</{tag}>')
    with ZipFile(DEST / "TurboTears-2026-demo.zip", "w") as archive:
        for index, photo in enumerate(photos, 1):
            archive.write(photo, f"{index:02}-{photo.name}")
    (DEST / "index.html").write_text("\n".join(page) + "</body></html>", encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
