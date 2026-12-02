"""Race two actual hubs on disposable PostgreSQL; supply FLYWHEEL_TEST_PG_DSN."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import json

import build_pilot
from smoke import api, port, wait
from db import shared
from intake.service import Intake


class Failover(unittest.TestCase):
    def test_two_hubs_and_restore(self):
        dsn = os.environ["FLYWHEEL_TEST_PG_DSN"]
        space = "acceptance-" + str(uuid.uuid4())
        root = Path(self.enter_temp())
        historical = root / "legacy.sqlite"
        with closing(sqlite3.connect(historical)) as db:
            db.executescript("""CREATE TABLE templates(id TEXT PRIMARY KEY,definition TEXT NOT NULL);""")
            workflow = (build_pilot.ROOT / "templates/delivery.json").read_text()
            db.execute("INSERT INTO templates VALUES ('archived-workflow',?)", (workflow,))
            db.commit()

        with patch.dict(os.environ, FLYWHEEL_ORCHESTRATION_DSN=dsn, FLYWHEEL_ORCHESTRATION_SPACE=space,
                        FLYWHEEL_ORCHESTRATION_PYTHON=sys.executable):
            self.addCleanup(self.remove_space, dsn, space)
            counts, _ = shared.initialize(historical)
            self.assertEqual(counts, {"templates": 1})
            with self.assertRaises(Exception):
                shared.initialize(historical)
            pilot = build_pilot.Pilot()
            self.addCleanup(pilot.doCleanups)
            pilot.setUp()
            port2 = port()
            second = f"http://127.0.0.1:{port2}"
            env = dict(os.environ, FLYWHEEL_DB=str(root/"unused"), FLYWHEEL_BIND=f"127.0.0.1:{port2}",
                       FLYWHEEL_CONFIG=str(pilot.profile.parent/"users.json"),FLYWHEEL_BUILD_PROFILE=str(pilot.profile))
            binary = os.environ.get("FLYWHEEL_TEST_BINARY", str(build_pilot.ROOT/"target/debug/flywheel"))
            replica = subprocess.Popen([binary,"hub"],env=env)
            self.addCleanup(pilot.stop,replica)
            wait(lambda: api(second, "/mode", ""))
            intake2 = Intake(root/"unused", dict(users=pilot.intake.users), pilot.intake.profiles, second)
            dispatchers = iter((pilot.intake.dispatch, intake2.dispatch))
            with patch.object(pilot.intake,"dispatch",side_effect=lambda:next(dispatchers)()):
                op = pilot.admit(second=True)
            self.assertEqual(len(api(second,"/api/worker/builds",pilot.worker)),1)
            # A verified approval fixture at the decision boundary avoids external publication.
            head = "1"*40
            with shared.transaction() as path, closing(sqlite3.connect(path)) as db:
                db.execute("UPDATE build_decisions SET head=?,observed=?,decision='pending' WHERE operation=?",(head,head,op))
                db.commit()
            def decide(base):
                req = Request(base+"/api/builds/"+op+"/decision",json.dumps(dict(head_sha=head,decision="approved")).encode(),
                              headers={"Authorization":"Bearer "+pilot.reviewer,"Content-Type":"application/json"})
                try:
                    with urlopen(req,timeout=10) as response:
                        return response.status
                except HTTPError as error:
                    return error.code
            with ThreadPoolExecutor(2) as pool:
                self.assertEqual(sorted(pool.map(decide,[pilot.hub,second])),[200,404])
            pilot.proc.kill()
            pilot.proc.wait()
            job = api(second,"/api/worker/builds",pilot.worker)[0]
            self.assertEqual(job["decision"],"requested_approved")
            self.assertEqual(job["submit"]["inputs"]["budget_cents"],75)
            self.assertEqual(api(second,"/api/builds",pilot.member),[])
            api(second,"/api/builds/"+op,pilot.member,status=404)
            backup = root/"after.sqlite"
            revision,digest,stats = shared.export(backup)
            self.assertGreater(revision,0)
            self.assertEqual(stats["build_assignments"],1)
            with closing(sqlite3.connect(backup)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM intake_dispatch WHERE run IS NOT NULL").fetchone()[0],1)
                self.assertEqual(db.execute("SELECT definition FROM templates WHERE id='archived-workflow'").fetchone()[0],workflow)
                self.assertEqual(db.execute("SELECT owner FROM runs WHERE id=?",(op,)).fetchone()[0],"owner-ada")
            self.assertFalse((root/"unused").exists())
            self.assertFalse((pilot.profile.parent/"hub.sqlite").exists())
            other = space+"-restore"
            with patch.dict(os.environ,FLYWHEEL_ORCHESTRATION_SPACE=other):
                self.addCleanup(self.remove_space,dsn,other)
                self.assertEqual(shared.initialize(backup)[0],stats)
                self.assertEqual(shared.export(root/"restored.sqlite")[2],stats)

    def enter_temp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return tmp.name

    @staticmethod
    def remove_space(dsn,space):
        with shared.psycopg.connect(dsn) as pg:
            pg.execute(f"DELETE FROM {shared.TABLE} WHERE space=%s",(space,))


if __name__=="__main__":
    unittest.main()
