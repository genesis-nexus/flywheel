// This transport is included only by the standalone preview generator.
const sessionStorage = {
  values: new Map([["fw-token","preview"]]),
  getItem(key) {return this.values.get(key) || null;},
  setItem(key,value) {this.values.set(key,value);},
  removeItem(key) {this.values.delete(key);},
};
const clock = () => Math.floor(Date.now()/1000);
let nextTicket = 0;
const workspace = {
  user:{id:"preview",role:"editor",has_runner:true,has_cloud:false,budget_cents:5000},
  reviewers:["preview"],
  adapters:{demo:0,hermes:0,pi:0,opencode:0,"hermes-coding":0,"hermes-pr-review":0},
  templates:PREVIEW_TEMPLATES,runs:[],
};
const sampleResources = [
  {revision:"prompt-evidence-v1",resource_id:"prompt-evidence",version:1,kind:"prompt",name:"Evidence brief",body:"Describe the objective, deliverable and evidence.",archived:false,author:"Flywheel"},
  {revision:"skill-review-v1",resource_id:"skill-review",version:1,kind:"skill",name:"Review checklist",body:"Check the change against its acceptance criteria.",archived:false,author:"Flywheel"},
];
function sampleRun(template, brief, target) {
  return {
    id:"preview-"+ ++nextTicket, template_id:template.id, workflow:structuredClone(template.workflow),
    owner:"preview",reviewer:"preview",target,brief,created_at:clock(),status:"queued",
    cursor:0,attempt:1,spent_cents:0,lease:null,review_due:null,feedback:"",
    artifacts:[],grades:[],events:[{actor:"preview",at:clock(),message:"Started sample run"}],
  };
}
function sampleArtifact(r, s) {
  if (s.adapter === "hermes-coding") return {
    label:`Patch and verification - attempt ${r.attempt}`,
    body:[
      "Simulated evidence · example patch; no checkout or tests were run.",
      `Objective\n${r.brief}`,
      "Independent check (simulated): passed\nThe preview instructions describe where to find non-PR evidence.",
      [
        "Patch:",
        "diff --git a/docs/Workspace.md b/docs/Workspace.md",
        "--- a/docs/Workspace.md",
        "+++ b/docs/Workspace.md",
        "@@ -26,1 +26,3 @@",
        "+In the offline preview, choose **All outcomes** to see patch and verification evidence.",
        "+",
        " ## Agent runtimes, prompts and skills",
      ].join("\n"),
      r.feedback && `Reviewer feedback\n${r.feedback}`,
    ].filter(Boolean).join("\n\n"),
    repository:"genesis-nexus/flywheel",url:null,
  };
  return {
    label:`Sample brief · attempt ${r.attempt}`,
    body:`Objective\n${r.brief}\n\nDeliverable\n${[s.prompt,...(s.skills||[])].filter(Boolean).map(id=>sampleResources.find(v=>v.revision===id)?.body).concat(s.instruction).join("\n\n")}\n\nEvidence\nThe preview records each attempt and its reviewer feedback.\n${r.feedback}`,
    url:null,
  };
}
function advanceSample(r) {
  while (r.cursor < r.workflow.steps.length) {
    const s=r.workflow.steps[r.cursor];
    if(s.kind==="approval") {r.status="review";r.review_due=clock()+s.nudge_after_seconds;return;}
    if(s.kind==="agent") {
      r.artifacts.push({step:r.cursor,attempt:r.attempt,artifact:sampleArtifact(r,s)});
    } else {
      const body=r.artifacts.at(-1)?.artifact.body || "";
      const misses=s.terms.filter(t=>!body.toLowerCase().includes(t.toLowerCase())).map(t=>"Missing term: "+t);
      if(body.length<s.min_chars)misses.push("Below minimum length");
      const total=s.terms.length+1;
      r.grades.push({attempt:r.attempt,step:r.cursor,total,passed:total-misses.length,misses});
      if(misses.length) {
        if(r.attempt>=r.workflow.max_attempts){r.status="failed";return;}
        r.attempt++;r.cursor=r.workflow.rework_from;r.feedback=misses.join(". ");continue;
      }
    }
    r.events.push({actor:"preview",at:clock(),message:s.name});
    r.cursor++;
  }
  r.status="completed";
}
function decideSample(r, decision, note) {
  r.events.push({actor:"preview",at:clock(),message:decision+(note?" · "+note:"")});
  r.review_due=null;
  if(decision==="reject")r.status="rejected";
  else if(decision==="revise"&&r.attempt>=r.workflow.max_attempts)r.status="failed";
  else {
    if(decision==="revise"){r.attempt++;r.cursor=r.workflow.rework_from;r.feedback=note;}
    else r.cursor++;
    advanceSample(r);
  }
}
const codingTemplate = workspace.templates.find(t=>t.id==="hermes-coding");
const codingSample = sampleRun(codingTemplate,"Document where to find non-PR evidence in the offline preview.","local/preview");
advanceSample(codingSample);
decideSample(codingSample,"approve","");
workspace.runs.push(codingSample);
function sampleOutcomes(params) {
  const groups=new Map(),items=[];
  for(const r of workspace.runs) for(const [ordinal,e] of r.artifacts.entries()) {
    const a=e.artifact,repository=a.repository || "";
    const pr=Number(a.url?.match(/\/pull\/(\d+)$/)?.[1]) || null;
    const g=groups.get(repository) || {repository,outcomes:0,pull_requests:0};
    g.outcomes++;if(pr)g.pull_requests++;groups.set(repository,g);
    items.push({run_id:r.id,ordinal,repository,pr,label:a.label,url:a.url,workflow:r.workflow.name,
      step:r.workflow.steps[e.step].name,attempt:e.attempt,produced_at:r.created_at});
  }
  const repo=params.get("repo"),pr=params.get("pr"),offset=Number(params.get("offset")) || 0;
  const filtered=items.filter(v=>(!repo||v.repository===(repo==="~"?"":repo)) &&
    (params.get("kind")!=="pr"||v.pr) && (!pr||Number(pr)===v.pr)).sort((a,b)=>b.produced_at-a.produced_at);
  return {repositories:[...groups.values()].sort((a,b)=>a.repository.localeCompare(b.repository)),
    total:filtered.length,offset,page_size:30,items:filtered.slice(offset,offset+30)};
}
async function fetch(path,options={}) {
  const url=new URL(path,"https://preview.invalid"),parts=url.pathname.split("/").filter(Boolean);
  const data=options.body?JSON.parse(options.body):null;
  function reply(value,status=200){return new Response(JSON.stringify(value),{status});}
  if(url.pathname==="/mode") return reply({mode:"Local"});
  if(!sessionStorage.getItem("fw-token"))return reply({error:"Sign in to the preview."},401);
  if(parts[1]==="state")return reply(workspace);
  if(parts[1]==="resources"){
    if(!data)return reply(sampleResources);
    const parent=sampleResources.find(r=>r.revision===data.parent);
    if(data.parent && (!parent || sampleResources.some(r=>r.resource_id===parent.resource_id && r.version>parent.version)))return reply({error:"Reopen the latest revision."},409);
    const revision="revision-"+ ++nextTicket;
    sampleResources.unshift({...data,revision,author:"preview",resource_id:parent?.resource_id || revision,version:(parent?.version || 0)+1});
    return reply({revision});
  }
  if(parts[1]==="outcomes")return reply(sampleOutcomes(url.searchParams));
  if(parts[1]==="templates"&&data) {
    const id="template-"+ ++nextTicket;
    workspace.templates.push({id,workflow:data});return reply({id});
  }
  if(parts[1]==="runs" && !parts[2] && data) {
    const t=workspace.templates.find(v=>v.id===data.template_id);
    const r=sampleRun(t,data.brief,data.target);
    for(const [i,runtime] of Object.entries(data.runtimes || {})) r.workflow.steps[i].adapter=runtime;
    workspace.runs.unshift(r);advanceSample(r);return reply(r);
  }
  const r=workspace.runs.find(v=>v.id===parts[2]);
  if(!r)return reply({error:"Run unavailable"},404);
  if(parts[3]==="decision"&&data) {
    if(r.status!=="review"||r.attempt!==data.attempt||r.cursor!==data.cursor)return reply({error:"Review already decided"},409);
    decideSample(r,data.decision,data.note);
  }
  return reply(r);
}
