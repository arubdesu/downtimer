# osquery extensions

Two Python extensions filling gaps that neither stock osquery nor the macadmins extension covers, plus the Santa cross-reference that motivated them.

| Extension | Table |
| --- | --- |
| `terraform_providers.py` | `terraform_providers` |
| `home_toolchains.py` | `home_toolchain_binaries` |

## Running them

These are unsigned scripts, so osquery needs `--allow_unsafe` unless they are root-owned. Give the extension about 10 seconds to register before querying: table registration is asynchronous, and a one-shot `--json` query fires before it lands.

```bash
python3 -m venv /tmp/osqext && /tmp/osqext/bin/pip install osquery
sed -i '' '1s|.*|#!/tmp/osqext/bin/python|' terraform_providers.py
chmod +x terraform_providers.py
osqueryi --allow_unsafe --extension ./terraform_providers.py
```

The `osquery` PyPI package and `thrift` are **not** present in `managed_python3` or the system Python, so a venv is required. That is also the argument for eventually porting these to Go and folding them into an extension that ships as a signed single binary with no interpreter dependency, such as the macadmins extension.

Two API details worth knowing:

- `osquery-python` exposes only `osquery.STRING` and `osquery.INTEGER`. There is no `BIGINT`, though `INTEGER` is fine since SQLite stores integers in up to 8 bytes.
- The plugin API is class-based, so the classes in these files are the framework's shape rather than a style choice.

## `terraform_providers`

One row per provider pin per `.terraform.lock.hcl`. A provider is arbitrary code fetched from a registry and executed with your cloud credentials, and the lock file is the only authoritative record of what a repo resolved to.

```sql
SELECT name, version, COUNT(DISTINCT project_path) AS projects
FROM terraform_providers GROUP BY 1, 2 ORDER BY 1;
```

Version spread becomes a one-line query: one provider pinned at several different versions across a set of projects is visible at a glance.

Walks `DEFAULT_SEARCH_ROOTS` unless a `search_root` constraint is given, depth-bounded at 8, skipping `.git`, `node_modules`, `.terraform` and `vendor` so one query cannot become a full-disk walk. The registry host is its own column, since private registries appear here too, and a provider from one cannot be compared against the public registry.

## `home_toolchain_binaries`

One row per Mach-O executable or `.app` bundle under a dot-directory at the root of a home. osquery's `apps` table walks `/Applications`, so tooling in `~/.local/bin`, `~/.amp/bin` or `~/.codex` is invisible to it, and those are precisely the binaries that self-update on someone else's schedule and sit on `$PATH`.

```sql
SELECT name, directory, team_id, adhoc, on_path
FROM home_toolchain_binaries WHERE signed = 0 OR adhoc = 1;
```

Filtered to Mach-O by magic bytes, deliberately: shell wrappers and Python entry points have no signature of their own, so signing columns would be empty and misleading. `signed` is derived from having an Authority rather than from codesign's exit code, because an ad-hoc signature verifies cleanly yet has no authority chain, and that distinction is the reason the column exists.

Unprivileged, it sees only the invoking user's home. An empty result for another user means "not visible", not "nothing installed".

## The Santa cross-reference

Joining the toolchain table against an organization's Santa rules (TEAMID, SIGNINGID and CDHASH) shows which binaries in home dot-directories no rule names. The commonality among the unnamed ones is not vendor, it is *distribution shape*: each arrived through a language version manager or an agent tool that vendors its own helpers, rather than as a signed app in `/Applications`.

**Ad-hoc signing is the structural problem.** A TEAMID or SIGNINGID rule cannot name an ad-hoc binary at all: there is no team and no stable signing identity. Only a CDHASH rule can, and a CDHASH rule breaks on every self-update, so it is unmaintainable for exactly the software that updates most often. An ad-hoc linter installed into `~/.local/bin` and resolved first on `$PATH` is the sharpest case: it runs on every commit and no durable rule can name it.

## Proposed new tables, in order of value

1. **`santa_rules`, which needs no new code.** `/var/db/santa/rules.db` is SQLite, and osquery's ATC (`auto_table_construction`) can expose it as a table. It is `root:wheel 0600` and `santactl rule` requires root, so this only works from a root `osqueryd`. That single config change makes "which binaries on disk have no Santa rule" a SQL join instead of the cross-reference above. The macadmins extension has no Santa table today.
2. **`signed_executables`, a generalized toolchain table.** Same signing columns, but for arbitrary path constraints rather than only dot-directories, so `/usr/local/bin`, `/opt` and `$PATH` are covered. The signing-identity extraction is the reusable part.
3. **Currency joins, which are already possible with no new code.** See the `curl` section below. The table reports what is pinned; core osquery fetches the registry and compares, in one query.
4. **`pre_commit_hooks`.** `~/.cache/pre-commit/db.db` is also SQLite and also ATC-exposable, mapping the opaque `repoXXXXXXXX` directories back to repo and revision. Cheap, and it retires a hand-written script.

## Currency checks in pure SQL, via the core `curl` table

osquery is not structurally incapable of upstream comparison: core osquery ships a `curl` table. It joins, and osquery's SQLite has `json_extract`, so a complete pin-currency check is one query. Fetch once per provider in a CTE, then join back so every project that pins it gets a row:

```sql
WITH latest AS (
  SELECT p.namespace, p.name,
         json_extract(c.result, '$.version') AS v
  FROM (SELECT DISTINCT namespace, name FROM terraform_providers) p
  JOIN curl c ON c.url = 'https://registry.terraform.io/v1/providers/'
                 || p.namespace || '/' || p.name
)
SELECT t.project_path, t.name, t.version AS pinned, latest.v AS latest
FROM terraform_providers t
JOIN latest ON latest.namespace = t.namespace AND latest.name = t.name
WHERE t.version != latest.v
ORDER BY t.name, t.project_path;
```

The `DISTINCT` subquery is the whole point: it sends one HTTP request per provider rather than one per pin, and it still returns a row per project. A naive `GROUP BY name, version` gets the request count down too, but only by collapsing away `project_path`, which is the column that makes the result actionable: it names the stack that needs the bump.

Discovery through Spotlight alone can miss lock files. On the computer this was measured on, two of the stacks behind upstream were ones a Spotlight-based discovery path had dropped, so before that fix they were not merely unreported, they were invisible.

The load-bearing detail is that `url` is part of the table's primary key and must be constrained, but osquery pushes a **join-derived** value into that constraint, so it fetches a different URL per row rather than needing a literal.

The same shape replaces the Mac App Store lookup in `checks_apple.lookup_store_versions`, and could do the XProtect comparison.

### Three limits that keep this from being a blanket answer

1. **No auth headers.** The schema is `url, method, user_agent, response_code, round_trip_time, bytes, result`. There is nowhere to put `Authorization`, so `api.github.com` is capped at 60 requests/hour unauthenticated. That rules out the pre-commit hook-currency case, which is why a hook-currency checker uses an HTTP client with a token instead.
2. **One request per row, no caching.** Without the `DISTINCT` subquery, every pin is a request, with the same provider URL repeating because the pin differs per project. Deduplicating is not a nicety: it is what keeps a fleet-wide query from hammering the registry.
3. **Every endpoint becomes an HTTP client.** Acceptable for a public registry, a different conversation for a fleet under egress policy.

So the pattern is: **tables report local state; currency is a saved query joining that state against `curl`**, and downtimer's daemon is only needed where authentication, caching, or rate-limit discipline is.
