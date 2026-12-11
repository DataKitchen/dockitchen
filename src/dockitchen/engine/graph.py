"""The step graph: seed is the root; each step names its parent with `after`."""
from __future__ import annotations

from dockitchen.engine.ids import order_key
from dockitchen.engine.steps import Step

SEED = "seed"


class GraphError(Exception):
    pass


class Graph:
    def __init__(self, steps: dict[str, Step], kids: dict[str, list[str]]):
        self.steps = steps
        self._kids = kids

    @classmethod
    def from_steps(cls, steps: list[Step]) -> "Graph":
        by_id: dict[str, Step] = {}
        for s in steps:
            if s.id in by_id:
                first = by_id[s.id]
                names = [x.path.name if x.path else x.id for x in (first, s)]
                raise GraphError(f"two step files have id {s.id}: {names[0]} and {names[1]}")
            by_id[s.id] = s
        kids: dict[str, list[str]] = {SEED: []}
        for s in steps:
            kids.setdefault(s.id, [])
        for s in sorted(steps, key=lambda s: order_key(s.id)):     # children in creation order (engine/ids.py)
            if s.after != SEED and s.after not in by_id:
                name = s.path.name if s.path else s.id
                raise GraphError(f"{name}: after: {s.after} names no step")
            kids[s.after].append(s.id)
        g = cls(by_id, kids)
        reached = set(g.descendants(SEED))
        loose = sorted(set(by_id) - reached, key=order_key)
        if loose:
            raise GraphError(f"cycle: steps {', '.join(loose)} never reach the seed")
        return g

    def children(self, id: str) -> list[str]:
        return list(self._kids.get(id, []))

    def parent(self, id: str) -> str:
        return self.steps[id].after

    def descendants(self, id: str) -> list[str]:
        out: list[str] = []
        for c in self.children(id):
            out.append(c)
            out.extend(self.descendants(c))
        return out

    def order(self) -> list[str]:
        return self.descendants(SEED)


def render_mermaid(graph: Graph, current: str, stale: set[str], unreproducible: set[str]) -> str:
    def cls(id: str) -> str:
        if id == current:
            return ":::current"
        if id in stale:
            return ":::stale"
        if id in unreproducible:
            return ":::unreproducible"
        return ""

    lines = ["graph TD", f'    seed["seed"]{cls(SEED)}']
    for id in graph.order():
        s = graph.steps[id]
        label = " ".join(x for x in (id, s.action, s.target) if x)
        lines.append(f'    {id}["{label}"]{cls(id)}')
    for id in graph.order():
        lines.append(f"    {graph.parent(id)} --> {id}")
    lines += ["    classDef current fill:#cfe8ff,stroke:#1c6fd1,stroke-width:3px",
              "    classDef stale fill:#fff3c4,stroke:#c9a100,stroke-dasharray:4 3",
              "    classDef unreproducible fill:#eee,stroke:#888,stroke-dasharray:2 2"]
    return "\n".join(lines) + "\n"
