# xml2cli

Bidirectional NETCONF XML ↔ CLI converter driven by official YANG tree models.

## Bundled board families

| Family | Boards | CLI style |
|--------|--------|-----------|
| **IHUB** | LANT-A, LMNT-A/B/C/D | `configure ...` |
| **NT** | LANT-A, LBNT-A, LDNT-A, LMNT-A/B/C/D | `system ...`, `nokia-debug ...` |
| **LT** | LLLT-A, LWLT-C, LGLT-D | LT roots + `onus onu <name> fromroot ...` |

YANG models live in `yang_model/`. Compiled schemas in `yang_schema/` (build step below).
`yang_model/boards.json` lists the bundled boards and is also the fallback for
older snapshots without a board manifest.

## Managing boards

Open **板卡管理** in the header, search by model (for example `LGLT-E`), check
models to add or uncheck them to remove, then click **保存并应用**. The list
comes from Nokia's overview and tree directory. Only IHUB, NCY-SHELF (NT)
and NCY-LT models are offered. Keep at least one model in each family.
An LT model selects the schema; choose the actual chassis slot separately.

Saving uses the same authorization as **更新模型** and affects all users.
It syncs the selected set to the server's current build. NT and LT require
standard and full trees; IHUB uses the standard tree for both modes. The
selection, trees and compiled schemas switch together only after validation.
The active list is stored in `.yang-releases/<release-id>/yang_model/boards.json`.
Future model updates preserve it. No manual edits or restarts are needed.
The submitting page refreshes its board selector; refresh other open tabs.
If a preferred model is removed, automatic detection uses the first remaining
model of that family. Select a specific board for model-specific commands.

## Install

```bash
pip install -e ".[dev]"
```

## Build schemas (required for configuration writes and XML → CLI)

```bash
PYTHONPATH=. python -m xml2cli build-schemas
# single board: --board LWLT-C
# full tree:     --yang-tree all   # writes yang_schema/{family}/{board}.all.json
```

## CLI Usage

```bash
# XML → CLI (auto-detect board)
xml2cli xml2cli input.xml

# CLI → XML RPC
xml2cli cli2xml "classifiers classifier-entry eg0 ..." --profile LWLT-C

# Start web UI
xml2cli serve --host 0.0.0.0 --port 8888
# HTTPS (needed for one-click paste from clipboard when using LAN IP, not localhost):
# openssl req -x509 -newkey rsa:2048 -keyout key.pem -out cert.pem -days 365 -nodes -subj /CN=localhost
# xml2cli serve --host 0.0.0.0 --port 8888 --ssl-certfile cert.pem --ssl-keyfile key.pem
```

Web UI: **Paste** reads the system clipboard when the browser allows it (HTTPS or `http://127.0.0.1`). Plain `http://<LAN-IP>` cannot auto-paste in modern browsers; use Ctrl+V in the input box or HTTPS as above.

NETCONF ports follow chassis layout: **831** IHUB, **832** NT, **833–848** LT slots 1–16. CLI SSH uses port **22**.

Legacy profile names still map: `831-ihub` → `IHUB-LMNT-A`, `832-nt` → `NT-LMNT-A`, `833-LT-1` → `LWLT-C` (port 833).

## Updating YANG models

The header shows the installed four-digit release (`2609` for `ls2609.421913`).
Opening the page only reads local metadata. The bundled version is an estimate
based on the archived Nokia directory listing; the first update verifies it
against the downloaded trees. Modified local trees show `未知` if their hashes
no longer match the manifest.

Click **更新模型** on the server's localhost web UI. By default, only loopback
clients can start updates. For remote access, set `XML2CLI_YANG_UPDATE_TOKEN`
in the service environment and restart the service. The dialog then requires
that token for all updates. Use HTTPS or an SSH tunnel for remote access;
don't expose a loopback-only instance through an unauthenticated proxy.

For a private service, setting `XML2CLI_YANG_ALLOW_NO_TOKEN=1` and unsetting
`XML2CLI_YANG_UPDATE_TOKEN` allows **anyone who can reach the service** to
update models and change the shared board list. A configured token takes
precedence. Restart the service after changing these settings.

The **server** needs access to the trusted Nokia overview URL configured in
`yang_model/yang_model_link.txt` and its `yang_trees/` directory. Prefer HTTPS
when available. The updater compares complete builds, including changes within
one major release, and uses ETags when provided. It checks all registered trees
and builds both schema variants before switching. A failed update leaves the
previous models active. No manual rebuild or service restart is needed.

The bundled files remain intact. `.yang-releases/current` identifies the active
snapshot containing `yang_model/version.json`, the trees and `yang_schema/`.
The CLI and web service both use this snapshot. The last snapshot is retained;
its ID is recorded as `previous` in the active manifest (`null` for the bundled
version). To revert, stop the service, replace the contents of `current` with
the previous ID or move `current` aside for the bundled version, then start it.

## Lightspan eCLI queries

In **CLI → XML**, enter one `show` per line and click **转换**. Conversion is offline.
To send the generated RPCs, verify the endpoint, fill in the device details and
click **执行查询**. Replies appear under **执行结果**; the output editor keeps
the generated RPCs.

```bash
xml2cli cli2xml 'show hardware-state component state oper-state' --profile NT-LMNT-A
xml2cli cli2xml 'show running-config system hostname' --profile NT-LMNT-A
xml2cli cli2xml 'show xpongemtcont-state gemports gemport' --profile LWLT-C
xml2cli cli2xml 'show state port 1/2/1 oper-state' --profile IHUB-LMNT-A
xml2cli cli2xml 'show configure service vpls 4093' --profile IHUB-LMNT-A
```

- `show <path>` uses `<get>` for state and `<get-config>` from `running` for configuration. `show running-config` reads the entire running datastore; an optional path restricts it to a configuration subtree.
- List keys are positional. `show hardware-state component Chassis state oper-state` selects one component. Omit `Chassis` to request all components with their names. Quote keys with spaces or names that match a child node, e.g. `component "state"`.
- Web/API auto-detection prefers NT for paths shared with LT. For LT, select the board model before conversion and the correct slot before executing. Use a separate batch for each endpoint. A mixed query/write batch or invalid path produces no RPCs.
- Queries read the bundled `yang_model/` trees directly, without rebuilding configuration schemas or fetching device models. Model availability and vendor namespaces can vary by release. Unknown namespace mappings are reported as conversion errors.

## Execution results

**配置下发** and **执行查询** stream per-command results into the right-hand panel.
NETCONF shows formatted XML, including `rpc-error`. SSH shows the command and
device output. CLI success is inferred from the prompt and common error messages,
not a guarantee that a pending change was committed. If a command fails or its
outcome is unknown, remaining commands are skipped. Prior changes are not rolled
back. Check device state before retrying, especially after a connection loss.

Copy, download (`execution.txt`) and clear operate independently of the middle
editor. Common password, secret and key fields are masked in the results, but
review device output for other sensitive data before sharing.

`POST /api/deploy/stream` accepts the same body as `/api/deploy` and returns
newline-delimited JSON events (`start`, `connected`, `running`, `step`, `done`).
Disable response buffering on reverse proxies. Existing JSON clients can continue
to use `/api/deploy`. Never resend a deployment to retrieve missing results.

## Tests

```bash
PYTHONPATH=. pytest -v
node --test tests/results.test.js
```

## Design docs

- Spec: `docs/superpowers/specs/2026-07-31-yang-driven-xml2cli-design.md`
- Plan: `docs/superpowers/plans/2026-07-31-yang-driven-xml2cli.md`
