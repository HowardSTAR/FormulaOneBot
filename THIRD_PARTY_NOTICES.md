# Third-party notices

TurboTears depends on third-party software and data services. This file records the principal direct dependencies and does not replace the license texts shipped by their authors. A release must preserve all notices required by `requirements.txt`, `front/package-lock.json` and the container images in use.

## Software

- FastAPI — MIT License — <https://github.com/fastapi/fastapi>
- Aiogram — MIT License — <https://github.com/aiogram/aiogram>
- aiosqlite — MIT License — <https://github.com/omnilib/aiosqlite>
- FastF1 — MIT License for the library code — <https://github.com/theOehrly/Fast-F1>
- React and React DOM — MIT License — <https://github.com/facebook/react>
- React Router — MIT License — <https://github.com/remix-run/react-router>
- Chart.js — MIT License — <https://github.com/chartjs/Chart.js>
- styled-components — MIT License — <https://github.com/styled-components/styled-components>
- Vite — MIT License — <https://github.com/vitejs/vite>
- Inter — SIL Open Font License 1.1 — <https://github.com/rsms/inter>
- Space Grotesk — SIL Open Font License 1.1 — <https://github.com/floriankarsten/space-grotesk>

Python and JavaScript dependency trees include additional transitive packages. Before every public binary/container release, generate and archive a complete dependency license report for the exact lockfiles used by that release.

Redis 7.4 container licensing is governed by the license terms published for that Redis version. It is not covered by this repository's MIT License.

## Flag artwork

- Country flag SVGs — flag-icons v7.3.2, copyright (c) 2013 Panayiotis Lipiridis, MIT License — <https://github.com/lipis/flag-icons/tree/v7.3.2>. Locally bundled in `front/public/flags/`, with the original license in that folder. Used for venue and entrant-nationality backgrounds; the set includes all country codes in the entrant nationality map.

## Data and platforms

- OpenF1 is an independent project intended for education, personal learning, research and non-commercial fan engagement. Its availability does not grant a Formula 1 license: <https://openf1.org/>
- FastF1's MIT License covers the client library, not automatically the race, results, statistics, timing or telemetry obtained through upstream sources.
- Jolpica F1 provides an Ergast-compatible API: <https://api.jolpi.ca/ergast/>
- Telegram Bot Platform and Mini Apps are governed by Telegram's applicable developer and privacy terms: <https://telegram.org/tos/bot-developers>
- Formula 1 editorial word-mark use and other intellectual-property restrictions are described in the Formula 1 Guidelines: <https://www.formula1.com/en/information/guidelines.4EOKE9RRqevL4niTK9kWyt>

No item in this notice grants rights to third-party trade marks or data beyond the relevant right holder's terms.

## Entrant biographies and photographs

Driver and constructor biographies use Wikipedia extracts. The page links to the source article and the [CC BY-SA 4.0 text license](https://creativecommons.org/licenses/by-sa/4.0/). Extracts are shortened and cleaned for presentation.

Optional photographs are resolved from Wikimedia Commons. Each displayed photograph carries its source page, author and license links supplied by Commons metadata. Non-free images and images without the required attribution are omitted. Photographs are shown proportionally with softened edges; they are not bundled into the application.

The isolated design preview uses these photographs:

- [2024 British GP qualifying — Norris](https://commons.wikimedia.org/wiki/File:2024_British_GP_qualifying_-_Norris.jpg), by 5225C, [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
- [McLaren MCL38](https://commons.wikimedia.org/wiki/File:McLaren_MCL38.jpg), by Liauzh, [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).

The entrant design preview includes short Russian adaptations of the Wikipedia articles [Lando Norris](https://en.wikipedia.org/wiki/Lando_Norris), [Oscar Piastri](https://en.wikipedia.org/wiki/Oscar_Piastri), and [McLaren](https://en.wikipedia.org/wiki/McLaren), under CC BY-SA 4.0. These snapshots describe historical facts through 2024; preview statistics remain illustrative and are labelled separately.

## Circuit centerlines

The optional 3D viewer uses normalized extracts of [f1-circuits](https://github.com/bacinger/f1-circuits), copyright © 2019–2025 Tomislav Bacinger, distributed under the [MIT license](/static/circuit/outlines.LICENSE.txt). A copy accompanies the generated outlines.

## Sign-in provider marks

The Google, Yandex and Telegram marks identify their respective authentication services. They remain the property of their respective owners and do not imply endorsement of F1Hub.

- Google G icon — Google Identity branding guidelines: <https://developers.google.com/identity/branding-guidelines>
- Yandex mark — OAuth for Yandex ID authorization page design example (cropped to the mark): <https://yandex.ru/dev/id/doc/ru/codes/buttons-design>
- Telegram mark — official Telegram press logo bundle: <https://telegram.org/press>
- Google Sans (Medium, Latin and Cyrillic subsets) — SIL Open Font License 1.1 — <https://github.com/googlefonts/googlesans>; license in `front/src/assets/auth-providers/GoogleSans-OFL.txt`. Fonts are served locally.
