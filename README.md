# job-agent

Local job search workspace that stores jobs in Postgres and shows them in NocoDB.

The current setup is for personal job hunting. It starts the local stack, applies database migrations, syncs configuration, and builds NocoDB views so jobs can be reviewed in a browser.

## Requirements

- Docker Desktop
- `mise`
- GitHub/CLI tools only if you want to push changes

## First run

Copy the example environment file if needed and fill in the required secrets:

```bash
cp .env.example .env
```

Install the locked Python environment:

```bash
mise run setup
```

Start the app:

```bash
mise run app
```

NocoDB opens at:

```text
http://127.0.0.1:8090
```

Hatchet opens at:

```text
http://127.0.0.1:8888
```

Login values come from `.env`.

## Daily use

```bash
mise run app
```

This command:

1. starts Postgres, Hatchet and NocoDB
2. applies migrations
3. syncs `config/companies.jsonl`
4. syncs `config/keywords.json`
5. creates or updates the NocoDB base and views

## Configuration

### Companies

Companies live in:

```text
config/companies.jsonl
```

Each line is one JSON object. Example:

```json
{"name": "Example", "active": false}
```

`active: false` keeps the company in the table but prevents scraping by default.

### Keywords

Keywords live in:

```text
config/keywords.json
```

Shape:

```json
{
  "include": {
    "title": ["software engineer"],
    "location": ["london"]
  },
  "exclude": {
    "title": ["senior"]
  }
}
```

After editing either config file, run:

```bash
mise run sync-companies
mise run sync-keywords
```

Or just run:

```bash
mise run app
```

## Useful tasks

| Task | Purpose |
|---|---|
| `mise run app` | Start the stack, migrate, sync config, build NocoDB views |
| `mise run sync-companies` | Sync `config/companies.jsonl` into Postgres |
| `mise run sync-keywords` | Sync `config/keywords.json` into Postgres |
| `mise run nocodb-setup` | Rebuild/recheck the NocoDB base and views |
| `mise run open -- --limit 15` | Open newest matching jobs in Chrome |
| `mise run lint` | Run Ruff lint and format checks |
| `uv run --locked pyrefly check` | Run Pyrefly over the whole project |

## Data safety

State is stored in Docker volumes and Postgres. Do not run:

```bash
docker compose down -v
```

Use the backup task before risky changes:

```bash
mise run backup
```
