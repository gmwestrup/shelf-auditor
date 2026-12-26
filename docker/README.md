# Docker / NAS edition

A small container that serves the page on port `8710`. It needs no library
folders: it only talks to the Audiobookshelf API. The saved connection, online
sources and undo history are kept in the volume `shelf-auditor-config`.

## Portainer

**Stacks > Add stack > Web editor**, paste [`portainer-stack.yml`](portainer-stack.yml),
and deploy. It uses the ready-made image `ghcr.io/gmwestrup/shelf-auditor`.
To update later: **Update the stack** with **Re-pull image** switched on.

## Build it yourself

```bash
cd /path/to/shelf-auditor/docker
docker compose up -d --build
```

Then open `http://<host-ip>:8710`. If a container named `shelf-auditor`
already exists, remove it first: `docker rm -f shelf-auditor`.

## Files in this folder

| File | Purpose |
|---|---|
| `shelf_auditor.py` | the whole application (identical to the Windows edition's file) |
| `portainer-stack.yml` | published image, host networking |
| `docker-compose.yml` | builds from this folder |
| `docker-compose.host.yml` | the same with host networking, for a NAS where the page can't be reached |
| `Dockerfile` | the image |

## Settings

| Variable | Default | What it does |
|---|---|---|
| `PORT` | `8710` | port the page is served on |
| `HOST` | `0.0.0.0` | address it listens on |
| `DATA_DIR` | `/config` | where the saved connection, online sources and undo history go |
| `DASHBOARD_PASSWORD` | none | asked for in the Connect panel; recommended, because anyone who opens the page can use the saved connection |

Keep it on your home network. Never port-forward it (see `SECURITY.md` in the
project repository).
