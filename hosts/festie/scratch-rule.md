# Temporary files

This machine's disk is shared with the whole homelab and has nearly filled up with agents' leftovers. Put anything you could make again (clones and worktrees for a look, build output, downloads, renders, logs, test data) in its own folder under `~/.cache/scratch/`, named after the task. A job deletes each folder there 7 days after the last write to it, or 30 days if it has a git checkout in it.

- Never keep the only copy of something there: push it, or move it out, first.
- Results, notes and scripts worth keeping go in the project instead, not in `~/.cache` or `/tmp`.
- When you finish a task, delete the large things you made for it, and use `git worktree remove` for worktrees.
- Don't delete files another session made without asking it.
