"""Network helper: timeouts, retries and a Cancel that works between requests."""

from __future__ import annotations

import threading
import time
from typing import Callable, Optional

import requests

USER_AGENT = "BibleImporter/1.0 (+https://github.com/ZeusGreek10/LivePresenter-custom-bibles)"


class Cancelled(Exception):
    """The volunteer pressed Cancel."""


CONNECT_TIMEOUT = 10        # seconds to reach the server; the other timeout is for each wait for an answer


class NetworkError(Exception):
    """The server did not answer, or answered with something we cannot use."""

    def __init__(self, message: str, offline: bool = False, status: int = 0):
        super().__init__(message)
        self.offline = offline
        self.status = status        # the HTTP status when the server answered with an error


_NO_NETWORK = ("NameResolution", "getaddrinfo", "Name or service not known", "nodename nor servname",
               "Failed to establish a new connection", "Network is unreachable", "No route to host",
               "Temporary failure in name resolution")


def _connection_error(e: Exception) -> NetworkError:
    """"No internet connection" only when the server could not be reached at all. A connection that was refused as
    not secure, a proxy problem or a connection cut half way is a problem with this one server: another server
    (or another way to get the Bible) may still work."""
    if isinstance(e, (requests.exceptions.SSLError, requests.exceptions.ProxyError)):
        err = NetworkError("A safe connection to the server could not be made.")
    elif any(s in str(e) for s in _NO_NETWORK):
        err = NetworkError("No internet connection.", offline=True)
    else:
        err = NetworkError("The connection to the server was lost.")
    err.__cause__ = e
    return err


def check(cancel: Optional[threading.Event]) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def sleep(seconds: float, cancel: Optional[threading.Event]) -> None:
    """Sleeps but wakes up at once when Cancel is pressed."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        check(cancel)
        time.sleep(min(0.2, max(0.0, end - time.monotonic())))


def get(url: str, *, headers: Optional[dict] = None, timeout: float = 20, retries: int = 3,
        cancel: Optional[threading.Event] = None, params: Optional[dict] = None,
        session: Optional[requests.Session] = None, backoff: float = 2.0) -> requests.Response:
    """GET with retries. Raises NetworkError (readable) or Cancelled."""
    h = {"User-Agent": USER_AGENT}
    h.update(headers or {})
    getter = session.get if session is not None else requests.get
    last: Optional[Exception] = None
    for attempt in range(max(1, retries)):
        check(cancel)
        try:
            r = getter(url, headers=h, timeout=(CONNECT_TIMEOUT, timeout), params=params)
            if r.status_code == 200:
                return r
            last = NetworkError(f"The server answered {r.status_code}.", status=r.status_code)
            if r.status_code in (400, 401, 403, 404):
                break  # trying again will not help
        except requests.exceptions.ConnectionError as e:
            last = _connection_error(e)
        except requests.exceptions.RequestException as e:
            last = NetworkError("The server did not answer in time.")
            last.__cause__ = e
        if attempt + 1 < retries:
            sleep(backoff * (attempt + 1), cancel)
    assert last is not None
    raise last


def download(url: str, *, headers: Optional[dict] = None, timeout: float = 20,
             cancel: Optional[threading.Event] = None,
             progress: Optional[Callable[[int, int], None]] = None) -> bytes:
    """Downloads a big file in pieces, reporting (bytes so far, total or 0)."""
    h = {"User-Agent": USER_AGENT}
    h.update(headers or {})
    try:
        with requests.get(url, headers=h, timeout=(CONNECT_TIMEOUT, timeout), stream=True) as r:
            if r.status_code != 200:
                raise NetworkError(f"The server answered {r.status_code}.", status=r.status_code)
            try:
                total = int(r.headers.get("Content-Length") or 0)
            except ValueError:
                total = 0
            chunks: list[bytes] = []
            done = 0
            for chunk in r.iter_content(8192):
                check(cancel)
                chunks.append(chunk)
                done += len(chunk)
                if progress:
                    progress(done, max(total, done))    # the stated size is of the packed data: never "350%"
            return b"".join(chunks)
    except requests.exceptions.ConnectionError as e:
        raise _connection_error(e)
    except requests.exceptions.RequestException as e:
        err = NetworkError("The download was interrupted.")
        err.__cause__ = e
        raise err
