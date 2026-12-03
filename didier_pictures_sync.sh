#!/bin/bash
# Copy Didier's pictures (didierhp:/mnt/data/pictures) to precision:/nas/Didier/pictures, only between
# 02:00 and 05:00 Paris time so his internet is free the rest of the day. Started each night at 02:00 Paris by
# didier-pictures.timer; stops by itself at 05:00 and carries on the next night where it left off.
# Never deletes anything on precision's side. Runs as joseph.   Test without copying: didier_pictures_sync.sh --dry-run
set -u
HOST=joseph@100.90.117.15
SRC=/mnt/data/pictures
DEST=/nas/Didier/pictures
STATUS=/nas/Didier/pictures-sync.json
LOG=/home/joseph/.config/papabackup/logs/didier-pictures.log
STREAMS=3                                   # parallel copies (one per year folder)
END_HOUR=5                                  # stop at 05:00 Paris time
DRY=""; [ "${1:-}" = --dry-run ] && DRY="--dry-run"
SSH="ssh -o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=30"

say() { echo "$(date '+%F %T') $*" >> "$LOG"; }
mkdir -p "$DEST" "$(dirname "$LOG")"

# how many seconds until 05:00 in Paris
now=$(date +%s); end=$(TZ=Europe/Paris date -d "$(TZ=Europe/Paris date +%F) 0$END_HOUR:00" +%s)
left=$(( end - now - 60 ))
if [ -z "$DRY" ] && [ $left -lt 300 ]; then say "Outside the 02:00-05:00 Paris window - not starting"; exit 0; fi
[ -n "$DRY" ] && left=600

# make sure his drive is there and full of pictures (protects against copying from an empty, unmounted folder)
n=$($SSH $HOST "ls $SRC 2>/dev/null | wc -l")
if [ "${n:-0}" -lt 10 ]; then say "Didier's photo drive is not reachable or not mounted ($n folders) - skipped tonight"; exit 1; fi

say "Starting${DRY:+ (dry run)}: $STREAMS streams, until $(TZ=Europe/Paris date -d @$end '+%H:%M') Paris time"
before=$(du -sb --exclude=.rsync-partial "$DEST" | cut -f1)
write_status() {   # state done copied_tonight [until]
    python3 - "$STATUS" "$@" <<'PY'
import json, sys, datetime
f, state, done, copied = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
try: st = json.load(open(f))
except Exception: st = {}
st.update(state=state, done=done, copied_tonight=copied, at=datetime.datetime.now().astimezone().isoformat(timespec='seconds'))
if len(sys.argv) > 5: st['until'] = datetime.datetime.fromtimestamp(int(sys.argv[5])).astimezone().isoformat(timespec='seconds')
if state == 'running': st.setdefault('first_started', st['at'])
json.dump(st, open(f, 'w'))
PY
}
if [ -z "$DRY" ]; then
    write_status running "$before" 0 "$end"
    ( while sleep 300; do d=$(du -sb --exclude=.rsync-partial "$DEST" | cut -f1); write_status running "$d" $((d-before)) "$end"; done ) &
    PROGRESS=$!
fi
years=$($SSH $HOST "ls -1 $SRC")
echo "$years" | timeout --signal=TERM $left xargs -d '\n' -P $STREAMS -I{} \
    rsync -rt --partial --partial-dir=.rsync-partial $DRY --exclude='._*' --exclude='.DS_Store' --exclude='@eaDir/' \
          -e "$SSH" "$HOST:$SRC/{}" "$DEST/" 2>> "$LOG"
rc=$?
[ -n "${PROGRESS:-}" ] && kill $PROGRESS 2>/dev/null
[ -n "$DRY" ] && { say "Dry run finished (rc=$rc) - nothing copied"; exit 0; }
after=$(du -sb --exclude=.rsync-partial "$DEST" | cut -f1)
copied=$(( after - before ))
if [ $rc -eq 0 ]; then state=complete; elif [ $rc -eq 124 ]; then state=paused; else state=error; fi
# his folder's size: known from the first scan; re-measured on the night the copy completes
if [ $rc -eq 0 ]; then t=$($SSH $HOST "du -sb --exclude='._*' --exclude='.DS_Store' $SRC 2>/dev/null | cut -f1"); [ "${t:-0}" -gt 0 ] && python3 -c "import json;f='$STATUS';s=json.load(open(f));s['total']=$t;json.dump(s,open(f,'w'))"; fi
write_status $state "$after" "$copied"
total=$(python3 -c "import json;print(json.load(open('$STATUS')).get('total',0))")
say "Stopped: $state (rc=$rc). Copied tonight: $((copied/1000000000)) GB. On precision: $((after/1000000000)) of $((total/1000000000)) GB"
