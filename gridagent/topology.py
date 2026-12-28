"""只处理权威系统给出的有效供电边，不推断断开的连接。"""

from collections import defaultdict, deque
from functools import reduce

from .contracts import Snapshot


class InvalidTree(ValueError):
    pass


class Forest:
    def __init__(self, s: Snapshot):
        nodes = set(s.node_refs)
        roots = set(s.root_ids)
        meters = set(s.meters)
        if (
            len(nodes) != len(s.node_refs)
            or len(roots) != len(s.root_ids)
            or len(meters) != len(s.meters)
            or not roots <= nodes
            or not meters <= nodes
            or roots & meters
        ):
            raise InvalidTree("INVALID_NODE_SET")
        self.children = defaultdict(list)
        self.parent = {}
        self.meters = meters
        for p, c in s.edge_refs:
            if p not in nodes or c not in nodes or p == c or p in meters or c in roots:
                raise InvalidTree("INVALID_EDGE")
            if c in self.parent:
                raise InvalidTree("MULTIPLE_PARENTS_OR_DUPLICATE")
            self.parent[c] = p
            self.children[p].append(c)
        self.depth = dict.fromkeys(roots, 0)
        self.root = {r: r for r in roots}
        queue = deque(roots)
        while queue:
            p = queue.popleft()
            for c in self.children[p]:
                self.root[c] = self.root[p]
                self.depth[c] = self.depth[p] + 1
                if self.depth[c] > 64:
                    raise InvalidTree("DEPTH_LIMIT")
                queue.append(c)
        if len(self.depth) != len(nodes):
            raise InvalidTree("CYCLE_OR_ORPHAN")

    def lca(self, ids: list[str]) -> str:
        if not ids or not set(ids) <= self.depth.keys():
            raise InvalidTree("UNKNOWN_NODE")
        if len({self.root[x] for x in ids}) != 1:
            raise InvalidTree("CROSS_ROOT")
        return reduce(self._pair, ids)

    def _pair(self, a, b):
        while self.depth[a] > self.depth[b]:
            a = self.parent[a]
        while self.depth[b] > self.depth[a]:
            b = self.parent[b]
        while a != b:
            a, b = self.parent[a], self.parent[b]
        return a

    def downstream(self, node):
        if node not in self.depth:
            raise InvalidTree("UNKNOWN_DEVICE")
        stack = [node]
        result = set()
        while stack:
            p = stack.pop()
            if p in self.meters:
                result.add(p)
            stack.extend(self.children[p])
        return result
