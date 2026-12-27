# After a Bash call, tells the agent when its commands used a lot of CPU on this machine.
# Linux adds a finished child's CPU time to its parent, and our parent is the agent: fields 16 and
# 17 of its stat are that sum. Only bash built-ins, as this runs after every call.
stat=$(</proc/$PPID/stat) 2>/dev/null || exit 0
read -ra f <<<"${stat##*) }"
now=$(((f[13] + f[14]) / 100)) file=${TMPDIR:-/tmp}/offload-hint-$PPID
[ -r "$file" ] && read -r before <"$file" || before=$now
echo "$now" >"$file"
used=$((now - before))
[ "$used" -ge 20 ] || exit 0
printf '{"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "Commands of this chat just used %d s of CPU on the machine that also runs the control plane. Start commands like that with offload, as ~/.claude/rules/offload.md says."}}' "$used"
