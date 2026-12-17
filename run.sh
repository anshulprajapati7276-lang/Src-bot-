#!/usr/bin/env bash
# Bot start. Band ho jaye to 5 sec baad khud dobara uthega.
cd "$(dirname "$0")" || exit 1

while true; do
  python3 bot.py
  echo ""
  echo "bot ruk gaya — 5 sec me dobara start..."
  sleep 5
done
