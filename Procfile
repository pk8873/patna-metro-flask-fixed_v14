web: gunicorn -w 4 -k gthread --threads 4 -b 0.0.0.0:$PORT wsgi:app
release: flask db upgrade || true
