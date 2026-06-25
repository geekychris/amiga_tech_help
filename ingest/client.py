"""Tiny HTTP client for gravel-server. One class, no surprises."""

from __future__ import annotations

import os
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

DEFAULT_BASE = os.environ.get("GRAVEL_URL", "http://127.0.0.1:8766")


class Gravel:
    """Thin synchronous wrapper around gravel-server's /v1 routes."""

    def __init__(self, base: str = DEFAULT_BASE, timeout: float = 30.0) -> None:
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

    # ---- introspection -------------------------------------------------

    def schema(self) -> dict:
        return self._get("/v1/schema")

    def stats(self) -> dict:
        return self._get("/v1/stats")

    # ---- nodes ---------------------------------------------------------

    def upsert_node(self, ty: str, fields: dict) -> int:
        r = self._post(f"/v1/upsert-node/{ty}", {"fields": fields})
        return int(r["id"])

    def get_node(self, node_id: int) -> dict:
        return self._get(f"/v1/node/{node_id}")

    def get_node_by_key(self, ty: str, key: str) -> Optional[dict]:
        try:
            return self._get(f"/v1/node-by-key/{ty}/{key}")
        except _NotFound:
            return None

    def nodes_of_type(self, ty: str) -> List[dict]:
        return self._get(f"/v1/nodes-of-type/{ty}")

    # ---- edges ---------------------------------------------------------

    def upsert_edge(
        self,
        ty: str,
        from_: Tuple[str, str] | int,
        to: Tuple[str, str] | int,
        props: Optional[dict] = None,
    ) -> int:
        body = {
            "from": _key_payload(from_),
            "to":   _key_payload(to),
            "props": props or {},
        }
        r = self._post(f"/v1/upsert-edge/{ty}", body)
        return int(r["id"])

    def neighbors(self, node_id: int) -> dict:
        return self._get(f"/v1/neighbors/{node_id}")

    # ---- query ---------------------------------------------------------

    def query(self, q: dict) -> dict:
        return self._post("/v1/query", q)

    # ---- batched upsert convenience ------------------------------------

    def upsert_nodes(self, ty: str, rows: Iterable[dict]) -> List[int]:
        out = []
        for row in rows:
            out.append(self.upsert_node(ty, row))
        return out

    # ---- private -------------------------------------------------------

    def _get(self, path: str) -> Any:
        url = self.base + path
        r = self.session.get(url, timeout=self.timeout)
        return _handle(r)

    def _post(self, path: str, body: dict) -> Any:
        url = self.base + path
        r = self.session.post(url, json=body, timeout=self.timeout)
        return _handle(r)


class GravelError(RuntimeError):
    pass


class _NotFound(GravelError):
    pass


def _handle(r: requests.Response) -> Any:
    if r.status_code == 404:
        raise _NotFound(r.text)
    if r.status_code >= 400:
        msg = r.text
        try:
            msg = r.json().get("error", msg)
        except Exception:
            pass
        raise GravelError(f"HTTP {r.status_code}: {msg}")
    if r.content:
        return r.json()
    return None


def _key_payload(ref) -> dict | int:
    if isinstance(ref, int):
        return ref
    if isinstance(ref, tuple) and len(ref) == 2:
        return {"ty": ref[0], "key": ref[1]}
    raise ValueError(f"bad key reference: {ref!r}")


def wait_for(base: str = DEFAULT_BASE, timeout_s: float = 10.0) -> Gravel:
    """Poll until the server answers /v1/stats. Useful at script startup."""
    deadline = time.time() + timeout_s
    g = Gravel(base=base)
    last_err = None
    while time.time() < deadline:
        try:
            g.stats()
            return g
        except Exception as e:
            last_err = e
            time.sleep(0.3)
    raise GravelError(f"gravel-server at {base} unreachable: {last_err}")
