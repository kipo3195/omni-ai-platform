"""MariaDB connection configuration shared by durable execution features."""

from contextlib import contextmanager
from urllib.parse import parse_qs, unquote, urlparse

import pymysql
from pymysql.cursors import DictCursor


class MariaDbConnections:
    def __init__(self, datasource_url: str, username: str, password: str):
        parsed = urlparse(datasource_url.strip().removeprefix("jdbc:"))
        if (
            parsed.scheme not in {"mariadb", "mysql"}
            or not parsed.hostname
            or not parsed.path.strip("/")
        ):
            raise ValueError("DATASOURCE_URL must identify a MariaDB database")
        charset = parse_qs(parsed.query).get("characterEncoding", ["utf8mb4"])[0]
        if charset.lower().replace("-", "") == "utf8":
            charset = "utf8mb4"
        self._options = {
            "host": parsed.hostname,
            "port": parsed.port or 3306,
            "database": unquote(parsed.path.lstrip("/")),
            "user": username or unquote(parsed.username or ""),
            "password": password or unquote(parsed.password or ""),
            "charset": charset,
            "autocommit": False,
            "cursorclass": DictCursor,
            "connect_timeout": 5,
            "read_timeout": 10,
            "write_timeout": 10,
        }

    @contextmanager
    def connection(self):
        connection = pymysql.connect(**self._options)
        try:
            yield connection
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
