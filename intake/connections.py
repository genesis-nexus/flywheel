"""Validate and persist connections created from the local intake console."""
import re


def local_profile(owner, data, users, previous):
    def field(name, limit, required=True):
        value = data.get(name, "")
        if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
            raise ValueError(f"Enter a valid {name.replace('_', ' ')}")
        return value.strip()

    def scope(name, pattern, error):
        values = list(dict.fromkeys(value.strip() for value in field(name, 4000).split(",") if value.strip()))
        if not values or any(not re.fullmatch(pattern, value) for value in values):
            raise ValueError(error)
        return values

    provider = field("provider", 10)
    if provider not in ("github", "jira") or (previous and previous["provider"] != provider):
        raise ValueError("Choose GitHub or Jira Cloud for the connection")
    token = field("token", 4096, required=False) or previous.get("token", "")
    if not token or not all(33 <= ord(char) <= 126 for char in token):
        raise ValueError("Enter a valid provider token")
    audience = data.get("audience", [])
    reviewers = {user["id"] for user in users if user["role"] != "viewer"}
    if not isinstance(audience, list) or any(not isinstance(user, str) or user not in reviewers for user in audience):
        raise ValueError("Choose reviewers from this workspace")
    profile = dict(label=field("name", 80), provider=provider, owners=[owner],
                   audience=sorted({owner, *audience}), token=token)
    if provider == "github":
        profile["resources"] = scope("repositories", r"[A-Za-z0-9-]+/(?!\.{1,2}$)[A-Za-z0-9_.-]+",
                                     "Enter comma-separated GitHub repositories as owner/repository")
    else:
        site = field("site", 120).rstrip("/").lower()
        if not re.fullmatch(r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.atlassian\.net", site):
            raise ValueError("Enter a Jira Cloud site such as https://your-team.atlassian.net")
        email = field("email", 254)
        if not re.fullmatch(r"[^\s:@]+@[^\s:@]+", email):
            raise ValueError("Enter the Atlassian account email for this token")
        cloud_id = field("cloud_id", 36, required=False)
        if cloud_id and not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", cloud_id):
            raise ValueError("Enter a valid Jira Cloud ID")
        profile.update(site=site, email=email, cloud_id=cloud_id,
                       projects=scope("projects", r"[A-Za-z][A-Za-z0-9]*",
                                      "Enter comma-separated Jira project keys"))
    return profile


