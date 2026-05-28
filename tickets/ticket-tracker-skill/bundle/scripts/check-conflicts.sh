#!/usr/bin/env bash
# tickets/scripts/check-conflicts.sh
#
# Scan all ticket markdown files; report:
# 1. code_surface overlaps among `status: in-progress` tickets (would step on each other)
# 2. tickets with `status: open` whose blocked_by isn't all `status: done`
# 3. tickets with `status: in-progress` whose blocked_by isn't all `status: done` (data integrity error)
#
# Markdown bootstrap helper until foxtrot T-FEAT-001 lands SQLite enforcement.
# Run from repo root: bash tickets/scripts/check-conflicts.sh

set -euo pipefail

TICKETS_DIR="$(dirname "$0")/.."
cd "$TICKETS_DIR"

# ---- collect ticket states ----

declare -A STATUS
declare -A SURFACE
declare -A BLOCKED_BY

for f in T-*.md; do
  [ -f "$f" ] || continue
  id="${f%.md}"

  status=$(awk '/^status:/ { print $2; exit }' "$f" 2>/dev/null || echo "unknown")
  STATUS["$id"]="$status"

  # code_surface = lines starting with "  - " within the code_surface YAML list
  surf=$(awk '
    /^code_surface:/ { in_surf=1; next }
    in_surf && /^[a-z_]+:/ { in_surf=0 }
    in_surf && /^  - / { sub(/^  - /, ""); gsub(/  *#.*/, ""); gsub(/^ +| +$/, ""); print }
  ' "$f")
  SURFACE["$id"]="$surf"

  # blocked_by = inline yaml list [...] or block list
  blocked=$(awk '
    /^blocked_by:/ {
      line=$0
      sub(/^blocked_by: */, "", line)
      gsub(/[][]/, "", line)
      gsub(/ /, "", line)
      gsub(/,/, " ", line)
      print line
      exit
    }
  ' "$f")
  BLOCKED_BY["$id"]="$blocked"
done

# ---- 1. code_surface overlaps among in-progress ----

echo "=== CONFLICT CHECK 1: code_surface overlaps among in-progress tickets ==="
IN_PROGRESS=()
for id in "${!STATUS[@]}"; do
  if [ "${STATUS[$id]}" = "in-progress" ]; then
    IN_PROGRESS+=("$id")
  fi
done

if [ "${#IN_PROGRESS[@]}" -le 1 ]; then
  echo "OK: $((${#IN_PROGRESS[@]})) in-progress ticket(s); no overlaps possible."
else
  found=0
  for i in $(seq 0 $((${#IN_PROGRESS[@]} - 2))); do
    for j in $(seq $((i + 1)) $((${#IN_PROGRESS[@]} - 1))); do
      a="${IN_PROGRESS[$i]}"
      b="${IN_PROGRESS[$j]}"
      a_surf="${SURFACE[$a]}"
      b_surf="${SURFACE[$b]}"
      # check for shared lines
      while IFS= read -r path_a; do
        [ -z "$path_a" ] && continue
        while IFS= read -r path_b; do
          [ -z "$path_b" ] && continue
          # exact match or glob-vs-glob simple check (full equality only for v1)
          if [ "$path_a" = "$path_b" ] && [ -n "$path_a" ]; then
            echo "CONFLICT: $a and $b both touch '$path_a'"
            found=1
          fi
        done <<< "$b_surf"
      done <<< "$a_surf"
    done
  done
  [ "$found" -eq 0 ] && echo "OK: no exact code_surface overlaps."
fi

# ---- 2. open tickets with unresolved blocked_by ----

echo ""
echo "=== CONFLICT CHECK 2: open/in-progress tickets with unresolved blocked_by ==="
found=0
for id in "${!STATUS[@]}"; do
  s="${STATUS[$id]}"
  if [ "$s" = "open" ] || [ "$s" = "in-progress" ] || [ "$s" = "claimed" ]; then
    for dep in ${BLOCKED_BY[$id]:-}; do
      [ -z "$dep" ] && continue
      dep_status="${STATUS[$dep]:-MISSING}"
      if [ "$dep_status" != "done" ]; then
        echo "BLOCKED: $id (status=$s) depends on $dep (status=$dep_status)"
        if [ "$s" = "in-progress" ]; then
          echo "  ERROR: in-progress ticket with unresolved blocked_by — should be 'blocked' or 'open'."
        fi
        found=1
      fi
    done
  fi
done
[ "$found" -eq 0 ] && echo "OK: all open/claimed/in-progress tickets have resolved blocked_by."

# ---- 3. summary ----

echo ""
echo "=== SUMMARY ==="
declare -A COUNTS
for id in "${!STATUS[@]}"; do
  s="${STATUS[$id]}"
  COUNTS[$s]=$((${COUNTS[$s]:-0} + 1))
done
for s in open claimed in-progress review blocked done refuted wontfix; do
  c=${COUNTS[$s]:-0}
  [ "$c" -gt 0 ] && echo "  $s: $c"
done

# ---- 4. queue distribution ----

echo ""
echo "=== QUEUE DISTRIBUTION (open + claimed + in-progress only) ==="
declare -A Q_COUNTS
for f in T-*.md; do
  [ -f "$f" ] || continue
  id="${f%.md}"
  s="${STATUS[$id]}"
  if [ "$s" = "open" ] || [ "$s" = "claimed" ] || [ "$s" = "in-progress" ]; then
    q=$(awk '/^queue:/ { print $2; exit }' "$f" 2>/dev/null || echo "unknown")
    Q_COUNTS[$q]=$((${Q_COUNTS[$q]:-0} + 1))
  fi
done
for q in "${!Q_COUNTS[@]}"; do
  echo "  $q: ${Q_COUNTS[$q]}"
done | sort
