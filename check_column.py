import psycopg2
conn = psycopg2.connect(dbname="mificha_db", user="mificha", password="secret", host="localhost")
cur = conn.cursor()
cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name=%s AND column_name=%s", ("user", "consultorio"))
rows = cur.fetchall()
print('Campo consultorio:', rows)
cur.close()
conn.close()