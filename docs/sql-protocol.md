# 4D SQL server wire format (as implemented)

`cli/sql4d.go` speaks the protocol of 4D's SQL server (TCP 19812 by default),
the one 4D's ODBC driver uses. 4D does not publish a specification; this
description comes from observing a 4D 21.2 server and is what the driver
relies on. Everything below was verified against `tests/fixture`.

## TLS

With *Enable TLS* on (Settings → SQL, `<sql><publication enable_ssl="true">`),
the server speaks TLS from the first byte on the same port: there is no
in-protocol upgrade, and the protocol below runs inside the TLS session. 4D
21.2 negotiated TLS 1.3. A plain-TCP client is reset when it sends its first
request. A plain-TCP server, in turn, does not reject a TLS ClientHello; it
waits, so a client only learns the server is plain when its handshake times
out. Without its own certificate files, 4D serves a self-signed certificate
(subject `www.4d.com`, no subject alternative names) generated at each start.

## Requests

Text, CRLF line endings, ended by an empty line:

```text
<n> COMMAND\r\n
Header-Name:value\r\n
...
\r\n
```

`<n>` is a client counter echoed in the reply.

| Command | Headers sent |
| --- | --- |
| `LOGIN` | `USER-NAME-BASE64`, `USER-PASSWORD-BASE64`, `REPLY-WITH-BASE64-TEXT:Y`, `PROTOCOL-VERSION:13.0` |
| `EXECUTE-STATEMENT` | `STATEMENT-BASE64`, `OUTPUT-MODE:RELEASE`, `FIRST-PAGE-SIZE:<rows>` |
| `FETCH-RESULT` | `STATEMENT-ID`, `COMMAND-INDEX:000`, `FIRST-ROW-INDEX`, `LAST-ROW-INDEX` (0-based, inclusive), `OUTPUT-MODE:RELEASE` |
| `CLOSE-STATEMENT` | `STATEMENT-ID` |
| `LOGOUT` | – |

## Replies

`<n> OK` or `<n> ERROR`, headers, empty line. Errors carry `Error-Code`,
`Error-Component-Code` and `Error-Description` (generic, e.g. 1301 "Failed to
parse statement", 1102 "Failed to execute statement"). An error leaves the
session usable.

A successful `LOGIN` returns `Server-Version`, `Protocol-Version` (13.0) and
`Session-ID`. In a project without access control, `Designer` and
`Administrator` log in with an empty password; an empty user name is refused.

`EXECUTE-STATEMENT` returns:

| Header | Example |
| --- | --- |
| `Statement-ID` | `3` (session-wide counter) |
| `Result-Type` | `Result-Set` or `Update-Count` |
| `Column-Count`, `Row-Count`, `Row-Count-Sent` | totals and rows in this reply |
| `Column-Types` | `VK_LONG VK_STRING VK_TIME …` |
| `Column-Aliases-Base64` | base64 of `[ID] [name] <expression> ` |
| `Column-Updateability` | `Y Y N …` |

Aliases keep the catalog spelling for bracketed or `*` columns and are upper
case for unquoted references; expressions are `<expression>`.

## Binary rows

`Row-Count-Sent` rows follow the headers with no length prefix, so the stream
can only be framed by decoding it. If any column is updatable, each row starts
with a status byte and a little-endian int32 record number. Each cell starts
with a status byte: `'1'` value follows, `'0'` NULL (nothing follows), `'2'`
error (int32 code follows).

| Type | Encoding (little-endian) | 4D field |
| --- | --- | --- |
| `VK_BOOLEAN` | int16 | Boolean |
| `VK_WORD`, `VK_BYTE` | int16 | Integer |
| `VK_LONG` | int32 | Longint |
| `VK_LONG8` | int64 | Integer 64 bits, `COUNT(*)` |
| `VK_REAL` | float64 | Real |
| `VK_FLOAT` | int32 exponent, byte sign, int32 length, mantissa | Float |
| `VK_TIME`, `VK_TIMESTAMP` | uint16 year, byte month, byte day, uint32 milliseconds | Date |
| `VK_DURATION` | int64 milliseconds | Time |
| `VK_STRING`, `VK_TEXT` | int32 n; n < 0: −n UTF-16 code units follow | Alpha, Text |
| `VK_BLOB` | int32 length, bytes | BLOB |
| `VK_IMAGE` | int32 length, image bytes in their stored format | Picture |
| `VK_BLOB_OBJ` | int32 length, 4D's internal object encoding | Object |

`Update-Count` results carry one bare int64 per row sent (no status byte):
the number of affected rows.

## Literals and identifiers accepted by 4D SQL

- Identifiers: `[name]` only. `"name"` and `` `name` `` fail to parse.
- Dates and times as strings: `'2024-01-02'`, `'08:30:00'`; `{d '…'}` escapes
  are not accepted for times.
- Booleans: `TRUE` / `FALSE` in `SET` and `VALUES`; comparing a Boolean
  column with `TRUE` or `1` in `WHERE` fails.
- BLOBs: `X'414243'`.
- `LIMIT n OFFSET m` works; derived tables (`FROM (SELECT …)`) do not parse.

## What the SQL language API of 4D cannot do (why the driver uses the wire)

Inside 4D, `SQL EXECUTE` binds results to arrays whose number and types must be
known in advance, so arbitrary queries cannot be described. Binding to Object
or BLOB arrays, or `SQL LOAD RECORD` into an offscreen list box, hangs headless
4D. tool4d implements none of the SQL commands (error 33). The wire protocol
returns column names and types for any statement, which is why ad-hoc SQL goes
to the SQL server and the component handles ORDA work.
