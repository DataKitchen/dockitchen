"""0.7 (P11): Save as pack… and Share pack in a browser. Settings' reviewer row opens the dialog with that reviewer
ticked; Check shows the files and what was taken out, Save pack writes packs/<name>/, Share pack pushes it to a local
bare repo (never a real host), and Settings then lists it under Packs you made. The Templates page has the button too."""
from __future__ import annotations

import subprocess

from dockitchen.packs import manifest

from .browser import open_app
from .test_settings_page import git, own  # noqa: F401 - the fixture


def test_save_as_pack_then_share(page, own, tmp_path):  # noqa: F811
    fx, p = own                     # (CI's $DOCKITCHEN_LEAK_WORDS reach the server too; nothing here holds one)
    reviewer = fx.root / git(fx.root, "ls-files", "*reviewers/editor.md").splitlines()[0]
    reviewer.write_text("model: some-model\n" + reviewer.read_text())
    git(fx.root, "commit", "-qam", "a reviewer with its own model", env=fx.env)
    open_app(page, p, "/settings")
    page.click("button[aria-label='Save editor as a pack']")
    page.wait_for_selector(".pkdlg .pk-pick input")
    assert page.is_checked(".pkdlg input[value='reviewers/editor']")
    assert not page.is_checked(".pkdlg input[value='voices/house']")
    assert page.is_disabled(".pkdlg .btn.pri")                         # nothing is saved before a check
    page.fill(".pkdlg .field:first-of-type input", "editor-pack")
    page.click(".pkdlg .btn:has-text('Check')")
    page.wait_for_selector(".pkdlg .pk-ok")
    text = page.text_content(".pkdlg .pk-out")
    assert "personas/reviewers/editor.md" in text and "its model: line" in text
    assert not (fx.root / "packs").exists()
    page.click(".pkdlg .btn.pri")
    page.wait_for_selector(".pkdlg .btn:has-text('Share pack…')")
    assert manifest.read(fx.root / "packs" / "editor-pack")["contents"] == {"reviewers": ["editor"]}

    remote = tmp_path / "share.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    page.click(".pkdlg .btn:has-text('Share pack…')")
    page.wait_for_selector(".pkdlg input[placeholder^='git@']")
    page.fill(".pkdlg input[placeholder^='git@']", str(remote))
    page.click(".pkdlg .btn:has-text('Share pack')")
    page.wait_for_function("() => /Shared v1\\.0\\.0/.test(document.querySelector('.pkdlg .pk-out').textContent)")
    assert git(remote, "tag") == "v1.0.0"
    page.keyboard.press("Escape")
    assert page.query_selector(".pkdlg") is None

    open_app(page, p, "/settings")
    page.wait_for_selector(".pk-panel")
    assert "Shared v1.0.0" in page.text_content(".pk-panel")

    open_app(page, p, "/templates/post")
    page.wait_for_selector("button[aria-label='Save Post as a pack']")
