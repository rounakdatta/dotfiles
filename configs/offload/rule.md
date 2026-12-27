# Heavy commands

This machine also runs the homelab's control plane, and its provider holds the CPU back once we have used a lot of it. So start every command that needs more than about 10 seconds of CPU with `offload`: builds, test suites, browsers, renders, installs. It runs on the machine with the most room, at the same path, and the files it changes come back.

    offload npm test
    offload 'npm ci && npx playwright test | tail -40'
    offload - <<'END'
    a longer script, without quoting trouble
    END

- The project you are in goes along, or the one the command does a `cd` to. So does every file and folder that the command, or a script it runs, names by its path. `--with PATH` adds one. Secrets that git does not keep, and files that only you may read, go only when `--with` names them.
- When a call ends, so does everything it started, and one that is stopped may bring nothing back. So put a dev server and the browser that looks at it in one call. Or use `offload --port 5173 npm run dev`: that port answers here too, and the server sees your later edits with the next `offload` in that project.
- `node_modules`, `.venv`, `target` and the like stay there for the next run unless they exist here. So does anything installed globally.
- Start as many as you like at once: what does not fit waits its turn. Give each a generous timeout, or run it in the background.
- The other machines reach the internet, but not the tailnet or the cluster. So run these here: whatever talks to those, git commits, logins and signed-in browsers, `pass`, and anything for work.
- `offload --status` shows the machines, `offload --help` the rest.
