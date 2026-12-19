"""Local developer entrypoint. Cloud instances run Gunicorn instead."""

from bookshelf import create_app

if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=8000)
