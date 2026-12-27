#!/usr/bin/env bash
# Runs a command in the environment of ./shell.nix. script-envs.nix builds these ahead of time, since nix-shell takes
# a second to evaluate and garbage collection deletes what it built.

env=~/.local/share/script-envs/${PWD##*/}
[[ -x $env ]] && exec "$env" "$@"
exec nix-shell --run "${*@Q}"
