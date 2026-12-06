"""Tarjan SCC / DFS cycle detection and half-open interval overlap verification."""

from __future__ import annotations

from collections import defaultdict
from typing import Iterable, Sequence

from .contracts import IntervalOverlapConflict, StandardEpochRecord


def detect_supersede_cycles(edges: Iterable[tuple[str, str]]) -> list[tuple[str, ...]]:
    """Detect self-loops and multi-hop cycles in supersession edges via DFS and Tarjan SCC."""
    adj: dict[str, list[str]] = defaultdict(list)
    nodes: set[str] = set()
    for src, dst in edges:
        if not src or not dst:
            continue
        adj[src].append(dst)
        nodes.add(src)
        nodes.add(dst)

    for node in adj:
        adj[node].sort()

    # Tarjan SCC to identify cyclic components
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    cyclic_nodes: set[str] = set()

    def strongconnect(node: str) -> None:
        nonlocal index_counter
        indices[node] = index_counter
        lowlink[node] = index_counter
        index_counter += 1
        stack.append(node)
        on_stack.add(node)

        for nxt in adj.get(node, ()):
            if nxt == node:
                cyclic_nodes.add(node)
            if nxt not in indices:
                strongconnect(nxt)
                lowlink[node] = min(lowlink[node], lowlink[nxt])
            elif nxt in on_stack:
                lowlink[node] = min(lowlink[node], indices[nxt])

        if lowlink[node] == indices[node]:
            scc: list[str] = []
            while True:
                member = stack.pop()
                on_stack.remove(member)
                scc.append(member)
                if member == node:
                    break
            if len(scc) > 1:
                cyclic_nodes.update(scc)

    for node in sorted(nodes):
        if node not in indices:
            strongconnect(node)

    if not cyclic_nodes:
        return []

    # Reconstruct deterministic witness cycle paths via 3-color DFS
    color: dict[str, int] = {}
    path: list[str] = []
    cycles: list[tuple[str, ...]] = []
    seen_cycles: set[tuple[str, ...]] = set()

    def dfs_witness(u: str) -> None:
        color[u] = 1
        path.append(u)
        for v in adj.get(u, ()):
            if color.get(v, 0) == 1:
                idx = path.index(v)
                cyc = tuple(path[idx:] + [v])
                if cyc not in seen_cycles:
                    seen_cycles.add(cyc)
                    cycles.append(cyc)
            elif color.get(v, 0) == 0:
                dfs_witness(v)
        path.pop()
        color[u] = 2

    for node in sorted(cyclic_nodes):
        if color.get(node, 0) == 0:
            dfs_witness(node)

    return cycles


def compute_topological_order(
    nodes: Iterable[str],
    edges: Iterable[tuple[str, str]],
) -> tuple[str, ...]:
    """Compute Kahn topological order (older -> newer) assuming an acyclic graph."""
    node_set = set(nodes)
    adj: dict[str, list[str]] = defaultdict(list)
    indegree: dict[str, int] = {n: 0 for n in node_set}
    for src, dst in edges:
        node_set.add(src)
        node_set.add(dst)
        indegree.setdefault(src, 0)
        indegree[dst] = indegree.get(dst, 0) + 1
        adj[src].append(dst)

    queue = sorted(n for n, deg in indegree.items() if deg == 0)
    order: list[str] = []
    while queue:
        cur = queue.pop(0)
        order.append(cur)
        for nxt in sorted(adj.get(cur, ())):
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
                queue.sort()
    return tuple(order)


def detect_interval_overlaps(
    records: Sequence[StandardEpochRecord],
    active_statuses: tuple[str, ...] = ("ACTIVE",),
) -> list[IntervalOverlapConflict]:
    """Check half-open [effective_from, effective_until) intervals per standard family."""
    by_family: dict[str, list[StandardEpochRecord]] = defaultdict(list)
    conflicts: list[IntervalOverlapConflict] = []

    for rec in records:
        if rec.effective_until is not None and rec.effective_from >= rec.effective_until:
            conflicts.append(
                IntervalOverlapConflict(
                    family=rec.family,
                    standard_a=rec.standard_id,
                    standard_b=rec.standard_id,
                    overlap_start=rec.effective_from,
                    overlap_end=rec.effective_until,
                    reason_code="ERR_INVALID_HALF_OPEN_INTERVAL",
                )
            )
        if rec.status in active_statuses:
            by_family[rec.family].append(rec)

    for family, members in sorted(by_family.items()):
        ordered = sorted(members, key=lambda r: (r.effective_from, r.standard_id))
        for i in range(len(ordered)):
            for j in range(i + 1, len(ordered)):
                a = ordered[i]
                b = ordered[j]
                # Overlap condition for half-open [s1, e1) and [s2, e2):
                # max(s1, s2) < min(e1, e2), treating None as +infinity
                start = max(a.effective_from, b.effective_from)
                if a.effective_until is None and b.effective_until is None:
                    end = None
                    overlaps = True
                elif a.effective_until is None:
                    end = b.effective_until
                    overlaps = start < end
                elif b.effective_until is None:
                    end = a.effective_until
                    overlaps = start < end
                else:
                    end = min(a.effective_until, b.effective_until)
                    overlaps = start < end

                if overlaps:
                    conflicts.append(
                        IntervalOverlapConflict(
                            family=family,
                            standard_a=a.standard_id,
                            standard_b=b.standard_id,
                            overlap_start=start,
                            overlap_end=end,
                            reason_code="ERR_EFFECTIVE_INTERVAL_OVERLAP",
                        )
                    )
    return conflicts
