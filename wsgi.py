"""
Production WSGI entry point for LeadRadar.
Usage: gunicorn wsgi:app -w 4 -b 0.0.0.0:5001
"""
from app import app, init_db

# Initialize database on startup
init_db()

if __name__ == "__main__":
    app.run()
