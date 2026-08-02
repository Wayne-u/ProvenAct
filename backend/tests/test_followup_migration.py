from sqlalchemy import create_engine, inspect

from app.persistence.migrations.followups import migrate_followup_composer


def test_followup_composer_migration_preserves_existing_content():
    engine = create_engine('sqlite://')
    with engine.begin() as connection:
        connection.exec_driver_sql(
            'CREATE TABLE conversation_followups (id TEXT PRIMARY KEY, content TEXT NOT NULL)'
        )
        connection.exec_driver_sql(
            "INSERT INTO conversation_followups (id, content) VALUES ('one', 'original')"
        )
        migrate_followup_composer(connection)
        migrate_followup_composer(connection)
        row = connection.exec_driver_sql(
            'SELECT composer_text, mentions_json FROM conversation_followups WHERE id = ?',
            ('one',),
        ).one()
        columns = {item['name'] for item in inspect(connection).get_columns('conversation_followups')}

    assert {'composer_text', 'mentions_json'}.issubset(columns)
    assert row == ('original', '[]')
