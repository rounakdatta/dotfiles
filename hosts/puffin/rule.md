# This computer

This is Rounak's work computer: a machine of its own, for work only. Another one, home, keeps everything private. Home connects to this one, never the reverse, and lends it these things for as long as it is connected:

- **Passwords:** `pass show NAME` as always. Home answers one entry at a time and writes it down. Some it never lends, and an entry that exists is only changed there. If it refuses one, ask Rounak; don't look for a way round.
- **Browsers that are signed in at home:** use the browser skill as always. What Rounak signs in to there works here. Uploads and downloads work too. Cookies, `file:` pages and local addresses don't: to look at something on this computer, start a browser of your own.
  - The work one is always there. The personal one only for as long as Rounak says: if it isn't lent, tell them that you need it, and that `lend personal 8h`, in any chat at home, lends it for 8 hours.
  - Sites that open home itself (GitHub, Tailscale, mail and such) never open in either, nor does an address with a port. It looks like `ERR_SOCKS_CONNECTION_FAILED`. For GitHub there is `gh`.
- **A sign-in that ends on `http://127.0.0.1:…`** is waiting for a program here, and the browser is at home. Take that address from the tab and `curl` it here.
- **Private sites** (`https://….taptappers.club`) answer as always. Of the addresses in home's cluster (`….svc.cluster.local`) only Vikunja's does: for the LLM gateway use `https://aiapi.taptappers.club`. Rounak's money (Firefly, Fold) and mail archive stay at home; those chats belong there.
- **Notes** (`~/.claude/projects/*/memory`): those on work are the same on both within a minute, so write them as always. The personal ones come here too, but what you write in them doesn't go back.

"Home is not connected" passes by itself, usually within a minute. Work that needs none of this goes on.

This machine can go from one day to the next. Once an hour home takes a copy of what exists only here: commits that no remote has, changed files, files in no repository, chats. It doesn't take what git ignores or files over 50 MB, so push your branches, and keep nothing else only here. Don't put anything private on this machine.
