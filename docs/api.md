# HTTP API

The dashboard is a static page plus this JSON API, served by the Kodi Manager service inside Kodi
(default port 8765). This list follows `ROUTES` in `src/kodi_manager/server.py`; the handlers are in
`api_status.py`, `api_addons.py` and `api_widgets.py` next to it.

For a computer-side Python client and offline parsing, see the [library guide](library.md).
For service installation and profile tokens, use [setup](setup.md).

## Conventions

- **Auth.** Every `/api/` request needs `Authorization: Bearer TOKEN`. The exceptions are
  `POST /api/identity/proof` (it proves the server to a client and reveals nothing about the token) and
  `GET /api/bootstrap/status`, only while legacy installer files exist (the portable release never
  creates them). A missing or wrong token answers `401` with code `unauthorized`. When **Allow LAN
  access** is on, requests from non-private addresses are refused with `403` `forbidden`.
- **Host names.** Pages and API requests are served only when the `Host` header is `localhost` (or a
  `*.localhost` name), a `*.local` name, a loopback, private or link-local IP address, or the address
  the dashboard is bound to (a request without `Host` is also served). Any other name answers `403`
  `host_not_allowed`, so a web page that points its own name at the TV (DNS rebinding) cannot use the
  dashboard. Open it as `http://<tv-ip>:8765` or `http://<name>.local:8765`.
- **Envelope.** Success: `{"ok": true, "data": …}`. Failure: `{"ok": false, "error": {"code": "…",
  "message": "…", "details": {…}}}`. Clients should branch on `code`, not on the message text.
- **Writes.** Turn on **Enable writes** for changes through the dashboard. Otherwise writes return
  `403` `write_disabled`. Read-only requests and the identity check work with writes off. From
  0.7.46, you can separately allow authenticated voice search from the device running Kodi.
  A write that changes settings makes a backup first. A `POST` or `PATCH` whose `Origin` header names
  another host answers `403` `origin_mismatch`; the dashboard itself is same-origin.
- **Busy Kodi.** Actions that would interrupt viewing refuse with code `playback_active` while
  something is playing. Install from zip, fix repair, menu rebuild, opening an add-on's or the skin's
  settings on the TV and Trakt sync answer `400` and cannot be forced. A manual checkpoint and
  re-applying protected settings answer `409` and cannot be forced; a checkpoint also stops, and is
  discarded, if playback starts while it copies. Add-on and stack restores answer `409`; resend the
  same body with `"force": true` to restore anyway.
- **The active skin's settings are applied live.** Kodi keeps the running skin's settings in memory
  and writes them over `addon_data/<skin>/settings.xml` on its next save, so a restore that only
  replaced the file would be undone. When a restore includes the active skin, its settings are also
  set through the `Skin.SetBool`/`Skin.SetString`/`Skin.Reset` builtins and read back:
  `live: {skin_settings: {skin, status, changed, failed[]}}`, where `status` is `applied`, `partial`
  (`failed` names the settings Kodi did not take), `not_active`, `unsupported` (Kodi before 20) or
  `no_settings_file` (the snapshot has no settings.xml, so live settings are left as they are).
  `live: {error, detail}` means the files were restored but the live step failed.
- Bodies are JSON objects of at most 1 MB with a fixed `Content-Length` and no transfer encoding.
  The complete body must arrive within 20 seconds; incomplete or malformed bodies never reach
  the action handler, including actions with no body fields. Header receipt has a separate
  five-second deadline. `ID` is a Kodi add-on id, URL-encoded.

## Status and discovery

### Portable clients (0.7.16+)

| Method | Route | Result |
| --- | --- | --- |
| GET | `/api/portable/state` | `platform` (`tvos` or `other`), native `active` (`true`/`false`/`null`), persistent `device_id`, current `profile` label and Kodi-relative `profile_root` |
| GET | `/api/portable/file?path=userdata/guisettings.xml` | Active-profile/add-on text: `path`, `bytes`, `sha256`, `base64`; at most 600,000 bytes. From 0.7.17: `device_id`, `profile_root` |

From 0.7.17, file queries may include expected `device_id` and `profile_root`; mismatches or changes during a read are refused. The absolute target uses the captured profile.

Both require the existing bearer token. File reads allow simple ASCII paths under the **active**
profile or `addons/`, with `.xml`, `.json`, `.properties`, `.txt` or `.po` extensions. Traversal,
other profiles, symlinks and oversized files are refused. Responses contain raw private data;
clients must redact model/display output and store backups privately. No arbitrary write endpoint
is provided. Device identity is a Manager-instance UUID, preserved on self-restore, not hardware
identity. On tvOS, every POST/PATCH also requires confirmed native active Kodi, even a forced
restore or read-only preview; unknown/inactive state answers `400` before its handler. Other
platforms retain their existing behavior. See [tvOS storage/recovery limits](apple-tv.md).

| Method and path | Writes | Request | Response `data` |
|---|---|---|---|
| `GET /api/status` | – | – | `service_version`, `Kodi version`, `server` `{host, port}`, `write_enabled`, `allow_lan`, `active_skin`, `current_time`, `platform`, `stack` (detected skin, helpers, players, `warnings`) |
| `GET /api/overview` | – | – | The dashboard's first screen in one cheap call (no add-on scan, log read or network request): `profile`, `kodi_version`, `service_version`, `write_enabled`, `playback` `{active, type, title, media}` (`active` is `null` when Kodi did not answer), `memory` (as the Health check, with `available_mb`, `total_mb`, `kodi_mb`, `swap_used_pct`), `internet` (the newest connection check with `hosts[{name, seconds}]` and `age_seconds`, or `null`), `rows` `{cached, failing, persistent, stale, empty}`, `kodi_started_at` (when the Kodi process started; `null` where unknown), `backups` `{count, last, times[], nightly}`, `protection` `{fixes, baseline}`, `accounts[{id, label, status, detail, days_left, renews}]` |
| `GET /api/metrics/history?days=1..7` | – | – | The 7-day history behind the charts (see below): `{resolution_seconds, retention_days, days, now, count, series{t[], memory_available_mb[], memory_total_mb[], kodi_mb[], swap_used_pct[], rows_cached[], rows_failing[], rows_persistent[], network_status[], kodi_started_at[]}, hosts[], latency_ms{HOST: [ms]}, kodi_starts[]}`; `kodi_starts` lists each Kodi start inside the window. Arrays are aligned with `t` (Unix seconds); `null` marks a figure that was not sampled. `days` outside 1–7 answers `400` `bad_request`. |
| `GET /api/bootstrap/status` | – | – | `{installed, web_url, needs_auth, nonce_present}` (legacy installer only) |
| `GET /api/stack` | – | – | Detected stack: `skin` (with `bingie_like`), `tmdbhelper`, `fenlight`, `fen`, `pov`, `cocoscrapers`, `trakt`, `trakt_integration`, `warnings`, … |
| `GET /api/health` | – | – | `{status, checks[], stats{}, recent_errors[], recent_warnings[], log_history{}}` (log lines masked like `/api/kodi/logs`) |
| `GET /api/integrations` | – | – | Account-integration summary per add-on |
| `GET /api/addons` | – | – | Array of add-ons: `addon_id`, `name`, `version`, `installed`, `enabled`, `config_present`, … |
| `GET /api/addons/ID` | – | – | That add-on plus `warnings[]` and `related` details |
| `GET /api/search/config?q=TEXT` | – | – | `{query, count, results[]}`; each result has `addon_id`, `addon_name`, `group`, `id`, `label`, `value`, `type`, `editable`, `masked`, `warning` (at most 500) |
| `GET /api/logs` | – | – | `{lines[]}`: the service's last 200 log lines |
| `GET /api/kodi/logs` | – | – | `{lines[]}`: the last 500 lines of Kodi's log, with tokens, keys and bearer headers masked |
| `GET /api/kodi/logs/history?level=all&limit=100&before=ID` | – | – | Masked 24-hour history: `entries[{id,timestamp,level,line}]`, `counts{errors,warnings,notices,warning_lines}`, `total`, `has_more`, `next_before`, `retention_hours`, `since`, `now`, `tracking_started_at`, `last_scan_at`, `available`, `catching_up`. `level`: all/error/warning/notice; limit 1–500; use `next_before` for the next page. Invalid filters answer 400. |
| `GET /api/kodi/logs/history?issue=ID&group_offset=0` | – | – | Adds `issues`, `issue_total`, `issues_ready`, `groups_has_more`, `group_offset`, `selected_issue`, `recording_version`. Each issue has an ID, title, source evidence, explanation/next step, counts, first/last seen, masked latest sample and comparison fields. Optional `issue` is a 32-character lowercase hex ID and filters the original entries; `group_offset` is 0–1,000,000, with 25 groups per page. Groups cover the full retained filter, independently of raw-entry paging. Incomplete migration is indicated by `issues_ready=false`. |
| `POST /api/kodi/logs/review` | ✓ | – | Body `{issue: ID}` records a per-issue comparison point in the shared history database and returns `{issue, reviewed_at}`. Authentication and write mode are required. Original entries, IDs, timestamps and counts stay intact. Unknown/expired issue IDs answer 400. |
| `GET /api/debug/paths` | – | – | Kodi version, platform and resolved profile paths |
| `GET /api/debug/stack-raw` | – | – | Raw add-on probes, merged records and the classified stack |

Since 0.7.25, Health's log check uses a persisted rolling 24-hour history and each line's log level. Its `kodi_log_warnings` statistic counts actionable
warning lines; `kodi_log_notices` counts evidenced startup/compatibility notices and
`kodi_log_warning_lines` counts all raw warning lines. `recent_warnings` retains raw warnings,
including notices. The focus-button exception applies only to active `skin.bingie` versions
2.0.2.3 and later 2.0.2.N releases: their intentional focus controls are unchanged. Other skins, versions and unsupported controls still raise warnings. A duplicate-message
notice without a known harmless original remains actionable.

Fixing a cause does not remove its previous entries; each expires after 24 hours. Entries
keep the classification recorded when collected, including after a compatibility update.

Issue counts describe recorded lines, not the total messages suppressed by Kodi. `since_baseline`
counts entries whose IDs and timestamps follow the review point, or the Manager-version
recording point when no review exists. A late import of older events cannot appear as recurrence.
An automatic point marks first collection by that Manager version, not a verified add-on fix or
an exact installation time. `null` means no comparison point exists. Review annotations persist
across profile changes/restarts, without changing Health severity or creating a Kodi configuration
backup. `/api/health` adds `log_issues` (up to five groups) and grouping/recording metadata.

Since 0.7.30, health checks for dashboard access (`write_mode`) and optional integrations
(`stack`) have `status: "info"`. They do not raise overall health severity. Other warning/error
checks, including retained logs, still determine the top-level status. Clients should display
unknown check statuses conservatively rather than treating them as errors.

The collector runs every two seconds, including during playback, without Kodi calls from its worker.
It incrementally reads `kodi.log` and `kodi.old.log`, stores masked entries and file cursors in
`special://masterprofile/addon_data/service.kodi.addonadmin/log-history.db`, and shares that history
across profiles. Retention uses Kodi's local log timestamps; undated continuation lines inherit
preceding timestamps (file modification time when no timestamp is available). Repeated physical
lines remain separate entries. Log rotation, service restarts and repeated reads do not duplicate
committed entries. Collection reads at most 1 MiB plus complete-line/context overhead per file per pass.
`catching_up` marks an incomplete initial import; unavailable or stale collection raises a Health warning.

History begins when this collector is installed/enabled. It recovers earlier entries only from logs
still on disk; it cannot recover files already overwritten while collection was off. The Health
preview shows the newest 20 entries; the paginated history exposes every retained entry. The
existing `/api/kodi/logs` raw-tail response is unchanged. No raw credentials are stored in history.

## Add-on settings and backups

For add-on, playback and account saves, send a non-empty batch with one explicit
value per setting in each store. To clear a text field that allows it, send
`""`. Missing values and `null` are rejected. Use `raw` only for saved XML
entries that have no schema definition.

`GET /api/addons` returns the existing inventory plus `purpose`, `role`, `role_label`,
`has_service` (true/false when a manifest was read, otherwise null), `active_skin`,
`required_by[{addon_id, name, enabled, optional}]` and `cleanup{code, label, detail}`.
`GET /api/addons/ID/settings` includes these explanations in `addon_info`.
Bundled-folder evidence and core framework IDs identify Kodi components; an official repository
alone does not make an add-on a system component. Reverse dependencies include disabled installed
add-ons and optional imports. They exclude saved-config-only entries. Hints cover the current
profile and do not detect integrations selected in settings, skin actions or widgets. A missing
dependent is never proof that uninstalling is safe. This API does not uninstall or disable add-ons.

| Method and path | Writes | Request | Response `data` |
|---|---|---|---|
| `GET /api/addons/ID/settings` | – | – | `{addon_id, name, adapter, groups[{label, settings[]}], warnings[], editable, read_only_reason}`. Each setting has `id`, `label`, `type`, `value`, `default`, `options`, `editable`, `masked`, `description`, `warning`. When `editable` is `false`, show the settings read-only with `read_only_reason`. |
| `PATCH /api/addons/ID/settings` | yes | `{"changes": [{"id": "SETTING", "value": "VALUE", "source": "settings.xml"}]}`; `source` defaults to `settings.xml`. Use `settings.db` for Fen Light database entries or `raw` for raw XML. Send at least one edit and only one value per ID in each store. | `{changed_count, backup_id, warnings[]}`. `403 addon_not_allowed` for add-ons outside the detected stack unless listed in **Also allow editing these add-ons**. |
| `POST /api/addons/ID/backup` | yes | `{}` | Backup manifest: `{backup_id, addon_id, addon_name, addon_version, timestamp, files_copied, …}` |
| `GET /api/addons/ID/backups` | – | – | `{backups[]}`: that add-on's manifests, newest first |
| `POST /api/addons/ID/restore` | yes | `{"backup_id": "…", "force": false}` | `{restored: true, backup_id, undo_backup_id, restart_required, live?}`. Restore `undo_backup_id` to undo. `live` is present when the active skin was restored (see below). |
| `POST /api/addons/ID/open-settings` | yes | `{}` | `{opened}`: opens the add-on's own settings dialog on the TV. Refused while playing. |
| `POST /api/stack/backup` | yes | `{}` | Checkpoint manifest: `{backup_id, timestamp, included_folders[], skipped_folders[], …}` covering the skin, helpers and players |
| `GET /api/stack/backups` | – | – | `{backups[]}`: checkpoint manifests |
| `GET /api/backups/timeline` | – | – | `{items[], count}`: checkpoints and playback-setting backups, newest first, each with `kind`, `component_count`, `skipped_count` |
| `POST /api/stack/restore` | yes | `{"backup_id": "…", "force": false}` | `{restored[], skipped[], undo_backups{ADDON_ID: BACKUP_ID}, restart_required, live?}`. Restore each undo backup with `POST /api/addons/ID/restore` to undo. `live` as for one add-on. |

Checkpoint manifests made by 0.7.8 and later also carry `total_bytes`.
Version 0.7.45 adds `tree_sha256` to add-on and checkpoint manifests. It is a
hex digest for a single add-on and an object mapping add-on IDs to hex digests
for a checkpoint. It covers relative paths and file contents. Restore still
accepts older snapshots without this field.

Backups live in the Kodi profile under `addon_data/service.kodi.addonadmin/backups`. See
[recovery](recovery.md) for retention and restoring by hand.

## Playback setup and accounts

| Method and path | Writes | Request | Response `data` |
|---|---|---|---|
| `GET /api/pipeline` | – | – | `{nodes[], edges[], routing{}, summary{primary_player, secondary_players, scraper_module, helper, health, accounts}, settings_groups[], discovery}` |
| `GET /api/pipeline/debug` | – | – | `{pipeline, paths, stack_raw}` |
| `POST /api/pipeline/rescan` | read | `{}` | Same as `GET /api/pipeline` after re-reading add-ons |
| `POST /api/pipeline/backup` | yes | `{}` | Manifest `{backup_id, included_components[], skipped_components[], …}` |
| `PATCH /api/pipeline/settings` | yes | `{"changes": [{"component", "setting_id", "source", "value"}]}` | `{backup_id, changed_count, changed_settings[], warnings[], restart_recommended}`; `400 invalid_pipeline_setting` for anything outside the routing controls |
| `POST /api/pipeline/switch-player` | yes | `{"target_player_addon_id", "apply_to", "keep_current_as_fallback": true}` | `{supported, backup_id, reason, …}`; `400 switch_player_blocked` when routing is player-file based |
| `POST /api/playback/test` | read | `{"target_player_addon_id", "plugin_url"}` | Dry run: `{ok, dry_run: true, target_player_addon_id, steps[{step, ok, detail}], pipeline_routing}`. Never starts playback. |
| `GET /api/accounts` | – | – | `{groups[], summary{trakt, torbox, tmdb, debrid}, notes[]}` |
| `PATCH /api/accounts/settings` | yes | `{"changes": [{"component", "setting_id", "source", "value"}]}` | `{backup_id, changed_count, changed_settings[], …}`; `400 account_write_blocked` |
| `POST /api/trakt/sync` | yes | `{}` | Runs `script.trakt` sync; `404 trakt_unavailable` if it is not installed and enabled. Refused while playing. |

## Kodi actions

| Method and path | Writes | Request | Response `data` |
|---|---|---|---|
| `POST /api/addons/install` | yes | `{}` | `{opened, next_step}` or `{opened: false, error}`. Opens Kodi's own **Install from zip file** dialog on the TV; Kodi has no API to install a ZIP from a path. Refused while playing. |
| `POST /api/windows/open-skin-settings` | yes | `{}` | `{opened}`. Refused while playing. |
| `GET /api/fixes` | – | – | `{healthy, bundled, repairable, detail, groups[{label, status, installed_version, tested_version}]}` |
| `POST /api/fixes/repair` | yes | `{}` | `{detail, …}`. Backs up, then restores tested copies of known files. Refused while playing. |

## Home layout (supported skins)

The layout editor works on skins Kodi Manager can read safely (`stack.skin.bingie_like` today).
Other skins report read-only sections with `reasons`.

| Method and path | Writes | Request | Response `data` |
|---|---|---|---|
| `GET /api/widgets/sources` | – | – | `{sources[{addon_id, label, path, enabled, traversable}]}` |
| `GET /api/widgets/layout` | – | – | `{revision, sections[], inactive_sections[], menu_entries[], max_rows, can_apply, new_section_available, new_section_reasons[], reasons[]}`. With writes off, `can_apply` is false and every entry in `sections[]` has `editable: false`. |
| `POST /api/widgets/browse` | read | `{"path": "plugin://…", "start": 0, "limit": 48, "refresh": false, "family_preview": false, "max_rating": "12A"}` | One page of a folder: `{items[], children[], skips[], classification, can_use_as_widget, …}` plus `family_preview` when asked |
| `POST /api/widgets/suggestions` | read | `{}` | Suggested family rows |
| `POST /api/widgets/row-preview` | read | `{"section_id", "row_id", "limit"}` | Titles a saved row shows today |
| `POST /api/widgets/layout/preview` | read | Plan: `{"section_id", "label", "rows": [{"id"?, "label", "path", "action"?}], "expected_revision"}` | The resulting layout with `can_apply` and `reasons` |
| `POST /api/widgets/layout/apply` | yes | The same plan | `{applied, backup_id, changed_files, …}` after re-checking the profile and revision |
| `POST /api/widgets/layout/rebuild` | yes | `{}` | `{started}`: asks the skin to rebuild its menu. Refused while playing. |

Get the layout, pick a section, keep its `revision` as `expected_revision` and the existing row ids and
actions, preview the complete plan, check `can_apply` and `reasons`, then apply **the same plan**. Send
the revision you edited from, not the one the preview returns: a different revision means the layout
changed on the TV (another device or Kodi's own editor), and applying an older plan would undo that.
The dashboard then re-reads the layout and continues only if that section is unchanged.

Browse, row previews, family rows and cached rows only ever run read-only listings. For POV, Fen,
Fen Light, TMDb Helper (and its Bingie fork), BBC iPlayer, Bingie Widgets and Kodi Manager's own
rows, the routing parameter (`mode=`, `info=` or `action=`) must name one of that add-on's listing
routes (`KNOWN_ROUTES` in `src/kodi_manager/route_guard.py`, taken from each router); any other
route, a path-based route or a repeated routing parameter is refused with `400` `bad_request`.
Other add-ons are refused when a query value or path segment reads as an action (play, settings,
sign-in, cache, …).

## Cached rows (optional widget cache)

| Method and path | Writes | Request | Response `data` |
|---|---|---|---|
| `GET /api/widget-cache` | – | – | `{root, entries[{source, items, age_seconds, fetched_at, stale, progress, health{failures, last_failure, reason, retry_at}, preview[{title, poster}]}], queued}`. `preview` holds up to six titles with their HTTPS poster URLs (empty when the artwork is not HTTPS). Since 0.7.9 each entry also has `title` (the skin's label for the row, or a readable name from the path), `title_from` (`skin` or `path`), `addon_name` and `where` (the skin sections that show it). |
| `POST /api/widget-cache/refresh` | read | `{}` | `{queued}`: number of cached sources queued for refresh |
| `GET /api/widget-cache/url?source=plugin://…&pages=2&hide_watched=true` | – | – | `{url}`: the cached URL to give a skin widget; `400 bad_request` for an unsupported source |
| `GET /api/widget-cache/rows` | – | – | Array of rows `{id, label, source, pages, hide_watched, widget_url}` |
| `POST /api/widget-cache/rows` | yes | `{"label", "source", "pages", "hide_watched"}`; `pages` is 1–5 (larger values are clamped to 5) | The saved row. Saving an existing source updates it. |
| `POST /api/widget-cache/rows/remove` | yes | `{"id"}` | `{removed: true}` |

See [widget cache](widget-cache.md) for how skins use these rows.

## Search history and voice search

Searches are kept per Kodi profile (newest first, 50 at most, repeats moved to the top) in
`addon_data/service.kodi.addonadmin/search_history.json`.

In 0.7.46 and later, **Allow voice search on this device when writes are off** lets an
authenticated local helper call `POST /api/search/voice` while the dashboard stays read-only.
This per-profile setting defaults to off. It accepts only loopback connections and still requires
the current profile’s token. It opens Search and saves the query in that profile. Removing
history, other writes and voice requests from another device still require **Enable writes**.
The status endpoint returns both `write_enabled` and `allow_local_voice`.

| Method and path | Writes | Request | Response `data` |
|---|---|---|---|
| `POST /api/identity/proof` | read, no token | `{"nonce": "<32–128 lowercase hex>"}` | `{proof, version}`: `proof` is hex HMAC-SHA256 with the Manager token as key over `kodi-manager-identity-v1:` + nonce. Lets a client on the TV confirm it reached this Kodi Manager before sending the token; use a fresh random nonce each time. |
| `POST /api/search/voice` | yes or local voice permission | `{"query": "the traitors"}` | `{opened: true, query, how}` (`how` is `bingie`, or the TMDb Helper add-on used) or `{opened: false, reason}` (`empty_query`, `no_search_handler`). Puts the text into the running skin's search as if typed there and records it. Bingie: its search window with `Skin.String(CustomSearchTerm)`; other skins: a TMDb Helper search in Videos. For a voice helper app on the TV. |
| `GET /api/search/history` | – | – | `{entries[{query, at}]}` |
| `POST /api/search/history/remove` | yes | `{"query": "…"}` or `{"all": true}` | `{removed}` |

Skins list suggestions and record searches through the plugin, with the typed text last and
unencoded (`$ESCINFO[...]`):

- `plugin://service.kodi.addonadmin/?mode=search_history&limit=5&target=<URL-encoded prefix>&query=…`
  lists earlier searches that start with the text (then those with a later word that does), newest
  first; an empty query lists the most recent. Each item has the property `search_history=true`
  and, with `target`, the property `path` = target + the search (URL-encoded).
- `RunPlugin(plugin://service.kodi.addonadmin/?mode=search_history_add&query=…)` records one.

## Boundaries

Changes to Kodi Manager's own settings (Allow LAN access, Enable writes, port and so on) apply while
it runs; no Kodi restart is needed. Enable writes does not make every action safe during viewing:
schedule disruptive operations while the TV is free.

Folder, row, layout and dry-run playback previews are read operations, but they run the installed
add-ons' own code, which may make network requests. Use them in bounded pages.

The API returns stored add-on values, including account tokens, unmasked so they can be entered and
repaired from the dashboard. Anyone with the bearer token can read them: keep the token private and
turn on LAN access only on a network you trust. The `parse_schema` library function still masks
secret-like values by default. Account, debug and log responses and backups are private diagnostics;
do not send them to an untrusted service. The API is plain HTTP with no encryption: use it only on a
trusted LAN. Clients must have private or loopback addresses. An SSH local port forward (open
`http://localhost:PORT`) or a VPN that uses private (RFC 1918) or IPv6 ULA addresses works.
VPN addresses in 100.64.0.0/10, such as Tailscale's IPv4 addresses, are refused.

These APIs manage installed Kodi functionality. They do not create cloud accounts, migrate Trakt
history, authorize debrid services or install third-party playback or skin patches. Family filters
help with discovery and are not parental access control.

### Protected settings (0.7.3)

| Method and path | Access | Body | Result |
| --- | --- | --- | --- |
| `GET /api/baseline` | read | – | `{items[{key, kind, label, expected, current, ok, missing}], count, drifted}` |
| `POST /api/baseline/capture` | write | `{"items": [{"kind": "addon_setting", "addon", "id", "label"?, "value"?} \| {"kind": "kodi_setting", "id", ...} \| {"kind": "addon_xml", "addon", "tag", ...}]}` | Protects each item at its current (or given) value: `{protected[], count}` |
| `POST /api/baseline/apply` | write | `{"keys"?: [...]}` | Re-applies drifted items: `{applied[], failed[], restart_required, core_saved?}`. `core_saved` is present when a Kodi setting was re-applied: `true` once Kodi wrote guisettings.xml and every value was read back from it, `false` when it did not (the value then holds only until Kodi exits cleanly), `null` when the file could not be read. |
| `POST /api/baseline/remove` | write | `{"keys": [...]}` | `{count}` |

Health also lists **Protected settings**, **Trakt sign-in**, **TorBox subscription**, **Nightly
checkpoint**, **Internet (add-on services)** and **Memory**; a check may carry
`action: {label, path}` that the dashboard offers as a button.

### History for the charts (0.7.8)

The service keeps `addon_data/service.kodi.addonadmin/metrics_history.json` in each Kodi profile. It
samples from its watchdog loop at most every 15 minutes and **only while the TV is idle**, so
playback adds no work and shows as a gap. A sample holds memory figures, cached-row counts and the
newest internet check, the latter only when a new check ran since the previous sample (the history
never makes a request of its own). Samples older than 7 days are dropped, the file is capped at 800
samples and 256 KB and written atomically; a damaged file starts a fresh history. Account checks
(Health, `/api/overview`) also carry `days_left`, and the internet check carries `hosts[]`. Since 0.7.9 the
memory check carries `pressure`: `tight` when swap is nearly full and under a quarter of memory is free
(Android may then close Kodi in the background), `low` when memory is running out; full swap alone is `ok`.

Log history and Health's `log_history` include `since_update_counts` (errors, warnings,
notices) and `last_problem_at` (Unix seconds, or null when none remain). Update counts
are null until a version marker exists; otherwise they cover retained events after
that marker's timestamp/ID, independently of pagination, filters and per-issue reviews.
They do not imply a current fault or a full day of observation. Check `available` and
`catching_up` before interpreting a zero. Original totals and Health severity remain
unchanged; the dashboard labels them as recorded history.

## Optional operation diagnostics

Development builds advertise operation-record/support-bundle v1 under `/api/health`'s
`diagnostics` field. `GET /api/diagnostics/support` requires the same bearer token as other APIs.
It adds no write permission. See [operation records](operation-records.md) for envelope fields,
correlation, failure outcomes, limits and privacy. Existing response data remains compatible.
