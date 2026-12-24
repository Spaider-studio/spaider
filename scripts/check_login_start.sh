#!/bin/sh
# Starts SpAIder the way a login does, and sees whether it is still there afterwards. For a machine of CI only:
# it works in the real home folder, because launchd and systemd know no other.
set -eu
[ "${CI:-}" = true ] || { echo "Only in CI: this stops and changes the SpAIder of whoever runs it."; exit 1; }
healthy() { curl -fsS -o /dev/null http://localhost:8000/health; }

if [ "$(uname)" = Linux ]; then
  sudo loginctl enable-linger "$(id -un)"
  export XDG_RUNTIME_DIR="/run/user/$(id -u)"
fi
spaider up --native --at-login
spaider doctor | grep "start at login"
spaider down

if [ "$(uname)" = Linux ]; then
  systemctl --user start spaider.service
else
  launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/studio.spaider.plist"
  for _ in $(seq 60); do healthy && break; sleep 3; done
fi
# launchd and systemd end what is left of a command shortly after it.
sleep 15
healthy || { cat "$HOME/.spaider/native/logs/login.log" || journalctl --user -u spaider.service -n 40; exit 1; }
echo "ok: it runs, and stays, after a start by the system"

if [ "$(uname)" = Linux ]; then
  systemctl --user stop spaider.service
  if healthy; then echo "FAILED: it still runs after systemd stopped it"; exit 1; fi
else
  spaider down
fi
spaider up --native --no-at-login
[ ! -e "$HOME/.config/systemd/user/spaider.service" ] && [ ! -e "$HOME/Library/LaunchAgents/studio.spaider.plist" ]
echo "ok: it no longer starts at login"
