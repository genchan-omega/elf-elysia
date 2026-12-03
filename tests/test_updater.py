"""updater.update() を、一時的な git リポジトリと偽の uv で動かす（ネットワークは使わない）。"""

import asyncio
import subprocess
import time
from pathlib import Path

import pytest

from elf_elysia import updater


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repos(tmp_path: Path):
    """origin（bare）と、それを clone した作業フォルダ（ラズパイ側に相当）。"""
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    author = tmp_path / "author"
    git(tmp_path, "clone", str(origin), str(author))
    for repo in (author,):
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "config", "user.name", "test")
    (author / "a.txt").write_text("1\n")
    git(author, "add", "a.txt")
    git(author, "commit", "-m", "first")
    git(author, "push", "origin", "main")
    pi = tmp_path / "pi"
    git(tmp_path, "clone", str(origin), str(pi))
    return author, pi


def fake_uv(tmp_path: Path, monkeypatch, exit_code: int = 0) -> None:
    script = tmp_path / "uv"
    script.write_text(f'#!/bin/sh\necho fake-uv "$@"\nexit {exit_code}\n')
    script.chmod(0o755)
    monkeypatch.setenv("UV_BIN", str(script))


def push_change(author: Path, text: str) -> None:
    (author / "a.txt").write_text(text)
    git(author, "commit", "-am", f"change to {text.strip()}")
    git(author, "push", "origin", "main")


def test_already_latest(repos, tmp_path, monkeypatch):
    _, pi = repos
    fake_uv(tmp_path, monkeypatch)
    r = asyncio.run(updater.update(pi))
    assert r.ok and not r.changed and r.message == "すでに最新"


def test_update_fast_forward(repos, tmp_path, monkeypatch):
    author, pi = repos
    fake_uv(tmp_path, monkeypatch)
    push_change(author, "2\n")
    r = asyncio.run(updater.update(pi))
    assert r.ok and r.changed and r.message == "更新した"
    assert (pi / "a.txt").read_text() == "2\n"
    assert any("change to 2" in c for c in r.commits)


def test_rollback_when_check_fails(repos, tmp_path, monkeypatch):
    author, pi = repos
    before = git(pi, "rev-parse", "HEAD")
    fake_uv(tmp_path, monkeypatch, exit_code=1)
    push_change(author, "3\n")
    r = asyncio.run(updater.update(pi))
    assert not r.ok and "元のコミットに戻した" in r.message
    assert git(pi, "rev-parse", "HEAD") == before
    assert (pi / "a.txt").read_text() == "1\n"


def test_refuses_local_changes(repos, tmp_path, monkeypatch):
    author, pi = repos
    fake_uv(tmp_path, monkeypatch)
    push_change(author, "4\n")
    (pi / "a.txt").write_text("手元で編集\n")
    r = asyncio.run(updater.update(pi))
    assert not r.ok and "手元で変更" in r.message
    assert (pi / "a.txt").read_text() == "手元で編集\n"


def test_restart_note_roundtrip(tmp_path):
    note = tmp_path / "data" / "restart.json"
    updater.save_restart_note(note, application_id=1, token="t", old="a", new="b")
    assert oct(note.stat().st_mode & 0o777) == "0o600"
    got = updater.pop_restart_note(note)
    assert got and got["new"] == "b" and not note.exists()

    updater.save_restart_note(note, token="t")
    data = note.read_text().replace(str(int(time.time())), "0")
    note.write_text(data)
    assert updater.pop_restart_note(note) is None  # 古いメモは捨てる
