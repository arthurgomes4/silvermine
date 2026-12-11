import os

from silvermine import cli


def test_load_env_reads_dotenv_without_overriding(monkeypatch, tmp_path):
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
    cli._load_env()
    assert os.environ["CLI_TEST_NEW"] == "existing"
    assert os.environ["CLI_TEST_BARE"] == "bare"


def test_load_env_without_dotenv_is_a_no_op(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CLI_TEST_MISSING", raising=False)
    cli._load_env()
    assert "CLI_TEST_MISSING" not in os.environ
