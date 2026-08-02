from sqlalchemy import inspect


def migrate_followup_composer(connection) -> None:
    if "conversation_followups" not in inspect(connection).get_table_names():
        return
    columns = {
        column["name"] for column in inspect(connection).get_columns("conversation_followups")
    }
    if "composer_text" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE conversation_followups ADD COLUMN composer_text TEXT NOT NULL DEFAULT ''"
        )
        connection.exec_driver_sql(
            "UPDATE conversation_followups SET composer_text = content"
        )
    if "mentions_json" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE conversation_followups ADD COLUMN mentions_json TEXT NOT NULL DEFAULT '[]'"
        )
