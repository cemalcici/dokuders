from importlib.resources import files

import psycopg


def apply_schema(dsn: str) -> None:
    schema = files(__package__).joinpath("schema.sql").read_text(encoding="utf-8")
    with psycopg.connect(dsn, connect_timeout=2) as connection:
        connection.execute(schema)
