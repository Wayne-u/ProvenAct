from __future__ import annotations


def cancel_runs(connection, rows, reason: str) -> None:
    for row in rows:
        connection.exec_driver_sql(
            "UPDATE conversation_runs SET status = 'canceled', stage = 'canceled', "
            "current_activity = ?, error = ?, tool_checkpoint_json = '{}', "
            "finished_at = CURRENT_TIMESTAMP WHERE id = ?",
            (reason, reason, row["id"]),
        )
        connection.exec_driver_sql(
            "UPDATE messages SET status = 'canceled', error = ? WHERE id = ?",
            (reason, row["assistant_message_id"]),
        )
        connection.exec_driver_sql(
            "UPDATE tool_approvals SET status = 'canceled', decision = 'cutover', "
            "decided_at = CURRENT_TIMESTAMP WHERE run_id = ? AND status = 'pending'",
            (row["id"],),
        )
        connection.exec_driver_sql(
            "UPDATE tool_executions SET status = 'error', error = ? "
            "WHERE run_id = ? AND status IN ('planned', 'queued', 'running')",
            (reason, row["id"]),
        )

