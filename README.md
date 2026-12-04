# tabularis-4d

A [Tabularis](https://tabularis.dev) database driver for **4D**, plus the 4D
component that serves it. Requires **4D 21 LTS** or later.

Tabularis does not support 4D out of the box. This repository adds it in two
complementary ways, which the driver combines automatically:

| Path | What it gives Tabularis | Needs |
| --- | --- | --- |
| **4D SQL server** | The SQL editor (any statement), table browsing with server-side paging, catalog (tables, columns, primary/foreign keys, indexes, views), row editing through SQL | 4D or 4D Server with the SQL server started (port 19812 by default). Not available in tool4d. |
| **Tabularis4D bridge** (this component) | Catalog, table browsing and row editing through **ORDA**: entity events and validation run, Object fields read and write as JSON, pictures and BLOBs round-trip | The component installed in the 4D application and `Bridge.start()` called. Works in 4D, 4D Server and tool4d. |

With both configured, SQL handles queries and the catalog, and the bridge
handles inserts, updates, deletes, BLOB/picture downloads and Object fields.
With only one, the driver uses what is available; with only the bridge, the
SQL editor is limited to `SELECT * FROM table [WHERE …] [ORDER BY …] [LIMIT n]`
(see [Bridge-only queries](#bridge-only-queries)).

```text
Tabularis ──JSON-RPC (stdio)──► tabularis-4d ──4D SQL protocol (TCP 19812)──► 4D SQL server
                                     │
                                     └──HTTP + bearer token (loopback)──► tabularis-4d bridge ──stdio──► Tabularis4D component (ORDA)
```

One Go executable plays every role: started by Tabularis it is the driver;
started by the component (`tabularis-4d bridge`) it is the loopback HTTP
relay, the same pattern as [miyako/dashboard](https://github.com/miyako/dashboard).
4D's own web server is not used.

## Install the driver in Tabularis

Each release carries the driver for Tabularis next to the 4D component:

| Asset | Platform |
| --- | --- |
| `tabularis-4d-plugin-darwin-arm64.zip` | macOS, Apple silicon |
| `tabularis-4d-plugin-darwin-x64.zip` | macOS, Intel |
| `tabularis-4d-plugin-win-x64.zip` | Windows x64 |

Unzip the one for your platform into Tabularis's plugin folder, keeping the
files (`.tabularium`, `tabularis-4d` or `tabularis-4d.exe`, licenses) directly
in `fourd/`:

| OS | Folder |
| --- | --- |
| macOS | `~/Library/Application Support/tabularis/plugins/drivers/fourd/` |
| Windows | `%APPDATA%\tabularis\plugins\drivers\fourd\` |
| Linux | `~/.local/share/tabularis/plugins/drivers/fourd/` (no Linux build is published; build from source) |

The same `.tabularium` works on every platform: Tabularis appends `.exe` on
Windows. The release also carries `default.tabularium`, the standalone
manifest the Tabularis plugin registry reads. The driver executables are not
code-signed.

From a checkout, `python3 scripts/install_plugin.py` builds the driver and
installs it for the current user instead. Restart Tabularis; **4D** appears in
the database types.

### Connection form

| Field | Meaning |
| --- | --- |
| Host | Machine running 4D (`127.0.0.1`) |
| SQL server port | 4D SQL server port, `19812` by default. Leave `0` to ask the bridge which port 4D uses. |
| 4D user / 4D password | A 4D user allowed to use SQL. In a project without access control, `Designer` with an empty password. |
| SSL/TLS tab | Encrypts the SQL connection when 4D's SQL server has **Enable TLS** on (Settings → SQL). See below. |

#### Encrypting the SQL connection

With *Enable TLS* on, 4D's SQL server speaks TLS from the first byte on the
same port, and plain connections are refused. Pick the mode on the
connection's SSL/TLS tab:

| SSL mode | Behaviour |
| --- | --- |
| `disabled` | Plain TCP (default). |
| `preferred` | TLS if the server speaks it, otherwise plain TCP. A plain server only fails the handshake after up to 3 seconds; later connections to it skip TLS. Not protected against an active attacker. |
| `required` | TLS, certificate not verified: protects against eavesdropping only. |
| `verify_ca` | TLS, certificate chain verified against *CA Certificate* (or the system roots); host name not checked. |
| `verify_identity` | TLS, chain and host name verified. |

*CA Certificate* is a PEM file; for a self-signed server certificate, give the
certificate itself. *Client Certificate* and *Client Key* send a client
certificate if the server asks for one.

Without its own `key.pem`/`cert.pem`, 4D's SQL server uses a self-signed
certificate it generates **at every start** (subject `www.4d.com`), so only
`required` works with it: install a certificate on the server to use the
verify modes.

### Plugin settings (Settings → Plugins → 4D)

| Setting | Meaning |
| --- | --- |
| 4D bridge URL | `http://127.0.0.1:27812`, the address `Bridge.start()` listens on. Empty disables the bridge. |
| 4D bridge token | The token passed to `Bridge.start()`. |
| Use the 4D SQL server | Turn off to work through the bridge only. |

**Test connection** checks the SQL server whenever *Use the 4D SQL server* is
on, and fails with its error even if the bridge answers (the message says the
bridge works). A bridge that is unreachable does not fail the test while SQL
works, since the bridge settings are shared by all 4D connections; with the
SQL server turned off, the bridge must answer.

The bridge settings apply to every 4D connection in Tabularis: Tabularis offers
per-connection custom fields only to plugins that ship a UI bundle, which this
first version does not. They are stored in Tabularis's plugin settings file,
not in the OS keychain.

## Use the component in 4D

Add the dependency (or copy `tabularis-4d.4dbase` into `Components/`). New
component tags are **prefix-free** SemVer (`0.1.0`, never `v0.1.0`). This is not
[Follow 4D version](https://blog.4d.com/follow-4d-version-a-smarter-way-to-manage-your-dependencies/),
whose host-aligned tags look like `20.2.3` or `20R3.2`; do not select Follow 4D
for this component.

```json
{"version":2100,"dependencies":{"tabularis-4d":{"github":"miyako/tabularis-4d","tag": "0.1.0"}}}
```

Start the bridge from `On Startup` (4D) or `On Server Startup` (4D Server):

```4d
var $status : Object
$status:=cs.Tabularis4D.Bridge.new().start({listen: "127.0.0.1:27812"; token: $secret})
// $status: {ok; status: "running"; port: 27812; url: "http://127.0.0.1:27812"; token}
```

and stop it from `On Exit` / `On Server Shutdown`:

```4d
cs.Tabularis4D.Bridge.new().stop()
```

- `listen` defaults to `127.0.0.1:27812`, away from the ports 4D itself uses
  (19812 SQL, 19813 client/server, 19814); use port `0` to let the OS choose
  (read it back from `$status.port`).
- `token` must be at least 16 characters; omit it to have one generated and
  returned in `$status.token`. Treat it as a password.
- `readOnly: True` refuses inserts, updates and deletes.
- The bridge only listens on loopback. `allowRemote: True` permits another
  address, over plain HTTP; prefer an SSH tunnel.
- `start()` waits up to `timeout` seconds (default 10) for the bridge to
  listen. `cs.Tabularis4D.Bridge.new().status` reports its state at any time.

Requests run in the worker `Tabularis4D.bridge`, one at a time, with the
privileges of that 4D process. See [Bridge.md](component/tabularis-4d/Documentation/Classes/Bridge.md)
for the API and the HTTP protocol.

### Enable the SQL server

Settings → SQL → *Launch SQL Server at Startup*, or call `START SQL SERVER`
in `On Startup`. 4D's SQL server applies 4D's users and SQL access rights.

## What works

| Tabularis feature | SQL server | Bridge only |
| --- | --- | --- |
| Tables, columns, primary keys | ✓ | ✓ |
| Foreign keys | ✓ (relations declared as foreign keys) | ✓ (all 4D relations) |
| Indexes | ✓ including composite | single-field only |
| Views | ✓ (definition text unavailable) | – |
| SQL editor | ✓ any 4D SQL | `SELECT * FROM t [WHERE …] [ORDER BY …] [LIMIT n]` |
| Browse, filter, sort, paginate | ✓ (server-side cursor) | ✓ (filters need 4D or 4D Server, not tool4d) |
| Edit cells, insert, delete rows | ✓ (through the bridge when configured) | ✓ ORDA |
| Object fields | shown as a placeholder | ✓ JSON |
| Pictures, BLOBs | ✓ | ✓ |
| Create/alter tables, routines, triggers, EXPLAIN | – | – |

### Bridge-only queries

Without the SQL server, the driver hands the bridge queries of the form
`SELECT * FROM table [WHERE condition] [ORDER BY …] [LIMIT n]`, which covers
Tabularis's table browsing, grid filters and sorting. Rows go through ORDA, so
Object fields come back as JSON.

- Without `WHERE` and with at most one sort column, the bridge uses ORDA alone
  and works everywhere, including tool4d.
- A `WHERE` condition (or a sort on several columns) is evaluated with
  `QUERY BY SQL` by 4D's own SQL engine, so the SQL server need not run. It
  works in 4D and 4D Server, not in tool4d, which reports that it needs one of
  them. Errors are 4D's parser messages, with the position.
- Outside `'strings'` and `[identifiers]`, a condition may not contain 4D
  expression references (`:var`, `<<var>>`), ODBC escapes (`{fn …}`), `;` or
  comments. It runs with the bridge's privileges, like every bridge request.
- Anything else (column lists, joins, aggregates, `GROUP BY`) needs the SQL
  server.

In 4D 21.2, `x IN (SELECT col …)` returns only the first record (and `NOT IN`
all but the first) when `col` has a Cluster B-tree index, through the SQL
server and the bridge alike; use `= ANY (…)` or `EXISTS` instead.

SQL written by Tabularis uses ANSI `"identifiers"`; 4D only accepts
`[identifiers]`, so the driver rewrites double-quoted and back-quoted
identifiers outside strings and comments. It also unwraps Tabularis's
`SELECT * FROM (… LIMIT n) AS limited_subset`, since 4D SQL has no derived
tables. 4D reports unquoted column names in upper case; the driver restores
the catalog spelling when it is unambiguous.

Known limits: 4D SQL errors carry only a generic description ("Failed to
execute statement"); there is no statement cancellation, so the query-timeout
setting is not offered; Tabularis's per-connection read-only mode is not
offered because 4D's SQL server cannot enforce it.

The SQL wire format the driver implements was established by observing a 4D
21 server; it is described in [docs/sql-protocol.md](docs/sql-protocol.md).

## CLI

| Command | Output |
| --- | --- |
| `tabularis-4d --version` | `{"protocol":1,"version":"0.1.5"}` |
| `tabularis-4d describe` | versions and supported modes |
| `tabularis-4d` | Tabularis driver: JSON-RPC 2.0 on stdin/stdout |
| `tabularis-4d bridge --listen 127.0.0.1:27812` | bridge, started by the component; reads its token from stdin |

## Development

```sh
(cd cli && go vet ./... && go test ./...)
python3 -m unittest discover -s tests -v
python3 scripts/fixture.py start     # headless 4D with sample data, SQL server and bridge
(cd cli && FOURD_SQL=127.0.0.1:19812 go test -run Live -v ./...)
# against a server with Enable TLS on: add FOURD_SQL_TLS=required (or verify_ca with FOURD_SQL_CA=cert.pem)
python3 tests/e2e_driver.py          # JSON-RPC session against the fixture
python3 scripts/fixture.py stop
```

[`tests/fixture`](tests/fixture) is a 4D project with every field type, a
relation and seeded rows. `scripts/fixture.py` runs it in headless 4D
(`--headless`), not tool4d, because tool4d has no SQL server.

## Build and acceptance

Go standard library only, source minimum Go 1.23. macOS ships a universal
executable; Windows ships x64. The free macOS ARM64 tool4d pin is **21.1 /
archive build 100562**, fixed URL and SHA256 in `package.json.tool`.

```sh
python3 scripts/ci_config.py download-tool4d --root .
python3 scripts/accept_local.py --root . --repository miyako/tabularis-4d \
  --tool4d .tools/tool4d.app/Contents/MacOS/tool4d --cross
```

`python3 scripts/package_plugin.py --out DIR` packages the Tabularis plugin
ZIPs, `default.tabularium` and `tabularis-4d-plugin.json` (evidence binding each
ZIP to its native build manifest) from the three verified builds in `build/`.
CI runs it on every push; **Build** runs it after acceptance, and
`release_assets.py` re-checks every plugin ZIP against the accepted native
builds before publishing it with the component.

`--cross` produces Go artifacts on macOS, **not** native foreign-platform
execution. Local acceptance is **partial / release_ready:false**: native
Intel/Windows 4D, client/server sessions and Dependency Manager installation
need separate execution. The inherited fresh-template initializer tests are
skipped after initialization, as their starter sources are removed.

**Bump version** updates synchronized source metadata; **Build** publishes only
after separate authorization and the existing provenance/signing gates. The
inherited `workflow-contract.json` is checked with
`python3 scripts/workflow_contract.py --root .`; install its development-only
parser from `tooling/requirements-workflow.txt` if missing. Signed-release
credentials remain [user-owned](AGENTS.md#user-owned-credential-setup-and-reuse):
only the user runs `scripts/set-release-secrets.sh`; setup does not authorize
publication. See [AGENTS.md](AGENTS.md) for the full packaging/release playbook.

## License

MIT. The bundled Go runtime notice is in `component/tabularis-4d/Resources/licenses/`.
