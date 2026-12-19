"""Bounded read-only demonstration against the local Compose service."""

from locust import HttpUser, between, task


class Reader(HttpUser):
    host = "http://nginx:8000"
    wait_time = between(1, 2)

    def on_start(self):
        if self.host != "http://nginx:8000":
            raise ValueError("This scenario only supports the internal Compose address")

    @task(3)
    def catalog(self):
        self.client.get("/", allow_redirects=False)

    @task(2)
    def search(self):
        self.client.get(
            "/", params={"q": "Булгаков"}, name="Поиск по автору", allow_redirects=False
        )

    @task
    def health(self):
        self.client.get("/healthz", allow_redirects=False)
