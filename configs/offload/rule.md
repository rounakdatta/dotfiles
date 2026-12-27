# Heavy commands

This machine also runs the homelab's control plane, and its provider holds the CPU back once we have used a lot of it. So start every command that needs more than about 10 seconds of CPU with `offload`: builds, test suites, browsers, renders, installs, searches of a whole disk. It runs on the machine with the most room, at the same path, and the files it changes come back.

    offload npm test
    offload 'npm ci && npx playwright test | tail -40'
    offload - <<'END'
    a longer script, without quoting trouble
    END

- What a command needs has to run inside the same call: a dev server together with the browser that looks at it. Or `offload --port 5173 npm run dev`, and that port answers here too.
- The project you are in goes along, and so do the files and folders that the command, or a script it runs, names. `--with PATH` adds one.
- Start as many as you like at once: what does not fit waits its turn. Give each a generous timeout, or run it in the background.
- Run these here: git commits, logins and signed-in browsers, `pass`, and anything for work.
- `offload --status` shows the machines, `offload --help` the rest.
