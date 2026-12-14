import os

from silvermine import cli


def _run_main(monkeypatch, tmp_path):
    monkeypatch.setattr("silvermine.pipeline.run", lambda run_file, output_root: None)
    cli.main(["run", str(tmp_path / "run.jsonc"), "--output-root", str(tmp_path / "out")])


def test_main_loads_env_file_without_overriding(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "# comment\n"
        "NO_EQUALS_LINE\n"
        'CLI_TEST_NEW="quoted"\n'
        "CLI_TEST_BARE=bare\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CLI_TEST_NEW", "existing")
    monkeypatch.delenv("CLI_TEST_BARE", raising=False)
    _run_main(monkeypatch, tmp_path)
    assert os.environ["CLI_TEST_NEW"] == "existing"
    assert os.environ["CLI_TEST_BARE"] == "bare"


def test_main_without_env_file_is_a_no_op(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CLI_TEST_MISSING", raising=False)
    _run_main(monkeypatch, tmp_path)
    assert "CLI_TEST_MISSING" not in os.environ
