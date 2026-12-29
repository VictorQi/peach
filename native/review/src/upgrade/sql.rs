//! These commands run on the host's existing connection. Nothing commits here.

pub const RETRY: &str = "UPDATE ledger_upgrade_item SET state='pending',attempts=0,retry_at=NULL,
    updated_at=? WHERE state IN ('failed','deferred')";
pub const COUNTS: &str =
    "SELECT CASE WHEN state='failed' AND retry_at IS NULL THEN 'failed' ELSE 'deferred' END,
    count(*) FROM ledger_upgrade_item WHERE state IN ('failed','deferred') GROUP BY 1";
pub const SCOPE: &str =
    "SELECT COALESCE((SELECT MAX(id) FROM asset),0), COALESCE((SELECT MAX(id) FROM entity),0)";
pub const PROBES: &str = "UPDATE asset SET duration=NULL
    WHERE medium='video' AND duration<=0 AND disposal IS NULL RETURNING id";
pub const CODES: &str = "SELECT id,code,CASE WHEN json_valid(field_owners)
    THEN json_extract(field_owners,'$.code') IS ?2 ELSE 0 END,coalesce(name,'')
    FROM asset WHERE medium='video' AND id IN (SELECT value FROM json_each(?1))";

const SEED: &str = "INSERT OR IGNORE INTO ledger_upgrade_item(rule,asset_id,generation,state,run_id,attempts,retry_at,
    result_json,updated_at) VALUES(:rule,:asset_id,:generation,:state,:run_id,:attempts,:retry_at,:result,:at)";
const DISPATCH: &str = "INSERT INTO ledger_upgrade_item(rule,asset_id,generation,state,run_id,updated_at)
    VALUES(:rule,:asset_id,:generation,'queued',:run_id,:at) ON CONFLICT(rule,asset_id) DO UPDATE SET
    state='queued',generation=excluded.generation,run_id=excluded.run_id,updated_at=excluded.updated_at
    WHERE ledger_upgrade_item.run_id IS NOT excluded.run_id
    AND (ledger_upgrade_item.state NOT IN ('done','cancelled','queued')
         OR (ledger_upgrade_item.generation<>excluded.generation AND EXISTS
             (SELECT 1 FROM task_run WHERE id=excluded.run_id AND status IN ('pending','running'))))";
const SETTLE: &str = "INSERT INTO ledger_upgrade_item(rule,asset_id,generation,state,run_id,attempts,retry_at,updated_at)
    VALUES(:rule,:asset_id,:generation,:state,:run_id,:attempts,:retry_at,:at)
    ON CONFLICT(rule,asset_id) DO UPDATE SET state=excluded.state,generation=excluded.generation,
    run_id=excluded.run_id,attempts=excluded.attempts,retry_at=excluded.retry_at,updated_at=excluded.updated_at
    WHERE ledger_upgrade_item.state IN ('pending','queued')
    AND (ledger_upgrade_item.run_id IS NULL OR ledger_upgrade_item.run_id IS excluded.run_id)
    AND (ledger_upgrade_item.generation='' OR ledger_upgrade_item.generation=excluded.generation)";
const FINISH: &str = "INSERT INTO ledger_upgrade_item(rule,asset_id,generation,state,run_id,retry_at,result_json,updated_at)
    VALUES(:rule,:asset_id,:generation,:state,:run_id,:retry_at,:result,:at)
    ON CONFLICT(rule,asset_id) DO UPDATE SET state=excluded.state,generation=excluded.generation,
    run_id=coalesce(excluded.run_id,ledger_upgrade_item.run_id),retry_at=excluded.retry_at,
    result_json=json_patch(ledger_upgrade_item.result_json,excluded.result_json),updated_at=excluded.updated_at
    WHERE (ledger_upgrade_item.state='queued' AND ledger_upgrade_item.run_id IS excluded.run_id
           AND ledger_upgrade_item.generation=excluded.generation)
       OR (ledger_upgrade_item.state NOT IN ('queued','cancelled')
           AND (ledger_upgrade_item.run_id IS NULL OR ledger_upgrade_item.run_id IS excluded.run_id
                OR excluded.run_id IS NULL))
       OR (ledger_upgrade_item.state<>'queued'
           AND (ledger_upgrade_item.state<>'cancelled' OR ledger_upgrade_item.generation<>excluded.generation)
           AND EXISTS (SELECT 1 FROM task_run WHERE id=excluded.run_id AND status='running'))";

pub fn items(mode: &str) -> Option<&'static str> {
    Some(match mode {
        "seed" => SEED,
        "dispatch" => DISPATCH,
        "settle" => SETTLE,
        "finish" => FINISH,
        _ => return None,
    })
}
