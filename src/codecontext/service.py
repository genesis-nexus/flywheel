"""Wire a scope to its index and optional graph. Shared by the CLI and the MCP server."""
from dataclasses import dataclass
from pathlib import Path

from . import generator, graph as graph_module, index as index_module
from .scope import Scope, Source


@dataclass
class Session:
    source: Source
    state: Path
    budget: int = 600
    count_tokens: object = None
    graph_python: str = None
    scope_report: dict = None

    def __post_init__(self):
        self.state = Path(self.state)
        self.state.mkdir(parents=True, exist_ok=True)
        self._index = None
        self._server = None
        self._identity = None
        self._graph_error = None

    @property
    def index_path(self):
        if self._index is None:
            target = self.state / (self.source.key + ".sqlite")
            index_module.build_index(self.source, target)
            self._index = target
        return self._index

    @property
    def graph_error(self):
        return self._graph_error

    def graph(self):
        """Open the private graph once; a missing or failed graph degrades to text."""
        if self._server is not None or self._graph_error is not None:
            return self._server
        if not self.graph_python:
            self._graph_error = "no graph interpreter configured"
            return None
        adapter = graph_module.CGRAdapter(self.graph_python, self.state / "graph",
                                          self.source.scope.repository.rsplit("/", 1)[-1])
        try:
            identity = adapter.build(self.source)
            self._server = adapter.open(self.source, identity)
        except (graph_module.CGRUnavailable, graph_module.CGRRefused) as error:
            self._graph_error = str(error)[:300]
        return self._server

    def map(self, request, *, budget=None, symbols=(), phrases=(), paths=()):
        return generator.build_map(request, self.source, budget=budget or self.budget,
                                   count_tokens=self.count_tokens, index=self.index_path,
                                   graph=self.graph(), symbols=symbols, phrases=phrases, paths=paths)

    def close(self):
        if self._server is not None:
            self._server.close()
            self._server = None
