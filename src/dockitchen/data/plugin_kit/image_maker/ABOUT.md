## What it does

An **image maker** draws the picture for an `image` step: the step's `backend: images/{{name}}` names it.
`generate(prompt, start_image, out_path)` writes a PNG to `out_path` and returns
`ImageResult(path, record)`; the record is kept in the run's log. This starter paints a plain square in a colour
picked from the prompt, with nothing but the standard library, so it works with no account. Replace `generate()` with
a call to your image service (read its key with `dockitchen.keys.get(...)`), and raise
`dockitchen.backends.images.NoImageBackend` with the reason when it cannot make a picture.
