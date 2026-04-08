# Reaction Docker Wrapper

This folder can now start Reaction from `D:\hackaton_x` using Docker Compose.

## Start

Run this from `D:\hackaton_x`:

```powershell
docker compose up
```

For detached mode:

```powershell
docker compose up -d
```

## What it starts

- `api`: runs the published `reactioncommerce/reaction:4.2.7` image
- `storefront`: runs a minimal React storefront that reads from the local Reaction API
- `mongo`: MongoDB with replica set initialization
- `redis`: Redis
- `maildev`: local SMTP/web UI for email testing

## URLs

- API: http://localhost:3000
- Storefront: http://localhost:4000
- MailDev UI: http://localhost:1080

`STORE_URL` is set to `http://localhost:4000` because Reaction requires it for authentication and reset-link generation.

The storefront fetches `primaryShop` and `catalogItems` through a Vite proxy. If the Reaction API is still starting or the catalog is empty, it falls back to a clearly labeled demo catalog so the page still opens locally.

## Storefront Reload

The storefront is fully Dockerized and uses a bind mount for `./storefront`, so edits in `storefront/src`, `storefront/index.html`, and `storefront/styles.css` should reload without rebuilding the image.

Use this for normal development:

```powershell
docker compose up -d storefront
```

Use this only when dependencies or Docker config changed:

```powershell
docker compose up -d --build storefront
```

If `package.json` changed and the container still behaves like the old dependency set, reset the storefront dependency volume and rebuild:

```powershell
docker compose down
docker volume rm hackaton_x_storefront-node-modules
docker compose up -d --build storefront
```

## Stop

```powershell
docker compose down
```

## Note

This wrapper uses the published Reaction image because the cloned monorepo Dockerfile cannot complete a clean image build here without additional workspace packages being available from npm.