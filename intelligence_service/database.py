import psycopg


def get_intelligence_connection():
    return psycopg.connect(
        dbname="FootballIntelligence",
        user="postgres",
        password="J-brown2026",
        host="localhost",
        port="5432",
    )