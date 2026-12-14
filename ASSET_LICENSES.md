# Asset licensing register

This register documents provenance and license status. A file is not cleared for production merely because it exists in the repository or in `app-assets.zip`.

## Fonts loaded by the frontend

- Inter — Google Fonts / upstream project — SIL Open Font License 1.1.
- Space Grotesk — Google Fonts / upstream project — SIL Open Font License 1.1.

The frontend serves licensed WOFF2 files locally through `front/src/assets/fonts.css`; it makes no runtime request to Google Fonts. Sources and OFL notices are recorded in `front/src/assets/fonts/README.md`.

## Flags

Status: provenance and license not verified in this change. Files are served from `app/assets/country` after unpacking `app-assets.zip`. Do not assume an open license until source, author, version and license are recorded for each set.

## Driver photographs

Status: intentionally not audited or modified in this change at the user's request. No license is asserted here. Production/public distribution requires a per-file source and license or removal.

## Team and organisation logos

Status: intentionally not audited or modified in this change at the user's request. Official logos and confusingly similar marks require permission from the respective right holders.

## Circuit illustrations and outlines

- `front/public/static/circuit/outlines.json` contains projected centerlines from [f1-circuits.geojson](https://github.com/bacinger/f1-circuits/blob/master/f1-circuits.geojson). Copyright © 2019–2025 Tomislav Bacinger. MIT notice distributed in `front/public/static/circuit/outlines.LICENSE.txt`. Source digest and conversion are in `scripts/prepare_circuits.py`. These historical outlines have no certified elevations or seasonal turn labels.

- `front/public/static/circuit/Sepang Grand Prix.svg` — derived circuit centreline from `my-1999.geojson` by Tomislav Bacinger, source: https://github.com/bacinger/f1-circuits/blob/master/circuits/my-1999.geojson ; project license: MIT (https://github.com/bacinger/f1-circuits/blob/master/LICENSE.md), copyright 2019–2025 Tomislav Bacinger. MIT permits copying, modification, public and commercial display worldwide without an expiry, provided copyright and license notices are preserved. The full notice is distributed as `front/public/static/circuit/Sepang Grand Prix.LICENSE.txt`. This is a schematic historical outline, not FIA-certified 2026 corner/zone data.

Status: intentionally not audited or modified in this change at the user's request. Existing SVG files and archived circuit materials remain pending a separate provenance and circuit-IP review.

## Application screenshots and other graphics

- `app/profile_avatar_assets/{scarlet,cobalt,mint}-v1.png` — original fictional racing-driver renders generated for this application with OpenAI's built-in image generation tool on 2026-10-10. No third-party photographs, real driver likenesses, logos or sponsors were supplied. Generation prompts and composition details are recorded in `docs/avatar-assets.md`; these are generated assets, not licensed photographs or official team graphics.

Status: pending. Screenshots may reproduce underlying photographs, logos, circuit graphics or protected interface elements and therefore require a derivative-material review.

## Tyre illustrations

- `front/src/pages/next-race/TyreIllustration.tsx` — original code-native vector artwork created for TurboTears on 2026-10-25 at the user's request. Three slick roles plus Intermediate and Full Wet; no third-party photograph, logo, lettering or tyre render is included. The geometry and shading are authored in the component and distributed under the repository's source-code terms. No separate third-party attribution, media, territory, term or commercial-use restriction is added by this asset. Acquisition/proof: component source and `docs/weekend-design.md`. The role colours and distinction between slick/intermediate/wet are factual reference information from Pirelli's official 2026 range announcement: https://press.pirelli.com/it/pirelli-svela-le-gomme-2026-di-f1-nuovo-design-e-mescole/ . These are schematic illustrations, not official Pirelli product imagery.

## Admission rule

For every new visual or font asset, record before release:

1. repository path;
2. title and author/right holder;
3. original source URL or acquisition record;
4. exact license or written permission;
5. allowed media, territory, term and commercial-use status;
6. required attribution and proof-of-license location.

If these fields cannot be completed, the asset must not enter production.

