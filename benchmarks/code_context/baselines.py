"""The three comparison arms the plan names, all measured on the delivered packet."""
import re

from benchmarks.repository_context.retrieval import retrieve
from . import generator


def block_end(lines, line, kind):
    """The enclosing block of one hit, as a reader would expand it after grep."""
    if kind == "py":
        head = lines[line - 1]
        indent = len(head) - len(head.lstrip())
        end = line
        for number in range(line + 1, min(line + 40, len(lines)) + 1):
            text = lines[number - 1]
            if text.strip() and (len(text) - len(text.lstrip())) <= indent and number > line:
                break
            end = number
        return min(end, line + 12)
    depth, end = 0, line
    for number in range(line, min(line + 60, len(lines)) + 1):
        text = lines[number - 1]
        depth += text.count("{") - text.count("}")
        end = number
        if depth <= 0 and number > line:
            break
    return min(end, line + 12)


def literal(snapshots, request, *, budget=600, count_tokens=None):
    """What a harness gets from literal search: matching lines, then the block it reads."""
    counter = count_tokens or (lambda text: len(text.encode("utf-8")))
    terms = generator.words(request)
    if not terms:
        return {"packet": "", "tokens": 0, "bytes": 0, "entries": [], "truncated": False, "status": "ok"}
    header = [f"{s.repository}@{s.sha}" for _, s in sorted(snapshots.items())]
    body, entries, truncated = [], [], False
    hits = []
    definition = re.compile(r"(?:class|def|function|const|let|var|interface|type)\s+([A-Za-z_$][\w$]*)")
    for key, snapshot in sorted(snapshots.items()):
        for path in sorted(snapshot.files):
            for number, text in enumerate(snapshot.lines(path), 1):
                folded = text.casefold()
                coverage = sum(term.casefold() in folded for term in terms)
                if not coverage:
                    continue
                match = definition.search(text)
                # A reader greps for the definition first; give literal search that same reach.
                if match and any(match.group(1).casefold() == term.casefold() for term in terms):
                    coverage += 2
                hits.append((-coverage, key, path, number))
    hits.sort()
    for _, key, path, number in hits:
        snapshot = snapshots[key]
        lines = snapshot.lines(path)
        end = block_end(lines, number, "py" if path.endswith(".py") else "js")
        entry = dict(corpus=key, path=path, start=number, end=end,
                     text="\n".join(f"{path}:{n}: {lines[n - 1]}" for n in range(number, end + 1)))
        body.append(entry)
        if counter("\n".join(header + [e["text"] for e in body])) <= budget:
            entries.append(entry)
        else:
            body.pop()
            truncated = True
    packet = "\n".join(header + [e["text"] for e in entries])
    return {"packet": packet, "tokens": counter(packet), "bytes": len(packet.encode()), "entries": entries,
            "truncated": truncated, "status": "ok", "hits": len(hits)}


def map_sqlite(snapshots, request, *, indexes, budget=600, count_tokens=None):
    """Flywheel's existing packet: the reviewed map plus SQLite FTS5 candidates."""
    counter = count_tokens or (lambda text: len(text.encode("utf-8")))
    share = max(1, budget // max(1, len(snapshots)))
    parts, entries, truncated = [], [], False
    for key, snapshot in sorted(snapshots.items()):
        index = (indexes or {}).get(key)
        try:
            result = retrieve(snapshot, "C", request, index=index, cap=share, count_tokens=count_tokens)
        except Exception as error:  # a missing or stale index falls back to text inside retrieve
            return {"packet": "", "tokens": 0, "bytes": 0, "entries": [], "truncated": False,
                    "status": "error", "reason": str(error)[:200]}
        parts.append(result["content"])
        entries.extend(dict(corpus=key, **citation) for citation in result["citations"])
        truncated = truncated or result["truncated"]
    packet = "\n".join(parts)
    return {"packet": packet, "tokens": counter(packet), "bytes": len(packet.encode()), "entries": entries,
            "truncated": truncated, "status": "ok"}


def cgr(snapshots, request, *, server, symbols=(), budget=600, count_tokens=None):
    """CGR alone: its resolutions and its own slice, with the lines it points at.

    A resolve hit is a location, so the lines are read from the admitted snapshot
    the way a harness would read them; a context piece already carries source.
    """
    counter = count_tokens or (lambda text: len(text.encode("utf-8")))
    if server is None:
        return {"packet": "", "tokens": 0, "bytes": 0, "entries": [], "truncated": False,
                "status": "not_run", "reason": "pinned CGR package or graph unavailable"}
    header = [f"{s.repository}@{s.sha}" for _, s in sorted(snapshots.items())]

    def source_for(path, start, end):
        for key, snapshot in sorted(snapshots.items()):
            if path in snapshot.files:
                lines = snapshot.lines(path)
                end = min(max(end, start), len(lines), start + 4)
                if 1 <= start <= len(lines):
                    return key, "\n".join(lines[start - 1:end])
        return None, ""

    pieces = []
    for symbol in symbols:
        try:
            for hit in server.call("resolve", {"target": symbol}) or []:
                pieces.append((hit["path"], int(hit["start_line"]), int(hit["end_line"]), "definition"))
                qualified = hit.get("qualified_name")
                if qualified:
                    for caller in (server.call("callers", {"qualified_name": qualified}) or {}).get("callers", [])[:3]:
                        pieces.append((caller["path"], int(caller["start_line"]), int(caller["end_line"]), "caller"))
        except Exception:
            continue
    slice_ = {}
    try:
        slice_ = server.call("context", {"target": request, "budget_tokens": min(budget, 600)}) or {}
    except Exception as error:
        slice_ = {"pieces": [], "error": str(error)[:200]}
    for piece in slice_.get("pieces", []):
        span = piece.get("span") or [1, 1]
        pieces.append((piece["file"], int(span[0]), int(span[1]), piece.get("why_included") or "context",
                       piece.get("source")))
    entries, truncated, seen = [], False, set()
    for piece in pieces:
        path, start, end, role = piece[0], piece[1], piece[2], piece[3]
        if (path, start) in seen:
            continue
        seen.add((path, start))
        key, text = source_for(path, start, end)
        if key is None:
            continue
        if len(piece) > 4 and piece[4]:
            text = piece[4]
        entry = dict(corpus=key, path=path, start=start, end=min(end, start + 4), role=role,
                     text=f"{role} {path}:{start} " + text.splitlines()[0] + ("\n" + "\n".join(text.splitlines()[1:]) if len(text.splitlines()) > 1 else ""))
        entries.append(entry)
        if counter("\n".join(header + [e["text"] for e in entries])) > budget:
            entries.pop()
            truncated = True
    packet = "\n".join(header + [e["text"] for e in entries])
    return {"packet": packet, "tokens": counter(packet), "bytes": len(packet.encode()), "entries": entries,
            "truncated": truncated, "status": "ok"}
