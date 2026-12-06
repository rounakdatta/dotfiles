# Your account email address

Claude Code holds any web call, or shell command that reaches the network, for the user's approval when its input contains the signed-in account's email address, and that stops unattended work. So never write that address into commands, URLs, headers, request bodies or scripts: for test data, logins and identity headers use a placeholder such as test@example.com. Don't look it up at run time to get around this either. Use the real address only when the user explicitly asks you to send it.
