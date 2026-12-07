"""覆盖临时任务退出及外部目录保护。"""
import os
import sys

import pytest

from scripts import workspace_maintenance_20261202 as maintenance


@pytest.mark.parametrize(("system_temp", "exit_code"), [(False, 0), (True, 7)])
def test_only_task_directory_is_cleaned(tmp_path, monkeypatch, system_temp, exit_code):
    repo = tmp_path / "repo"
    repo.mkdir()
    system_base = tmp_path / "system-temp"
    system_base.mkdir()
    retained = system_base / "other-task.txt"
    retained.write_text("keep", encoding="utf-8")
    monkeypatch.setattr(maintenance, "ROOT", repo)
    monkeypatch.setattr(maintenance.tempfile, "gettempdir", lambda: str(system_base))
    child_script = (
        "import os, sys, tempfile\n"
        "from pathlib import Path\n"
        "scratch = Path(os.environ['MED_AUDIT_TASK_TMP'])\n"
        "assert all(Path(os.environ[key]) == scratch for key in ('TEMP', 'TMP', 'TMPDIR'))\n"
        "assert Path(tempfile.gettempdir()) == scratch\n"
        "assert Path.cwd() == Path(sys.argv[1])\n"
        "assert scratch.parent == Path(sys.argv[2])\n"
        "(scratch / 'nested').mkdir()\n"
        "(scratch / 'nested' / 'generated.txt').write_text('temporary')\n"
        "raise SystemExit(int(sys.argv[3]))\n"
    )
    base = system_base if system_temp else repo / "review/.scratch"
    original_temp = os.environ.get("TEMP")
    command = [sys.executable, "-c", child_script, str(repo), str(base), str(exit_code)]

    assert maintenance.run_in_scratch(command, system_temp=system_temp) == exit_code
    assert not list(base.glob("med-audit-task-*"))
    assert retained.read_text(encoding="utf-8") == "keep"
    assert os.environ.get("TEMP") == original_temp


def test_linked_review_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "ROOT", tmp_path)
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    try:
        (tmp_path / "review").symlink_to(unrelated, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"系统不允许创建测试目录链接：{exc}")

    with pytest.raises(OSError, match="工作区临时路径经过链接"):
        maintenance.run_in_scratch([sys.executable, "-c", "raise SystemExit(1)"])

    assert not list(unrelated.iterdir())
