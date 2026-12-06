#!/usr/bin/env bash
# Run one PapaBackup job through its web API and wait for it (for cron).  usage: run_job.sh JOB_ID
# Succeeds only if a new run finished without errors (its "last backup" time changed and it is marked OK).
set -u
JOB=$1; API=http://127.0.0.1:9999; CFG=$HOME/.config/papabackup/config.json
# The API needs a login; scripts send the token PapaBackup keeps in this owner-only file.
AUTH="X-PapaBackup-Token: $(cat "$HOME/.config/papabackup/api-token" 2>/dev/null)"
ts() { date '+%F %T'; }
last() { python3 -c "import json;c=json.load(open('$CFG'));j=next((j for j in c['backup_jobs']+c.get('custom_jobs',[]) if j['id']=='$JOB'),{});print(j.get('last_backup'),j.get('last_backup_ok'))"; }
before=$(last)
curl -fsS -X POST -H "$AUTH" -H 'Content-Type: application/json' -d '{}' "$API/api/backup/$JOB" >/dev/null || { echo "$(ts) $JOB: could not start (is PapaBackup running?)"; exit 1; }
sleep 10
while st=$(curl -fsS -H "$AUTH" "$API/api/backup/$JOB/status" | python3 -c 'import json,sys;print(json.load(sys.stdin).get("status","?"))') && [ "$st" = running ]; do sleep 30; done
after=$(last)
if [ "$after" = "$before" ]; then echo "$(ts) $JOB: FAILED - the run did not finish (status: ${st:-no answer}; PapaBackup may have restarted)"; exit 1; fi
echo "$(ts) $JOB: finished, $( [ "${after##* }" = True ] && echo OK || echo 'with ERRORS - see its log in PapaBackup')"
[ "${after##* }" = True ]
