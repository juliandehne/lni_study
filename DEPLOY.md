# Hosting the paper annotator on a server

The web annotator (`src/annotate_webapp.py`) runs as a Docker container behind
Caddy, which provides HTTPS with a free Let's Encrypt certificate. The image
holds only code and the schema; papers are processed in memory/`/tmp` and are
forgotten after an hour. The SAIA token is a **Docker secret**, never part of
the image or of git.

## What you need

- a Linux server with Docker Engine and the compose plugin
  (`docker compose version` works)
- a DNS name pointing at the server (e.g. `annotator.example.org`)
- ports 80 and 443 open (80 is needed for the certificate challenge)

## Setup

```sh
git clone <lni_study repo> lni_study && cd lni_study

# 1. secrets (see "How Docker secrets work" below)
chmod 700 secrets
printf '%s' 'PASTE-SAIA-TOKEN' > secrets/saia_token.txt     # or: : > secrets/saia_token.txt
openssl rand -base64 18 > secrets/webapp_password.txt
chmod 644 secrets/*.txt

# 2. the domain
echo "DOMAIN=annotator.example.org" > .env.deploy

# 3. build and start
docker compose --env-file .env.deploy up -d --build
docker compose logs -f annotator        # shows "token : ..." and "password-protected"
```

Open `https://annotator.example.org`, log in with any user name and the password
from `secrets/webapp_password.txt`.

**Update** after a `git pull` (e.g. a changed `category_schema.yaml`):
`docker compose --env-file .env.deploy up -d --build`.
**Stop:** `docker compose down`.

## Three ways to run it

| `saia_token.txt` | `webapp_password.txt` | Result |
|---|---|---|
| your token | a password | people with the password use **your** token (and quota); they may still type their own |
| empty | empty | open page, **every user enters their own SAIA token** on the page; nobody can spend yours |
| empty | a password | as above, plus a password in front |
| your token | empty | **refused at start**: an open page with your token would let anyone spend it |

A token typed on the page is sent in a request header over HTTPS, used for that
one annotation and never written to disk, a log or the job record. "remember in
this browser" keeps it in that browser's local storage only.

## How Docker secrets work

**The problem they solve.** The obvious way to hand a token to a container is
an environment variable (`-e SAIA_TOKEN=...` or `environment:` in compose). That
works, but the value then sits in plain text in places you don't control well:
`docker inspect` shows it to anyone who can talk to the Docker daemon, it is
inherited by every child process, it ends up in crash dumps and debug output,
and it is easy to commit by accident inside a compose file. Baking it into the
image (`ENV`, `COPY .env`) is worse: everyone who can pull the image has it.

**What a secret is.** A secret is a small file that Docker mounts into the
container **read-only at `/run/secrets/<name>`** at run time. It is not part of
the image, not visible in `docker inspect`, and not in the environment. The
application reads it like any file. That is exactly what this app does: it
looks for `/run/secrets/saia_token` and `/run/secrets/webapp_password`
(function `read_secret` in `annotate_webapp.py`; it also accepts
`SAIA_TOKEN_FILE=/path` and, as a last resort, a plain `SAIA_TOKEN` variable).

**How it is wired up here** (`docker-compose.yml`):

```yaml
services:
  annotator:
    secrets: [saia_token, webapp_password]     # mount these two into this service

secrets:
  saia_token:
    file: ./secrets/saia_token.txt             # where the value comes from on the host
```

The top-level `secrets:` block says where each secret's value comes from; the
`secrets:` list in the service says which containers get it. Only services that
list a secret can read it (Caddy, for example, does not get the token).

**Two flavours, and which one this is.**

- *Compose secrets* (what this setup uses, plain `docker compose`): the value
  is a file on the server, bind-mounted into the container. Simple, no cluster
  needed. The file keeps its host permissions, which is why the guide uses
  `chmod 644` on the files (the app runs as an unprivileged user and must read
  them) but `chmod 700` on the `secrets/` folder (other server users cannot get
  in). Protect the server account; whoever is root on the server can read it.
- *Swarm secrets* (`docker swarm init`, then `docker stack deploy`): the value
  is stored **encrypted** in the swarm's Raft log, sent only to nodes running a
  service that needs it, and kept there in an in-memory filesystem. You create
  it once from stdin, so no file needs to stay on disk:

  ```sh
  printf '%s' 'PASTE-SAIA-TOKEN' | docker secret create saia_token -
  ```

  and declare it `external: true` in the compose file instead of `file:`.
  Worth it with several servers; for one server compose secrets are fine.

**Changing the token.** Edit `secrets/saia_token.txt`, then
`docker compose --env-file .env.deploy up -d --force-recreate annotator`. The
app reads the secret once at start.

**What still needs care.** A secret protects the token from the image, git,
`docker inspect` and logs. It does not protect against someone who is root on
the server or who can run `docker exec` into the container; limit who has those.
Keep `secrets/*.txt` and `.env.deploy` out of git (both are in `.gitignore`).

## Without Caddy (you already have a reverse proxy)

Delete the `caddy` service and the `ports` it had, and publish the app on
localhost only:

```yaml
  annotator:
    ports: ["127.0.0.1:8765:8765"]
```

Then point your proxy (nginx, Traefik, ...) at `127.0.0.1:8765`, allow 60 MB
uploads, and make sure it does not log the `X-SAIA-Token` and `Authorization`
request headers. Never publish port 8765 directly on the internet: without
HTTPS the token and password travel in clear text.

## Limits and knobs

| Setting | Where | Default |
|---|---|---|
| papers annotated in parallel | `WEBAPP_WORKERS` in compose | 4 |
| open (queued + running) jobs before "server busy" | `MAX_OPEN_JOBS` in the code | 20 |
| result kept for | `JOB_TTL_S` in the code | 1 h |
| upload size | `MAX_UPLOAD_BYTES` / Caddy `max_size` | 60 MB |
| SAIA rate limit | per token, in the app | 10/min, 200/h |

The Ollama backend is not part of this image: a server GPU set-up is a separate
step (an `ollama` service plus `--backend ollama --ollama_url http://ollama:11434`).
