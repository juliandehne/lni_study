# secrets/

Files here are mounted into the container by `docker-compose.yml` as Docker
secrets. They are git-ignored; only this README is committed.

| File | Content | Required |
|---|---|---|
| `saia_token.txt` | the SAIA API token, one line | the file must exist; leave it **empty** if every user should enter their own token on the page |
| `webapp_password.txt` | the password for the page (any user name works) | must exist; must be **non-empty** when `saia_token.txt` is not empty |

Create them on the server, not on your laptop:

```sh
chmod 700 secrets                       # other server users cannot enter the folder
printf '%s' 'PASTE-TOKEN-HERE' > secrets/saia_token.txt
openssl rand -base64 18 > secrets/webapp_password.txt   # or type your own
chmod 644 secrets/*.txt                 # the container's user (uid 10001) must read them
```

Why 644 and not 600: plain `docker compose` (not Swarm) bind-mounts the file
with its host permissions, and the app runs as an unprivileged user inside the
container. The `700` on the folder still keeps other people on the server out.
