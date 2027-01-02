# Compatibility and verification

These are alpha releases. Passing a fixture test does not establish live TV compatibility.

| Component | Evidence | Limit |
| --- | --- | --- |
| Library/client | Python 3.9+; Linux/Windows CI on 3.9, 3.11, 3.13; macOS local tests | A computer install does not install the TV service |
| Service code on Kodi's Python | CI runs the test suite on Python 3.8, the version Kodi 19–21 embeds on Android | The library package itself still needs 3.9+ |
| 0.7.46 on Kodi 23 Alpha 1 | [Android 11 emulator](https://github.com/glasgowm148/skin.bingie/actions/runs/53316473163), 1 January build. Installed through Companion setup, authenticated locally, kept LAN access and general writes off, and passed a simulated speech result to Bingie using the device-only voice option. [Upgrading from 22 RC2](https://github.com/glasgowm148/skin.bingie/actions/runs/53316328310) kept Manager enabled. Host tests also pass on Python 3.15. | No physical microphone or Shield running 23. The old Shield exit workaround remains limited to 22 Beta 2 and RC1. |
| 0.7.46 through Bingie Companion setup | NVIDIA Shield, Kodi 22 RC1 and Bingie 2.1.0.20. A clean profile installed the staged release ZIP. Confirmed identity, sign-in, read-only defaults and local voice opt-in. A fixed phrase reached Bingie while LAN access and writes stayed off. History edits still returned 403. | Checked the text handoff only. Speech recognition, microphone and assistant role were outside this check. |
| 0.7.45 through Bingie Companion setup | On 1 January 2027, a clean NVIDIA Shield installation on Kodi 22 RC1 and Bingie 2.1.0.17 loaded without Manager. After confirmation, the installed ZIP matched the public release and stayed enabled after a restart. Verified local identity, rejected unauthenticated requests and rejected search while read-only. With writes enabled, a text query appeared in Bingie. | This checked same-device use with LAN access off. The physical microphone and external browser access were outside this test. |
| 0.7.45 public service ZIP | Isolated NVIDIA Shield installation on Android 11, Kodi 22 RC1 and Bingie 2.1.0.9 → 2.1.0.10. Verified local access with LAN off, identity check, status authentication, add-on settings and delivery of search text to Bingie. The search route refused writes until explicitly enabled. | Text supplied to the voice endpoint. Speech recognition and the physical mic button remain unverified. |
| 0.7.30 library/ZIP | Task-focused Overview, expandable navigation, current/historical Health separation and informational access/integration checks; existing auth/profile/backup/tvOS safeguards retained. Python, Node, desktop/phone browser, type, wheel and deterministic ZIP checks | Public ZIP not installed on the Shield; check this tag’s CI results |
| Kodi service, live | Household 0.7.29 on an NVIDIA Shield, Kodi 22 RC1, two profiles and Bingie 2.0.2.5: retained history survives updates/restarts, metadata browsing and automatic profile round trip verified | One customized device with separate household/provider patches; public ZIP installation on other devices is unverified |
| Shield exit workaround | Opt-in; enabled only on Android Kodi 22.0 BETA2 and RC1 with NVIDIA's driver. Ends the exit after Kodi has saved its settings: at skin unload, or more than 60 s (boot clock; 3000 polls as a fallback) stalled after "Stopping all". Armed when Kodi announces the quit | RC2 and later, and the final release, stay disabled until checked on a Shield |
| Widget cache | Live on the Shield above: cached rows, View more, multi-page rows, per-row hide watched, background refresh, TMDb Helper playback from a cached row | Needs Kodi 20+ (ListItem info tags). Other skins' `widgetPath` routing and the cached-rows picker are covered by tests, not yet live |
| Android TV / Google TV / Android-based Fire OS | Uses public Kodi Python APIs and resolved storage paths; NVIDIA exit gate covered by synthetic tests | Public ZIP installation, performance and hardware behavior unverified on these devices; Vega OS unsupported |
| Apple TV / tvOS | 0.7.23 synthetic virtual/physical XML routing, nested-profile confinement, read/write/rollback, backup/restore/undo/pruning, pipeline-file capture, authenticated bounded reads and inactive-action refusal | Experimental; no physical Apple TV tests. Native active state must be readable; tvOS backup/cache manifests can be purged. See [tvOS guide](apple-tv.md) |
| Kodi service | Requires Kodi `xbmc.python` API 3.0.0 | No universal Kodi/firmware guarantee |
| Layout writes | Reviewed Bingie 2.0.2 and Skin Shortcuts 2.0.3 versions **and source hashes** | Other versions, including Bingie 2.0.2.22 and 2.1.0.10, are view-only here. Use the [TV menu editor](https://github.com/glasgowm148/skin.bingie/blob/main/docs/getting-started.md#build-home) for those releases. |
| Provider browsing | Enabled installed providers, real directory routes; POV, Fen, Fen Light, TMDb Helper, BBC iPlayer and Bingie Widgets limited to an allowlist of their listing routes, checked against 9,383 plugin URLs from one household TV | Provider code may use network/accounts; availability varies; other add-ons are checked for action words only |
| Config recovery | Synthetic add-on and stack backup, checksum, restore and undo tests, including snapshots created before 0.7.45 | Covers configuration only. APKs, Android app data and cloud history need separate recovery. |

Start with read-only access and inspect the installed versions/profile. A customized Manager may
contain separate fixes absent here: back it up before replacing it. Confirm the viewer is finished
before TV navigation, restarts or writes. See [recovery](recovery.md), [API](api.md) and
[private security reporting](../SECURITY.md).

Before broad promotion, verify the service on a spare or backed-up device: install through Kodi,
sign in to the dashboard, inspect each profile, check settings, playback setup and backups, then test
one reversible settings change and its undo. Record the device, Android/Kodi/skin versions and actual
results.
