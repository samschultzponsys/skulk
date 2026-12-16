# ⚠️ Skulk is now Lanthology

> [!IMPORTANT]
> **This repository is archived. Skulk gets no more updates.**
> Skulk's IP address manager is now part of **[Lanthology](https://github.com/samschultzponsys/lanthology)**,
> which has everything Skulk does (pools, the subnet map, free-IP finder, duplicate IPs, device history,
> Prowl, ntfy alerts, every controller) plus switch ports, SNMP monitoring and per-person access.
> Its **Simple mode** keeps it as light as Skulk: just IPAM and switch ports, with no sign-in on your LAN.

## Moving to Lanthology (about 5 minutes)

1. **Start Lanthology** next to Skulk, using its
   [`compose.yaml`](https://github.com/samschultzponsys/lanthology/blob/main/compose.yaml)
   (image `ghcr.io/samschultzponsys/lanthology`, port **20090**). For a Skulk-like setup, uncomment
   `LANTHOLOGY_MODE: "simple"` and `LANTHOLOGY_LAN_OPEN: "true"` before the first start.
2. **Open** `http://<host>:20090`. With `LANTHOLOGY_LAN_OPEN` you're straight in from your LAN;
   otherwise sign in as `admin` with the password from `docker logs lanthology 2>&1 | grep -A6 "ADMIN SIGN-IN"`.
3. **Stop Skulk** (`docker compose stop` in its folder) so its database is complete.
4. In Lanthology: **Settings → Environments → Import from Skulk**, and pick `data/ipam.db` from
   Skulk's folder (or a copy from `data/backups`). Choose *A new environment*, or the UniFi console
   you already added there. Pools, devices, notes, locks, deleted devices, history, Prowl finds,
   sync options and your controller's settings come over.
5. **Prowl** needs host networking for MAC addresses, as before: see the end of Lanthology's
   `compose.yaml`.
6. When everything's there, remove Skulk: `docker compose down` and delete its folder.

Not carried over: Skulk's sign-in users, branding and GitHub Issues panel. Set those up in
Lanthology (Settings → Sign-in, Branding, and the Feedback board with GitHub sync).
Full guide: [Moving from Skulk](https://github.com/samschultzponsys/lanthology#moving-from-skulk).

---

*The rest of this page describes Skulk as it was.*

# Skulk

*IP tracking & mapping for your network.*

A lightweight, self-hosted IP Address Management tool. Your controller or router
(UniFi, TP-Link Omada, Alta Labs, OpenWrt, MikroTik, OPNsense, Pi-hole, AdGuard Home,
Technitium) stays the DHCP source of truth. This is the planning and visualization
layer on top of it: color-coded pools, automatic sorting by subnet, drag-and-drop
device assignment, duplicate-IP detection, a subnet map with a free-IP finder,
device makers from MAC addresses, alerts through ntfy or webhooks, a history of
every device, an optional network scan (Prowl mode) for devices the controller
doesn't know, a two-way GitHub Issues panel, and CSV export so you're never locked
to one DHCP server.

Stack: Flask + SQLite + React (via CDN, no build step). Single container.

## Screenshots!
<img width="1094" height="834" alt="scipam1" src="https://github.com/user-attachments/assets/afbe6034-0c26-48e2-9d88-d5e6e419cc2a" />
<img width="1087" height="481" alt="scipam4" src="https://github.com/user-attachments/assets/f9a97237-8e1f-4a07-b4f1-efd6be8bd162" />
<img width="376" height="529" alt="scipam3" src="https://github.com/user-attachments/assets/9581fdc7-e55b-4643-9f97-725bed13f52f" />
<img width="1134" height="700" alt="scipam2" src="https://github.com/user-attachments/assets/38ac2601-b03d-4bfb-8149-d2aaf49eb4a9" />

# CSV Export Data
<img width="998" height="126" alt="scipam5" src="https://github.com/user-attachments/assets/ecc9d988-1d13-4ee2-953f-5f08222e1dda" />

## Data & privacy

**Everything lives in `data/`** next to the compose file, mounted at `/data`:

- `ipam.db` (SQLite): devices, pools, exclusions, settings, platform credentials,
  Security settings (users, tokens, SSO), the GitHub token, a local copy of the
  repo's GitHub issues (plus any changes not sent yet) and the session secret
- `backups/`: automatic pre-upgrade copies of the DB
- `branding/`: an uploaded icon
- `fonts/`: drop-in fonts (optional)

**Your data carries over between containers.** `data/` is a volume, so pulling a
new image and recreating the container reuses it. Schema changes are additive
only: new tables, new columns, new settings. Before the app starts a new version
against an existing DB, it writes a consistent copy to `data/backups/`
(`ipam-v<old>-<timestamp>.db`) and keeps the newest 10. To roll back, stop the
container, copy a backup over `data/ipam.db`, and run the older image tag.

**The app only contacts:**
- the controller or router you configure, during sync;
- `ghcr.io` and `api.github.com`, every 6 hours, for the update check (the image's
  tag list and the repo's `CHANGELOG.md`). You can turn this off in Settings →
  Maintenance, or hard-disable it with `IPAM_UPDATE_CHECK=false`;
- `api.github.com` for the Issues panel, if it's on: every 10 minutes by default,
  when the panel opens, and when you post something. Hard-disable it with
  `IPAM_ISSUES=false`;
- your OIDC provider, if you use SSO sign-in;
- your ntfy server or webhook URL, if alerts are on. Alerts carry device names, IPs,
  MACs and makers;
- the addresses in your pools' subnets, if Prowl mode is on (a TCP knock on a few
  ports of each address; nothing leaves your network).

Device makers are looked up in a list built into the image, so MACs never leave
the box for that. There is no telemetry and no analytics. The browser loads React and Babel from
unpkg. Credentials are stored server-side and never sent to the browser: secret
fields always load blank.

Sign-in passwords are stored as scrypt hashes, and access tokens as SHA-256 hashes.
Secrets the app has to *use*, such as controller API keys, the SSO client secret,
the GitHub token and the session secret, are stored in the DB as-is, protected by
filesystem permissions. That's standard for self-hosted tools, and the DB never
leaves your box. Keep `data/` off any shared or synced location.

## Repo layout

```
.
├── CHANGELOG.md            # release notes + THE version number (newest "## x.y")
├── Dockerfile              # image recipe, built by the Action (not locally)
├── compose.yaml            # deploy: runs the prebuilt GHCR image
├── .github/
│   ├── workflows/          # Action: build + push to GHCR (:x.y), then GitHub Releases
│   └── scripts/            # release-notes.sh, publish-releases.sh
├── .gitignore              # excludes data/, *.db
└── app/
    ├── app.py              # Flask app: API, sync, pools, fonts, version + update check
    ├── addresses.py        # pool usage, subnet map, free-IP finder
    ├── alerts.py           # ntfy / webhook alerts after each sync
    ├── auth.py             # sign-in: LAN/WAN zones, local, OIDC, tokens
    ├── branding.py         # logo style, icon rendering + uploads
    ├── issues.py           # GitHub Issues: two-way sync, outbox, Issues panel API
    ├── history.py          # device timeline + activity feed
    ├── platforms.py        # one class per sync platform
    ├── prowl.py            # Prowl mode: optional subnet sweep
    ├── vendors.py          # device maker from the MAC (built-in IEEE list)
    ├── requirements.txt
    └── static/             # index.html, login.html, brand.js, favicon.svg
        └── fonts/          # ← upload font files here (baked into the image)
```
GitHub is the single source of truth: every push to `main` builds and publishes
the image, and that image is the only supported way to run the app.

## Deploy

Skulk ships as a prebuilt container image
(`ghcr.io/samschultzponsys/skulk-ipam`, amd64 + arm64). Grab
[`compose.yaml`](compose.yaml), put it in a folder on the host, and:

```bash
docker compose up -d          # serves on port 20080
```

To update: `docker compose pull && docker compose up -d`. Your `data/` folder is
reused and backed up automatically. You can pin a version tag (e.g. `:1.7`) instead
of `:latest`. To carry over an existing instance, copy its `ipam.db` into `./data/`
before first start.

**Coming from Spazcat IPAM?** The app was renamed to Skulk in 1.9 and the image
moved to `ghcr.io/samschultzponsys/skulk-ipam`. The old `spazcat-ipam` image gets
no more updates. To switch, run `docker compose down`, then replace your
`compose.yaml` with the new one (or change the service, `image:` and
`container_name:` to `skulk-ipam`) and run `docker compose up -d`. Keep the same
`./data` folder: your devices, pools and settings carry over. You'll sign in once
more because the session cookie was renamed.

The container has a health check (`/healthz`) and runs on the Waitress production
web server. There's no local-build or bare-metal path. Changes go through GitHub,
and the Action builds the image.

## Sync platforms

Pick one in **⚙ → Platform**, fill in its fields, **Test connection**, then **Save**
and **Sync**. Only one platform is active at a time. After a switch, devices from the
old platform go offline and age out normally. Nothing is deleted.

| Platform | How it connects | What you need |
|---|---|---|
| **UniFi** | UniFi OS API key (`X-API-KEY`) | Network app → Settings → Integrations → Create API Key. Host e.g. `https://10.0.1.1`, site usually `default`. |
| **TP-Link Omada** | Omada Open API, client-credentials | Controller → Settings → Platform Integration → Open API → Add New App, mode **Client**, a role with site view access. Host e.g. `https://10.0.1.2:8043`, the site *name* (e.g. `Default`). The Omada ID is auto-detected. |
| **Alta Labs Route10** *(experimental)* | SSH (read-only) | Alta has no public API yet. The Route10 runs OpenWrt, so this reads its DHCP leases, static leases and neighbor table over SSH. Enable SSH on the Route10 and use a password or a pasted private key. |
| **OpenWrt** | SSH (read-only) | Same as above, for any OpenWrt router using dnsmasq. |
| **MikroTik RouterOS 7** | REST API (`/rest/ip/dhcp-server/lease`) | `www-ssl` service enabled and a user (a read-only group is enough). |
| **OPNsense** | REST API, key + secret | System → Access → Users → API keys. Supports ISC DHCPv4, Kea, and dnsmasq leases. |
| **Pi-hole v6** | REST API | Only if Pi-hole is your DHCP server. An app password is recommended. |
| **AdGuard Home** | REST API, basic auth | Uses AdGuard's DHCP leases and static leases when it's your DHCP server. Persistent clients (Settings → Client settings) that list both a MAC and an IP are imported too, with their names, so a DNS-only AdGuard still adds the devices you've named there. Clients identified only by IP are skipped because devices are tracked by MAC. |
| **Technitium DNS** | REST API, token or user/password | Reads leases from Technitium's DHCP server. Reserved leases show as RES. An API token is recommended (Administration → Sessions → Create Token). |
| **None** | — | Manual-only IPAM; the Sync button is hidden. |

"Verify TLS" is off by default for self-signed controller certs. Secret fields show
**✓ saved**. Leave a saved secret blank to keep it, or click *clear* to remove it.

Adding another platform is one class in `app/platforms.py`: declare its fields and
return `{mac: {ip, name, hostname, online, is_reserved, last_seen}}` from
`get_clients()`.

## Pools & automatic sorting

- A pool's **subnets** are CIDRs (`10.0.20.0/24`), comma-separated for several.
- **Put new devices into their matching pool** (Settings → Sync & pools, *on* by
  default): a new device goes straight to the pool whose subnet contains its IP.
  The most specific subnet wins, so a `/28` carved out of a `/24` claims its own
  devices. With no match, the device lands in Unallocated. Quick-add follows the
  same rule.
- **Re-sort every device on every sync** (*off* by default): each sync, manual or
  timed, moves every unlocked device into its matching pool. This overrides
  drag-and-drop, so **lock** (🔒) a device to keep it where you put it.
- **Lock reserved devices** (*on* by default): a device with a reservation on the
  controller (UniFi fixed IP, a DHCP static lease, …) is locked automatically when
  it's first seen as reserved. Removing the reservation lifts that automatic lock;
  locks you set yourself are never touched. Unlock a reserved device by hand to opt
  it out; it stays unlocked while the reservation stays.
- **Sort all devices into matching pools now**: a one-off button for devices that
  existed before a pool was defined, or before you turned the setting on.
- Creating or editing a pool has a checkbox, on by default, to pull in its matching
  devices right away.
- Sorting never moves locked devices, devices with no matching pool, or stale
  devices (offline past the grace period and not reserved). Stale devices stay in
  Unallocated, so the grace-period fallback and auto-sort don't fight.

## Pool settings

Each pool's **edit** dialog has a live preview of its header, plus:

- **Color**: 40 presets across bright, deep and pastel shades, a color wheel, or
  type any hex value.
- **Keep free** (shown while pool usage is on): addresses the free-IP finder never
  suggests, such as the gateway and the DHCP range. Single addresses or ranges:
  `10.0.20.1, 10.0.20.100-199`. Left empty, the first address of each subnet is
  kept free as the likely gateway.

- **Hide this pool while it has no devices.** A hidden pool shows again as soon as
  anything is in it. That includes Unallocated, which reappears the moment a device
  lands there. It also shows while you drag a device, so it still works as a drop
  target. A "N empty pools hidden — show" link under the search bar reveals hidden
  pools so you can edit them.
- **Header style:**
  - font (any installed font, or the global header font from Appearance)
  - size, bold, italic, UPPERCASE and letter spacing
  - name color and header tint strength
  - whether the color dot, subnets, notes and device count show

  *Reset style* returns the header to the defaults.
- The **▼ caret** on each header collapses the pool. This is remembered per
  browser, and a collapsed pool still accepts dropped devices.

## On your phone

The layout adapts on screens up to 640px wide:

- **Toolbar:** Sync, + Pool and ⚙ stay visible. Activity, Issues, CSV export, theme,
  text size and sign out are in the **⋯** menu.
- **Device rows** stack as IP with badges and lock, then name, then MAC and maker.
- **Tap a device** to open it. Touch screens can't drag and drop, so change the
  **Pool** field to move a device. **Delete** is in the same dialog.
- **Dialogs** open as sheets from the bottom, and each has an **×** in the corner.
- **Add to Home Screen** (Safari: Share → Add to Home Screen; Chrome: ⋮ → Add to
  Home screen) opens the app full screen with its own icon and your app name.

## Duplicate IPs & stale data

Controllers remember every client they have ever seen, along with the *last* IP it
had. An old phone MAC (private-address rotation), a retired device, or a reservation
you switched off can all "have" an address that something else holds today.

- The **duplicate banner** counts only live claims: devices that are online,
  reserved, locked or added manually. Two of those on one IP is a real conflict.
- An offline, non-reserved device whose IP is held (or more recently held) by
  someone else gets a muted **STALE** tag instead. It's history, not a conflict.
- UniFi reservations follow the "Use fixed IP" toggle. A disabled reservation no
  longer pins its old address, and a reservation removed on the controller clears
  here on the next sync.
- A device's *last seen* is the controller's own timestamp. The sync time is no
  longer used, so old history ages out.
- **Forget offline clients not seen for N days** (off by default) keeps old history
  out entirely. It never removes locked, reserved or manual devices, or devices with
  notes. A pruned device comes back if it reconnects.
- MACs are stored in one format (`aa:bb:cc:dd:ee:ff`), whatever the controller sends.

## Pool usage, subnet map & free IPs

Settings → Sync & pools → **Show pool usage** (*on* by default). Turn it off to hide
all of this.

- Each pool with an IPv4 subnet (a `/16` or smaller) shows a **fill bar** in its
  header, e.g. *42/254*: addresses in use out of the usable ones. It turns orange at
  75% and red at 90%.
- **Click the bar** for the **subnet map**: one square per address, a `/24` at a
  time (bigger subnets get a picker).
  - **in use**: online, reserved, locked or added by hand
  - **seen recently**: an offline device had it within the grace period, so it may
    come back. It's never suggested as free.
  - **kept free**: on the pool's *Keep free* list
  - **free**: anything else, including addresses last used longer ago than the
    grace period
  - reserved addresses get an orange outline, duplicates a red one

  Tap an address to see who has it, edit that device, copy the address, or add a
  device on it.
- **Next free IP**: the map lists the next five free addresses. When adding or
  editing a device, **Next free** fills in the first free address of the device's
  pool.

The app only knows about devices it has seen. A static IP set by hand on a device
that never talks to your controller won't show as in use, so add those as manual
devices.

## Device makers

Settings → Appearance → **Show the device maker** (*on* by default). Each device
shows its maker next to the MAC: *Apple*, *Espressif*, *Ubiquiti*, *Raspberry Pi
Foundation*… It's read from the MAC's first half using the official IEEE list built
into the image (through the `netaddr` package), so nothing is looked up online.

Phones and laptops often use a **private (randomized) MAC** per network. Those show
as *Private MAC*: the real maker is hidden on purpose. The maker is also in the
device dialog, in alerts and in the CSV export (`vendor` column).

## Alerts

Settings → **Alerts** (*off* by default). Alerts are checked after every sync, so
they're as quick as your auto-sync interval.

**Alert me when:**
- **A new device comes online**: one the app has never seen. Old history that the
  controller remembers doesn't count, and neither does the very first sync.
- **Two devices start using the same IP**: the same live claims as the duplicate
  banner.
- **A locked or reserved device goes offline** and stays offline for a while (15
  minutes by default, so phones dozing off Wi-Fi don't trigger it).
- **A pool gets nearly full**: over a percentage you pick (90% by default). Needs
  pool usage on. *Off* by default.
- **Auto-sync can't reach the controller**, and again when it recovers.
- **Prowl finds an unknown address**: something answers on an address no known
  device explains. Needs Prowl mode.

Each thing is sent **once**: a duplicate or an offline device isn't repeated on every
sync, and fires again only after it has cleared. When you switch alerts on, whatever
is already true is skipped, so you aren't flooded.

**Send with:**
- **ntfy**: the topic URL, e.g. `https://ntfy.sh/my-network-alerts`, or your own
  ntfy server. Subscribe to the topic in the ntfy app. Anyone who knows a public
  ntfy.sh topic can read it, so pick a hard-to-guess name or use an access token.
- **Webhook**: a JSON `POST` with `event`, `title`, `message` and `items` (one line
  per device). It also sends `text` and `content`, so **Slack** and **Discord**
  incoming webhooks show it as is. For **Home Assistant**, make an automation with a
  *Webhook* trigger and use `{{ trigger.json.title }}` and
  `{{ trigger.json.message }}` in a notify action.

The optional **token** is sent as `Authorization: Bearer <token>` to that URL only.
Like other secrets it's write-only: it never comes back to the browser. **Send
test** checks the setup with what's in the form. If a send fails during a sync, the
reason is in the container log; the sync itself carries on.

## Device history & activity

Settings → Maintenance → **Keep a history of every device** (*on* by default).

- **History** in each device's dialog is its timeline, newest first:
  - first seen, and the IP and pool it showed up with
  - IP changes and pool moves, with where from and where to
  - locked / unlocked, reservation added / removed
  - came online / went offline
  - renamed, other edits (MAC, hostname, notes), deleted, restored, forgotten

  Each line says **who**: your user name (or *web* without sign-in), *sync*,
  *auto-sort* or *grace period*. History follows the MAC, so a device you delete and
  get back keeps its past.
- **◷ Activity** in the toolbar (in **⋯** on a phone) is the same across all devices.
  Online / offline changes are hidden by default since they're the noisy ones. Tap
  a device name to open it.
- **Keep history for** N days (90 by default, 0 = forever). Older entries are
  removed hourly. Turning history off stops recording; what's there stays until it
  ages out.

## Prowl mode

Settings → **Prowl** (*off* by default). Your controller only knows devices that
talk to it. Prowl mode looks for the rest: static IPs set on the device itself,
things behind another router, anything that never asks your DHCP server.

- **How it looks:** it knocks on a few common ports (80, 443, 22, 53, 445, 8080, 554
  and 62078 by default) on every address in each pool's IPv4 subnet. Any answer,
  even "refused", means something is there. It needs no special permissions.
- **What it scans:** pool subnets of a `/22` or smaller, up to 4096 addresses per run.
  Bigger subnets are skipped and listed in the Prowl tab.
- **When:** every 60 minutes by default (0 = only when you press **Prowl now**). A
  `/24` usually takes a few seconds.
- **What you get:** addresses in use that no known device explains are listed at the
  top of the page. **+ add device** opens a new device with the IP (and MAC, if
  known) filled in. **ignore** hides it from the list, but the address still counts
  as in use. On the subnet map these show with a dashed outline, and **Next free**
  never suggests them. Finds older than the grace period stop counting.
- **Host networking gives better results.** In `compose.yaml`, add
  `network_mode: host` to the service and remove the `ports:` section (the app still
  listens on port 20080). The app then also reads the kernel's ARP table, so it gets
  each device's MAC and maker, and it catches phones and PCs whose firewall ignores
  every port.
- **Firewalls that answer for everything:** a firewall that *rejects* traffic to
  another VLAN, or a transparent proxy, answers for every address. When 90% or more
  of a subnet answers and ARP doesn't confirm it, Prowl ignores those answers and
  says so in the Prowl tab.

## Auto-sync

Settings → Sync & pools → **Auto-sync every N minutes / hours / days** (0 = manual
only). The timer runs server-side, so it keeps running with no browser open. If
the controller can't be reached, the app waits one full interval before retrying.

## Appearance: fonts & app name

- **App name**: the top-left wordmark, browser tab title and login page
  (Settings → Appearance).
- **Fonts**: pick separate fonts for the **logo**, the **headers** (pool names,
  dialog titles), and the **text** (device rows and everything else). Changes
  preview live.
- **Adding fonts**: upload `.otf` / `.ttf` / `.woff` / `.woff2` files to
  [`app/static/fonts/`](app/static/fonts/) in GitHub (*Add file → Upload files*).
  The Action bakes them into the image. For a quick test without a rebuild, drop
  files into `data/fonts/` on the host and reload. There's no HTML to edit: the
  server generates the `@font-face` rules. See
  [`app/static/fonts/readme.md`](app/static/fonts/readme.md).
- If a file with `ethnocentric` in its name is present, the logo defaults to it
  (the original wordmark).
- Theme (☀/🌙) and text size (A−/A+) are in the toolbar. All appearance settings are
  stored per instance, so every browser sees the same settings.

## Logo & icon

**Settings → Appearance** has two branding sections. Changes preview live, and
**Save** keeps them.

- **Logo style** for the top-left wordmark and the login page. Pick a **gradient**
  (2–3 colors, a direction, or one of the presets), a **solid** color or an
  **outline**. Gradient and solid fills can also take a pattern overlay (stripes,
  diagonal, dots, checker or grid) with its own color, strength and scale. There's
  also an optional glow.
- **Icon** for the browser tab, bookmarks and home screen. Recolor the stock grid
  icon: gradient or solid background, tile color, and a rounded, circle or square
  shape. **Match logo** copies your logo colors. Or **upload your own**.
- **Uploads:** PNG, JPG, WebP, GIF, ICO or SVG, up to 2 MB. Raster images are
  re-encoded to PNG, and the home-screen icons (180/192/512 px and Android's
  maskable) are generated from them. SVG uploads are used for the browser tab
  only, and are rejected if they contain scripts, links or embedded content.
  Uploads are stored in `data/branding/`.

Icon URLs include a version (`/icon/favicon?v=3`) that changes with every edit, so
a reverse-proxy cache can't keep serving the old icon.

## Versions, changelog & updates

- Versions are always **`MAJOR.MINOR` with a single-digit minor**: `1.0`, `1.1` …
  `1.9`, then `2.0`.
- **[`CHANGELOG.md`](CHANGELOG.md) is the single source of truth.** Its newest
  `## x.y` heading is the version the app reports and the tag the Action publishes
  (`:latest`, `:x.y`, `:sha-…`). The build fails if the heading isn't `x.y`.
- In the app, the version shows in the **bottom-left corner**. Click it to open the
  changelog. The changelog also opens by itself the first time someone visits and
  again after an update (tracked per browser).
- **Update dot**: every 6 hours the server checks for a newer `x.y`. It reads the
  image's tags on GHCR and the repo's `CHANGELOG.md` through the GitHub API. When
  a newer version exists, a pulsing dot appears next to the version. The changelog
  popup then shows that version's notes and the pull command. The image, repo and
  an optional token are set in Settings → Maintenance → *Update source*, so forks
  can point it at their own image.

**Private image or repo:** in Settings → Maintenance → *Update source*, set the
image (`ghcr.io/owner/name`), the GitHub repo (`owner/name`) and a GitHub token, then
click **Save & check now**.
- **Fine-grained token** (`github_pat_…`): grant *Contents: Read-only* on the repo.
  GitHub's container registry doesn't accept fine-grained tokens, so the version and
  release notes are read from the repo's `CHANGELOG.md`, which is the same source the
  build tags the image from.
- **Classic token** (`ghp_…`): `read:packages` to read the image tags, plus `repo` if
  the repo is private.

The token is stored server-side and never sent back to the browser. It's only ever
sent to `ghcr.io` and `api.github.com`. `IPAM_GITHUB_TOKEN`, `IPAM_UPDATE_REPO` and
`IPAM_UPDATE_IMAGE` override (and lock) these fields. When an update exists, the
changelog popup shows the new version's notes before you pull.

**Cutting a release:** add a new `## x.y — YYYY-MM-DD` section at the top of
`CHANGELOG.md` with the notes, and push to `main`. The build publishes the
`:x.y` image and then a **GitHub Release** `vx.y`, tagged on that commit, with that
section as its notes (see the repo's *Releases* page). Older versions without a
release are backfilled the same way, so the Releases page always matches the
changelog.

If a changelog section is edited later, the next build updates that release's notes
to match.

GitHub won't let the build's own token tag a commit that has an older copy of the
workflow file, so releases for versions shipped before the current workflow (v1.0–v1.5)
can't be created with it. The build logs a warning and carries on. To create them, add
a repository secret `RELEASE_TOKEN` (Settings → Secrets and variables → Actions)
holding a token with workflow permission, then run the **build-image** workflow
manually (Actions → build-image → Run workflow). Those tags are dated to their
original commits. GitHub always shows a release's publish date as the day it was
created, so each release's title and notes carry its original date.
- classic token: `repo` and `workflow`
- fine-grained token: *Contents* and *Workflows*, both read & write

## GitHub issues

**◎ Issues** in the toolbar (the ⋯ menu on phones) opens the repo's GitHub issues
inside the app. The number on the button is the open-issue count, and a dot
appears when something has changed since you last looked.

- **Browse:** Open / Closed / All, search by title, `#number` or author, and filter
  by label. Issues and comments show as GitHub renders them, with links opening in
  a new tab.
- **Open an issue:** **+ New issue**, then a title, a description with a Markdown
  **Preview**, and labels. Tick *Add app info* to append the version, sync platform
  and browser, which helps with bug reports. The draft is kept if you close the
  dialog.
- **Work on an issue:** comment, close it as done or *not planned*, reopen it, edit
  the title, description or labels, and edit or delete your own comments.

**How the sync works.** The app keeps a copy of the issues in `ipam.db`, so the
panel opens instantly and still works when GitHub is down.
- Anything you do in the app is sent to GitHub right away.
- Changes on GitHub are pulled every 10 minutes (Settings → Maintenance → *GitHub
  issues*; 0 = only when the panel opens) and whenever you open the panel.
- Comments deleted on GitHub are caught too. **Full resync** rebuilds the local copy
  from scratch, which also drops issues that were deleted or moved.

If GitHub can't be reached, or refuses a change, the change is kept and marked
**⏳ not sent**. A box at the top of the panel shows the reason. Waiting changes are
sent in order on every sync, and each one has **Retry** and **Discard**.

**Setup.** The panel uses the GitHub token from *Update source* (see above). If
update checks are hard-disabled, the token field appears in the Issues section
instead. The repo defaults to the update-source repo, and you can point it at a
different one.
- **Fine-grained token:** add *Issues: Read and write* on the repo, alongside
  *Contents: Read-only* for update checks.
- **Classic token:** needs `repo`.

Without a token, a public repo can be read but nothing can be sent. A missing
permission is named in the error, for example "give it Issues: Read and write on
the repo".

Everything is posted as the token's GitHub account. With *Sign issues and comments*
on (the default), each post ends with a small "Sent from <app name> by <user>" line,
so it's clear who wrote it. Anyone who can sign in to the app can post through the
token, so give the token access only to the repo you want.

## Authentication

### First start

Sign-in is **on by default**. The first time the container starts, it creates the
user `admin` with a random password and prints it in a box in the log (use your
container's name):

```bash
docker logs skulk-ipam 2>&1 | grep -A6 "ADMIN SIGN-IN"
```
```
  ╔══════════════════════════════════════════════════════╗
  ║               SKULK  -  ADMIN SIGN-IN                ║
  ╠══════════════════════════════════════════════════════╣
  ║     username :  admin                                ║
  ║     password :  Nx7e-zfgu-Dejp-P9Fk                  ║
  ...
```

Sign in, then change the password in **Settings → Security**. A banner in the app
reminds you. Until you change it, the box is printed on every start, so you can
still find it after the container is recreated.

### Settings → Security

Everything is configured in the app:

- **Who needs to sign in**, separately for **LAN** (client IP inside your LAN
  networks; default: the private ranges) and **WAN** (everything else). Tick any
  combination of *Username + password*, *SSO (OIDC)* and *Access link / token*, and
  **any one** of them signs you in. *No sign-in* can't be combined with others.
- **Users.** Add users, change passwords, delete users. Scripts can use HTTP Basic
  auth with these users.
- **Access tokens.** Create one with a label and you get a ready-made link
  (`https://ipam.example.com/?token=…`) plus the header form
  (`Authorization: Bearer …`). The token is shown **once** and stored hashed.
  Opening the link signs the browser in and removes the token from the address bar.
  Revoke a token any time.
- **SSO (OIDC).** Issuer, client ID and secret, login button text, optional
  auto sign-in, and allowed users or groups. **Test provider** checks the discovery
  document, and the tab shows the redirect URI to register at your provider.
- **Networks & reverse proxy.** LAN networks, trusted proxies, public URL, session
  length and HTTPS-only cookie.
- The top of the tab shows the IP and zone the app sees for you, with warnings for
  risky setups.

Safety rails:
- **Only someone signed in with a password or SSO can change these settings**, not
  a visitor on a *No sign-in* network and not a token session. On an open LAN, the
  tab has a **Sign in to edit** link.
- A save that would lock *you* out, such as dropping the method you're signed in
  with on the network you're on, needs an explicit confirmation. A method that isn't
  set up yet (for example SSO with no issuer) can't be enabled.
- You can't delete your own user, the last user while password sign-in is on, or
  the last token while access links are on.
- A session only counts in a zone that allows the method it was created with. For
  example, a password login made at home doesn't carry over to a WAN that is set to
  SSO only.

Examples of common setups:

| LAN | WAN | use |
|---|---|---|
| No sign-in | SSO + password | open at home, SSO (or password fallback) from outside |
| Password | SSO, with auto sign-in | always sign in; from outside go straight to Authentik |
| No sign-in | Access link | a wall tablet with a bookmarked link |

### Environment overrides & recovery

Every setting can also be set with an environment variable in `compose.yaml`.
**An environment variable wins over the UI**, and the field shows as locked in
Settings → Security. Use these for infrastructure-as-code, or to get back in when
the UI config is broken.

| var | overrides |
|---|---|
| `IPAM_AUTH_LAN` / `IPAM_AUTH_WAN` | methods, e.g. `none` or `local,oidc` (`none`, `local`, `oidc`, `token`) |
| `IPAM_AUTH_USER` + `IPAM_AUTH_PASSWORD` or `IPAM_AUTH_PASSWORD_HASH` | adds or overrides one user (default name `admin`) while set |
| `IPAM_AUTH_USERS` | more users: `alice:<hash-or-password>,bob:<...>` |
| `IPAM_AUTH_TOKENS` | extra tokens: `label:SECRET,...`; `IPAM_AUTH_TOKEN_PARAM` renames `?token=` |
| `IPAM_LAN_NETWORKS`, `IPAM_TRUSTED_PROXIES`, `IPAM_PUBLIC_URL` | networks / proxy |
| `IPAM_OIDC_ISSUER`, `IPAM_OIDC_DISCOVERY_URL`, `IPAM_OIDC_CLIENT_ID`, `IPAM_OIDC_CLIENT_SECRET`, `IPAM_OIDC_SCOPES`, `IPAM_OIDC_REDIRECT_URI`, `IPAM_OIDC_AUTO_LOGIN`, `IPAM_OIDC_BUTTON_TEXT`, `IPAM_OIDC_ALLOWED_USERS`, `IPAM_OIDC_ALLOWED_GROUPS`, `IPAM_OIDC_GROUPS_CLAIM` | SSO |
| `IPAM_SESSION_DAYS`, `IPAM_COOKIE_SECURE` | sessions |
| `IPAM_AUTH_ENABLED=true` | legacy: password sign-in on both zones |
| `IPAM_AUTH_RESET=true` | **resets** Settings → Security to the defaults and prints a new admin password. Remove it after one start. |

Locked out? Either:
- add `IPAM_AUTH_USER: "rescue"` and `IPAM_AUTH_PASSWORD: "something-long"`, sign in
  with that and fix the settings, then remove the two variables; or
- set `IPAM_AUTH_RESET: "true"`, restart, get the new admin password from the log,
  then remove the variable.

A password hash for the environment can be made with the image itself:

```bash
docker run --rm ghcr.io/samschultzponsys/skulk-ipam python -c \
  "from werkzeug.security import generate_password_hash as g; print(g('yourpassword'))"
```

In compose YAML, write each `$` in the hash as `$$`. Failed password and token
attempts are rate limited: 10 per 15 minutes per client IP.

### OIDC setup

1. At your provider (Authentik, Authelia, Keycloak, Pocket ID, Google, …), create an
   OAuth2/OIDC "confidential" client. Use the redirect URI shown in Settings →
   Security, which is `https://<your ipam url>/auth/oidc/callback`.
2. In Settings → Security → SSO, enter the issuer URL, client ID and secret, click
   **Test provider**, then **Save security settings**.
3. Tick *SSO (OIDC)* for WAN and/or LAN, then save again.

The flow uses PKCE and validates the ID token's signature, issuer, audience and
nonce. With auto sign-in on, `/login?manual=1` still shows the login page, and
signing out lands there too, so you don't bounce straight back into SSO.

### Behind a reverse proxy (Nginx Proxy Manager, Traefik, Caddy…)

1. Proxy `https://ipam.example.com` → `http://<docker host>:20080` (websockets not
   needed). NPM: add a Proxy Host, scheme `http`, port `20080`, then request an SSL
   certificate and turn on *Force SSL*.
2. The app trusts `X-Forwarded-For` / `-Proto` / `-Host` **only** from the
   trusted proxies (default: private ranges and loopback, which covers NPM on
   the same host or LAN). It reads the header right to left, so a client can't
   inject a fake LAN address.
3. Set the public URL in Settings → Security if the proxy doesn't send
   `X-Forwarded-Host` / `-Proto`. This matters for the OIDC redirect URI.
4. If you only ever reach the app over HTTPS, tick *HTTPS-only cookie*.
5. Open Settings → Security from outside (for example, on your phone with Wi-Fi
   off) and check that it shows your public IP and **WAN**.
6. Asset caching in the proxy (NPM's *Cache Assets*) is fine: the sign-in cookie is
   never sent with scripts, styles, fonts or icons, so a cache can't hand it to anyone else.

Don't port-forward 20080 straight from your router. With Docker's userland proxy,
every connection can appear to come from the Docker gateway (a private address),
which would count as LAN. The Security tab warns when it sees this.

### Sessions

Sessions are signed, HttpOnly, SameSite=Lax cookies. Their length and the
HTTPS-only flag are set in Settings → Security. `IPAM_SECRET_KEY` optionally sets
the signing secret; otherwise a stable one is generated and stored in the DB.
Before sign-in, only these are reachable:
- the login page
- the app name and logo style
- the fonts
- the icons and the home-screen app manifest
- `/healthz`

## Other environment variables

| var | purpose |
|-----|---------|
| `IPAM_DB` | DB path (default `/data/ipam.db`); `backups/`, `branding/` and drop-in `fonts/` sit next to it |
| `PORT` | listen port (default `20080`) |
| `IPAM_THREADS` | web server threads (default 8) |
| `IPAM_UPDATE_CHECK` | `false` to hard-disable the GHCR update check |
| `IPAM_UPDATE_IMAGE` | image to check for updates (default `ghcr.io/samschultzponsys/skulk-ipam`); also settable in the UI |
| `IPAM_UPDATE_REPO` | GitHub repo whose `CHANGELOG.md` is read for new versions (default `samschultzponsys/skulk`) |
| `IPAM_GITHUB_TOKEN` | GitHub token for a private image/repo and the Issues panel; also settable in Settings → Maintenance |
| `IPAM_ISSUES_REPO` | repo for the Issues panel (default: the update-source repo); also settable in the UI |
| `IPAM_ISSUES` | `false` to hard-disable the GitHub Issues panel and its sync |

## Behavior notes

- Pools sort by subnet (first CIDR); Unallocated is pinned on top.
- Online devices show stronger (pool-color accent); offline ones recede. **RES**
  reflects fixed-IP / static-lease assignments on the controller.
- **Lock** a device (🔒) to protect it from auto-sort and the grace-period fallback.
  Reserved devices are locked automatically (Settings → Sync & pools).
- Offline, non-reserved devices past the grace period (default 7 days) fall back to
  Unallocated, so the IP stays visible. They are never silently deleted.
- Deleting a synced device excludes it permanently, so sync won't re-add it. Restore
  it any time from Settings → Maintenance.
- Search matches ip / name / hostname / mac / notes, plus pool name, notes and
  subnet. IP search is octet-aware (`10.0.1.2` ≠ `10.0.1.200`).
- CSV export is included.
