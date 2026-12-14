# Images from the app: add your own, or make one

Date: 2026-12-14. Status: approved 2026-12-14.

## Intent

In the app's draft panel, a writer can put a real image into a document without leaving the app or asking an agent in
a terminal. Two ways:

1. **Add image**: bring an image you already have (a file on your computer, a screenshot on the clipboard, or a URL).
2. **Make image**: describe a picture, and the workspace's image maker draws it. A maker is a step plugin the
   workspace names; for example, one that has the model write an on-brand HTML figure and renders it to PNG.

Why: today a request for an image in a comment ("add a picture of X", "use the screenshot from post Y") becomes a text
revise, and a revise can only write a placeholder such as `![...](images/out/[image file needed])`, which shows as a
blank gap. In practice writers then place every image by hand from a terminal.

## Goals

- From the draft panel, on any paragraph or image: **Add image** (file, paste or URL) and **Make image** (a description).
- The image shows in the draft as soon as the step finishes, is saved in the document's `images/out/`, and survives a
  replay: it is a recorded step like any other, never a change under `build/`.
- A missing image is visible: a placeholder shows as a "Missing image" box with Add image and Make image on it, not
  a blank gap.
- Make image on an image the maker made redraws it from a new description (a redo).
- Works for any workspace. What Make image draws with is set in two places: a template's `image_maker:` (for the
  documents made from it) or company-wide in `defaults.image_maker` (the workspace file or the org pack). The
  template's wins; with neither, Make image is not offered. (Asked for 2026-12-14.)

## Non-goals

- A built-in AI image model (cartoons, illustrations). A later piece; it would be another image maker, so Make image's
  dialog must not need to change for it.
- Image editing in the app (crop, resize, annotate).
- Reading image requests out of free-text comments and routing them automatically.

## Anti-goals (would be a failure even if it works)

- An image that shows in the app but is lost on replay, or that lives only under `build/`.
- A revise step that still writes `[image file needed]` or another broken image path into the text.
- Make image costing model calls without the writer seeing the most it can cost first.
- Fetching a URL turning the app into a way to reach the machine's local network.

## Constraints (from the code as it is)

- A hand edit (`action: edit`) whose text holds several blocks replaces the target with all of them; the first keeps
  the target's id and the rest get new ids (`_edit`, `_finish_ids`). So "after this paragraph" is an edit whose text
  is the paragraph plus the image line, and "replace" is an edit whose text is the image line. No new step kind.
- Step plugins (`action: plugin`, a `plugin.yaml` manifest, `dockitchen.step_api`) can ask the engine for model calls
  (`model_cb`, roles `writer reviewer meta-review design template`) and save assets; today `{python}` is always
  dockitchen's own interpreter, and assets stay under `build/` (`_link_saved_images`).
- `dockitchen.step_api` uses only the standard library.
- Element ids: an image is `img:<name>`; since 0.2.8 an image that took a paragraph's id keeps it as `<!-- p:pN -->`.
  `--scope image` accepts only `img:` targets today; `--scope paragraph` accepts `p<n>`.
- App actions are CLI commands run by `app/api/actions.py`; bodies are JSON of at most 1 MB (`security.MAX_BODY`); free
  text goes to the command in a file; identifiers are checked against patterns; a document saved by a newer dockitchen
  takes no change (409).
- The workspace file and the org pack merge a `defaults` map (it already holds `defaults.voice`).

## Approaches considered

For making pictures: (A) the model writes an on-brand HTML figure that is rendered to PNG: no new account, exact brand
and spelling, good for diagrams and cards, weak at drawings; (B) an AI image model: real illustrations, but a new key,
per-image cost, brand drift and garbled words; (C) both in one dialog. **Chosen: bring-your-own plus A**, with A
supplied by the workspace's maker plugin; B is a non-goal.

For where Make image's drawing lives: **(i) a step plugin named by the workspace (chosen)**, so the engine and app stay
generic; (ii) an image backend in the engine (rejected: brand code in the engine, and backends cannot ask for model
calls); (iii) agents writing image scripts in a terminal (the status quo; it stays for hand-made image sets).

## Design

### In the draft panel

Beside the floating **Comment** button that follows the hovered paragraph, two more: **Add image** and **Make image**
(Make image only when the workspace has a maker). A placeholder renders as a dashed box with its description and the
same two buttons:

```
 ┌──────────────────────────────────────────────┐
 │  Missing image                                │
 │  a contract written as a YAML file            │
 │  [ Add image ]  [ Make image · up to 2 calls ]│
 └──────────────────────────────────────────────┘
```

**Add image** dialog: drop a file, paste from the clipboard, or paste a URL; alt text (required; prefilled from a
placeholder's description); caption (optional); where: *after this paragraph* (default on a paragraph) or *replace this
image* (default on an image or placeholder). Add puts it in at once (no model call).

**Make image** dialog: what the picture should show (prefilled from a placeholder or the image's alt text), where, and
the cost line "Up to N model calls" where N is the maker's `max_calls` (default 1). It runs as a job; the draft shows
the image when the job finishes.

Both appear only where the draft panel can change the document today (latest draft, writable, not locked).

### What gets recorded

- **Add image**: the file is saved as `images/out/<doc>-<slug>.<ext>` (slug from the alt text, `-2`, `-3` if taken) and
  committed with the step; the step is a hand edit as described under Constraints, so it replays with no model call.
- **Make image**: a plugin step (`action: plugin`, `plugin: <maker>`, the target, `params: {where: after|replace}`, the
  description as the step's note).

### Engine and CLI

- `dockitchen add-image <doc> --target <id> (--file <path> | --url <url>) --alt <text> [--caption <text>]
  [--where after|replace]`: checks and stores the file in `images/out/`, then records and runs the edit step. Prints
  the usual `step <id>: <folder>` line. The app's `image.add` calls it.
- Edit targets: `--scope paragraph` accepts an image with a paragraph id; `--scope image` accepts `img:` ids as today.
- **Images from plugins land in `images/out/`**: after a plugin step, each asset that the returned document uses as an
  image is copied to `images/out/<doc>-<first 10 hex of sha256>.<ext>` and the document points there. The plugin's
  other assets stay in its run folder.
- **Plugin interpreter**: a step manifest may say `venv: <name>`; the engine runs `{python}` as that workspace venv and
  puts dockitchen's package folder (for `step_api`) and the workspace's `plugin_pythonpath` on `PYTHONPATH`. A missing
  venv stops the step naming it and the workspace's known venvs. The manifest file is already a trusted item, so the
  name is covered by the trust check.
- **Plugin `max_calls`** in the manifest (integer, default 1): the app's estimate for Make image.
- **Replay**: a Make image step replays like other model steps: reused unless stale (description, target, parent or
  the maker's code changed). When it runs again it is a fresh call, and a different picture gets a new content-named
  file.
- **Placeholders, not broken paths**: the draft, revise, rewrite and apply-review prompts say: when the text needs an
  image you cannot make, write a placeholder (`<!-- img:<name> placeholder -->` then `![<what it shows>](pending)`),
  never an image line with an invented path. After those steps, any paragraph that is only `[image needed: …]` /
  `[image … needed …]`, and any image whose path contains `[`, becomes such a placeholder with that description.

### Server side (app)

- `POST /api/docs/{doc}/image.add`: JSON `{target, alt, caption?, where, file: {name, data_base64}} | {..., url}`; a
  route-specific body limit of 14 MB (10 MB of image). Checks: type is PNG, JPEG, WebP or GIF by its first bytes
  (SVG refused: it can carry script); at most 10 MB; target exists in the current draft.
- URL fetches (in `add-image`): http and https only; every address the host resolves to, and every redirect's (at
  most 3), must be public (not loopback, private, link-local, multicast, reserved); 20 s timeout; the same type and
  size checks on the bytes.
- `POST /api/docs/{doc}/image.make`: `{target, description, where}`; a job of `add <doc> plugin --plugin <maker> …`
  then `run`, with the estimate `max_calls`; 400 when the document has no image maker (its template's
  `image_maker:`, else `defaults.image_maker`).
- Both 409 when the document was saved by a newer dockitchen, like the other actions; `can()` reports `image.add`
  always and `image.make` only with a maker, so the canvas shows the buttons accordingly.

### After an image is added or made

A design review is offered as today (`review --reviewers <a design reviewer>`); nothing runs automatically.

## Testing

- Engine: `add-image` after a paragraph and replacing a placeholder (round-trip, replay with no model call, ids);
  URL guard refusals; plugin `venv` resolution and missing venv; plugin image assets copied to `images/out/`; the
  placeholder clean-up.
- App (Playwright, `tests/app/`): Add image from a file and from a URL (a local test server, and a refused private
  address); Make image with the fake backend and a test maker; the Missing image box; no Make image without a maker;
  409 on a newer document; the body limit.

## Left to the builder

- The dialogs' layout and wording within the app's existing style (`tests/app/mockup/` for spacing and buttons).
- File naming details beyond the rules above.
