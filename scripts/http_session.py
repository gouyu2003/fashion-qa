"""Login helper for the HTTP acceptance clients."""
def login_client(client, username, password, *, origin=None):
    url = client.base_url
    client.headers['Origin'] = origin or f'{url.scheme}://{url.netloc.decode()}'
    response = client.post('/api/v1/auth/login', json={'username': username, 'password': password})
    response.raise_for_status()
    client.headers['X-CSRF-Token'] = response.json()['csrf_token']
    return response.json()['user']
