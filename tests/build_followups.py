"""Durable check polling, branch contention and owner projections on the actual hub."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock
import build_pilot
from smoke import api
from intake.store import db
sys.path.insert(0,str(build_pilot.ROOT/"apps/flywheel/src/pr_checks"))
from poll import apply, begin, execute, observe


class Followups(unittest.TestCase):
    def test_reorder_race_and_caps(self):
        pilot=build_pilot.Pilot()
        self.addCleanup(pilot.doCleanups)
        pilot.setUp()
        op=pilot.admit()
        database=pilot.profile.parent/"hub.sqlite"
        repo=pilot.cfg["repository"]
        old,new,third="a"*40,"b"*40,"c"*40
        owner=pilot.cfg["principal"]
        with db(database) as c:
            stored=json.loads(c.execute("SELECT state FROM build_assignments WHERE operation=?",(op,)).fetchone()[0])
            stored.update(head_sha=old,intent=dict(repository=repo,head_sha=old,base_sha=pilot.cfg["base_sha"],
                base_ref="refs/heads/main",head_ref="refs/heads/flywheel/"+op),
                receipts={"draft_pr":{"status":"confirmed","draft_pr_number":17}},outcome="verified_draft_pr")
            c.execute("UPDATE build_assignments SET state=? WHERE operation=?",(json.dumps(stored),op))
            c.execute("UPDATE build_decisions SET decision='approved',head=?,observed=? WHERE operation=?",(old,old,op))
        def start():
            return begin(database,owner,repo)[0]
        policy=dict(rounds=2,budget_cents=6,round_cents=3)
        failed=[dict(id=8,name="linux",status="completed",conclusion="failure")]
        success=[dict(id=9,name="linux",status="completed",conclusion="success")]
        early,current=start(),start()
        apply(database,current,old,failed,policy)
        apply(database,early,old,success,policy)
        proof=lambda job,head:[dict(head_sha=head,verdict="verified")]
        validation=Mock(side_effect=proof)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _:execute(database,current,old,validation),range(2)))
        validation.assert_called_once()
        apply(database,start(),old,failed,policy)
        delayed,next_head=start(),start()
        apply(database,next_head,new,success,policy)
        apply(database,delayed,old,success,policy)
        execute(database,next_head,new,validation)
        self.assertEqual(validation.call_count,2)
        def owner_view():
            return api(pilot.hub,"/api/builds/"+op,pilot.owner)
        self.assertEqual(owner_view()["decision"]["state"],"stale")
        self.assertEqual(owner_view()["check_head"],new)
        self.assertEqual(len(owner_view()["followups"]),2)
        for caps in (dict(policy,rounds=1,budget_cents=100),dict(policy,rounds=100,budget_cents=6)):
            apply(database,start(),third,failed,caps)
            self.assertIn("limit reached",owner_view()["followup_action"])
        for url in pilot.urls:
            self.assertEqual(api(url,"/api/builds",pilot.member),[])
            api(url,"/api/builds/"+op,pilot.member,status=404)
            api(url,"/api/builds/"+op+"/decision",pilot.reviewer,dict(head_sha=old,decision="approved"),404)
        self.assertEqual(begin(database,"member-bo",repo),[])
        remote=Mock(bot="app",repo_id=1)
        remote.marker.return_value="marker"
        pr=dict(number=17,state="open",draft=True,user={"login":"app"},body="marker",
                head=dict(repo={"id":1},sha=new,ref="flywheel/"+op),
                base=dict(repo={"id":1},sha=pilot.cfg["base_sha"],ref="main"))
        remote.api.side_effect=[pr,{"check_runs":[dict(failed[0],head_sha=old),dict(success[0],head_sha=new)]},pr]
        self.assertEqual(observe(remote,current),(new,success))


if __name__=="__main__":
    unittest.main()
