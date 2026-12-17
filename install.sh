#!/usr/bin/env bash
# One-time setup. Termux / Linux / VPS — sab pe yahi chalao.
set -e

echo "==> Python check"
if command -v python3 >/dev/null 2>&1; then
  PY=python3
else
  echo "python3 nahi mila — install karo: pkg install python (Termux) ya apt install python3 python3-pip"
  exit 1
fi
$PY -V

echo "==> pip check"
if ! $PY -m pip --version >/dev/null 2>&1; then
  echo "pip nahi hai, install kar rahi hoon..."
  if command -v pkg >/dev/null 2>&1; then
    pkg install -y python
  elif command -v apt >/dev/null 2>&1; then
    apt update && apt install -y python3-pip
  fi
fi

echo "==> libraries install (telethon)"
$PY -m pip install --upgrade --quiet pip
$PY -m pip install --quiet -r requirements.txt

echo "==> check"
$PY -c "import telethon; print('telethon', telethon.__version__)"

echo ""
echo "DONE ✅  ab chalao:  bash run.sh"
