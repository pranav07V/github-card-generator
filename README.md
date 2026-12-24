# GitHub Dev Card Generator

Type a GitHub username, pick a theme, and get a card to view, link to or download.

## Run it on your computer

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/). From this folder:

```
uv venv --python 3.12 backend/.venv
uv pip install --python backend/.venv -r backend/requirements.lock
```

Copy `.env.example` to `backend/.env` and fill in what you need. Everything in it is
optional: without a Gemini key, cards are made without the AI agent.

Start it with `backend/.venv/Scripts/python backend/main.py` on Windows or
`backend/.venv/bin/python backend/main.py` elsewhere, then open http://localhost:8080.
Only this computer can open it. To try it from a phone on the same Wi-Fi, set `HOST=0.0.0.0`
in `backend/.env`; anyone on that network can then use it, and your Gemini quota.

If uv reports `UnknownIssuer`, your antivirus or company network is scanning HTTPS.
Add `--system-certs` to the uv command.

## Test it

```
cd backend
.venv/Scripts/python -m unittest
```

The tests use no network. `RUN_LIVE_TESTS=1` adds checks that call GitHub and Gemini.
`check_models.py` sends one short request to see whether your Gemini key and model work.

## Run it with Docker

Create `backend/.env` first, then `docker compose up --build` and open http://localhost.
Saved cards are kept in `backend/static/cards`.

## Run it for other people

- **`GITHUB_TOKEN`**: set it on the backend. Without it all visitors share 60 GitHub
  requests an hour, about 30 cards.
- **`TRUSTED_PROXIES`**: needed for the limit per visitor, about 20 ordinary cards an hour, or
  120 with a token. It is how many addresses your proxies add to the end of
  `X-Forwarded-For`, counting the visitor's own. Docker compose sets it to 1; change it in
  `docker-compose.yml`, not in `backend/.env`. Too low, and visitors can all be limited
  together. With this project's nginx and backend both on Cloud Run it should be 3, but
  that is untested: look at a real header first.
- **Keep the backend private**: visitors should only reach it through the proxy. Anyone who
  can call it directly can fake their address and avoid the limit.
- **Saved cards**: Cloud Run empties the disk whenever an instance stops. A shared link then
  makes the card again from the person's current profile. To keep the original cards,
  mount a storage bucket at `/app/static`.
- **`/health`** shows the AI agent as `ready`, `paused` (it failed in the last 5 minutes;
  the log says why) or `off`. Cards are made in every case.

## Undo a bad release

Tag each version you deploy, for example `git tag release-1`.

- **Docker:** `git switch --detach release-1`, then `docker compose up --build -d`.
- **Cloud Run:** `gcloud run services update-traffic SERVICE --to-revisions=REVISION=100`.

Cards are plain files and there is no database, so there is nothing to migrate back.

## Changing libraries

`backend/requirements.txt` has the allowed ranges and `backend/requirements.lock` the exact
versions that get installed. To update, run this in `backend`, then run the tests:

```
uv pip compile requirements.txt --universal --python-version 3.12 --no-header --no-annotate --upgrade -o requirements.lock
```
