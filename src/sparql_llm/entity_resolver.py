"""Match entity names from a question against the labels in data/entity_names.json.

Lexical fuzzy matching (rapidfuzz), not embeddings: names need typo, accent and word-order
tolerance, which BM25 and dense vectors handle poorly. Calibrated on the 65,800 live labels:
token_set finds subsets ("Ogi" → "Ogi, Adolf"; "Ludwig Forrer" → "Forrer-Dändliker, Ludwig")
and token_sort ranks the exact form first.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from rapidfuzz import fuzz, process

from sparql_llm.project import Project, label_property_names
from sparql_llm.utils import logger

SCORE_CUTOFF = 86
_NOT_A_NAME = re.compile(r"^[\d\s./\-:]*$")


def normalise(text: str) -> str:
    """Lowercase, strip accents and punctuation, collapse spaces."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", ascii_text).split())


@dataclass
class Candidate:
    uri: str
    label: str
    type: str
    score: float
    birth: str = ""
    death: str = ""
    #: How the label relates to the name asked for: "exact", "contains the name",
    #: "partial" (the label is only part of the name) or "similar spelling".
    match: str = ""

    @property
    def years(self) -> str:
        if self.birth and self.death:
            return f"{self.birth}–{self.death}"
        if self.birth:
            return f"b. {self.birth}"
        return f"d. {self.death}" if self.death else ""


@dataclass
class Resolution:
    name: str
    candidates: list[Candidate]
    total: int


class EntityResolver:
    """Loads the entity files lazily (one per project) and reloads them when they change on disk."""

    def __init__(self, path: Path | list[Path]) -> None:
        self.paths = path if isinstance(path, list) else [path]
        self._mtime: tuple[float, ...] | None = None
        self._rows: list[dict[str, str]] = []
        self._keys: list[str] = []
        self._warned = False

    def _load(self) -> bool:
        existing = [p for p in self.paths if p.is_file()]
        if not existing:
            self._rows, self._keys, self._mtime = [], [], None
            if not self._warned:
                logger.info("Entity resolution unavailable: %s not built yet", ", ".join(map(str, self.paths)))
                self._warned = True
            return False
        try:
            mtime = tuple(p.stat().st_mtime for p in existing)
        except OSError:
            return bool(self._rows)
        if mtime == self._mtime:
            return bool(self._rows)
        try:
            rows = [row for p in existing for row in json.loads(p.read_text(encoding="utf-8"))["entities"]]
            keys = [normalise(r["label"]) for r in rows]
        except Exception as exc:
            logger.warning("Entity resolution unavailable: cannot read the entity names (%s)", exc)
            self._rows, self._keys = [], []
        else:
            self._rows, self._keys = rows, keys
        self._mtime = mtime
        return bool(self._rows)

    @property
    def available(self) -> bool:
        return self._load()

    def resolve(self, name: str, limit: int = 8) -> Resolution | None:
        """Candidates for one name; None if the name is not a name or no entity file exists."""
        query = normalise(name)
        if not query or _NOT_A_NAME.match(name.strip()) or not self._load():
            return None
        hits = process.extract(query, self._keys, scorer=fuzz.token_set_ratio, limit=None, score_cutoff=SCORE_CUTOFF)
        kinds = {idx: _match_kind(query, key) for key, _, idx in hits}
        # Only a label that holds the whole name may hide the rest. token_set also scores
        # 100 when the label is a mere part of the name ("Bern" for "University of Bern"),
        # and letting that suppress everything sends the question to the wrong entity.
        if any(kinds[idx] in _STRONG for _, _, idx in hits):
            hits = [h for h in hits if kinds[h[2]] in _STRONG]
        ranked = sorted(
            hits,
            key=lambda h: (
                _is_placeholder(self._rows[h[2]]),
                _KIND_ORDER[kinds[h[2]]],
                not (self._rows[h[2]].get("birth") or self._rows[h[2]].get("death")),
                -fuzz.token_sort_ratio(query, h[0]),
                -h[1],
            ),
        )
        candidates = []
        for _, score, idx in ranked[:limit]:
            row = self._rows[idx]
            candidates.append(
                Candidate(
                    row["uri"], row["label"], row["type"], round(score),
                    row.get("birth", ""), row.get("death", ""), kinds[idx],
                )
            )
        return Resolution(name, candidates, len(hits))


_STRONG = {"exact", "contains the name"}
_KIND_ORDER = {"exact": 0, "contains the name": 1, "similar spelling": 2, "partial": 3}


def _is_placeholder(row: dict[str, str]) -> bool:
    """A person known only by surname plus '??', nothing, or initials ("Weber, F", "Weber, J.").

    Real but uninformative: ranked after named people so a bare surname does not open
    with a list of placeholders.
    """
    if row.get("type") != "Person" or "," not in row["label"]:
        return False
    words = re.findall(r"[^\W\d_]+", row["label"].split(",", 1)[1])
    return all(len(w) == 1 for w in words)


def _match_kind(query: str, key: str) -> str:
    q, k = query.split(), key.split()
    if sorted(q) == sorted(k):
        return "exact"
    if set(q) <= set(k):
        return "contains the name"
    if set(k) <= set(q):
        return "partial"
    return "similar spelling"


def describe_for_tool(
    resolver: EntityResolver, name: str, project: Project, entity_type: str = "", limit: int = 5
) -> str:
    """The answer of the MCP resolve_entity_uri tool: candidates, or how to fall back."""
    label = label_property_names([project])
    if not resolver.available:
        return (
            "The entity index has not been built yet (admin → Rebuild index). Use a label filter on "
            f"{label} instead."
        )
    resolution = resolver.resolve(name, limit=max(limit, 1) * 4)
    candidates = [
        c for c in (resolution.candidates if resolution else []) if not entity_type or c.type.lower() == entity_type.lower()
    ][:limit]
    if not candidates:
        return (
            f"No entity matching '{name}' was found. Fall back to a label filter on {label} "
            "and tell the user the name was not found exactly."
        )
    lines = [f"Found {len(candidates)} candidate(s) for '{name}' (a \"partial\" one is only part of the name):"]
    for c in candidates:
        years = f", {c.years}" if c.years else ""
        lines.append(f"- <{c.uri}> {c.label} ({c.type}{years}) — {c.match}")
    note = ambiguity_note(name, candidates)
    if note:
        lines.append(note)
    elif len(candidates) > 1:
        lines.append("If several fit and the question does not say which, ask the user instead of guessing.")
    return "\n".join(lines)


def ambiguity_note(name: str, candidates: list[Candidate]) -> str:
    """What to do when several entities carry the whole name, or "" when at most one does.

    Models treat an "exact" label as settling the matter, and a bare "ask the user" was not
    enough: asked "Where did Henri Junod work as a missionary?", qwen took the exact "Junod,
    Henri" (a pastor) over "Junod, Henri-Alexandre" (the missionary). Querying every
    candidate lets the data pick the one the question is about.
    """
    strong = [c for c in candidates if c.match in _STRONG]
    if len(strong) < 2:
        return ""
    uris = " ".join(f"<{c.uri}>" for c in strong)
    return (
        f"AMBIGUOUS: {len(strong)} entities carry the name '{name}'. An \"exact\" label does not make it the one "
        "meant: several can share a label, and people are often called by part of their name. Unless the question itself names which one "
        "(dates, a second first name), do not pick one: query them all at once with "
        f"VALUES ?entity {{ {uris} }}, return each one's label with the results, and let the results show "
        "which one fits the question (role, place, period). In the answer, say there are several with this "
        "name and which one the facts belong to. If the results still do not tell them apart, list them "
        "with their years and ask the user which one is meant."
    )


_resolvers: dict[str, EntityResolver] = {}


def get_resolver(project: Project) -> EntityResolver:
    """The resolver over this project's entity names only; rebuilt when its file location changes."""
    # A project without an entities block has no names to resolve, whatever is left on disk.
    paths = [project.entity_names_path] if project.entities else []
    resolver = _resolvers.get(project.id)
    if resolver is None or resolver.paths != paths:
        resolver = _resolvers[project.id] = EntityResolver(paths)
    return resolver
