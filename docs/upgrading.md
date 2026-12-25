# Upgrading

What changes when you start a new version of SpAIder on your data, newest first, and how to move an installation from Docker to one without Docker or back.

Whatever you upgrade from, keep a copy of the data: `spaider export` for one knowledge base, or a dump of the database as in [the first two steps below](#from-docker-to-no-docker-and-back).

## How to upgrade

```bash
spaider down
uv tool upgrade spaider-cli     # or: pipx upgrade spaider-cli
```

Then start the server that belongs to the new command:

| You have | Run |
|---|---|
| No Docker | `spaider up --native` |
| Docker, without a checkout | `spaider init --docker`. It asks for the model again, and keeps data, secrets and keys. |
| A checkout | `git pull`, and then `docker compose up -d --build` or `spaider up --native` |

Without Docker, `spaider up --native` copies your data to `~/.spaider/native/copies` before it installs another version, and keeps the last three copies. In a checkout, `git pull` changes the program without that, so make a copy yourself. With Docker, make one yourself, as in [the first two steps below](#from-docker-to-no-docker-and-back).

To go back to such a copy, install the version of the CLI that belongs to it (`spaider --version` before the update; 0.7.1 of the server came with 0.5.1), and put the copy in place of the data. What was added since then is not in it:

```bash
spaider up --native --no-at-login     # the older command cannot be started at login
spaider down
uv tool install spaider-cli==0.5.1
cd ~/.spaider/native
mv data data-newer
cp -R copies/2026-12-25T093000-0.7.1/data data
cp copies/2026-12-25T093000-0.7.1/.env .env
spaider up --native
```

Later, `uv tool install spaider-cli@latest` takes you to the newest version again.

If `uv tool upgrade` says that `spaider-cli` is pinned, or finds nothing new, run `uv tool install --refresh spaider-cli@latest`.

At last, `spaider mcp install` brings your clients the current skill.

## From 0.9 to 0.10

Nothing to do. The Studio has new colors, and it is light or dark as your device is set. On a phone the menu is at the bottom, and what is not there is under **More**.

## From 0.8 to 0.9

No data migration.

**The Studio looks different.** The menu has five places: Reviews, Memory, Knowledge bases, Activity and Settings. The rest
is under Advanced. It opens on Reviews when something waits for you. Many things have plainer names,
[here is the list](studio.md#words-that-changed-in-09). Links and bookmarks still work, and so do the API and the commands.

**If you use the API yourself:** when the language model or the database is away, the status is 503 with one sentence that
says what to do. It was 500 or 422 before. A program that waits and tries again on 503 needs no change.

**A text that failed for good before the update** stays that way, for example because the model was switched off. Send it again.

**The skill of your agents** changed a little: `spaider mcp install`.

## From 0.8.0 to 0.8.1

**Look at your model.** Providers switch models off: OpenAI ends `gpt-4o`, `gpt-4o-mini` and `gpt-4.1` on 14 January
2027, and Anthropic ended `claude-sonnet-4-5` on 30 November 2026. With such a model nothing new is learned, and
questions get no answer. What you have stays. `spaider doctor` says whether yours is one of them, and this changes it:

```bash
spaider model gpt-6-luna          # OpenAI
spaider model claude-haiku-5-5    # Anthropic
```

The provider and your key stay the same, and nothing is stored again, because the model for the search is another one.
In a checkout with Docker, run `git pull` and `docker compose up -d --build` first.

## From 0.7 to 0.8

Start 0.8 on your existing data. Nothing has to be migrated, and nothing answers differently.

## From 0.6 to 0.7

Start 0.7 on your existing data. Nothing has to be migrated. What you will notice:

- **Everyone signs in to the Studio once more.** The browser used to keep the key and now keeps a session.
- **Fewer results.** Recall and `query` used to return whatever was nearest. Now they return what fits, and say so if
  nothing does. `RECALL_MIN_RELEVANCE=0` in `.env` brings the old behavior back.
- **Questions on the review page**, if **Supersede updates** is on. A contradiction that was not certain used to
  disappear. In your existing knowledge bases the switch stays as it is. In new ones it is on while reviews are.
- **Some descriptions are gone.** At the first start, descriptions that a model wrote about a name are removed if the
  text they came from does not say so. The texts themselves are not touched. The log says how many it were.
- **A text with a key in it is refused.** `REFUSE_SECRETS=false` in `.env` switches that off.
- **A grant whose end is not a date has ended.** Any text used to be accepted there, and "tomorrow" never came.
- Run `spaider mcp install` once more for your clients. They then say who they are, and get the current skill.
- To build the images yourself, you need Docker Compose 2.17 or later.

## From 0.5 to 0.6 or 0.7

Start 0.7 on your existing data. Nothing has to be migrated, and two things are worth knowing.

**Facts that 0.5 replaced.** With **Supersede updates** switched on, 0.5 marked an outdated relation but left
other copies of the sentence in place, so it can still be recalled. The API says so in its log when it starts.
0.6 does not clean this up by itself, because the model behind 0.5 also replaced facts that were still true, such
as a second supported login method. Look at the list first:

```bash
docker exec spaider-backend-api python -m app.scripts.retire_superseded                 # Lite: spaider-backend-lite
docker exec spaider-backend-api python -m app.scripts.retire_superseded --restore ID    # this one is still true
docker exec spaider-backend-api python -m app.scripts.retire_superseded --apply         # withhold the others
```

`spaider review undo` takes back a single one afterwards.

**Facts that 0.5 never compared.** If **Supersede updates** and tidying up are both on, the sleep cycle now also
looks at older facts such as "The owner of the billing service is Team Falcon", oldest first. What it replaces
is in `spaider review list --status automatic`. A fact in which 0.5 recognised nothing at all is still left out.
Write it again to have it compared.

**Descriptions of entities.** From 0.6 on, each one records which text it came from, and goes with it. For older
ones that is unknown. If you delete or replace a fact, the older descriptions of the entities it mentions are
removed too, even if they said something else. The facts themselves stay.

## From 0.4 to 0.5

This one needs a data migration. See [Migrating from 0.4 to 0.5](migrating-to-0.5.md).

## From Docker to no Docker, and back

Everything moves with one dump of the database: knowledge, accounts, keys, roles, grants, reviews, what can be undone, and
the audit log. Both ways of running SpAIder use Neo4j 5.23. Run the same version of SpAIder on both sides, so upgrade
first. It takes about ten minutes, in which nobody can use it. The data in Docker is not changed.

**1. Stop the server, count, and stop the database.** The counts are the check at the end.

```bash
mkdir spaider-move && cd spaider-move
echo 'MATCH (n) UNWIND labels(n) AS what RETURN what, count(*) AS n ORDER BY what;' > count.cypher
echo 'MATCH ()-[r]->() RETURN type(r) AS what, count(*) AS n ORDER BY what;' >> count.cypher

docker stop spaider-backend-lite
docker exec -i spaider-neo4j sh -c 'NEO4J_USERNAME=neo4j NEO4J_PASSWORD="${NEO4J_AUTH#*/}" cypher-shell --format plain' < count.cypher > before.txt
docker stop -t 120 spaider-neo4j     # it writes everything to disk first
```

With the full profile, let the texts that wait in Kafka be read first: they are not in the database yet. Then run
`docker compose --profile full stop` and `docker start spaider-neo4j` instead of the first `docker stop`.

**2. Write the dump, and copy the files of the server.** With the full profile these are in `spaider-backend-api:/app/data`.

```bash
docker run --rm --volumes-from spaider-neo4j neo4j:5.23-community neo4j-admin database dump neo4j --to-stdout > neo4j.dump
docker cp spaider-backend-lite:/data ./api-data
```

**3. Set up SpAIder without Docker, and stop it again.** `--skip-mcp` leaves your editors alone: their keys stay valid.

```bash
spaider init --native --skip-mcp
spaider down
```

**4. Carry over the settings.** Open the old `.env` (`~/.spaider/stack/.env`, or the one in your checkout) next to
`~/.spaider/native/.env`. Copy `CONNECTOR_SECRET_KEY`, all lines that begin with `LLM_` or `EMBEDDING_`, and whatever else
you had changed. An address with `host.docker.internal` becomes `localhost`. Leave `NEO4J_PASSWORD` as it is. The
embedding model has to be the same as before, or nothing is found by its meaning.

**5. Load the dump and the files.** This replaces what the new, empty one holds.

```bash
N=~/.spaider/native
export JAVA_HOME=$($N/venv/bin/python -c "import jdk4py; print(jdk4py.JAVA_HOME)") NEO4J_CONF=$N/conf
$N/neo4j-community-*/bin/neo4j-admin database load neo4j --from-stdin --overwrite-destination=true < neo4j.dump
cp -R api-data/. $N/data/api/
spaider up --native
```

`spaider up` says that it switched to the key you had. You can ignore its hint about your editor.

**6. Check.** Both files have to be the same. If somebody used SpAIder in between, `AuditEvent` may be higher.

```bash
NEO4J_USERNAME=neo4j NEO4J_PASSWORD="$(sed -n 's/^NEO4J_PASSWORD=//p' $N/.env)" $N/neo4j-community-*/bin/cypher-shell --format plain < count.cypher > after.txt
diff before.txt after.txt && echo "Nothing is missing"
spaider recall "something you know is in there"
```

Then delete `neo4j.dump`: it holds everything the memory knows, readable. Keep the Docker volumes until you are sure.
Don't start both, because they use the same ports.

**What stays behind.** With Lite, only the sign-ins to the Studio, cached answers and jobs that were running. The full
profile keeps two more things elsewhere, and they do not move:

- ClickHouse: audit entries and usage numbers about who wrote and asked. What people decided is in Neo4j, and moves.
- Postgres: the state and the credentials of connectors. They read their sources again, and need their credentials again.

**The way back** is the same in the other direction, and what was written in the meantime comes along. In the same folder
and terminal:

```bash
spaider down
$N/neo4j-community-*/bin/neo4j-admin database dump neo4j --to-stdout > back.dump
docker run --rm -i --volumes-from spaider-neo4j neo4j:5.23-community neo4j-admin database load neo4j --from-stdin --overwrite-destination=true < back.dump
docker cp $N/data/api/. spaider-backend-lite:/data
docker run --rm --user 0 --volumes-from spaider-backend-lite --entrypoint chown neo4j:5.23-community -R 10001:10001 /data
spaider up
```

The line with `chown` gives the files back to the user that the server runs as. In a new terminal, set `N`, `JAVA_HOME`
and `NEO4J_CONF` again as in step 5. If the containers are gone, `docker compose --profile lite create` in the folder of
the stack makes them again, with your data. To go back without what was written since, `spaider up` alone is enough.
