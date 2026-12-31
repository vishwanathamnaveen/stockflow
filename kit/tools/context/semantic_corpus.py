"""Dependency map for incremental corpus assembly. No paths from the map are opened.
Missing, damaged or incompatible maps fall back to the existing corpus builders.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from common import write_atomic


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def content(path: Path):
    if not path.is_file():
        return None
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class Corpus(list):
    """Group documents by input and retain their *positions* in the verified index.
    Positions preserve ordering and repeated ids. A rename drops the old group.
    """
    def __init__(self, directory, profile):
        super().__init__()
        self.path = directory / 'sources.json'
        self.profile = fingerprint(profile)
        self.groups = {}
        self.lookups = {}
        self._prior_lookups = {}
        self._previous = {}
        self._records = []
        self._docs_sha = None
        self.reused = self.regenerated = 0
        try:
            state = json.loads(self.path.read_bytes())
            digest = state.pop('checksum')
            if digest != fingerprint(state) or self.profile != state['profile']:
                return
            raw = (directory / 'docs.jsonl').read_bytes()
            meta = json.loads((directory / 'meta.json').read_bytes())
            if state['docs_sha'] != hashlib.sha1(raw).hexdigest() or state['docs_sha'] != meta['docs_sha']:
                return
            self._records = [json.loads(line) for line in raw.splitlines()]
            self._docs_sha = state['docs_sha']
            self._previous = state['groups']
            self._prior_lookups = state.get('lookups', {})
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            pass

    def records(self, checksum):
        """The verified prior rows, when a caller is reading the same revision."""
        return self._records if checksum and self._docs_sha == checksum else None

    def add(self, key, inputs, generate):
        identity = fingerprint(inputs)
        start = len(self)
        prior = self._previous.get(key)
        if prior and prior['inputs'] == identity:
            self.extend(self._records[prior['start']:prior['stop']])
            self.reused += 1
        else:
            self.extend(generate())
            self.regenerated += 1
        self.groups[key] = {'inputs': identity, 'start': start, 'stop': len(self)}

    def lookup(self, key, inputs, generate):
        """Include misses by binding the sparse result to all queried identifiers."""
        signature = fingerprint(inputs)
        prior = self._prior_lookups.get(key)
        if prior and prior["inputs"] == signature:
            self.lookups[key] = prior
        else:
            self.lookups[key] = dict(inputs=signature, hits=generate())
        return self.lookups[key]["hits"]

    def save(self, docs_sha):
        state = dict(profile=self.profile, groups=self.groups, lookups=self.lookups, docs_sha=docs_sha)
        write_atomic(self.path, json.dumps(dict(state, checksum=fingerprint(state))))
