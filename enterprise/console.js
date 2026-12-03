// A browser session is authenticated by the TLS identity proxy on each API call.
sessionStorage.setItem("fw-token","corporate-session");
if(location.pathname==="/organization") document.addEventListener("DOMContentLoaded",async()=>{
  const el=id=>document.getElementById(id);
  async function api(path,data) {
    const options=data===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)};
    const res=await fetch("/api/"+path,options), value=await res.json();
    if(!res.ok)throw Error(value.error||"Request failed");
    return value;
  }
  function button(label,fn){
    const b=document.createElement("button");b.textContent=label;b.onclick=()=>act(fn);return b;
  }
  async function act(fn){
    try{await fn();}catch(err){el("message").textContent=err.message;}
  }
  function text(tag,value){const n=document.createElement(tag);n.textContent=value;return n;}
  let active;
  async function refresh(){
    el("evidence").replaceChildren();
    const items=await api("org/pending");
    el("pending").replaceChildren(...items.map(i=>button(i.repository+" · attempt "+i.attempt+" · "+i.run,async()=>{
      const path="org/review/"+i.run,detail=await api(path),c=detail.candidate;
      el("evidence").replaceChildren(text("h3",c.repository+" · "+c.base),text("p","Independent check · exit "+c.exit_code),
        text("pre",c.output),text("pre",c.patch),button("Endorse this revision",async()=>{
          await api(path,{attempt:detail.attempt,evidence:detail.evidence});el("message").textContent="Endorsement recorded.";await refresh();}));
    })));
    if(!items.length)el("pending").textContent="No candidates await your endorsement.";
    const state=await api("state");
    if(state.user.role!=="admin")return;
    el("admin").hidden=false;
    const profiles=await api("org/profiles");active=profiles.active;el("active").textContent="Active version "+active;
    const retries=await api("org/publications");
    el("publication-status").replaceChildren(...(retries.length?[text("h2","Publication attempts"),
      ...retries.map(r=>text("p",r.run+" · "+r.error+" · attempts "+r.attempts))]:[]));
    el("versions").replaceChildren(...profiles.versions.filter(v=>v.id!==active).map(v=>new Option(v.id,v.id)));
  }
  el("activate").onclick=()=>act(async()=>{await api("org/activate",{document:JSON.parse(el("policy").value),expected:active});await refresh();});
  el("rollback").onclick=()=>act(async()=>{await api("org/rollback",{version:el("versions").value,expected:active});await refresh();});
  el("export").onclick=()=>act(async()=>{
    let after=0,all=[];
    while(true){const page=await api("org/audit",{after});all.push(...page.events);if(page.events.length<500)break;after=page.next;}
    const a=document.createElement("a");a.href=URL.createObjectURL(new Blob([JSON.stringify(all)],{type:"application/json"}));
    a.download="flywheel-audit.json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  });
  await act(refresh);
});
