"""为前台命令分配独立的 Med-Audit 临时目录，退出时清理。"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def run_in_scratch(command: list[str], *, system_temp: bool = False) -> int:
    if system_temp:
        base = Path(tempfile.gettempdir()).resolve(strict=True)
    else:
        review = ROOT / "review"
        base = review / ".scratch"
        for directory in (review, base):
            if directory.resolve() != directory:
                raise OSError(f"工作区临时路径经过链接：{directory}")
            directory.mkdir(exist_ok=True)

    scratch = Path(tempfile.mkdtemp(prefix="med-audit-task-", dir=base))
    identity = scratch.stat()
    try:
        env = os.environ.copy()
        env.update(dict.fromkeys(("TEMP", "TMP", "TMPDIR", "MED_AUDIT_TASK_TMP"), str(scratch)))
        return subprocess.run(command, cwd=ROOT, env=env, check=False).returncode
    finally:
        try:
            current = scratch.lstat()
        except FileNotFoundError:
            current = None
        if current is not None:
            if scratch.resolve(strict=True) != scratch or not os.path.samestat(identity, current):
                raise OSError(f"临时目录已被替换，拒绝清理：{scratch}")
            shutil.rmtree(scratch)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--system-temp", action="store_true", help="使用系统临时目录")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- 后的前台命令及参数")
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("请在 -- 后提供要运行的前台命令")
    try:
        return run_in_scratch(command, system_temp=args.system_temp)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError) as exc:
        print(f"临时任务失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
