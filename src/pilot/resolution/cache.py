"""Recovery cache: stores validated *descriptors* (never candidate ids). Every hit is re-matched against the current observation and re-validated."""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass

from .models import ElementCandidate, PageObservation, TargetSpec
from .text import norm


def spec_fp(spec: TargetSpec) -> str:
    return hashlib.sha256(spec.model_dump_json().encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Descriptor:
    role: str; name: str; section: str; input_type: str; tag: str


class RecoveryCache:
    def __init__(self, ttl_s: float = 3600, max_items: int = 512):
        self._d: dict[tuple, tuple[float, Descriptor]] = {}; self.ttl, self.max = ttl_s, max_items
        self.hits = self.misses = self.invalidations = 0

    @staticmethod
    def struct_fp(obs: PageObservation) -> str:
        """Interface fingerprint WITHOUT names: multiset of (role, tag, input type). Relabelling keeps it (the descriptor re-match + validator handle that); adding / removing controls changes it."""
        from collections import Counter
        return hashlib.sha256(repr(sorted(Counter((c.role, c.tag, c.input_type) for c in obs.candidates).items())).encode()).hexdigest()[:12]

    @staticmethod
    def key(tenant: str, connection: str, workflow_version: str, step_id: str, op_index: int, spec: TargetSpec, obs: PageObservation, policy_version: str = "") -> tuple:
        return (tenant, connection, workflow_version, step_id, op_index, spec_fp(spec), obs.path, RecoveryCache.struct_fp(obs), policy_version)

    def get(self, key: tuple) -> Descriptor | None:
        v = self._d.get(key)
        if v and time.monotonic() - v[0] < self.ttl: return v[1]
        if v: self._d.pop(key, None)
        return None

    def put(self, key: tuple, c: ElementCandidate) -> None:
        if len(self._d) >= self.max: self._d.pop(next(iter(self._d)))
        self._d[key] = (time.monotonic(), Descriptor(c.role, norm(c.name), norm(c.section), c.input_type, c.tag))

    def invalidate(self, key: tuple) -> None:
        if self._d.pop(key, None) is not None: self.invalidations += 1

    @staticmethod
    def match(d: Descriptor, obs: PageObservation) -> ElementCandidate | None:
        """Exactly one candidate must satisfy the descriptor; zero or several => miss (multiple candidates invalidate the entry)."""
        hits = [c for c in obs.candidates if c.role == d.role and c.tag == d.tag and c.input_type == d.input_type and norm(c.name) == d.name and norm(c.section) == d.section]
        return hits[0] if len(hits) == 1 else None
