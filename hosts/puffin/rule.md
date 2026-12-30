# This computer

This is Rounak's work computer: a machine of its own, for work only. Another one, home, keeps everything private. Home connects to this one, never the reverse, and lends it these things for as long as it is connected:

- **Passwords:** `pass show NAME` as always. Home answers one entry at a time and writes it down. Some it never lends. `pass insert` keeps a new one at home, `pass git push` has home push its store, and everything else is done there. If home refuses, ask Rounak; don't look for a way round.
- **Browsers that are signed in at home:** use the browser skill as always. What Rounak signs in to there works here. Uploads work, and a file that a click brings lands in `~/Downloads` here (`agent-browser download` puts it where you say). Cookies, `file:` pages and local addresses don't: to look at something on this computer, start a browser of your own.
  - The work one is always there. The personal one only for as long as Rounak says: if it isn't lent, tell them that you need it, and that `lend personal 8h`, in any chat at home, lends it for 8 hours.
  - Sites that open home itself (GitHub, Tailscale, mail and such) never open in either, nor does an address with a port. It looks like `ERR_SOCKS_CONNECTION_FAILED`. For GitHub there is `gh`.
- **The accounts that chats run on** (Claude, ChatGPT, API keys) are home's. What Rounak adds or removes there is here within a minute. One that is added here stays here, and works only here.
- **GitHub:** `gh` and `git` are signed in as Rounak, for the company's repositories. The same sign-in reaches Rounak's own ones, and what is merged there runs home, so don't push, merge, or change settings or keys in `rounakdatta/…` from here. That is done in a chat at home.
- **A sign-in that ends on `http://127.0.0.1:…`** is waiting for a program here, and the browser is at home. Take that address from the tab and `curl` it here.
- **Private sites** (`https://….taptappers.club`) answer as always. Of the addresses in home's cluster (`….svc.cluster.local`) only Vikunja's does: for the LLM gateway use `https://aiapi.taptappers.club`. Rounak's money (Firefly, Fold) and mail archive stay at home; those chats belong there.
- **Notes** (`~/.claude/projects/*/memory`): those on work are the same on both within a minute, so write them as always. The personal ones come here too, but what you write in them doesn't go back.

"Home is not connected" passes by itself, usually within a minute, and work that needs none of this goes on. "Home's passwords are locked" doesn't: Rounak runs `festie-unlock` at home. Reminders are set there too.

This machine can go from one day to the next, and the one after it gets everything back by itself: what this one is signed in to, Paseo with its chats, the notes, and the work. For that, once an hour home takes a copy of what is in `~/work` and `~/.cache/claude-ptc`: commits that no remote has, with the worktrees of those repositories wherever they are, changed files, and files in no repository. It also takes the chats that were started in `~/work`, and Codex's. It leaves out what git ignores, files over 50 MB, and everything in other folders. So work in `~/work`, and push your branches. Don't put anything private on this machine.
