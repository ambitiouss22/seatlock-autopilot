from scripts import check_secrets

# Built here so this file does not itself look like it holds a key.
FAKE_KEY = "rzp_" + "test_" + "A1b2C3d4E5f6G7"


def test_reports_the_pattern_but_never_the_value(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TOOL_KEY", "my-own-tool-key")
    path = tmp_path / "notes.txt"
    path.write_text(f"key = {FAKE_KEY}\nsend my-own-tool-key\nnothing here\n", encoding="utf-8")
    assert check_secrets.main([str(path)]) == 1
    output = capsys.readouterr().out
    assert "notes.txt:1  razorpay-key" in output and "notes.txt:2  your-TOOL_KEY" in output
    assert FAKE_KEY not in output and "my-own-tool-key" not in output


def test_never_opens_secret_files_and_honours_gitignore(tmp_path):
    (tmp_path / ".gitignore").write_text("*.ps1\nsamples/\n!keep.ps1\n", encoding="utf-8")
    (tmp_path / "samples").mkdir()
    for name in (".env", ".env.example", "key.txt", "a.db", "run.ps1", "keep.ps1",
                 "samples/s.json", "code.py"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    found = {p.name for p in check_secrets.project_files(tmp_path)}
    assert found == {".gitignore", "keep.ps1", "code.py"}
