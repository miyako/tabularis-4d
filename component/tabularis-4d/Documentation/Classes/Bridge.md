# Bridge

`cs.Tabularis4D.Bridge` runs the loopback HTTP bridge that lets the Tabularis
4D driver read the catalog and edit rows through ORDA. One bridge runs per 4D
instance; it lives in the worker `Tabularis4D.bridge`.

```4d
var $bridge : cs.Tabularis4D.Bridge
$bridge:=cs.Tabularis4D.Bridge.new()
$status:=$bridge.start({listen: "127.0.0.1:27812"; token: $secret})
...
$bridge.stop()
```

## Constructor

`cs.Tabularis4D.Bridge.new({target : Text})`: `target` is `macOS-universal` or
`Windows-x64`; omit it to use the current platform.

## Functions

### start(options : Object) : Object

Launches the bundled `tabularis-4d bridge` process and waits until it listens.

| Option | Type | Default | Meaning |
| --- | --- | --- | --- |
| `listen` | Text | `127.0.0.1:27812` | Address and port. The default stays clear of 4D's own ports (19812–19814). Port `0` lets the OS choose. |
| `token` | Text | generated | Bearer token clients must send; at least 16 characters. |
| `readOnly` | Boolean | `False` | Refuse `insert`, `update` and `delete`. |
| `allowRemote` | Boolean | `False` | Permit a non-loopback `listen` address (plain HTTP). |
| `timeout` | Number | `10` | Seconds to wait for readiness. |

Returns `{ok; status; port; url; token; error; stderr}`. `status` is
`running` on success. A second `start()` while a bridge is starting, running or
stopping returns `ok: False` without touching the running one. The token is
returned so a generated one can be shown to the user; do not log it.

### stop() : Object

Closes the bridge's stdin (the CLI exits), forces termination after 3 seconds,
and waits up to 5 seconds for `status` to become `stopped`. Returns `status`.

### status : Object (read-only)

`{ok; status; port; url; error; stderr}`. `status` is one of `stopped`,
`starting`, `running`, `stopping`, `failed`. State is shared through
`Storage.Tabularis4D_bridge`, so any process can read it.

### version() : Object

Runs `tabularis-4d --version` (stdout `{"protocol":1,"version":"0.1.10"}`):
`{ok; stdout; stderr; exitCode; value: {protocol; version}}`
or `{ok: False; error: {code; message}}`.

## HTTP protocol (bridge protocol 1)

`POST /v1/rpc` with `Authorization: Bearer <token>` and a JSON body
`{"method": "...", "params": {...}}`. The reply is HTTP 200 with
`{"result": ...}` or `{"error": {"code", "message"}}`; 401 without a valid
token. `GET /v1/health` (authenticated) returns `{"ok": true, "protocol": 1}`.

| Method | Params | Result |
| --- | --- | --- |
| `info` | – | `{database; application; version; readOnly; sqlPort; bridgeProtocol}` |
| `tables` | – | `[{name; schema: null; comment: null}]` |
| `columns` | `{table}` | Tabularis column objects; `data_type` is `INT`, `VARCHAR`, `DATE`, `TIME`, `BOOLEAN`, `JSON` (Object fields), … |
| `foreignKeys` | `{table}` | one entry per 4D relation starting from the table |
| `indexes` | `{table}` | single-field indexes (`PRIMARY` for the primary key) |
| `select` | `{table; order; desc; offset; limit}` | `{columns; rows; total}` |
| `filter` | `{table; where; orderBy; offset; limit}` | `{columns; rows; total}`: `SELECT * FROM table WHERE where [ORDER BY orderBy]` through `QUERY BY SQL` (4D and 4D Server; not tool4d). `where` and `orderBy` may not contain `:`, `<<`, `{`, `;` or comments outside strings and identifiers. |
| `insert` | `{table; data: {field: value}}` | `{affected: 1; primaryKey}` |
| `update` | `{table; pkColumn; pkValue; column; value}` | `{affected}` |
| `delete` | `{table; pkColumn; pkValue}` | `{affected}` |
| `blob` | `{table; column; pk: {field: value}}` | `{mime; base64}` |

Values use Tabularis's conventions: dates `YYYY-MM-DD`, times `HH:MM:SS`,
pictures (as PNG) and BLOBs as `BLOB:<size>:<mime>:<base64>` (grid values over
256 KB omit the data; fetch them with `blob`), Object fields as JSON.

Requests run one at a time inside the `Tabularis4D.bridge` worker, with that
process's privileges. The worker is cooperative, which `filter` relies on:
`QUERY BY SQL` is not thread safe. Writes use `entity.save(dk auto merge)` and
`entity.drop()`, so entity class events and validation apply. Tables without a
primary key are listed but cannot be browsed or edited through ORDA.

Between 4D and the CLI the bridge speaks newline-delimited JSON over the
SystemWorker's stdio: `hello` (with the token) from 4D, `ready` (with the
port) from the CLI, then `request`/`response` pairs matched by `id`.
