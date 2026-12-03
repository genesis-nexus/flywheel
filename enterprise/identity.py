"""Verify enterprise access tokens before translating them to loopback hub principals."""
import json
from pathlib import Path
from urllib.parse import urlsplit


class Identity:
    def __init__(self, path, users):
        import jwt
        config=json.loads(Path(path).read_text())
        self.issuer=config["issuer"]
        self.audience=config["audience"]
        self.subjects=config["subjects"]
        if not self.subjects or len(set(self.subjects.values()))!=len(self.subjects):
            raise ValueError("Map each corporate identity to a distinct principal")
        self.groups=config["groups"]
        self.users={user["id"]:user for user in users}
        self.origins=set(config["origins"])
        if (not self.audience or not self.origins or any(not self.https(v) for v in [self.issuer,*self.origins])
                or any(urlsplit(v).path not in ("","/") for v in self.origins)
                or any(i not in self.users for i in self.subjects.values())
                or any(role not in ("admin","editor","reviewer","viewer") for role in self.groups.values())):
            raise ValueError("Invalid corporate issuer, origin or principal mapping")
        self.algorithm=config.get("algorithm","RS256")
        if self.algorithm not in ("RS256","EdDSA"):
            raise ValueError("Use asymmetric verification keys")
        self.keys={}
        self.jwks=None
        if "jwks_uri" in config:
            if not self.https(config["jwks_uri"]) or "keys" in config:
                raise ValueError("Configure one trusted HTTPS key set")
            self.jwks=jwt.PyJWKClient(config["jwks_uri"],timeout=5)
        else:
            for raw in config["keys"]:
                if not raw.get("kid") or raw["kid"] in self.keys or "d" in raw or raw.get("use","sig")!="sig":
                    raise ValueError("Expected unique public signing keys")
                self.keys[raw["kid"]]=jwt.PyJWK.from_dict(raw,algorithm=self.algorithm).key

    @staticmethod
    def https(url):
        u=urlsplit(url)
        return u.scheme=="https" and bool(u.hostname) and not (u.username or u.password or u.query or u.fragment)

    def user(self, token):
        import jwt
        try:
            if not token or len(token)>16384:
                raise ValueError()
            header=jwt.get_unverified_header(token)
            if header.get("alg")!=self.algorithm or header.get("crit") or not isinstance(header.get("kid"),str):
                raise ValueError()
            key=self.jwks.get_signing_key(header["kid"]).key if self.jwks else self.keys[header["kid"]]
            claims=jwt.decode(token,key,algorithms=[self.algorithm],audience=self.audience,issuer=self.issuer,
                              options={"require":["iss","aud","exp","iat","sub","groups"]})
            principal=self.users[self.subjects[claims["sub"]]]
            groups=claims["groups"]
            if not isinstance(groups,list) or principal["role"] not in [self.groups.get(g) for g in groups]:
                raise ValueError()
            return principal
        except (jwt.PyJWTError,ValueError,KeyError,TypeError) as exc:
            raise PermissionError("An authorized corporate sign-in is required") from exc

    def internal_bearer(self, headers, method):
        forwarded=headers.get("X-Forwarded-Access-Token")
        if forwarded and method not in ("GET","HEAD") and headers.get("Origin") not in self.origins:
            raise PermissionError("Invalid corporate request origin")
        token=forwarded or headers.get("Authorization","").removeprefix("Bearer ")
        return "Bearer "+self.user(token)["token"]
