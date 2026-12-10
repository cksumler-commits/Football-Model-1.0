"""Simple connectivity check using the shared desktop DB configuration."""

from database import get_connection


try:
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    print("Database connection successful!")
except Exception as error:
    print("Database connection failed:")
    print(error)
