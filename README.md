# Gift List

Self-hosted wishlists for the whole family. Everyone gets an account and their own list; anyone
can view a list as a guest without signing up. Paste a product link and it pulls in the name, picture and price.
Prices are re-checked automatically, and anything on sale gets a red **SALE −xx%** badge.

When a page sells several versions (CD and vinyl, colors, sizes), it tracks the version your link
points to, and you can switch versions from the item's edit screen.

## Run it

Needs Docker with Compose.

```bash
# copy this folder to your server, then:
nano docker-compose.yml        # adjust settings if you like
docker compose up -d --build
```

Open `http://<server-ip>:8080`. The first page lets people sign in, create an account with an invite code from someone who already has one, or pick someone's list to view as a guest. Each list has its own
address, `http://<server-ip>:8080/u/<username>`, that you can send to family.

The **first account created** becomes the admin and takes over any list made before accounts existed.

Everything is stored in `./data` (SQLite database + cached product images). Back up that folder.

## Dockge / any Docker host, via GitHub (recommended)

1. Create a GitHub repo named `giftlist` and push this folder to it. The included workflow
   (`.github/workflows/docker.yml`) builds the image on every push and publishes it as
   `ghcr.io/<you>/giftlist:latest`. Check the **Actions** tab; the first build takes about 2 minutes.
2. After the first build, go to your GitHub profile → **Packages** → `giftlist` → **Package settings**
   → **Change visibility** → Public, so your server can pull it without logging in. (Or keep it private
   and run `docker login ghcr.io` on the server with a token that has `read:packages`.)
3. In Dockge, create a stack named `giftlist`, paste `dockge-compose.yaml`, fill in your username,
   pool and password, and deploy.
4. **Updating:** push changes to GitHub, wait for the build, then click **Update** on the stack in Dockge.

## TrueNAS SCALE (24.10 or newer), without GitHub

1. **Datasets.** In *Datasets*, create `apps/giftlist` on your pool, then a child dataset `data`
   inside it. Edit the `data` dataset's permissions: owner user **apps**, group **apps**.
2. **Copy the code.** Copy this folder into `/mnt/POOL/apps/giftlist/src`, using an SMB share or
   `scp`, for example.
3. **Build the image.** Open *System > Shell* and run:
   ```bash
   sudo docker build -t giftlist:local /mnt/POOL/apps/giftlist/src
   ```
4. **Install.** Go to *Apps > Discover Apps*, open the **⋮** menu, choose **Install via YAML**, name
   the app `giftlist`, and paste in `truenas-app.yaml` (with POOL and the password changed).
5. Open `http://<truenas-ip>:8080`.

**Updating later:** copy the new code into `src`, run the same `docker build` command, then
**Stop** and **Start** the app in the Apps screen.

If port 8080 is already in use, change the left side of the port line, e.g. `"8095:8080"`.

## Settings (environment variables)

| Variable | Default | What it does |
|---|---|---|
| `ALLOW_SIGNUP` | true | Set to `false` to stop all new accounts. |
| `REQUIRE_INVITE` | true | New accounts need an invite code made by someone who already has an account (the very first account doesn't). `false` = anyone who can open the site can sign up. |
| `SITE_TITLE` | Wishlists | Heading on the sign-in page |
| `PUBLIC_URL` | *(empty)* | Address people use to open the site, e.g. `http://192.168.4.10:9090`. Needed for email resets (it's used to build the links). |
| `ETSY_API_KEY` | *(empty)* | Etsy blocks automated page visits; with a free key from etsy.com/developers (format `keystring:shared_secret`) Etsy links use Etsy's official API instead. |
| `SMTP_HOST` / `SMTP_PORT` | *(empty)* / 587 | Mail server for password-reset emails. Leave empty to turn email resets off. |
| `SMTP_USER` / `SMTP_PASSWORD` | *(empty)* | Login for the mail server |
| `SMTP_FROM` | `SMTP_USER` | Address the emails come from |
| `SMTP_SECURITY` | starttls | `starttls` (port 587), `ssl` (port 465) or `none` |
| `EFFECTS` | auto | `auto` = snow in December, confetti on a person's list in their birthday month (a December birthday gets confetti through the birthday, then snow). `off` turns them off; `snow` or `confetti` forces one. |
| `REFRESH_HOURS` | 12 | How often all prices are re-checked (0 = never) |
| `SALE_DROP_PERCENT` | 5 | A price this % below the item's usual price counts as a sale |

## How "on sale" is decided

An item is marked on sale if either:
1. the store shows a "was" / list / strikethrough price higher than the current price, or
2. the current price is `SALE_DROP_PERCENT`% or more below its usual price (the median of the last
   60 days of price checks). This needs a few checks of history first.

The small line next to each store name is the item's recent price trend.

## Using the list

- **✎ (edit)**: rename an item, set the price by hand, add notes (size/color), mark it as a top pick,
  change the tracked link, or delete it.
- **Version**: when a page sells several versions, pick the one to track.
- **Mark purchased**: moves the item to a "Purchased" section that only you can see.
- Links that can't be read (blocked sites, non-store pages) are still added. Just fill in the name
  and price yourself.

## Importing an Amazon wish list

Under the add box, **Import from an Amazon wish list**: on Amazon open the list, tap **Share**, copy the link
and paste it in. The list must be set to *Shared* or *Public*. You'll see every item with a checkbox;
items already on your list are greyed out, so importing again later only adds new ones. Imported items
are regular Amazon items (automatic price checks and sale badges). If Amazon shows its bot check, wait a
few minutes and try again.

## Sites that block the app (Etsy and others)

When a store turns the app away, it asks **Microlink** (a public link-preview service, the kind that makes
link previews in chat apps) for the name, photo and price, and fills in whatever it gets. Anything still
missing is asked for in the "Fill in the details" box. The free service allows a limited number of
lookups per day; the app keeps some for new links and uses the rest for price checks.

| Variable | Default | |
|---|---|---|
| `LINK_PREVIEW_FALLBACK` | true | `false` stops sending blocked links to Microlink |
| `LINK_PREVIEW_DAILY_LIMIT` | 20 | Lookups per day |
| `MICROLINK_API_KEY` | *(empty)* | Optional key from microlink.io for a bigger allowance |

## Etsy

Etsy blocks all automated reading, including the free link-preview service, so Etsy links go straight to
the "Fill in the details" box: the name comes from the link, you type the price and can add a photo.
(If you ever get an Etsy API key, `ETSY_API_KEY: "keystring:sharedsecret"` makes Etsy automatic.)

## Known limits

- **Amazon** fights automated price checks. Sometimes it shows a captcha, and that check is skipped
  (the last known price stays, with a ⚠ note). Links to the brand's own store are more reliable.
- Some stores build their pages entirely with JavaScript and publish no product data. For those,
  enter the price by hand.
- Checks are spaced a few seconds apart so stores don't treat it as a bot.

## Accounts

- **Signed in** you can add and edit items on your own list only. Others' lists are read-only.
- **The admin** (the first account) can edit every list: add, edit, delete, priorities, photos. A yellow note shows whose list you're editing.
- **Invite** (top right, when signed in) makes a code like `K7QP-M2XR` and a link to send. Each code
  makes one account and expires after 7 days; unused ones can be cancelled from the same screen.
- **I'm getting this**: on someone else's list, signed-in people can mark an item they'll buy. Others see
  "Mom is getting this" (and the item moves to the end); the list's owner never sees anything. Guests are
  asked to sign in or create an account first. The admin can clear a claim.
- **People**: you and your people see each other's lists. Add someone by email (connected right away if
  they have an account, otherwise you get an invite link; signing up with it connects you). Signed-in
  people who open your list link are connected automatically. Either person can remove the other;
  opening the link again won't reconnect them. The admin sees everyone, isn't connected by opening lists,
  and can manage anyone's people from People on that person's list (pick an account or add by email).
- **Groups**: anyone can make a group under People and be in as many as they like. Every member sees
  every other member's list. Any member can invite by email or share the group link (it asks people to
  sign in or sign up, then joins them). The group's creator, or the admin, can rename it, remove members,
  make a new link or delete the group. Anyone can leave. Your groups have their own panel on the home
  screen (and Groups in the ☰ menu). "Your people" on the home screen lists only people you're connected
  with directly; group members are reached from their group. The admin can add any existing account to a group.
- **White elephant**: open a group and tap *Start a white elephant*. Pick **in person** (real gifts; the app
  draws the turn order and tracks who has what, steals, locks and the last swap) or **online** (everyone adds a
  gift with a link, picture and a hint on the wrapping; gifts stay hidden until opened, and who brought each
  one is shown when the game ends). Settings: price limit, steals before a gift locks, and whether player 1
  gets a last swap. No stealing straight back. The host can tap for anyone, undo moves, and delete the game.
  Screens update on their own every few seconds.
- **Guests** (not signed in) see no list of people on the front page; links to a list still work.
- **Views**: Large pictures, Compact, or List (no pictures), next to Sort; remembered per browser.
- **Purchased** items are hidden from everyone but the list's owner.
- **Account** (top right) changes your password or signs you out. Changing it signs out your other devices.
- **Birthday** (asked at sign-up, editable under Account) makes confetti fall on that person's list during
  their birthday month. Nobody else ever sees the date.
- **Forgot a password?** "Forgot password?" on the sign-in page sends a request to the admin (the
  first account). When the admin signs in, a yellow box lists the requests with a **Make temporary
  password** button; share the password it shows, and the person picks a new one on their next sign-in.
  If email is also set up (below), they get a reset link by email too. The admin's own password, or
  anyone's, can also be reset from the server's shell:
  ```bash
  docker exec -it giftlist python -m app.manage list
  docker exec -it giftlist python -m app.manage reset-password <username>
  docker exec -it giftlist python -m app.manage delete-user <username>
  ```

### Setting up email (Gmail example)

1. Turn on 2-Step Verification for the Google account, then create an **App password** at
   https://myaccount.google.com/apppasswords.
2. Add to the stack's `environment:` and redeploy:
   ```yaml
   PUBLIC_URL: "http://192.168.4.10:9090"   # how people reach the site
   SMTP_HOST: "smtp.gmail.com"
   SMTP_PORT: "587"
   SMTP_USER: "you@gmail.com"
   SMTP_PASSWORD: "abcd efgh ijkl mnop"   # the app password
   ```
   "Forgot password?" appears on the sign-in page once these are set.

## Remote access

To reach it from outside your home, put it behind a reverse proxy with HTTPS (Caddy, Nginx Proxy
Manager, Traefik), or use Tailscale / Cloudflare Tunnel. Keep `REQUIRE_INVITE` on so strangers can't create accounts.

## Development

```bash
pip install -r requirements.txt pytest httpx
DATA_DIR=./data uvicorn app.main:app --reload --port 8080
pytest tests
```
