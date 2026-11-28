from fastapi.testclient import TestClient

from scripts.http_session import login_client


class AdminClient(TestClient):
    """Run existing API assertions through the same login and middleware as the browser."""

    def __init__(self, app, **kwargs):
        super().__init__(app, base_url='http://127.0.0.1:8100', client=('127.0.0.1', 50000), **kwargs)

    def __enter__(self):
        client = super().__enter__()
        try:
            login_client(client, 'admin', 'admin123')
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return client
