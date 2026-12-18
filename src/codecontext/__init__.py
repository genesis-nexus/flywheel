"""codecontext: a deterministic, model-free first-turn context map for any repository.

    from codecontext import Scope, Source, build_map
    scope = Scope("acme/api", "0f1e...", ("src/app.ts", "services/handler.py"))
    source = Source(scope, root="/srv/acme")
    packet = build_map("add a 14-day reporting window", source, budget=600)

No generative model, embedding model, vector service or network call is involved in
indexing, ranking or serving. The same scope and request always produce the same bytes.
"""
from .generator import build_map, collect, render
from .graph import CGRAdapter, CGRRefused, CGRUnavailable, TOOLS, VERSION, available
from .index import build_index, export_graph, readonly
from .scope import Scope, Source, discover_paths
from .tokens import counter

__all__ = ["Scope", "Source", "build_map", "collect", "render", "build_index", "export_graph",
           "readonly", "discover_paths", "counter", "CGRAdapter", "CGRUnavailable", "CGRRefused",
           "TOOLS", "VERSION", "available"]
__version__ = "0.1.0"
