# netbox-mermaid — Agent Operating Guide

Adapted from the sibling `../netbox-database` plugin (same engineering + test discipline),
re-targeted to a **meta / visualization** role. Unlike its lineage, this plugin has **no models,
no migrations, no forms/tables/filtersets** — instead a **collectors** package, a **builder**, a
**sanitizer**, a UI **view + template**, and a REST **APIView**.

`netbox-mermaid` is an **AGPL-3.0** NetBox 4.6 plugin: it introspects the **entire NetBox
source-of-truth** and renders it as one readable, well-structured **Mermaid** `flowchart` — in the
UI and as a source-string REST API. See **DESIGN.md** for the render pipeline, the collector
registry, the builder, the sanitizer threat-model, and verification owed.

**No hard dependencies — introspection design.** `required_plugins = []`. Every in-house plugin is
an OPTIONAL source: one collector per source, each guarded by `apps.is_installed(<app_label>)` + a
guarded import, so an absent plugin is a **graceful skip**, never an error. Installed alone, the
plugin renders the core-only diagram.

**Sanitize = "safe to share publicly."** The `sanitize=True` transform redacts hostnames, IPs,
e-mails, secret refs, tenant names, and pks to deterministic generic per-kind labels **before**
render, preserving structure + kinds + relationships and node/edge counts. It is the load-bearing
safety feature — never weaken it.

---

## Key Directives / Rules

### DO, ALWAYS:
- Keep the plugin **model-free**. If you find yourself adding `models.py` / a migration, stop — this
  plugin reads existing objects, it does not own data.
- Add a new **diagram** source as a **one-file drop-in**: a `Collector` subclass in `collectors/`,
  guarded by `app_label`, registered in `registry.py`. Import the source's models **inside**
  `collect()`, never at module top. Any new `kind` needs a colour in `builder._KIND_COLORS` **and** a
  distinct abbreviation in `sanitizer._ID_ABBR` (+ a `_GENERIC_LABEL`).
- The **report** needs **no** per-plugin code — it introspects generically. A new `netbox_*` plugin
  and all its models appear in the report automatically. Keep it that way: never hand-write a report
  serialiser for one model. The diagram is curated (topology only); the report is exhaustive (all
  fields) — put per-row detail omitted from the diagram there, not in a bloated collector.
- A cluster's site is `cluster._site` (NetBox >= 4.2 `CachedScopeMixin`); never `cluster.site` /
  `cluster__site`, which raise FieldError. `safe_collect` logs a failing collector instead of hiding it.
- A collector reads its plugin's fields by name, so a rename or removal in that plugin breaks it, and `safe_collect`
  turns the break into an empty section on prod. Every collector that reads a plugin's own fields gets a DB test in
  `tests/test_collectors.py` (`PluginReaderDriftTest`) that calls `collect()` directly, and a plugin field change
  lands with this repo's collector change (card 593: N3 renamed reticulum's host fields, N2 made webserver's
  `cert_ref` the `certificate` FK, now drawn as a `tls` edge to the pki cert).
- `Scope.view` picks which collectors run (`Collector.views`); `Scope.tenant_id` filters every host
  through `includes_device` / `includes_vm`, so a collector that uses them needs no tenant code.
- Draw **containment as nesting, not edges** (tenant box → site → location → host → guest/service)
  and keep edges for real relationships (cables and network attachments as `style="line"`,
  integrations, mirrors) — an operator must be able to trace what connects to what, so never trade
  a connection line away for compactness. Judge every layout change by rendering a real tenant's
  views to PNG and reading them as the IT tech who has to use them: one-strip widths, spaghetti,
  untraceable connections or unlabeled boxes are bugs.
- Reconstruct cross-plugin node ids via `nid(prefix, pk)` — never import a peer collector. A dangling
  edge (owning plugin absent) is dropped by the builder; that is the intended graceful behavior.
- Escape every label through `builder.escape_label`; emit only labels into Mermaid, never `raw_attrs`.
- Any time you modify a source file, extend its test under `netbox_mermaid/tests/` **without mocks**
  so `manage.py test netbox_mermaid` discovers it, and update co-located `.md`.
- **SPDX header on every source file**: `# SPDX-License-Identifier: AGPL-3.0-or-later`.

### DO NOT, EVER, UNDER ANY CIRCUMSTANCE:
- Add a hard dependency on any in-house plugin, or import a plugin's models at module top level.
- Weaken the sanitizer: never let a real hostname, IP, e-mail, secret ref, tenant name, or pk reach
  the sanitized output; never break its determinism or its count-preservation guarantee.
- Load `mermaid.min.js` from a CDN or add inline `<script>`/`onclick` — NetBox's CSP forbids it;
  vendor the asset locally and keep JS in the static init file.
- Make assumptions, or answer with "is likely" / "probably" / "might be".
- Use frame-local / thread-local state instead of passing data via parameters.
- Skip a failing test; keep a broken path as a fallback; re-implement a function in a second place.
- **Mock the database, the ORM, or the NetBox API test client.** Tests run against a **real test
  database** with real `dcim.Device` / `virtualization.VirtualMachine` (+ sibling rows when installed).

### Python / Django Guidelines:
- Package-relative imports inside `netbox_mermaid` (`from .builder import build_diagram`); core/
  sibling models use the real path **inside** the collector method (`from dcim.models import Device`).
- `from __future__ import annotations`; type every signature; `X | None` over `Optional`.

---

## Architecture (NetBox 4.6 plugin, model-free)

| File | Responsibility |
|------|----------------|
| `__init__.py` | `PluginConfig` — name `netbox_mermaid`, `base_url='mermaid'`, min/max 4.6, `required_plugins=[]` |
| `collectors/base.py` | `Node` / `Edge` / `Scope` dataclasses, `nid()` id scheme, `Collector` base + `safe_collect` guard, host-resolution helpers |
| `collectors/core.py` | always-on core: Site / Device / VM / Tenant (drawn in every `view`) |
| `collectors/physical.py` | `view` physical / all: VM → hosting device (`runs on`), device ↔ device cables |
| `collectors/logical.py` | `view` logical / all: VLAN containers holding their prefixes; host → VLAN by interface assignment and by address |
| `collectors/{services,hostrole,database,webserver,wordpress,ai,pki,email,federation,cloudflare,lb_acl,pf,dhcp,datalink,wireguard,reticulum,meshcore,zfs,guests}.py` | one optional source each (guarded on `app_label`) |
| `collectors/registry.py` | `COLLECTORS` list + `collect_all(scope)` — the diagram extension point |
| `builder.py` | assemble → Mermaid `flowchart TD` (subgraph nesting, classDef/shape, escaping); `build_diagram(scope, sanitize)` orchestrator |
| `sanitizer.py` | `Sanitizer` — public-safe deterministic redaction. Every emitted `kind` needs a **distinct** `_ID_ABBR` (the counter is per-kind; a shared abbr mints colliding synthetic ids) — `tests/test_collectors.py` enforces this |
| `report/introspect.py` | **generic** SoT introspection: walks every model of the core apps + every installed `netbox_*` plugin, serialises all fields → one JSON-safe dict. No per-plugin code |
| `report/toon.py` | standalone TOON encoder (no NetBox imports) — tabular uniform-object arrays, inline primitive arrays, `-` list fallback |
| `report/render.py` | `render_report(data, fmt)` → `(content, content_type, filename)` for markdown / json / toon |
| `views.py`, `urls.py`, `navigation.py` | UI pages (`PluginMenu` "SoT Diagram" + "SoT Report") |
| `templates/netbox_mermaid/{diagram,report}.html` | detail pages (extend `base/layout.html`) |
| `static/netbox_mermaid/mermaid.min.js`, `diagram-init.js` | vendored renderer + CSP-safe init |
| `api/views.py`, `api/urls.py` | DRF `APIView`s → `diagram/` (`{mermaid, …counts, sanitized}`) + `report/` (raw content-typed markdown/json/toon) |

---

## Testing (NO MOCKS — real DB, NetBox test framework)

- `tests/test_builder.py`: real Site/Device/VM graph → `flowchart` header, node ids/labels, subgraph
  nesting, label escaping; a plugin assertion guarded behind `apps.is_installed(...)`.
- `tests/test_sanitizer.py`: seeded graph → asserts **none** of the real hostnames/IPs/secret-refs
  survive, the same real value maps to the same generic label (determinism), and node/edge **counts**
  are preserved. Pure (`SimpleTestCase`).
- `tests/test_api.py`: `GET /api/plugins/mermaid/diagram/` (+ `?sanitize=true`) → 200, non-empty
  `mermaid`, integer counts, `sanitized` echo.
- `tests/test_collectors.py`: registry wiring + guarded-skip safety; **kind-id abbreviation
  uniqueness** (guards the synthetic-id-collision class of bug).
- `tests/test_toon.py`: TOON encoder units (tabular / inline / fallback / quoting) — pure, no DB.
- `tests/test_report.py`: `build_report` over a real graph → structure, exhaustive field capture,
  redaction/coercion helpers, markdown/json/toon render.
- `tests/test_report_api.py`: `GET /api/plugins/mermaid/report/` per format → content-type, parseable
  JSON, seeded object present, download disposition, auth gate.
- **Run**: `python /opt/netbox/app/netbox/manage.py test netbox_mermaid --keepdb -v2`.
- **Verification owed (no NetBox env in the build host):** the full test run, plus a **live UI
  render** confirming the vendored `mermaid.min.js` draws under NetBox's CSP. `py_compile` passes on
  every module today. Never skip a failing test — fix the root cause.

---

## Licensing
- **AGPL-3.0-or-later**, SPDX header in every file (SOP → *Code Quality and Testing*).

## Gate and ratchets

Never run lint, type checks or tests on the desktop. The gate runs on a build runner under a Chief of Staff GO, on an
ephemeral NetBox at prod's release with every SI 186 plugin loaded (SOP *Testing a NetBox Plugin on a Build Runner*),
in two tiers; the slow tier runs only once the fast tier is green at that SHA.

- **Fast:** `tools/test_ratchet.py`, `ruff format --check` (zero diff, hard), then the measured metrics: `ruff check`,
  `basedpyright --strict` (app and tests counted apart), `--verifytypes` (needs `netbox_mermaid/py.typed`), `vulture
  --min-confidence 80` and `tools/ratchet.py scan`; then `tools/ratchet.py check fast`.
- **Slow:** `makemigrations netbox_mermaid --check --dry-run`, the suite under coverage (`[tool.coverage]` in
  `pyproject.toml`), then `tools/ratchet.py check slow` and `final`.

`.ratchet-baseline.json` holds every metric; a metric may improve and never regress. The gate never writes the
baseline: a seed or an improvement fails the run with the whole baseline printed between `RATCHET_BASELINE_BEGIN` and
`RATCHET_BASELINE_END`, and that block is committed as the new baseline. `tools/ratchet.py` and `tools/test_ratchet.py`
are byte-identical copies of netbox-host's reference (checked by md5); change them there first.
