function decorate() {
  const inspector = document.querySelector("#inspector .launch-actions");
  const template = inspector?.querySelector('[data-action="launch"]')?.dataset.id;
  if (template && !inspector.querySelector(".intake-link")) {
    const link = document.createElement("a");
    link.className = "secondary intake-link";
    link.href = "/intake?workflow=" + encodeURIComponent(template);
    link.textContent = "Configure intake";
    inspector.append(link);
  }
  const summary = document.querySelector(".run-summary");
  const receipt = summary?.querySelector("p")?.textContent.match(/Intake receipt: ([a-f0-9-]{36})$/);
  if (receipt && !summary.querySelector(".intake-origin")) {
    const link = document.createElement("a");
    link.className = "intake-origin";
    link.href = "/intake?receipt=" + receipt[1];
    link.textContent = "View captured source";
    summary.append(link);
  }
}
new MutationObserver(decorate).observe(document.body,{childList:true,subtree:true});
decorate();
