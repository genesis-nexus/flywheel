"""Hosted identity acceptance through the paired gateways, with disposable Ed25519 keys."""
import base64
import json
import os
from pathlib import Path
import secrets
import sqlite3
from contextlib import closing
import subprocess
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import build_pilot
from smoke import api, wait


def encode(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class Identity(unittest.TestCase):
    def test_hosted_and_rotation(self):
        pilot = build_pilot.Pilot()
        self.addCleanup(pilot.doCleanups)
        pilot.setUp()
        pilot.stop(pilot.proc)
        root = pilot.profile.parent
        key = Ed25519PrivateKey.generate()
        SSO = root / "identity.json"
        def trust(signing_key):
            SSO.write_text(json.dumps(dict(issuer="https://issuer.test",audience="flywheel",
                keys={"test":encode(signing_key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw))},
                subjects={"001":"owner-ada","002":"member-bo","003":"reviewer-lee"})))
        trust(key)
        def jwt(sub,**overrides):
            claims=dict(iss="https://issuer.test",aud="flywheel",sub=sub,exp=int(time.time())+600)
            claims.update(overrides)
            material=encode(b'{"alg":"EdDSA","kid":"test"}')+"."+encode(json.dumps(claims).encode())
            return material+"."+encode(key.sign(material.encode()))
        config = root/"users.json"
        users=json.loads(config.read_text())
        users["users"][2].update(role="editor",central_token=secrets.token_hex(24))
        users["users"][0]["worker_token"]=secrets.token_hex(24)
        config.write_text(json.dumps(users))
        logfile=root/"service.log"
        tokens=root/"identities"
        tokens.mkdir()
        legacy=pilot.owner
        pilot.owner,pilot.member,pilot.reviewer=jwt("001"),jwt("002"),jwt("003")
        (tokens/"owner-ada").write_text(pilot.owner)
        with patch.dict(os.environ,FLYWHEEL_IDENTITY_PROFILE=str(SSO),FLYWHEEL_INTAKE_TOKENS=str(tokens)):
            env=dict(os.environ,FLYWHEEL_DB=str(root/"hub.sqlite"),FLYWHEEL_CONFIG=str(config),
                     FLYWHEEL_BUILD_PROFILE=str(pilot.profile),FLYWHEEL_BIND=pilot.hub.split("//")[1])
            with logfile.open("wb") as output:
                hub=subprocess.Popen([os.environ.get("FLYWHEEL_TEST_BINARY",str(build_pilot.ROOT/"target/debug/flywheel")),"hub"],
                                     env=env,stderr=output)
            self.addCleanup(pilot.stop,hub)
            wait(lambda:api(pilot.hub,"/api/state",pilot.owner))
            path="/api/identity/grants"
            def grant(actor,audience="worker",target="central",ttl=300,**extra):
                return api(pilot.hub,path,actor,dict(audience=audience,target=target,ttl_seconds=ttl,**extra))
            first=grant(pilot.owner)
            second=grant(pilot.owner,replace=first["id"])
            other=grant(pilot.member)
            local=grant(pilot.owner,target="local")
            publisher=grant(pilot.owner,audience="publisher")
            pilot.link=build_pilot.Hub(pilot.hub,second["token"])
            op=pilot.admit()
            for base in pilot.urls:
                for denied in (legacy,jwt("001",aud="different"),jwt("001",iss="other"),jwt("unknown"),jwt("001",exp=0)):
                    api(base,"/api/state",denied,status=401)
                if base == pilot.urls[0]:
                    for denied in (first,publisher):
                        api(base,"/api/worker/builds",denied["token"],status=401)
                    api(base,"/api/publisher/builds",second["token"],status=401)
                    for grant_ in (other,local):
                        self.assertEqual(api(base,"/api/worker/builds",grant_["token"]),[])
                        api(base,"/api/worker/builds/"+op+"/journal",grant_["token"],status=404)
                else:
                    api(base,"/api/worker/builds",second["token"],status=404)
                api(base,"/api/builds",second["token"],status=401)
                self.assertEqual(api(base,"/api/builds",pilot.member),[])
                for suffix in ("","/events","/artifact"):
                    api(base,"/api/builds/"+op+suffix,pilot.member,status=404)
                api(base,"/api/builds/"+op+"/events",pilot.reviewer,status=404)
                api(pilot.hub,"/api/worker/builds/"+op,second["token"],{"action":"observed","head_sha":"1"*40},403)
                api(pilot.hub,"/api/publisher/builds/"+op,publisher["token"],{"action":"renew","event":{"kind":"effect_receipt"}},403)
                state=api(base,"/api/intake/board",pilot.owner)
                self.assertEqual(state[0]["run"],op)
                self.assertEqual(api(base,"/api/intake/board",pilot.member),[])
            with closing(sqlite3.connect(root/"hub.sqlite")) as db:
                db.execute("UPDATE build_decisions SET decision='pending', head=?,observed=? WHERE operation=?",("a"*40,"a"*40,op))
                db.commit()  # closing() ends the transaction, so the write is committed explicitly
            view=api(pilot.urls[1],"/api/builds/"+op,pilot.reviewer)
            self.assertNotIn("source_id",view)
            api(pilot.hub,path+"/"+second["id"]+"/revoke",pilot.member,{},404)
            api(pilot.hub,path+"/"+second["id"]+"/revoke",pilot.owner,{})
            api(pilot.hub,"/api/worker/builds",second["token"],status=401)
            short=grant(pilot.owner,ttl=2)
            api(pilot.urls[0],"/api/worker/demand",short["token"])
            time.sleep(2.1)
            api(pilot.hub,"/api/worker/demand",short["token"],status=401)
            trust(Ed25519PrivateKey.generate())
            api(pilot.hub,"/api/state",pilot.owner,status=401)
            with closing(sqlite3.connect(root/"hub.sqlite")) as db:
                audit=db.execute("SELECT issued,uses,revoked FROM identity_grants WHERE id=?",(second["id"],)).fetchone()
                self.assertTrue(all(audit))
                transcript=str(db.execute("SELECT * FROM identity_grants").fetchall())
            for value in (pilot.owner,first["token"],second["token"]):
                self.assertNotIn(value,logfile.read_text()+transcript)


if __name__=="__main__":
    unittest.main()
