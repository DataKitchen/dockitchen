"""0.6.5: the plugin samples (scripts/samples.py, the `samples/` workspace). The fake-model run passes, the stand-ins
answer as the services they replace, the demo blog never writes the workspace it copies, and nothing in `samples/`
approves code. CI's `samples` job runs the script itself, with litellm installed and `--strict`."""
from __future__ import annotations

import importlib.util
import io
import json
import shutil
import sys
import urllib.request
from pathlib import Path

import pytest

from dockitchen import portable

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"

needs_posix = pytest.mark.skipif(portable.WINDOWS, reason="the command destination's sample runs sh; Windows is 0.7")


@pytest.fixture(scope="module")
def samples():
    spec = importlib.util.spec_from_file_location("dockitchen_samples_script", ROOT / "scripts" / "samples.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop(spec.name, None)


def lines(report) -> str:
    return "\n".join(f"{r.status} {r.name}: {r.detail}" for r in report.results)


@needs_posix
def test_the_fake_model_samples_pass(samples):
    out = io.StringIO()
    report = samples.run(["fake"], out=out)
    assert report.count("FAIL") == 0, lines(report)
    names = [r.name for r in report.results]
    for kind in ("backend fake", "backend codex-cli", "step plugin sample-step", "image maker sample-image-maker",
                 "destination file", "destination file as HTML", "destination preview linkedin",
                 "destination local-site", "destination webhook", "destination command", "destination website",
                 "notification slack rule", "notification webhook rule", "notification server alert"):
        assert any(kind in n for n in names), (kind, names)
    # litellm is an optional extra: a skip here, a pass in CI's samples job (--strict)
    skipped = [r for r in report.results if r.status == "SKIP"]
    assert all("litellm" in r.name for r in skipped), lines(report)
    assert "PASS  [fake] destination webhook" in out.getvalue()


def test_the_openai_stand_in_answers_like_the_api(samples):
    with samples.StandIns(completion_text="hello") as si:
        req = urllib.request.Request(si.url + "/v1/chat/completions", method="POST",
                                     data=json.dumps({"model": "m", "messages": []}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read())
        assert body["choices"][0]["message"] == {"role": "assistant", "content": "hello"}
        assert body["usage"]["prompt_tokens"] > 0
        assert si.chat == [{"model": "m", "messages": []}]
        hook = urllib.request.Request(si.url + "/hooks/x/y", method="POST", data=b'{"text": "hi"}')
        with urllib.request.urlopen(hook, timeout=10) as resp:
            assert resp.status == 200
        assert si.received("/hooks/x/") == [{"text": "hi"}]


def test_a_fake_pass_without_a_key_skips_the_anthropic_samples(samples, tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    report = samples.Report(out=io.StringIO())
    with samples.StandIns() as si:
        p = samples.Pass("anthropic", samples.MODELS["anthropic"], tmp_path, si)
        p.env["DOCKITCHEN_USER_CONFIG"] = str(tmp_path / "none.yaml")
        assert not samples.run_sample(report, "anthropic", p.backend_model)
    assert report.results[0].status == "SKIP"
    assert "ANTHROPIC_API_KEY" in report.results[0].detail or "anthropic package" in report.results[0].detail


def _source_workspace(samples, base: Path, si) -> Path:
    """A workspace with a drafted document and a remote: a samples pass's copy, after its draft."""
    p = samples.Pass("fake", samples.MODELS["fake"], base, si)
    p.setup()
    p.backend_model()
    return p.ws


@needs_posix
@pytest.mark.parametrize("runs", ["kept", "not in the repo"])
def test_the_demo_blog_publishes_and_never_writes_the_source(samples, tmp_path, runs):
    with samples.StandIns() as si:
        src = _source_workspace(samples, tmp_path / "src", si)
    if runs == "not in the repo":       # a workspace built on a server: the demo replays the document's text
        shutil.rmtree(src / "docs" / samples.DOC / "build")
    before = samples.tree_state(src)
    files = {p: p.read_bytes() for p in src.rglob("*") if p.is_file()}
    report = samples.Report(out=io.StringIO())
    samples.demo_blog(report, src, tmp_path / "demo")
    assert report.count("FAIL") == 0, lines(report)
    assert "replayed" in report.results[1].detail if runs == "not in the repo" else "replayed" not in report.results[1].detail
    assert samples.tree_state(src) == before
    assert {p: p.read_bytes() for p in src.rglob("*") if p.is_file()} == files
    assert "origin" in before["remotes"]
    copy = tmp_path / "demo" / "demo-blog" / "ws"
    assert samples.git(copy, "remote").strip() == ""


def test_the_demo_blog_refuses_a_folder_that_is_not_a_workspace(samples, tmp_path):
    report = samples.Report(out=io.StringIO())
    (tmp_path / "nothing").mkdir()
    samples.demo_blog(report, tmp_path / "nothing", tmp_path / "demo")
    assert report.results[0].status == "FAIL" and "dockitchen.workspace.yaml" in report.results[0].detail


def test_the_samples_workspace_approves_no_code():
    """Approvals live only in the temp folder the samples command makes: a copy of `samples/` trusts nothing."""
    for path in SAMPLES.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            for word in ("DOCKITCHEN_TRUST", "trust.yaml", "trust-all", "approved_by", "sha256:"):
                assert word not in text, (path, word)
    assert not list(SAMPLES.rglob("trust*.yaml"))


def test_every_sample_destination_is_in_the_template():
    import yaml
    template = yaml.safe_load((SAMPLES / "templates" / "sample" / "template.yaml").read_text())
    names = {yaml.safe_load(p.read_text())["name"] for p in (SAMPLES / "destinations").glob("*.yaml")}
    assert names == set(template["destinations"])
