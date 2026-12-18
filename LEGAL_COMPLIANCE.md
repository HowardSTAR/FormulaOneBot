# Legal deployment checklist

This checklist separates completed code changes from external actions that cannot be completed inside the repository. It is an engineering record, not an individual legal opinion.

## Completed in code

### Privacy cleanup, 3 December 2026

- Operator name and public email supplied by the owner are displayed; the legal correspondence address remains outstanding.
- Removed the blanket non-commercial/free-service claim; terms now distinguish core access and Boosty benefits. Documented subscription verification, support/refund enquiries and the fact that account deletion does not cancel Boosty.
- Registration and contact forms link to the relevant documents before submission.
- Opening Share no longer publishes data or copies a link. Publication requires a separate confirmation, with its scope, revision and timestamp recorded on the server.
- Older clients must refresh before creating personal shares. Legacy personal shares without the new permission receipt are inaccessible; no database records are deleted by this migration.
- Public profiles require an active, unrevoked profile publication. They exclude favourites and all prediction answers; revoking the last link closes public profile access.
- Account deletion also removes linked visits, Telegram delivery recipients/progress, reply-button mappings and contact messages matched to the account's supplied contact identifiers. Copies at external providers and backups still need an operator procedure.
- Optional browser analytics is off by default. Both `ANALYTICS_ENABLED=true` and `POSTHOG_ENABLED=true` are needed for PostHog forwarding; existing project keys do not opt a deployment in. These deployment switches are separate from the per-browser choice. Collection additionally requires a positive choice in the f1hub_stats cookie. Visitors can change it on /privacy. Do not enable collection before establishing its legal basis and any required consent.
- Authentication request totals are operational server counters grouped by provider, action and five-minute interval. They carry no identifiers, browser data, IP addresses, cookies or provider tokens, are never forwarded externally, and are pruned after 366 days. Optional browser analytics remains opt-in.
- Fonts are served locally; removed the obsolete claim about runtime Google Fonts requests.

### Release and external work still required

- Set `LEGAL_OPERATOR_ADDRESS` (build input `VITE_LEGAL_OPERATOR_ADDRESS`) to an actual address suitable for legal correspondence. Do not replace it with an invented address or a promise to disclose it on request.
- File the applicable Roskomnadzor processing notification; separately assess/notify cross-border transfers, including Telegram, email, push, Boosty, PostHog and iCloud as applicable.
- Agree and enforce retention periods for enquiries, security/access logs and all backup copies. The daily exporter working once is not proof of successful daily replication or restore readiness.
- Establish the owner's tax/subscription terms and confirm third-party content rights. Copy changes do not grant image, data or trademark licences.
- Deploy frontend and backend together and run `python -m app.migrate` before restarting runtime services. Migration 8 adds publication receipts; older public personal links stop working and need to be recreated with confirmation.

### Incident handling

The operator is the incident contact until another person is designated. Record detection time, affected systems/categories, suspected scope and actions. Contain access, preserve restricted evidence, and investigate without copying personal records into ordinary chats or public issue trackers. For incidents within article 21(3.1) of 152-FZ, notify Roskomnadzor within 24 hours of detection and provide investigation results within 72 hours of detection. Both deadlines run from detection. Restore only after closing the cause and reapplying account deletions; keep the incident report and evidence under a defined retention/access policy. This procedure still needs the owner's operational adoption.

Legal reference: https://www.consultant.ru/document/cons_doc_LAW_61801/d3fe43a7c415353b17faab255bc0de92bea127da/

## Earlier implementation record

- Product-facing brand changed to TurboTears.
- Visible unofficial-service and trade-mark disclaimer added to the global footer.
- `/privacy`, `/terms`, `/legal/ip`, `/about/data` and `/account/delete` added.
- Authenticated account deletion with password and explicit confirmation added.
- Privacy/IP requests accepted through the contact form.
- Data-source limitations and non-commercial status documented.
- MIT source-code license, third-party notices and asset register added.
- Inter and Space Grotesk confirmed as open-font choices in frontend code.

## Production blockers requiring operator input

- Set real `LEGAL_OPERATOR_NAME`, `LEGAL_OPERATOR_ADDRESS`, `LEGAL_CONTACT_EMAIL` and `DATA_STORAGE_LOCATION` before building the frontend. Generic fallback text is not a substitute for actual operator details.
- Approve and implement exact retention periods for activity logs, feedback, audit records and backups. Do not enable destructive scheduled cleanup until backup, incident-response and legal-retention requirements are reconciled.
- Confirm that the primary database used to collect Russian citizens' personal data meets applicable localization rules and document every processor and cross-border transfer.
- Determine whether the operator must notify Roskomnadzor before processing and file/update the notification where required.
- Register the production `/privacy` URL in BotFather and update the bot/Mini App title and descriptions to TurboTears.

## External rename and rollout

- Rename the public GitHub repository from `FormulaOneBot` to `TurboTears` and update remote URLs, badges, webhooks and CI credentials.
- Move the public site from any F1-branded domain to a neutral TurboTears domain; issue certificates and update DNS, `PUBLIC_WEB_URL`, `WEB_ORIGINS`, Telegram settings and email links together.
- Rename public social handles and store listings that use F1 / Formula 1 / Formula One as the product brand.
- Revoke or rotate old branded cookies during deployment and expect existing web sessions to require a new login.

## Rights and release controls

- Review data, image and brand permissions against the actual Boosty monetization. Free core access and a disclaimer do not establish non-commercial status or grant rights.
- Obtain written guidance or a license before substantial commercial use of results, timing, statistics or telemetry. Formula 1 directs licensing questions to `brandprotection@f1.com`.
- Complete the separate asset audit described in `ASSET_LICENSES.md`; this code change deliberately did not modify photographs, logos or circuit materials.
- Review whether `app-assets.zip` may legally remain in a public repository after the asset audit.
- Generate a complete dependency-license report for every public container release.
- Recheck Formula 1, OpenF1, Telegram and applicable privacy terms before material feature or monetization changes.

