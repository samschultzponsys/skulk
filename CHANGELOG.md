# Changelog

Versions are always `MAJOR.MINOR` with a single-digit minor: `1.0`, `1.1` … `1.9`, then `2.0`.
The newest `## x.y` heading below is the version the app reports and the tag the
GitHub Action publishes the image under — bump it here and nowhere else.

## 2.3 — 2026-12-16

### Changed
- **Skulk is now part of Lanthology**, and this is its last release. A banner at the top says so
  and links to the move: in Lanthology, Settings → Environments → *Import from Skulk* brings your
  pools, devices and history over. See the readme.

## 2.2 — 2026-12-16

### Security
- The sign-in cookie is no longer sent with scripts, styles, fonts and icons. Proxies that cache
  those files (like Nginx Proxy Manager's *Cache Assets*) could otherwise keep one person's cookie
  and hand it to the next visitor. NPM keeps copies apart per cookie, so this is a precaution
  for other caches; any response that does set the cookie now tells caches not to keep it.

## 2.1 — 2026-12-15

### Added
- **Device history** (Settings → Maintenance, *on* by default). Every device keeps
  a timeline: first seen, IP changes, pool moves, locks, reservations, online and
  offline, renames and edits, deletes and restores, and who did it (you, a sync,
  auto-sort or the grace period). Open it under **History** in the device dialog.
  It survives deleting and re-adding a device. Kept for 90 days by default.
- **Activity** (toolbar, or **⋯** on a phone): recent changes across all devices.
  Online and offline changes are hidden unless you ask for them.
- **Prowl mode** (Settings → Prowl, *off* by default). Scans your pools' subnets for
  addresses in use that the controller doesn't know about: static IPs set on the
  device, things behind another router, and so on.
  - Finds are listed at the top of the page with **+ add device** and **ignore**,
    show on the subnet map, and are never suggested as a free IP.
  - Runs every 60 minutes by default, or on demand with **Prowl now**.
  - With `network_mode: host` it also reads MACs (and makers), which catches
    firewalled phones and PCs.
  - If nearly a whole subnet answers, which usually means a firewall answers for it,
    those answers are ignored and the Prowl tab says so.
- **New alert:** Prowl finds an address in use that no known device explains.

## 2.0 — 2026-12-15

### Added
- **Alerts** (Settings → Alerts, *off* by default). Get a push through
  [ntfy](https://ntfy.sh) or a webhook (Home Assistant, n8n, Slack, Discord, …) when:
  - a new device comes online
  - two devices start using the same IP
  - a locked or reserved device has been offline for a while (15 minutes by default)
  - a pool gets nearly full (*off* by default; 90% by default)
  - auto-sync can't reach the controller, and when it's back

  Each thing is sent once, not on every sync, and switching alerts on skips whatever
  was already true. A **Send test** button checks the setup.
- **Pool usage** (Settings → Sync & pools, *on* by default). Pools with an IPv4
  subnet show a fill bar, e.g. *42/254*. Click it for the **subnet map**: every
  address in a grid, colored by in use, seen recently, free or kept free, with
  reserved and duplicate addresses outlined. Tap an address to edit its device, or
  add a device on a free one.
  - **Next free IP**: the map lists the next free addresses, and the device dialog
    has a **Next free** button that fills one in.
  - **Keep free** (pool **edit**): addresses or ranges that are never suggested, such
    as the gateway and the DHCP range. Without a list, the first address of each
    subnet is kept free as the likely gateway.
- **Device makers** (Settings → Appearance, *on* by default). Each device shows its
  maker (Apple, Espressif, Ubiquiti, …) next to the MAC, looked up in the official
  IEEE list built into the image. Nothing is sent anywhere. Randomized phone and
  laptop MACs show as *Private MAC*. The CSV export has a new `vendor` column.

## 1.9 — 2026-11-18

### Changed
- **Spazcat IPAM is now Skulk** (*IP tracking & mapping for your network*). A skulk
  is a group of foxes, which sneak around and keep track of everything.
  - The image moved to `ghcr.io/samschultzponsys/skulk-ipam`, and the container is
    now called `skulk-ipam`. The old `spazcat-ipam` image gets no more updates.
    See *Coming from Spazcat IPAM?* in the readme to switch over. Your `./data`
    folder carries over as is.
  - If you never changed the app name, it now shows **SKULK**. A custom name is
    kept.
  - The update check and Issues panel follow the new repo, `samschultzponsys/skulk`.
  - The session cookie was renamed, so you'll sign in once more after updating.
  - The *Spazcat* gradient preset is now called *Skulk*. Same colors.

## 1.8 — 2026-11-02

### Added
- **Lock reserved devices** (Settings → Sync & pools, *on* by default). A device
  with a reservation on the controller (UniFi fixed IP, a DHCP static lease, …) is
  locked automatically, so auto-sort and the grace-period fallback leave it alone.
  - Devices that are already reserved get locked when you update or switch it on.
  - If the reservation is removed on the controller, the automatic lock lifts again.
    Locks you set yourself are never touched.
  - Unlock a reserved device by hand to opt it out. It stays unlocked as long as
    the reservation stays.

## 1.7 — 2026-10-11

### Added
- **GitHub Issues panel** (◎ Issues in the toolbar, or the ⋯ menu on phones). It
  syncs both ways with the repo's GitHub issues:
  - browse open, closed or all issues, with search and a label filter
  - read each issue and its comments as GitHub renders them
  - **open new issues** with labels, a Markdown preview and an optional "app info"
    block (version, sync platform, browser) for bug reports. Drafts are kept if you
    close the dialog.
  - comment, edit the title, description and labels, close (done or not planned)
    and reopen
  - edit and delete your own comments
- **Two-way sync.** Changes made in the app go to GitHub straight away. Changes made
  on GitHub are pulled every 10 minutes (adjustable) and whenever the panel opens,
  including comments deleted there.
- **Nothing gets lost.** If GitHub can't be reached, or refuses a change, the change
  is kept and marked *not sent*. It's retried on every sync, and you can retry or
  discard it.
- The Issues button shows the number of open issues, plus a dot when something
  changed since you last looked.
- Settings → Maintenance → **GitHub issues**: turn the panel on or off, pick the repo
  (it defaults to the update-source repo), set the sync interval, and run a full
  resync.
- Posts can be signed "Sent from <app name> by <user>". Everything is posted as the
  token's GitHub account, so this shows who actually wrote it. It's on by default.

### Changed
- The GitHub token from 1.6 is reused. For a fine-grained token, add
  *Issues: Read and write* on the repo. A classic token needs `repo`.
- New environment variables: `IPAM_ISSUES_REPO` overrides (and locks) the repo, and
  `IPAM_ISSUES=false` turns the feature off entirely.

## 1.6 — 2026-10-08

### Added
- **Update checks for private images and repos.** Settings → Maintenance has a new
  **Update source** section:
  - the container image to watch
  - the GitHub repo
  - a **GitHub token**, stored server-side and never shown again
  - a **Save & check now** button
- **"What's new" before you update.** When a newer version exists, the update box
  in the changelog popup shows that version's release notes, read from the repo's
  `CHANGELOG.md`.
- **Fine-grained tokens** (`github_pat_…`) work. GitHub's container registry doesn't
  accept them, so the version is read from the repo's changelog instead, which is
  the same place the build takes it from. Give the token *Contents: Read-only* on
  the repo. Classic tokens (`ghp_…`) with `read:packages` read the image tags directly.
- Environment overrides `IPAM_GITHUB_TOKEN`, `IPAM_UPDATE_REPO` and
  `IPAM_UPDATE_IMAGE` lock the matching fields in the UI.

### Security
- The token is only ever sent to `ghcr.io` and `api.github.com`. It's never sent to
  another registry, even if the image setting points elsewhere.

## 1.5 — 2026-09-24

### Added
- **Logo style** (Settings → Appearance), previewed live on the real logo:
  - **Gradient** with 2–3 colors, a direction and 10 presets (Spazcat, Sunset,
    Ocean, Aurora, Fire, Candy, Mint, Neon, Gold, Steel)
  - **Solid** single color
  - **Outline** with a color and width
  - an optional **pattern overlay** on gradient or solid (stripes, diagonal, dots,
    checker, grid) with its own color, strength and scale
  - an optional **glow**

  The login page uses the same style.
- **Icon** for the browser tab and the home screen:
  - **Recolor the stock icon:** gradient or solid background, direction, tile color,
    and a rounded, circle or square shape. **Match logo** copies your logo colors.
  - **Upload your own:** PNG, JPG, WebP, GIF, ICO or SVG, up to 2 MB. Raster images
    are cleaned and re-encoded to PNG, and the home-screen icons are generated from
    it. SVGs are checked for scripts and used for the browser tab only.
- Icon URLs carry a version number, so browsers and reverse-proxy caches (such as
  Nginx Proxy Manager's "Cache Assets") pick up a new icon straight away.

## 1.4 — 2026-09-24

### Added
- **Phone layout.** On screens up to 640px wide:
  - a compact toolbar with a **⋯ menu** for CSV export, theme, text size and sign out
  - device rows that stack (IP, badges and lock, then name, then MAC) so nothing
    runs off the edge
  - pool headers that wrap, with notes on their own line
  - slightly smaller text overall (A−/A+ still adjust it)
- **Tap a device to open it** on phones. Touch screens can't drag and drop, so use
  the dialog's Pool field to move a device.
- **Delete button** in the device dialog.
- **× close button** on every dialog (changelog, settings, pool, device). It stays in
  the corner while you scroll.
- **Add to Home Screen:** a web app manifest and proper icons, so the app opens full
  screen like a native app, using your app name.

### Changed
- On phones, dialogs open as sheets from the bottom and use one column. The
  settings tabs scroll sideways, and the security table stacks.
- Form fields use 16px text on phones, so iPhones no longer zoom in when you tap one.
- Pages and API responses are sent with no-cache headers, so a browser or proxy
  can't keep showing an old version after you update.

## 1.3 — 2026-09-24

### Added
- **Sign-in is configured in the app.** Settings → Security now lets you:
  - pick the methods for LAN and WAN
  - add and remove users and change passwords
  - create and revoke access tokens (each shown once, with a ready-made link)
  - set up SSO (OIDC), including a **Test provider** button, the redirect URI to copy,
    the button text and auto sign-in
  - set networks, trusted proxies and session length
- **Secure by default.** New installs require sign-in on LAN and WAN as user
  `admin`, with a random password printed in a box in the container log
  (`docker logs spazcat-ipam`). The box reappears on every start until you change
  the password, and a banner in the app reminds you too.
- **Environment variables override the UI.** Every `IPAM_AUTH_*` / `IPAM_OIDC_*`
  variable still works; a field it sets shows as locked in the UI. Use them to
  recover from a broken config, or set `IPAM_AUTH_RESET=true` once to restore the
  defaults with a new admin password.
- **HTTP Basic auth** with a password user, for scripts.
- **40 preset pool colors** (was 11), plus a hex color field.

### Changed
- **Upgrading from 1.2 without `IPAM_AUTH_*` variables turns sign-in on.** Get the
  admin password from `docker logs spazcat-ipam`, then change it, or allow
  "No sign-in" on your LAN in Settings → Security.
- Only someone signed in with a password or SSO can change security settings. On a
  network with no sign-in, the Security tab has a "Sign in to edit" link. Saves that
  would lock you out are refused or need confirming.
- Access tokens are stored hashed.

## 1.2 — 2026-09-24

### Added
- **Pool settings.** Each pool's edit dialog now styles its header with a live
  preview. You can set:
  - the font (any installed font, or the global header font), size, bold, italic,
    UPPERCASE and letter spacing
  - the name color and the header tint
  - whether the color dot, subnets, notes and device count show
- **Hide when empty**, per pool. An empty hidden pool comes back while you drag a
  device, so it still works as a drop target. It also shows whenever it has devices.
  That includes Unallocated, which reappears the moment anything lands in it.
  A "N empty pools hidden — show" link lets you reach hidden pools to edit them.
- **Collapse caret** on every pool header. It's remembered per browser, and
  collapsed pools still accept drops.
- **Sign-in methods for reverse proxies (Nginx Proxy Manager, Traefik, Caddy…).**
  - Choose `none`, `local` (username/password), `oidc` (SSO) or `token` (access
    link / API bearer token), separately for **LAN** and **WAN** connections.
  - Methods can be combined, and any one enabled method is enough to sign in.
    `none` can't be combined with others.
  - The real client IP is read from `X-Forwarded-For`, but only from trusted
    proxies, so a WAN client can't pretend to be on your LAN.
- **OIDC**
  - Works with Authentik, Authelia, Keycloak, Pocket ID, Google and others.
  - Uses PKCE and can be limited to specific users or groups.
  - Optional **auto sign-in** that sends visitors straight to your identity provider.
  - The login page button text is customizable.
- **Access links:** `https://ipam.example.com/?token=…` signs a browser in and
  removes the token from the address bar. `Authorization: Bearer …` works for scripts.
- **Settings → Security** (read-only) shows the IP and zone the app sees for you,
  whether you came through a proxy, and the active sign-in rules. It warns about
  risky setups.
- Failed password and token attempts are rate limited (10 per 15 minutes per client).
- `/healthz` endpoint and a Docker health check.

### Changed
- Sign-in is configured with environment variables (`IPAM_AUTH_LAN`,
  `IPAM_AUTH_WAN`, …), so nobody using the app can switch it off.
  `IPAM_AUTH_ENABLED=true` still works and means `local` on both LAN and WAN.
- The app now runs on the Waitress production web server instead of Flask's
  development server. The port is unchanged (20080).
- The session cookie was renamed (`spazcat_ipam_session`), so you'll sign in once
  after upgrading.
- The database uses SQLite WAL mode, so syncs and page loads don't block each other.
- The manual / build-it-yourself deploy option was removed. Deploy with the
  published container image only.

## 1.1 — 2026-09-23

### Added
- **More sync platforms.** A dropdown in Settings → Platform chooses the source: UniFi,
  TP-Link Omada (Open API), Alta Labs Route10 (SSH, experimental), OpenWrt (SSH),
  MikroTik RouterOS 7, OPNsense, Pi-hole v6, AdGuard Home, Technitium DNS, or
  None (manual only).
- **Auto-sync in minutes, hours or days.**
- **Automatic pool sorting.** New devices land directly in the pool whose subnet
  contains their IP (most specific subnet wins). Optionally re-sort every device on
  every sync, manual or timed. Locked devices never move.
- **"Sort into pools now" button** (Settings → Sync & pools) for devices that existed
  before a pool was defined. Creating or editing a pool can also pull in its matching
  devices straight away.
- **Custom fonts.** Commit `.otf` / `.ttf` / `.woff` / `.woff2` files to `app/static/fonts/`
  to bake them into the image, or drop them into `data/fonts/` without a rebuild. Pick
  separate fonts for the logo, the headers and the body text in Settings → Appearance.
- **Custom app name** for the wordmark in the top left, the browser tab and the login page.
- **Version tag and changelog.** Click the version in the bottom-left corner to read this
  changelog. It opens by itself the first time you visit and again after an update.
  A pulsing dot appears when a newer image tag is published.
- **Optional pruning** of offline clients not seen for N days (off by default).
- **Automatic database backup** to `data/backups/` before the app upgrades to a new
  version. The newest 10 are kept.

### Fixed
- **Phantom duplicate IPs.** Only live claims now count as duplicates: devices that are
  online, reserved, locked or added manually. An offline client that merely *used* to
  hold an address gets a muted `STALE` tag instead of setting off the banner.
- UniFi clients with a fixed IP that was later switched off were still treated as
  reserved on their old address.
- A reservation removed on the controller never cleared in the IPAM.
- Every client the controller remembered was stamped "seen now" on each sync. This
  hid how old it was and stopped the grace-period fallback from ever running.
- MAC addresses are stored in one format (`aa:bb:cc:dd:ee:ff`), so `AA-BB-…` from another
  controller can't create a second row for the same device.
- Editing a device's MAC in the edit dialog now saves.

### Changed
- Offline, non-reserved devices past the grace period now actually fall back to
  Unallocated as documented. Expect a batch of old history to move there on the first
  sync after upgrading. Lock anything you want kept in place.

## 1.0 — 2026-07-01

- Initial release: UniFi sync (API key), color-coded pools, drag-and-drop, lock,
  grace-period fallback, duplicate-IP banner, exclusions, search, CSV export,
  light/dark theme, optional login.
