import sqlite3

db_path = "qa_agent_runs.sqlite"
try:
    conn = sqlite3.connect(db_path)
    c = conn.cursor()
    c.execute("UPDATE runs SET status = 'completed' WHERE status = 'running'")
    conn.commit()
    print(f"Updated {c.rowcount} runs to 'completed'.")
except Exception as e:
    print(f"Error updating db: {e}")
finally:
    if 'conn' in locals():
        conn.close()
