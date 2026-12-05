"""Signed-URL storage (local backend) and the API file endpoint."""

import time
from urllib.parse import parse_qs, urlparse

import pytest

from bskcloud.storage import LocalStorage


@pytest.fixture
def store(tmp_path):
    return LocalStorage(str(tmp_path / "s"), "secret", "http://testserver")


def test_put_get_and_signature(store):
    store.put_bytes("jobs/x/a.txt", b"hello")
    assert store.get_bytes("jobs/x/a.txt") == b"hello"
    url = store.signed_url("jobs/x/a.txt", 60)
    q = parse_qs(urlparse(url).query)
    exp, sig = int(q["expires"][0]), q["sig"][0]
    assert store.verify("jobs/x/a.txt", exp, sig)
    assert not store.verify("jobs/x/b.txt", exp, sig)  # signature bound to the key
    assert not store.verify("jobs/x/a.txt", exp + 1, sig)  # and to the expiry
    assert not store.verify("jobs/x/a.txt", int(time.time()) - 1, store.sign("jobs/x/a.txt", int(time.time()) - 1))


@pytest.mark.parametrize("key", ["../etc/passwd", "a/../../b", ""])
def test_path_traversal_rejected(store, key):
    with pytest.raises(ValueError):
        store.put_bytes(key, b"x")


def test_file_endpoint(client, services):
    services.storage.put_bytes("jobs/abc/data.bin", b"\x00\x01")
    url = services.storage.signed_url("jobs/abc/data.bin", 60)
    path = url.replace("http://testserver", "")
    r = client.get(path)
    assert r.status_code == 200 and r.content == b"\x00\x01"
    assert client.get(path.replace("sig=", "sig=x")).status_code == 403
    assert client.get("/files/jobs/abc/data.bin?expires=1&sig=abc").status_code == 403
