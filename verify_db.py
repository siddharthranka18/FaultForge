"""
verify_db.py — Utility script to inspect PostgreSQL databases and tables.
Can be run with any Python environment or via docker exec.
"""
import subprocess
import sys

def run_psql(query):
    cmd = [
        "docker", "exec", "-i", "faultforge-postgres",
        "psql", "-U", "faultforge", "-d", "postgres", "-t", "-A", "-c", query
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        return [line.strip() for line in res.stdout.strip().splitlines() if line.strip()]
    except Exception as e:
        print(f"Error running query '{query}': {e}")
        return []

def main():
    print("=" * 60)
    print("FaultForge Database Inspector")
    print("=" * 60)

    # 1. List databases
    dbs = run_psql("SELECT datname FROM pg_database WHERE datistemplate = false ORDER BY datname;")
    print(f"\n[Databases Found]: {', '.join(dbs)}")

    # 2. List tables for each database
    for db in dbs:
        cmd = [
            "docker", "exec", "-i", "faultforge-postgres",
            "psql", "-U", "faultforge", "-d", db, "-t", "-A", "-c",
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' ORDER BY table_name;"
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        tables = [t.strip() for t in res.stdout.strip().splitlines() if t.strip()]
        print(f"\nDatabase: [{db}]")
        if not tables:
            print("   |-- (no tables)")
        else:
            for t in tables:
                col_cmd = [
                    "docker", "exec", "-i", "faultforge-postgres",
                    "psql", "-U", "faultforge", "-d", db, "-t", "-A", "-c",
                    f"SELECT column_name || ' (' || data_type || ')' FROM information_schema.columns WHERE table_name = '{t}';"
                ]
                col_res = subprocess.run(col_cmd, capture_output=True, text=True)
                cols = ", ".join([c.strip() for c in col_res.stdout.strip().splitlines() if c.strip()])
                print(f"   |-- Table: {t}")
                print(f"       Columns: {cols}")

    print("\n" + "=" * 60)

if __name__ == "__main__":
    main()
