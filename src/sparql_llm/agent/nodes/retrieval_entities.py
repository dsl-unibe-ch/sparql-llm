"""Resolve the entity names in a question to URIs, for the model to use instead of label filters."""

from typing import Any

from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig

from sparql_llm.agent.request_project import project_of
from sparql_llm.agent.state import State, StepOutput
from sparql_llm.config import Configuration
from sparql_llm.entity_resolver import Resolution, ambiguity_note, get_resolver
from sparql_llm.project import Project, label_property_names
from sparql_llm.utils import logger

_ENTITIES_PREAMBLE = """--- ENTITIES FOUND ---
Names from the question, matched against the labels in the knowledge graph. Each candidate says how it matched:
"exact" (same words), "contains the name" (all its words, plus more such as a first name), "similar spelling",
or "partial" (the label is only part of the name, e.g. the city "Bern" for "University of Bern" — usually a different entity).
- Use the URI directly, e.g. `VALUES ?person { <uri> }`, instead of filtering on the label.
- If several candidates fit and the question does not say which one, do not guess. When a name is marked AMBIGUOUS, follow its note: query all its candidates in VALUES and let the results show which one the question is about.
- If candidates share the same label and nothing tells them apart, use all of them in VALUES.
- Ignore a candidate whose label does not denote the name in the question (a different person or place that merely looks similar).
- If a name has no match, or you ignore every candidate for it, treat it as not found: fall back to a label filter on {label} and tell the user the name was not found exactly.
"""


def entities_preamble(project: Project) -> str:
    return _ENTITIES_PREAMBLE.replace("{label}", label_property_names([project]))


def format_entities_message(resolutions: list[Resolution], project: Project) -> str:
    parts = [entities_preamble(project)]
    for res in resolutions:
        if not res.candidates:
            parts.append(f'\n"{res.name}": no match.')
            continue
        shown = f"{len(res.candidates)} of {res.total}" if res.total > len(res.candidates) else str(res.total)
        parts.append(f'\n"{res.name}": {shown} candidate(s)')
        for c in res.candidates:
            years = f", {c.years}" if c.years else ""
            parts.append(f"- <{c.uri}> {c.label} ({c.type}{years}) — {c.match}")
        note = ambiguity_note(res.name, res.candidates)
        if note:
            parts.append(note)
    return "\n".join(parts)


async def resolve_entities(state: State, config: RunnableConfig) -> dict[str, Any]:
    """Look up each extracted entity name; add the candidates as a message ahead of retrieval."""
    configuration = Configuration.from_runnable_config(config)
    names = state.structured_question.extracted_entities
    if not configuration.enable_entities_resolution or not names:
        return {}
    project = project_of(configuration)
    resolver = get_resolver(project)
    if not resolver.available:
        return {"steps": [StepOutput(label="🖇️ Entity index not built yet: names matched by label")]}
    try:
        resolutions = [r for r in (resolver.resolve(n) for n in names) if r is not None]
    except Exception as exc:
        # Resolution is an aid: a failure here falls back to label filters, never fails the chat.
        logger.warning("Entity resolution failed, falling back to label filters: %s", exc)
        return {"steps": [StepOutput(label="🖇️ Entity resolution unavailable: names matched by label")]}
    if not resolutions:
        return {}
    content = format_entities_message(resolutions, project)
    found = sum(1 for r in resolutions if r.candidates)
    return {
        "messages": [HumanMessage(content=content, name="resolve_entities")],
        "steps": [StepOutput(label=f"🖇️ Linked {found} of {len(resolutions)} entities", details=content)],
    }
