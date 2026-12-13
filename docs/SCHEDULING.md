# Scheduling

The scheduler only wakes agents. Each wake runs `arfleet run <agent>`, whose precheck decides whether there is work, so
a wake with nothing to do costs nothing and the schedule can be generous. `arfleet tick` runs every 15 minutes for the
deterministic steps. Agents wake at staggered minutes (`schedule.offset_minutes`, or a spread chosen for you) so they
don't all start together; hours and days live in each agent's `schedule` (`from`, `to`, `days`) and are enforced by the
runner, which also catches up after sleep.

```bash
arfleet schedule print
```

shows every file it would write: a job script in the private home (`bin/run_job.sh`, which sets `HOME` and `PATH`,
unsets `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN`, and sets `DISABLE_AUTOUPDATER=1`), plus one scheduler entry
per enabled agent and one for the tick.

## macOS: launchd

```bash
arfleet schedule write
```

```bash
for p in ~/Library/LaunchAgents/org.arfleet.<fleet>.*.plist; do launchctl bootstrap gui/$(id -u) "$p"; done
```

To stop one agent: `launchctl bootout gui/$(id -u)/org.arfleet.<fleet>.<agent>`. Each plist sets `RunAtLoad false`,
`ProcessType Background`, `LowPriorityIO` and `Nice 5`.

- **GUI-domain jobs only run while that user is logged in.** For an always-on machine: automatic login for the fleet's
  user (not available with FileVault on, so choose), `sudo pmset -a autorestart 1` after power cuts, and
  `sudo pmset -a sleep 0`.
- **Privacy access.** If the fleet folder is under a protected folder (Desktop, Documents, a network share), grant
  Files and Folders or Full Disk Access to the exact binaries that read it: the virtual environment's `python`, and
  `bash`.
- **One machine runs the fleet.** Two machines on the same fleet folder means double runs.

## Linux: systemd user units

```bash
arfleet schedule write --kind systemd
```

```bash
systemctl --user daemon-reload
```

```bash
systemctl --user enable --now arfleet-<fleet>-tick.timer arfleet-<fleet>-orchestrator.timer arfleet-<fleet>-engineer.timer
```

For timers to run while you are logged out: `loginctl enable-linger <user>`.

## Anywhere: cron

```bash
arfleet schedule print --kind cron
```

prints crontab lines to add with `crontab -e`. Cron jobs get a minimal environment; the job script sets what the run
needs.

## Nothing interactive

Anything that needs a password or a terminal (the token, git credentials, granting privacy access) is a setup step
you do by hand, once.
