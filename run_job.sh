#!/usr/bin/env bash
# Run one PapaBackup job through its web API and wait for it (for cron).  usage: run_job.sh JOB_ID
# Succeeds only if a new run finished without errors (its "last backup" time changed and it is marked OK).
set -u
JOB=$1; API=http://127.0.0.1:9999; CFG=$HOME/.config/papabackup/config.json
ts() { date '+%F %T'; }
last() { python3 -c "import json;c=json.load(open('$CFG'));j=next((j for j in c['backup_jobs']+c.get('custom_jobs',[]) if j['id']=='$JOB'),{});print(j.get('last_backup'),j.get('last_backup_ok'))"; }
before=$(last)
curl -fsS -X POST -H 'Content-Type: application/json' -d '{}' "$API/api/backup/$JOB" >/dev/null || { echo "$(ts) $JOB: could not start (is PapaBackup running?)"; exit 1; }
sleep 10
while st=$(curl -fsS "$API/api/backup/$JOB/status" | python3 -c 'import json,sys;print(json.load(sys.stdin).get("status","?"))') && [ "$st" = running ]; do sleep 30; done
after=$(last)
if [ "$after" = "$before" ]; then echo "$(ts) $JOB: FAILED - the run did not finish (status: ${st:-no answer}; PapaBackup may have restarted)"; exit 1; fi
echo "$(ts) $JOB: finished, $( [ "${after##* }" = True ] && echo OK || echo 'with ERRORS - see its log in PapaBackup')"
[ "${after##* }" = True ]
