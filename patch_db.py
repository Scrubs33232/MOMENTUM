import sqlite3

DATABASE = 'database.db'

def patch():
    print("Connecting to database...")
    conn = sqlite3.connect(DATABASE)
    cursor = conn.cursor()
    
    try:
        # Inject the missing avatar tracking column into the users table
        cursor.execute('ALTER TABLE users ADD COLUMN discord_avatar TEXT;')
        conn.commit()
        print("✅ Success! 'discord_avatar' column injected successfully.")
    except sqlite3.OperationalError as e:
        if "duplicate column name" in str(e).lower():
            print("ℹ️ The column already exists!")
        else:
            print(f"❌ Structural error: {e}")
    finally:
        conn.close()
        print("Database connection closed.")

if __name__ == '__main__':
    patch()