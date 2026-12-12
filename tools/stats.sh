#!/usr/bin/env bash
# Print task progress stats from tasks/*.md frontmatter (no LLM needed).
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)

awk '
function flush() {
	if (id == "") return
	total++
	by_status[status]++
	by_owner[owner, status]++
	owner_total[owner]++
	by_stage[stage, status]++
	stage_total[stage]++
	if (status != "done" && locked) locked_wip[owner]++
	id = ""
}
FNR == 1 {
	flush()
	owner = ""; stage = ""; status = ""; locked = 0; in_fm = 0
}
/^---$/ {
	if (FNR == 1) { in_fm = 1; next }
	else if (in_fm) { in_fm = 0; next }
}
in_fm && /^id:/ { id = $2 }
in_fm && /^owner:/ { owner = $2 }
in_fm && /^stage:/ { stage = $2 }
in_fm && /^status:/ { status = $2 }
in_fm && /^tests_locked:/ { if ($2 != "" && $2 != "null" && $2 != "\"\"") locked = 1 }
END {
	flush()
	done = by_status["done"] + 0
	wip  = by_status["in-progress"] + 0
	todo = by_status["todo"] + 0
	pct  = (total > 0) ? (done * 100 / total) : 0

	printf "Overall: %d/%d done (%.0f%%) | %d in-progress | %d todo | %d left\n\n",
		done, total, pct, wip, todo, total - done

	printf "%-8s %5s %5s %5s %5s %7s\n", "Owner", "Done", "WIP", "Todo", "Left", "Locked"
	split("ioan david", owners, " ")
	for (i = 1; i <= 2; i++) {
		o = owners[i]
		d = by_owner[o, "done"] + 0
		w = by_owner[o, "in-progress"] + 0
		t = by_owner[o, "todo"] + 0
		l = owner_total[o] - d
		lk = locked_wip[o] + 0
		printf "%-8s %2d/%-2d %5d %5d %5d %7d\n", o, d, owner_total[o], w, t, l, lk
	}

	printf "\n%-8s %5s %5s %5s\n", "Stage", "Done", "WIP", "Todo"
	for (s = 1; s <= 5; s++) {
		d = by_stage[s, "done"] + 0
		w = by_stage[s, "in-progress"] + 0
		t = by_stage[s, "todo"] + 0
		printf "Stage %-2d %2d/%-2d %5d %5d\n", s, d, stage_total[s], w, t
	}
}
' "$ROOT"/tasks/[DI]*.md
