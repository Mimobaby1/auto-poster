#!/bin/zsh
# Doppelklick: öffnet den Reel-Hub im Browser. Fenster offen lassen, solange du postest.
cd "$(dirname "$0")"
.venv/bin/python -m poster hub
