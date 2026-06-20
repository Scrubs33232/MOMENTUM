# update_db.py
import sqlite3

conn = sqlite3.connect('database.db')
cursor = conn.cursor()

try:
    # Add Discord columns to your existing users table safely
    cursor.execute("ALTER TABLE users ADD COLUMN discord_id TEXT;")
    cursor.execute("ALTER TABLE users ADD COLUMN discord_username TEXT;")
    cursor.execute("ALTER TABLE users ADD COLUMN discord_avatar TEXT;")
    conn.commit()
    print("Database schema successfully updated with Discord assets!")
except sqlite3.OperationalError:
    print("Columns already exist, ready to proceed.")
finally:
    conn.close()