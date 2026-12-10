#!/usr/bin/env bash
set -e
cd "$(dirname "${BASH_SOURCE[0]}")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "未找到 python3。请先安装 Python 3.10 或更新版本，然后重新运行。" >&2
  exit 1
fi
python3 -X utf8 launch.py