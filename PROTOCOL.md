# WiFi Share protocol, version 1

The fast mode between two devices that both run WiFi Share. FTP stays as the fallback for devices
without the app. This file is the single source of truth: if an implementation and this file
disagree, the implementation is wrong. If this file is ambiguous or wrong, say so; do not guess.

Key words MUST, SHOULD, MAY have their usual meaning. All integers are big endian. All text is UTF-8.

## 1. Roles

Every device runs a server while sharing is on, and acts as a client when its user opens another
device. The two directions are independent. "Client" below is whoever opened the TCP connection.

## 2. Identity

- One long-lived EC P-256 key and one self-signed X.509 certificate per installation.
- `fp` = lowercase hex SHA-256 of the DER certificate (64 characters). It is the device's identity.
- The private key never leaves the device. Android keeps it in AndroidKeyStore.
- Certificate validity dates, subject and extensions are ignored. Only `fp` counts.

## 3. Discovery (mDNS / DNS-SD, RFC 6762 and 6763)

- Service type `_wifishare._tcp`, domain `local`, default port **2122** (the SRV record decides).
- Instance name: the device name, at most 40 characters. The system may append " (2)".
- TXT: `v=1`, `id=<first 16 characters of fp>`, `kind=windows|android`.
- Optional TXT `n` = base64url without padding of the UTF-8 device name. Send it when the name is not
  ASCII, because Windows returns such instance names in lower case. For display only, and only if the
  instance name starts with it case-insensitively; keep what follows, such as " (2)".
- A device MUST advertise only while sharing is on **and** the current network is allowed by its
  user, only on that network's interface, and MUST withdraw the record when either stops being true.
- Finding devices means listening to mDNS answers. Implementations MUST NOT probe address ranges or
  ports. The only other way in is an address the user typed (`192.168.0.12` or `192.168.0.12:2122`).
- TXT data is a hint for the UI, never proof. Identity is proven only by TLS.

## 4. Transport

- TCP, then **TLS 1.3 only**. No plaintext, no downgrade. ALPN is not used.
- The server binds to the address of the allowed network, never to `0.0.0.0`, and closes connections
  from outside that subnet before TLS (loopback is allowed when bound to loopback, for tests).
- The server presents its certificate and *requests* a client certificate without requiring one.
  - Client certificate of a paired device: the connection is **authenticated** as that `fp`.
  - No client certificate: the connection is **anonymous** and may only do `hello` and `pair`.
  - Unknown client certificate: the handshake fails or the connection closes. Never treat as anonymous.
- A client connecting to a paired device sends its certificate and MUST compare the server's `fp`
  with the stored one right after the handshake, before sending any frame. Mismatch: close, tell the
  user. A client that wants to pair sends no certificate.
- TCP_NODELAY on. Idle timeout 120 s; 30 s for anonymous connections (except while waiting for the
  user in section 7) and 10 s for the TLS handshake. An anonymous connection lives at most 90 s.
- Limits: at most 8 connections per address and 32 in total, at most 4 anonymous in total.

## 5. Frames

`type: 1 byte` + `length: uint32` + `payload`.

| type | payload | maximum |
|---|---|---|
| `J` (0x4A) | one JSON object | 1 MiB |
| `D` (0x44) | raw file bytes, at least 1 byte | 1 MiB (senders SHOULD use 256 KiB) |

A longer frame, unknown type, or invalid JSON: close the connection without allocating the length.
Unknown JSON keys MUST be ignored.

A connection handles one request at a time, in order. The client opens more connections for parallel
work. A request is `{"op": "...", ...}`. An error is `{"err": "<code>", "msg": "<optional text>"}`
and leaves the connection usable, unless stated otherwise.

An anonymous connection asking for anything but `hello` and `pair` gets `unpaired`.

Codes: `unpaired`, `denied`, `notfound`, `exists`, `badpath`, `badrequest`, `busy`, `rejected`,
`timeout`, `io`, `nospace`, `changed`.

## 6. hello

First request on every connection; anything else before it gets `badrequest` and a close.

    > {"op":"hello","v":1,"name":"Notebook","kind":"windows"}
    < {"v":1,"name":"Galaxy S25","kind":"android","paired":true,"look":{...}}

Both sides SHOULD add `"port": <own server port>` while their server runs. The other side stores it with
the address it sees and uses both to connect back when mDNS shows nothing. A missing, non-integer or
out of range (1-65535) value is ignored; an address or port learned this way is never proof of identity.

`paired` says whether this connection is authenticated. `look` only when authenticated (section 10).
Unsupported `v`: `badrequest`, close. Names are untrusted: strip control characters, cut to 40.

## 7. Pairing (numeric comparison)

Both users see the same six digits and confirm on both devices. The commitment stops an attacker in
the middle from searching for nonces that give matching digits.

Anonymous connection. `A` = client, `B` = server. `Na`, `Nb`: 32 random bytes. In JSON, bytes are
lowercase hex; `cert` is base64 of A's DER certificate.

    A > {"op":"pair","cert":"<base64>","commit":"<hex SHA-256('wfs-commit' || Na)>"}
    B < {"nonce":"<hex Nb>"}
    A > {"nonce":"<hex Na>"}
        B verifies the commitment; on mismatch: err rejected, close.
    code = first 8 bytes of SHA-256('wfs-code' || fpA || fpB || Na || Nb) as uint64, mod 1000000,
           shown with leading zeros as "123 456"
           (fpA, fpB: the raw 32-byte digests. A takes fpB from TLS, B takes fpA from "cert".)
    both show the code and the other name; each side sends once its user decides:
    A > {"ok":true}      B < {"ok":true}

- Paired only when both sent and received `ok: true`. Then each stores
  `{fp, cert, name, kind, paired_at}`. `{"ok":false}`, a close, or 60 s without a decision:
  nothing is stored.
- The `ok` messages may cross; read and write independently.
- One pairing at a time per device; another gets `busy`.
- **Every attempt counts once B has sent its nonce.** If it then ends in any way other than success
  (close, wrong commitment, bad frame, rejection, timeout), `pair` from every address gets `busy` for
  5 s, and from that address for 30 s. Without this, someone in the middle could keep aborting and
  retrying until the digits happen to match.
- Both users pressed pair at once: a device whose own outgoing attempt to that same address has not
  reached the comparison yet compares fingerprints. The lower `fp` stays client and answers `busy`;
  the higher one drops its own attempt and serves the incoming one. This does not count as a failure.
- A `cert` equal to the own certificate: `rejected`, close.
- The digits MUST NOT be sent anywhere or logged. The UI asks "do both devices show this code?" and
  the confirming button MUST NOT be preselected.
- `cert` MUST parse as X.509 with a P-256 key. Otherwise `badrequest`, close.
- Afterwards both close; A reconnects with its certificate.
- `{"op":"unpair"}` on an authenticated connection: the server forgets the client, answers
  `{"ok":true}`, closes. Unpairing also works alone: delete the record, close its connections.

## 8. Files

### Paths

`Share/dir/file`, separated by `/`; the first part is the share's name in the list; `""` is the list
of shares. The receiver of any path MUST reject with `badpath`: empty parts, `.`, `..`, a leading
`/`, `\`, NUL and control characters, parts over 255 bytes, more than 64 parts, and on Windows also
`< > : " | ? *`, a trailing dot or space, and reserved names (`CON`, `PRN`, `AUX`,
`NUL`, `CONIN$`, `CONOUT$`, `COM` and `LPT` with 0-9 or superscript 1-3; with any extension). A part
matching `.wfs-*.part` (any case) is `badpath` in every operation, on every platform. After resolving links the target MUST still be inside the share. Links and junctions
leading outside are not listed. **A client MUST apply the same checks to paths a server sends it.**

### Modes

| mode | list, get | put new, mkdir | overwrite, delete, rename |
|---|---|---|---|
| `read` | yes | no | no |
| `upload` | yes | yes | no |
| `full` | yes | yes | yes |

The share itself can never be deleted or renamed remotely. Modes are the owner's decision and there
is no operation that changes them.

### list

    > {"op":"list","path":""}
    < {"items":[{"name":"Photos","dir":true,"mode":"read"}],"more":false}
    > {"op":"list","path":"Photos/2026"}
    < {"items":[{"name":"a.jpg","dir":false,"size":123,"mtime":1766400000}],"more":true}
    < {"items":[...],"more":false}

At most 500 items per frame, fewer if the frame would pass 1 MiB; requests are split the same way.
`more: true` with no items is an error, and a client stops after 200 000 items in total. `mtime` is whole Unix seconds. Partial files (below) are never listed.

### tree

Everything under a path, recursively, for planning a transfer. Same answer shape as `list`, `name`
is relative to `path` with `/`; directories come before their content. For a file: that one item,
with its own name. `tree` and recursive `delete` MUST NOT descend into links or junctions, not even
into those that stay inside the share; `tree` leaves them out.

    > {"op":"tree","path":"Photos/2026"}

### get

    > {"op":"get","files":[{"path":"Photos/2026/a.jpg","offset":0,"size":123,"mtime":1766400000}]}
    < {"f":0,"offset":0,"size":123,"mtime":1766400000}
    < D D D ...            exactly size - offset bytes
    < {"done":true}

At most 1000 files per request, answered in order. An `offset` over `size` counts as 0. `size` and `mtime` are what the client saw in
`tree`. If they no longer match, the server sends the file from offset 0 with the new values and the
client discards its partial. `offset` in the answer is the truth. A file that cannot be opened:
`{"f":0,"err":"notfound"}` and no data. If reading fails or the file shrinks midway, the server
closes the connection. A file being appended to is cut at the announced size.

### put

    > {"op":"put","dir":"Inbox","files":[{"p":"x/b.zip","size":10,"mtime":1766400000}]}
    < {"need":[[0,0]],"skip":[],"deny":[[1,"exists"]]}      [index, offset] / index / [index, code]
    > {"f":0}
    > D D D ...            exactly size - offset bytes
    < {"done":true,"failed":[[0,"nospace"]]}                after the last needed file

- `dir` + `/` + `p` is the target path. At most 1000 files per request. Missing directories are made.
- The client sends exactly the files in `need`, in that order. An empty `need`: `done` follows at once.
- Same size and mtime already there: `skip`. Different file there: `full` replaces it, `upload`
  answers `deny exists`.
- The server SHOULD check free space before answering.
- A partial file has one writer. A second connection putting the same one gets `deny busy`.
- On a write error the server keeps reading, discards that file, and reports it in `failed`.

### Partial files and resuming

Both `get` clients and `put` servers write to `.wfs-<first 16 hex of SHA-256(fp of the other device ||
"\n" || target path || "\n" || size || "\n" || mtime)>.part` next to the target (all as text; the target path is the protocol path
`Share/dir/file` on the server, for both `get` and `put`). Its length is
the resume offset. When complete: set mtime, then rename atomically over the target. On `upload`
shares the rename MUST fail rather than replace a file that appeared meanwhile. A partial longer than
`size` is deleted. Partials older than 7 days SHOULD be cleaned from shared folders.

### mkdir, delete, rename

    > {"op":"mkdir","path":"Inbox/new"}                      < {"ok":true}
    > {"op":"delete","path":"Inbox/old"}                     < {"ok":true}     recursive for directories
    > {"op":"rename","path":"Inbox/a","to":"Inbox/b"}        < {"ok":true}     never replaces: exists

For `rename` both the source and the target share MUST be `full`.
`delete` MUST remove a link itself, never the target's content.

## 9. Several connections

For big transfers a client SHOULD use up to 3 connections and split the file list between them
(largest first, small ones in batches). One file is never split.

## 10. Shared look

Paired devices may share their look: `{"theme":"royal","background":"dots","sounds":true,"at":1766400000}`.
`at` is when a user last changed it. Sent in `hello` by the server and through

    > {"op":"look","look":{...}}
    < {"look":{...}}          whichever is newer; equal "at": the server's

Each side adopts the newer one if its user left "same look on paired devices" on. Unknown theme or
background ids are ignored. `at` more than one day in the future is ignored. **Nothing else is ever
synchronised**: not folders, modes, allowed networks, name or password.

Themes: `royal midnight lagoon forest dusk graphite`. Backgrounds: `none dots waves veil`.

## 11. Optional abilities

A device lists what it understands beyond sections 6 to 10 in `hello`, in both directions:
`"can":["note","thumb","find","qr"]`. Missing means none; unknown entries are ignored. A client MUST NOT
send an operation the other side did not list. A device without one answers `badrequest`, as for any
unknown operation. Everything here except the QR form of `pair` needs an authenticated connection.

### note

A short text or link the user sent on purpose.

    > {"op":"note","text":"https://example.com"}             < {"ok":true}

1 to 65536 bytes of UTF-8 after removing control characters other than newline and tab; otherwise
`badrequest`. More than 20 notes a minute from one device: `busy`. The text is never logged or written
to disk. A link is never opened without the user, and only `http` and `https` are offered.

### thumb

    > {"op":"thumb","path":"Photos/a.jpg","max":256}
    < {"size":18231}
    < D D D ...            exactly size bytes, one JPEG
    < {"done":true}

`max` (64 to 512, required) bounds the longer side. `size` is at most 262144; a client closes on more. Rights as for
`get`. No picture can be made (not a picture, over 100 MB, over 100 megapixels, damaged, or stored only in a cloud):
`notfound`. The server makes at most 2 at a time for one device, more get `busy`. The client treats the bytes as untrusted.

### find

    > {"op":"find","path":"Photos","text":"tatry"}
    < {"items":[...],"more":false,"cut":true}

Files and folders under `path` whose own name contains `text`, ignoring case and accents. Same answer shape
and rules as `tree`, `name` relative to `path`; `path` may be `""` for all shares, names then start with the
share. `text` has 1 to 100 Unicode
code points. A share whose own name matches is a result too, and a `path` that is a file is matched like in `tree`. The server stops after 500 results or 10 s and then sets `"cut":true`
in the last frame; otherwise `cut` is left out.

### Pairing by QR code

B shows a code, A scans it. The text is `wfs:1:<addr>:<port>:<fpB, 64 hex>:<secret, 32 hex>` with 16 random
bytes as the secret. A connects anonymously, MUST compare B's `fp` with the code before sending any frame,
then

    > {"op":"hello",...}   < {...}
    > {"op":"pair","cert":"<base64>","proof":"<hex HMAC-SHA256(secret, 'wfs-qr' || fpA || fpB)>"}
    < {"ok":true}

Both store the other as in section 7, close, and A reconnects with its certificate. Showing the code and
scanning it are the two confirmations, so no digits are compared. The secret lives while the code is on
the screen, at most 120 s, and works once: the first `proof` uses it up whether right or wrong. A wrong
one counts as a failed attempt with the pauses of section 7. No code on the screen: `rejected`. Compare in
constant time; a malformed `proof` is a wrong one. While B pauses or another pairing runs it answers `busy` and the
code stays valid. The secret is never logged. A MUST refuse an address outside its current local network.

## 12. Test vectors

    Na = 00 01 02 … 1f          Nb = 20 21 22 … 3f
    fpA = 32 × aa               fpB = 32 × bb
    commit, code and partial name: see tests/vectors.json
