"""Object storage for simulation outputs.

Backends:

* ``gcs``   - Google Cloud Storage with V4 signed URLs (production on GKE).
* ``s3``    - any S3-compatible store (MinIO in Docker Compose, AWS S3).
* ``local`` - a directory on disk; downloads go through the API with an
  HMAC-signed, expiring token (unit tests and single-machine development).

Keys are ``jobs/<job_id>/<name>`` and ``sweeps/<sweep_id>/<name>``. Because
they are keyed by job ID, a redelivered job simply overwrites its own files.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import mimetypes
import shutil
import time
from pathlib import Path
from typing import Optional, Protocol
from urllib.parse import quote

from .config import Settings


class Storage(Protocol):
    def put_file(self, key: str, path: Path, content_type: Optional[str] = None) -> int: ...

    def put_bytes(self, key: str, data: bytes, content_type: Optional[str] = None) -> int: ...

    def get_bytes(self, key: str) -> bytes: ...

    def exists(self, key: str) -> bool: ...

    def signed_url(self, key: str, ttl_s: int, filename: Optional[str] = None) -> str: ...

    def ping(self) -> bool: ...


def _ctype(key: str, content_type: Optional[str]) -> str:
    if content_type:
        return content_type
    guess, _ = mimetypes.guess_type(key)
    return guess or "application/octet-stream"


def _safe_key(key: str) -> str:
    key = key.lstrip("/")
    if not key or ".." in key.split("/"):
        raise ValueError(f"invalid storage key {key!r}")
    return key


# --------------------------------------------------------------------------- local


class LocalStorage:
    def __init__(self, root: str, secret: str, public_base_url: str):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.secret = secret.encode()
        self.base = public_base_url.rstrip("/")

    def _path(self, key: str) -> Path:
        p = (self.root / _safe_key(key)).resolve()
        if self.root.resolve() not in p.parents:
            raise ValueError("key escapes storage root")
        return p

    def put_file(self, key: str, path: Path, content_type: Optional[str] = None) -> int:
        dst = self._path(key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(dst.suffix + ".tmp")
        shutil.copyfile(path, tmp)
        tmp.replace(dst)  # atomic: readers never see a partial file
        return dst.stat().st_size

    def put_bytes(self, key: str, data: bytes, content_type: Optional[str] = None) -> int:
        dst = self._path(key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(dst.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(dst)
        return len(data)

    def get_bytes(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def local_path(self, key: str) -> Path:
        return self._path(key)

    def sign(self, key: str, expires: int) -> str:
        mac = hmac.new(self.secret, f"{key}\n{expires}".encode(), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(mac).decode().rstrip("=")

    def verify(self, key: str, expires: int, sig: str) -> bool:
        if expires < time.time():
            return False
        return hmac.compare_digest(self.sign(key, expires), sig)

    def signed_url(self, key: str, ttl_s: int, filename: Optional[str] = None) -> str:
        expires = int(time.time()) + int(ttl_s)
        return f"{self.base}/files/{quote(_safe_key(key))}?expires={expires}&sig={self.sign(key, expires)}"

    def ping(self) -> bool:
        return self.root.exists()


# --------------------------------------------------------------------------- s3


class S3Storage:
    def __init__(self, settings: Settings):
        import boto3
        from botocore.config import Config

        common = dict(
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key,
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                          retries={"max_attempts": 5, "mode": "standard"}),
        )
        self.bucket = settings.storage_bucket
        self.client = boto3.client("s3", endpoint_url=settings.s3_endpoint_url, **common)
        # Presigned URLs must use the hostname the *browser* can reach (localhost
        # for compose), which can differ from the in-cluster endpoint.
        public = settings.s3_public_endpoint_url or settings.s3_endpoint_url
        self.signer = boto3.client("s3", endpoint_url=public, **common)

    def ensure_bucket(self) -> None:
        from botocore.exceptions import ClientError

        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError:
            self.client.create_bucket(Bucket=self.bucket)

    def put_file(self, key: str, path: Path, content_type: Optional[str] = None) -> int:
        self.client.upload_file(str(path), self.bucket, _safe_key(key),
                                ExtraArgs={"ContentType": _ctype(key, content_type)})
        return path.stat().st_size

    def put_bytes(self, key: str, data: bytes, content_type: Optional[str] = None) -> int:
        self.client.put_object(Bucket=self.bucket, Key=_safe_key(key), Body=data,
                               ContentType=_ctype(key, content_type))
        return len(data)

    def get_bytes(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=_safe_key(key))["Body"].read()

    def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self.client.head_object(Bucket=self.bucket, Key=_safe_key(key))
            return True
        except ClientError:
            return False

    def signed_url(self, key: str, ttl_s: int, filename: Optional[str] = None) -> str:
        params = {"Bucket": self.bucket, "Key": _safe_key(key)}
        if filename:
            params["ResponseContentDisposition"] = f'attachment; filename="{filename}"'
        return self.signer.generate_presigned_url("get_object", Params=params, ExpiresIn=int(ttl_s))

    def ping(self) -> bool:
        self.client.head_bucket(Bucket=self.bucket)
        return True


# --------------------------------------------------------------------------- gcs


class GCSStorage:
    def __init__(self, settings: Settings):
        from google.cloud import storage as gcs

        self.client = gcs.Client()
        self.bucket = self.client.bucket(settings.storage_bucket)
        self.signing_sa = settings.gcs_signing_service_account
        self._creds = None

    def _blob(self, key: str):
        return self.bucket.blob(_safe_key(key))

    def put_file(self, key: str, path: Path, content_type: Optional[str] = None) -> int:
        self._blob(key).upload_from_filename(str(path), content_type=_ctype(key, content_type))
        return path.stat().st_size

    def put_bytes(self, key: str, data: bytes, content_type: Optional[str] = None) -> int:
        self._blob(key).upload_from_string(data, content_type=_ctype(key, content_type))
        return len(data)

    def get_bytes(self, key: str) -> bytes:
        return self._blob(key).download_as_bytes()

    def exists(self, key: str) -> bool:
        return self._blob(key).exists()

    def signed_url(self, key: str, ttl_s: int, filename: Optional[str] = None) -> str:
        import datetime as dt

        kwargs = {}
        if filename:
            kwargs["response_disposition"] = f'attachment; filename="{filename}"'
        if self.signing_sa:
            # Under GKE Workload Identity there is no private key on disk; sign
            # through the IAM signBlob API using the pod's access token.
            import google.auth
            import google.auth.transport.requests

            if self._creds is None:
                self._creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
            if not self._creds.valid:
                self._creds.refresh(google.auth.transport.requests.Request())
            kwargs.update(service_account_email=self.signing_sa, access_token=self._creds.token)
        return self._blob(key).generate_signed_url(version="v4", expiration=dt.timedelta(seconds=int(ttl_s)),
                                                   method="GET", **kwargs)

    def ping(self) -> bool:
        return self.bucket.exists()


def make_storage(settings: Settings) -> Storage:
    if settings.storage_backend == "s3":
        return S3Storage(settings)
    if settings.storage_backend == "gcs":
        return GCSStorage(settings)
    return LocalStorage(settings.storage_local_dir, settings.secret_key, settings.public_base_url)
