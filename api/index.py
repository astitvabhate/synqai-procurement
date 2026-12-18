"""Vercel entry point.

Vercel runs the app as a serverless function and may not send the ASGI
startup event, so the database pool is opened here as well. The Dockerfile
remains the production container path.
"""

from app.main import create_app

app = create_app()
if app.state.pool.closed:
    app.state.pool.open(wait=False)
