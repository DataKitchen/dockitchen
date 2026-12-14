# Images from the App Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** From the app's draft panel, a writer can Add image (file, paste or URL) or Make image (a description drawn by the workspace's maker plugin), and the image lands in `images/out/` through a recorded, replayable step.

**Architecture:** Add image is a new CLI command, `add-image`, that stores the file and records an ordinary multi-block hand edit. Make image is an ordinary plugin step naming the document's image maker (its template's `image_maker:`, else the company-wide `defaults.image_maker`). The engine gains three plugin capabilities: a `venv:` interpreter, `max_calls`, and copying image assets into `images/out/`. It also turns broken image requests from writing steps into placeholders. The app adds two routes and the canvas adds two buttons, two dialogs and a Missing image box.

**Tech Stack:** Python 3.11+ (engine, CLI, app server on the stdlib HTTP stack), vanilla JS in `flow_canvas.html` and `app/static/pages/*.js`, pytest + Playwright (`tests/app/`).

**Spec:** `docs/superpowers/specs/2026-12-14-images-from-the-app-design.md`

## Global Constraints

- No organization words or person names anywhere in the repo (`tests/test_leaks.py`); examples use `acme`.
- Images: PNG, JPEG, WebP, GIF only, sniffed from the first bytes; SVG refused; at most 10 MB (10_000_000 bytes).
- `image.add` request body limit: 14 MB (14_000_000 bytes); every other route keeps `MAX_BODY` (1 MB).
- URL fetch: http/https only; every resolved address and every redirect target (at most 3) must be global (`ipaddress.ip_address(a).is_global`); timeout 20 s.
- Added file name: `images/out/<doc>-<slug>.<ext>`, slug from the alt text (`[a-z0-9-]`, at most 40 chars), `-2`, `-3`… if taken.
- Plugin image assets: `images/out/<doc>-<sha256 hex[:10]>.<ext>`.
- Maker setting: a template's top-level `image_maker: <plugin>` wins; else `defaults.image_maker` (workspace file or org pack); else none. Manifest `max_calls`: integer ≥ 1, default 1.
- Placeholder form: `<!-- img:<name> placeholder -->` then `![<description>](pending)`.
- A step command prints `step <id>: <folder>` and supports `--json` with a schema at `src/dockitchen/schemas/json/<command>.json` and a case in `tests/json_cases.py`.
- Changing `flow_canvas.html` means updating its hash and adding a dated note in `tests/test_imports.py` (`ASSET_SHA256`).

## Review Focus

1. **The paragraph is edited by someone else between dialog open and Add**: the edit's `base` is computed when the step is added, so a stale draft must refuse (409/stop) rather than overwrite. Test: Task 3 `test_add_image_refuses_when_target_missing`, and the app 409 in Task 7.
2. **The same image added twice / alt text with only punctuation**: the slug falls back to `image`, and the name gets `-2`. Test: Task 2 `test_store_image_names_and_suffix`.
3. **A URL that redirects to `127.0.0.1` or resolves to both a public and a private address**: refused. Test: Task 2 `test_fetch_refuses_private_redirect` and `test_fetch_refuses_mixed_resolution`.
4. **The maker plugin's venv is missing on this machine** (the org pack names it; the workspace's `venvs` does not): the step stops with a sentence naming the venv and the known ones, and the app shows it. Test: Task 5 `test_plugin_missing_venv_stops`.
5. **A huge pasted screenshot** (over 10 MB): the dialog says so before uploading, and the server returns 413 / a clear error. Test: Task 7 `test_image_add_too_large` and Task 8's dialog check.

---

### Task 1: Hand edits on images that kept a paragraph id

**Files:**
- Modify: `src/dockitchen/engine/runner.py` (`_edit`, `edit_base` only if needed)
- Test: `tests/test_edit_images.py` (new)

**Interfaces:**
- Produces: `dockitchen add <doc> edit --scope paragraph --target pN` works when `pN` is an image element; its text may hold several blocks (paragraph, image, caption) and every block after the first gets a new id (`img:<n>` for images).

- [ ] **Step 1: Write the failing tests** in `tests/test_edit_images.py`, using the engine helpers (`tests/engine_helpers.py`) to make a document whose draft has `<!-- p:p3 -->\n![Old](images/out/old.png)` and a plain paragraph `p2`:
  - `test_edit_replaces_image_with_paragraph_id`: an edit on `p3` with body `![New](images/out/new.png)` gives an element `("p3", "image")` with path `images/out/new.png`.
  - `test_edit_inserts_image_after_paragraph`: an edit on `p2` with body `<p2 text>\n\n![Chart](images/out/c.png)\n*Caption: Sales*` gives `p2` unchanged, then an image with an `img:<n>` id, alt `Chart`, caption `Sales`.
  - `test_edit_on_image_replays_without_model_call`: replaying the document reports 0 model calls and the same `current.md`.
- [ ] **Step 2: Run** `uv run pytest tests/test_edit_images.py -v`. Expected: the first test fails (today the image target's `text` is empty and the replace path assumes a paragraph). Note which fail; the insert case may already pass.
- [ ] **Step 3: Implement** in `_edit`: when the target element is an image, the parsed blocks replace it as they do for a paragraph, and the first block keeps the target id whatever its kind. `edit_base` for an image is the sha of its rendered block (`![alt](path)` plus caption), not of the empty `text`.
- [ ] **Step 4: Run** `uv run pytest tests/test_edit_images.py tests/test_document.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -s -m "Hand edits on an image with a paragraph id replace it, and an edit may add an image after its paragraph"`

### Task 2: Image store and safe URL fetch

**Files:**
- Create: `src/dockitchen/images_store.py`
- Test: `tests/test_images_store.py`

**Interfaces:**
- Produces:
  - `class ImageInputError(ValueError)`
  - `sniff_type(data: bytes) -> str | None` returns `"png" | "jpg" | "webp" | "gif"`.
  - `fetch_url(url: str, *, max_bytes: int = 10_000_000, timeout: float = 20, resolve=socket.getaddrinfo, max_redirects: int = 3) -> bytes`
  - `store_image(doc_root: Path, doc: str, alt: str, data: bytes) -> str` writes the file and returns the doc-root-relative path (`images/out/...`).
  - `MAX_IMAGE_BYTES = 10_000_000`

- [ ] **Step 1: Write the failing tests:**
  - `test_sniff_types`: PNG (`\x89PNG\r\n\x1a\n`), JPEG (`\xff\xd8\xff`), WebP (`RIFF....WEBP`), GIF (`GIF89a`) recognised; `<svg` and random bytes return `None`.
  - `test_store_image_names_and_suffix`: alt `"Six clauses, one YAML file"` → `images/out/doc-six-clauses-one-yaml-file.png`; storing again → `...-2.png`; alt `"!!!"` → `images/out/doc-image.png`.
  - `test_store_refuses_unknown_and_too_big`: SVG bytes and 10_000_001 bytes raise `ImageInputError` with "not a PNG, JPEG, WebP or GIF" / "larger than 10 MB".
  - `test_fetch_refuses_bad_scheme`: `file:///etc/passwd`, `ftp://x` raise.
  - `test_fetch_refuses_private_redirect`: a local `http.server` that answers 302 → `http://127.0.0.1:<port>/x.png`, with `resolve` faked so the first host looks public; raises "not a public address".
  - `test_fetch_refuses_mixed_resolution`: `resolve` returns one public and one `10.0.0.5` address; raises.
  - `test_fetch_ok`: `resolve` faked public, server returns PNG bytes; returns them.
- [ ] **Step 2: Run** `uv run pytest tests/test_images_store.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** with `urllib.request` and a custom `HTTPRedirectHandler` that re-checks each `Location`; connect to the checked address (not a second lookup) by resolving once per hop and passing the checked IP through a custom `HTTPConnection`/`HTTPSConnection` with SNI/Host set to the name. Read at most `max_bytes + 1` bytes.
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -s -m "Image store and a URL fetch that refuses non-public addresses"`

### Task 3: `dockitchen add-image`

**Files:**
- Modify: `src/dockitchen/engine/cli.py` (new `cmd_add_image`, registered next to `add`)
- Create: `src/dockitchen/schemas/json/add-image.json`
- Modify: `tests/json_cases.py` (a case), `docs/reference/commands.md` (the command)
- Test: `tests/test_add_image.py`

**Interfaces:**
- Consumes: Task 1 edit behaviour; Task 2 `store_image`, `fetch_url`, `ImageInputError`.
- Produces: `dockitchen add-image <doc> --target <id> (--file <path> | --url <url>) --alt <text> [--caption <text>] [--where after|replace] [--json]` — stores the file, adds an `edit` step after the current step, runs it, commits like `add`+`run`, prints `step <id>: <folder>`. JSON: `{"code", "step", "path", "lines"}`. `--where` defaults to `replace` when the target is an image, else `after`.

- [ ] **Step 1: Write the failing tests:**
  - `test_add_image_after_paragraph`: after `add-image DOC --target p2 --file x.png --alt "Chart"`, `current.md` has `p2`, then an image with `images/out/DOC-chart.png`; the file exists; `status` shows the new step as current.
  - `test_add_image_replaces_placeholder`: on a document with `<!-- img:hero placeholder -->\n![A hero](pending)`, `--target img:hero` places the image and the placeholder is gone from `status`'s open placeholders.
  - `test_add_image_refuses_when_target_missing`: `--target p99` exits 1 with "target p99 is not in the current draft" and stores no file.
  - `test_add_image_rejects_svg`: exits 1 with the Task 2 message, no step added.
  - `test_add_image_json_shape` via `tests/json_cases.py` (the schema test picks it up).
- [ ] **Step 2: Run** `uv run pytest tests/test_add_image.py tests/test_json_schemas.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `cmd_add_image(args) -> int`: read the current draft, check the target, get bytes (file or `fetch_url`), `store_image`, build the edit body (`after`: target text + blank line + image line [+ caption line]; `replace`: image line [+ caption]), write it to a temp body file, reuse `cmd_add` for `edit --scope paragraph|image` and `cmd_run`; remove the stored file if adding fails.
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -s -m "dockitchen add-image: put a file or a URL's image into a document as a hand edit"`

### Task 4: Placeholders instead of broken image paths

**Files:**
- Modify: `src/dockitchen/engine/prompts.py` (the writing prompts), `src/dockitchen/engine/runner.py` (after draft, revise, rewrite and apply-review outputs)
- Modify: `src/dockitchen/engine/document.py` (new helper)
- Test: `tests/test_image_placeholders.py`

**Interfaces:**
- Produces: `image_requests_to_placeholders(doc: Document, used: set[str]) -> Document` in `engine/document.py`.

- [ ] **Step 1: Write the failing tests:**
  - `test_request_paragraph_becomes_placeholder`: a paragraph `[image needed: cartoon of a contract as YAML]` becomes an image element `img:<n>`, placeholder, alt `cartoon of a contract as YAML`, path `pending`.
  - `test_broken_path_becomes_placeholder`: `![Both parts of a contract](images/out/[image file needed])` becomes a placeholder with alt `Both parts of a contract`.
  - `test_real_images_untouched`: `![x](images/out/x.png)` unchanged.
  - `test_prompts_carry_placeholder_rule`: the revise and draft prompts contain `<!-- img:<name> placeholder -->` and the words "never an image line with an invented path".
  - `test_revise_output_cleaned` (fake backend answering with a `[image needed: …]` paragraph): the step's document has the placeholder.
- [ ] **Step 2: Run** `uv run pytest tests/test_image_placeholders.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the helper (paragraphs matching `^\[image\b[^\]]*\]$` case-insensitive, description after the first `:` else the whole text; images whose path contains `[`) and call it on the writing steps' documents before ids are finished. Add the rule sentence to the shared writing instructions in `prompts.py`.
- [ ] **Step 4: Run** the tests plus `uv run pytest tests/ -k "prompt or revise" -q`. Expected: PASS (update prompt golden files if any test pins the prompt text, noting it in the commit).
- [ ] **Step 5: Commit** `git commit -s -m "Writing steps leave image placeholders, never broken image paths"`

### Task 5: Step plugins: `venv`, `max_calls`, image assets in `images/out/`

**Files:**
- Modify: `src/dockitchen/plugins/schemas/manifest.schema.json` (`venv`: string pattern `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`; `max_calls`: integer ≥ 1)
- Modify: `src/dockitchen/engine/step_host.py` (`command`, `minimal_env`), `src/dockitchen/engine/runner.py` (`_plugin`)
- Modify: `docs/how-to/write-a-step.md`, `docs/reference/plugin-api.md` (the two keys and the images/out rule)
- Test: `tests/test_plugin_images.py` (fixture plugins under `tests/fixtures/`)

**Interfaces:**
- Produces:
  - `step_host.command(manifest: dict, python: str | None = None) -> list[str]` (`{python}` → `python or sys.executable`)
  - `step_host.plugin_env(secrets: list[str], pythonpath: list[str]) -> dict[str, str]` (minimal env plus `PYTHONPATH`)
  - `runner.plugin_max_calls(name: str) -> int` (from the manifest, default 1) for the app's estimate.
  - After any plugin step, image elements whose path is one of the step's assets point at `images/out/<doc>-<sha10>.<ext>` (file copied there).

- [ ] **Step 1: Write the failing tests:**
  - `test_plugin_runs_in_named_venv`: a fixture manifest `venv: alt` whose script prints `sys.executable` into the document; the workspace's `venvs: {alt: <a symlink to the test's own python>}`; the document shows that path.
  - `test_plugin_missing_venv_stops`: `venv: nope` → the step stops with "venv 'nope' is not set in this workspace (known: alt)".
  - `test_plugin_step_api_importable_in_venv`: the venv script imports `dockitchen.step_api` with `PYTHONPATH` only (run with `-I`-free python from a venv without dockitchen installed: create one with `python -m venv` in tmp).
  - `test_plugin_image_asset_lands_in_images_out`: a fixture plugin saves `img-x.png` and returns `![X](img-x.png)`; `current.md` points at `images/out/<doc>-<sha10>.png` and the bytes match.
  - `test_max_calls_default_and_set`: 1 without the key, 2 with `max_calls: 2`.
- [ ] **Step 2: Run** `uv run pytest tests/test_plugin_images.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement**: resolve `venv` through `workspace.settings().venvs` in `_plugin`; pass the interpreter to `command`; `PYTHONPATH` = dockitchen package parent + `settings().plugin_pythonpath`; record `interpreter <path>` in the run lines. After `_link_saved_images` in `_plugin`, copy image assets (by extension png/jpg/jpeg/webp/gif) referenced by image elements to `images/out/` and repoint.
- [ ] **Step 4: Run** the tests and `uv run pytest tests/ -k plugin -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -s -m "Step plugins may name a workspace venv and max_calls; their images land in images/out"`

### Task 6: The workspace's image maker in the document state

**Files:**
- Modify: `src/dockitchen/engine/template_schema.json` (top-level `image_maker`: string, a step plugin name, same pattern as other plugin names)
- Modify: `src/dockitchen/app/docstate.py` (state gains `image_maker: {name, max_calls} | null`)
- Create or modify: an engine helper `image_maker_for(doc: str) -> str | None` (template's `image_maker`, else `settings().defaults.get("image_maker")`), used by docstate and Task 7
- Modify: `src/dockitchen/data/agents/SKILL.md`, `skills/dockitchen/SKILL.md` (Images section: Add image / Make image, `add-image`, the template's `image_maker:` and company-wide `defaults.image_maker`; drop "There is no image service yet")
- Test: `tests/app/test_docstate_images.py` (or the existing docstate test file)

**Interfaces:**
- Consumes: Task 5 `plugin_max_calls`.
- Produces: `image_maker_for(doc) -> str | None`; `state.image_maker` in the doc state JSON the doc page reads; `null` when neither the template nor `defaults.image_maker` names one, or the name is no step plugin.

- [ ] **Step 1: Write the failing tests:** state without the default → `image_maker is None`; with `defaults: {image_maker: acme-figure}` and the plugin registered (`max_calls: 2`) → `{"name": "acme-figure", "max_calls": 2}`; naming an unknown plugin → `None`; a template with `image_maker: acme-other` (registered) beats `defaults.image_maker: acme-figure` for documents from that template, and other documents still get `acme-figure`; a template `image_maker` with no workspace default works on its own; `dockitchen template check` (or the schema test) accepts the key and refuses a non-string.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement** in docstate.
- [ ] **Step 4: Run** them and `uv run pytest tests/test_agent_files.py -q` (the SKILL copies must stay identical). Expected: PASS.
- [ ] **Step 5: Commit** `git commit -s -m "Doc state names the workspace's image maker"`

### Task 7: App routes `image.add` and `image.make`

**Files:**
- Modify: `src/dockitchen/app/api/actions.py` (two routes; module docstring table), `src/dockitchen/app/security.py` (per-route limit), `src/dockitchen/app/bridge.py` (`files` may carry bytes)
- Test: `tests/app/test_image_routes.py`

**Interfaces:**
- Consumes: Task 3 command; Task 6 `image_maker`.
- Produces:
  - `POST /api/docs/{doc}/image.add` body `{target, alt, caption?, where?, file?: {name, data_base64}, url?}` → `{step, path}`; errors 400 (checks), 409 (newer document, or target gone), 413 (body).
  - `POST /api/docs/{doc}/image.make` body `{target, description, where?}` → the job shape of `_job` with `estimate_calls = max_calls`; 400 without a maker.
  - `security.body_limit(path: str) -> int` (14_000_000 for `/api/docs/<doc>/image.add`, else `MAX_BODY`).

- [ ] **Step 1: Write the failing tests:** add from base64 PNG → 200, file under `images/out/`, draft has it; add from a URL served by a local test server (resolver faked public) → 200; `test_image_add_too_large` → 413 for 14_000_001 bytes and 400 "larger than 10 MB" for an 11 MB image in a 14 MB body; SVG → 400; target missing → 409; newer document → 409; `image.make` without maker → 400; with a test maker (a fixture plugin that saves a 1×1 PNG, `max_calls: 2`) → a job whose `estimate_calls == 2` and that ends with the image in the draft.
- [ ] **Step 2: Run** `uv run pytest tests/app/test_image_routes.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement**: decode base64 into a bytes temp file passed to `add-image --file`; `url` passed as `--url`; `image.make` runs `["add", doc, "plugin", f"--plugin={maker}", "--scope=paragraph"|"image", f"--target={t}", "--set", f"where={w}", "--body-file", <description file>]` then `["run", doc, "{step}"]` via `_job`.
- [ ] **Step 4: Run** the tests. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -s -m "App: image.add and image.make"`

### Task 8: Draft panel: buttons, dialogs, Missing image box

**Files:**
- Modify: `src/dockitchen/flow_canvas.html` (buttons beside `pcm` in `showPcm`; dialogs; placeholder rendering in the Markdown renderer near the `![...](...)` branch), `src/dockitchen/app/static/pages/actions.js` (host actions `image.add`, `image.make`), `src/dockitchen/app/static/pages/doc.js` (`can('image.make')` false without `state.image_maker`)
- Modify: `tests/test_imports.py` (hash + dated note), `docs/how-to/use-the-app.md` (a short "Images" section)
- Test: `tests/app/test_image_dialogs.py`

**Interfaces:**
- Consumes: Task 7 routes; Task 6 `state.image_maker`.
- Produces: host actions `image.add` (payload `{target, alt, caption, where, file|url}`) and `image.make` (payload `{target, description, where}`), each returning `{message}` or `{cancelled: true}` like the others.

- [ ] **Step 1: Write the failing Playwright tests:**
  - Hovering a draft paragraph shows Comment, Add image, Make image (Make image absent without a maker).
  - Add image with a file input → the draft re-renders with an `<img>` whose `naturalWidth > 0` after the paragraph.
  - Add image with a URL → same (local server).
  - A file over 10 MB is refused in the dialog before any request ("Images up to 10 MB").
  - A `pending` placeholder renders as `.imgmiss` with its description and both buttons; Add image there replaces it.
  - Make image's confirm shows "Up to 2 model calls" with a `max_calls: 2` test maker; after the job, the image shows.
  - The existing mockup screenshot tests still pass (`tests/app/test_doc_page.py`).
- [ ] **Step 2: Run** `uv run pytest tests/app/test_image_dialogs.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** using the existing dialog helpers (`dlgBtn`, `dlgRow`, `confirmBox` in actions.js) and `appAct`; read files with `FileReader` to base64; paste via the `paste` event on the dialog; refresh the draft the way `comment.add` and `rebuild` do after a change.
- [ ] **Step 4: Run** `uv run pytest tests/app/test_image_dialogs.py tests/app/test_doc_page.py tests/test_imports.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -s -m "Draft panel: Add image, Make image and the Missing image box"`

### Task 9: Whole-suite check

- [ ] **Step 1:** `uv run pytest -q -p no:cacheprovider` (about 25 minutes). Expected: all pass except tests known flaky before this branch; rerun any failure alone before treating it as real.
- [ ] **Step 2:** Commit the spec and this plan (`docs/superpowers/`), then hand the branch to review.
