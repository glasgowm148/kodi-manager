<p align="center">
  <img src="docs/images/banner.svg" alt="Kodi Manager dashboard and Python library" width="100%">
</p>

<p align="center">
  <a href="https://github.com/glasgowm148/kodi-manager/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/glasgowm148/kodi-manager/ci.yml?branch=main&amp;style=flat-square&amp;label=CI" alt="CI status"></a>
  <a href="https://github.com/glasgowm148/kodi-manager/releases"><img src="https://img.shields.io/github/v/release/glasgowm148/kodi-manager?include_prereleases&amp;style=flat-square&amp;color=7dd3fc" alt="Latest release, including prereleases"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.9%2B-7dd3fc?style=flat-square" alt="Python library: 3.9 or newer"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-c4b5fd?style=flat-square" alt="MIT license"></a>
</p>

Search Kodi add-on settings from your phone or computer, see which player handles a title and restore a previous configuration. The dashboard runs inside Kodi. You can use it with any skin and a browser on your home network.

[Quick start](#quick-start) · [What you can do](#what-you-can-do) · [Agent setup](#one-prompt-for-both) · [Troubleshooting](docs/troubleshooting.md) · [Guides](https://glasgowm148.github.io/kodi-manager/)

## Quick start

**Using Bingie Experience?** Go to **Skin settings → Companion setup → Install Kodi Manager**. Confirm the install, then skip to [Open the dashboard](#open-the-dashboard). You can also find it under **Services** in the [Bingie repository](https://github.com/glasgowm148/skin.bingie#install). You only need one repository.

### Install on any skin

Use the following File Manager source if you don’t already have the Bingie repository.

```text
https://glasgowm148.github.io/kodi-manager/
```

1. In Kodi, open **Settings → File manager → Add source → None**, enter the URL and name it **Kodi Manager**.
2. Go to **Add-ons → Install from zip file → Kodi Manager → repository.kodi-manager.zip**. If prompted, enable **Unknown sources** for this step and turn it off once the repository installs.
3. Open **Install from repository → Kodi Manager Repository (preview) → Services → Kodi Manager → Install**.

### Open the dashboard

1. In **My add-ons → Services → Kodi Manager → Configure → Dashboard**, turn on **Allow LAN access** for your trusted home network. Leave **Enable writes** off and select **OK**.
2. On the TV, go to **Add-ons → Video add-ons → Kodi Manager → Open the dashboard on another device**. Kodi will show the address and access token.
3. Keep Kodi open. On a phone or computer connected to the same network, open the exact address shown and enter the token privately. You should see **Overview**.

![Kodi Manager Overview in a browser with device health, recent issues, playback and service status](docs/images/dashboard.png)

*All dashboard screenshots use demo data.* [Only see Configure?](docs/setup.md#only-configure-is-available) · [Can’t connect?](docs/troubleshooting.md) · [Full setup guide](docs/setup.md)

**Here for [Bingie voice search](https://github.com/glasgowm148/bingie-companion#voice-search)?** You can skip the browser steps and leave LAN access off for voice on the TV. In **Dashboard**, turn on **Allow voice search on this device when writes are off**. You can leave **Enable writes** off. Keep your token private.

## What you can do

| What you want to find out | Where to start |
| --- | --- |
| Which add-on has a setting I remember? | Search across add-ons by keyword. Open a result to compare the saved value and default. |
| Why did this title open in that player? | Check the [playback pipeline](docs/images/pipeline.png) from the skin through the metadata helper to the selected player. |
| Did the same problem happen yesterday? | Review grouped issues, masked logs and seven-day trends. |
| Can I undo a settings change? | Make a [checkpoint](docs/recovery.md) before editing. You can restore it and undo a restore. |
| Can I speed up my Home rows? | Try [cached widgets](docs/widget-cache.md) on Kodi 20+. Home layout changes require a reviewed Bingie and Skin Shortcuts combination. |

| See what needs attention | Compare the last seven days |
| --- | --- |
| [![Health checks with a playback issue and recent log entries](e2e/tests/__screenshots__/screenshots.spec.js/health-desktop-linux.png)](e2e/tests/__screenshots__/screenshots.spec.js/health-desktop-linux.png) | [![Seven-day trends for memory, streaming services and failing Home rows](e2e/tests/__screenshots__/screenshots.spec.js/trends-desktop-linux.png)](e2e/tests/__screenshots__/screenshots.spec.js/trends-desktop-linux.png) |

[Phone view](e2e/tests/__screenshots__/screenshots.spec.js/overview-phone-linux.png) · [Home row health](e2e/tests/__screenshots__/screenshots.spec.js/row-health-desktop-linux.png) · [Backup history and restore controls](e2e/tests/__screenshots__/screenshots.spec.js/backups-desktop-linux.png)

<details>
<summary>Watch the 45-second settings search demo</summary>

![Find quality settings across add-ons and compare a saved value to its default](docs/media/settings-demo.gif)

[Download MP4](https://github.com/glasgowm148/kodi-manager/raw/refs/heads/main/docs/media/settings-demo.mp4) · [Walkthrough and captions](docs/demo.md)

This silent demo uses the real dashboard with synthetic data in view-only mode.

</details>

<details>
<summary>See how Kodi Manager traces playback</summary>

![Example playback path from Bingie through TMDb Bingie Helper to POV](docs/images/pipeline.png)

A detected link shows how playback is routed. Check account status separately.

</details>

## One prompt for both

Use this to set up **[nvidia-MCP](https://github.com/glasgowm148/nvidia-MCP)** on your computer and **Kodi Manager** on your TV. If you only need the browser dashboard, you’re done after [Quick start](#quick-start).

Copy the block into an assistant such as Codex or Claude Code with access to local files, commands and MCP tools. Keep the remote handy. The assistant will show you where to find the TV’s IP address.

<details>
<summary>Show the setup prompt to copy</summary>

```text
Set up nvidia-MCP on this computer and Kodi Manager on my TV.
Clone https://github.com/glasgowm148/nvidia-MCP if needed.
Follow docs/agent-setup.md and docs/companion.md in that repo.

Ask which TV I use, then walk me through its menus one step at a time.
Explain how to find the IP address and enable Kodi HTTP control and
debugging where applicable. Use the tvOS guide for Apple TV. Wait for
my reply after each step. Ask for the IP on its own, then each required
port separately. Reuse what I have told you. Never scan my network.

Handle the computer setup, downloads and supported TV navigation.
Preserve my other MCP servers. Target only this TV and never interrupt
playback. Use private input for pairing codes, passwords and tokens.

Verify the MCP connection can read the TV and Kodi. Then check for
Kodi Manager in the active profile. Reuse a supported install. Back up
customisations before replacement and ask before any downgrade.
For a fresh install use Kodi’s native installer with the existing Bingie
repository or the following File Manager source
https://glasgowm148.github.io/kodi-manager/

Guide me through enabling Allow LAN access in Kodi Manager’s Dashboard
settings. Connect the active profile privately, verify read-only access
and give me the browser address. Ask before enabling writes. Leave writes
and provider browsing off when finished. If I ask for voice search, check
Manager 0.7.43+ and its identity first. Explain any required permission
and ask before changing it. Prefer the on-device voice permission if
available. Keep existing voice settings unless I request a change.
```

</details>

## Questions

**Can I browse without changing anything?** Kodi Manager starts read-only and listens only on the Kodi device. Enabling LAN access lets a browser on your network connect with the current profile’s token. Editing needs a separate **Enable writes** decision. [Permissions and profiles](docs/faq.md)

**Which devices have been tested?** The preview targets Kodi 19+. On an NVIDIA Shield with Kodi 22 RC1, we installed [0.7.46](https://github.com/glasgowm148/kodi-manager/releases/tag/v0.7.46) in a clean profile and confirmed that local voice search works with LAN access and dashboard edits off. We used a fixed phrase and left the microphone off. See [compatibility](docs/compatibility.md) for the limits of those checks. Android TV, Google TV and Android-based Fire TV use the [same setup](docs/setup.md#android-tv-and-fire-tv). Vega OS is unsupported. [Apple TV](docs/apple-tv.md) is experimental.

**How do updates work?** Repository installs follow Kodi’s auto-update settings and receive preview builds. [Back up a customised installation](docs/recovery.md) before replacing it. For a pinned version, follow the [manual ZIP instructions](docs/setup-agent.md).

<a id="optional-faster-home-screen-rows"></a>

[Optional faster Home rows and how to undo them](docs/widget-cache.md) · [More questions](docs/faq.md)

## For developers

The dependency-free Python 3.9+ library exposes `ManagerClient`, `parse_schema` and
`flatten_settings`. See the [library guide](docs/library.md) for installation and examples, the
[HTTP API](docs/api.md) for endpoints, and [Contributing](CONTRIBUTING.md) for tests and release checks.
Installing the library alone does not install the Kodi service.

### Verify a checkout

From the repository root, create an isolated environment and run the tests and builds below.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'
python -m pytest -q
ruff check .
node --test tests/*.js
python -m build
python scripts/build_addon.py
```

The Python tests use synthetic Kodi data and local HTTP fixtures. The UI tests use Node.js. The wheel and source archive are for Python users. To install the service in Kodi, use `dist/service.kodi.addonadmin-<version>.zip`.

## Practical guides

- [Which Kodi tool fits my task?](https://glasgowm148.github.io/kodi-manager/kodi-manager-vs-kore-yatse-chorus/)
- [Edit add-on settings from a browser](https://glasgowm148.github.io/kodi-manager/edit-kodi-addon-settings-browser/)
- [Back up and restore add-on settings](https://glasgowm148.github.io/kodi-manager/backup-restore-kodi-settings/)

## Documentation

The [documentation index](docs/README.md) covers all guides.

| I want to… | Guide |
| --- | --- |
| Install and sign in | [Setup](docs/setup.md) · [Troubleshooting](docs/troubleshooting.md) |
| Check device or skin support | [Compatibility](docs/compatibility.md) · [Apple TV](docs/apple-tv.md) |
| Configure home-screen rows | [Widget cache](docs/widget-cache.md) |
| Recover or upgrade | [Backups and recovery](docs/recovery.md) |
| Build an integration | [Python library](docs/library.md) · [HTTP API](docs/api.md) · [Private extensions](docs/extensions.md) |

[Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Security](SECURITY.md) · [MIT license](LICENSE).
This community project is independent of the Kodi Foundation, NVIDIA and add-on authors.
You supply your own add-ons and accounts.
