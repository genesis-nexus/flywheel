"""Resolve the Agent Hub skill revisions pinned to a PR review source."""


def review_skills(connection, pins, *, new_source=False):
    if not isinstance(pins, list) or len(pins) > 8:
        raise ValueError("Choose up to eight review skills")
    seen = set()
    result = []
    for pin in pins:
        if (not isinstance(pin, dict) or set(pin) != {"revision", "delivery"}
                or not isinstance(pin["revision"], str)
                or pin["delivery"] not in ("always", "on_demand")):
            raise ValueError("Choose a skill revision and delivery mode")
        row = connection.execute("""
            SELECT resource_id, name, body, version FROM resources
            WHERE revision=? AND kind='skill' AND archived=0
        """, (pin["revision"],)).fetchone()
        if row is None or row["resource_id"] in seen:
            raise ValueError("Select each available skill only once")
        if new_source and connection.execute("""
                SELECT 1 FROM resources WHERE resource_id=? AND version>?
                """, (row["resource_id"], row["version"])).fetchone():
            raise ValueError("Refresh and choose the latest active skill revision")
        seen.add(row["resource_id"])
        result.append(dict(**pin, name=row["name"], body=row["body"]))
    return result
