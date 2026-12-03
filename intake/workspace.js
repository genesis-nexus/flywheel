function decorate() {
  const inspector = document.querySelector("#inspector .launch-actions");
  const template = inspector?.querySelector('[data-action="launch"]')?.dataset.id;
  if (template && !inspector.querySelector(".intake-link")) {
    const link = document.createElement("a");
    link.className = "secondary intake-link";
    link.href = "/intake?workflow=" + encodeURIComponent(template);
    link.textContent = "Configure intake";
    inspector.append(link);
    if (template === "hermes-pr-review") { link.href += "&source=pr_review"; link.textContent = "Connect pull requests"; }
    if (template === "hermes-coding") {
      const issues = document.createElement("a");
      issues.className = "secondary";
      issues.href = link.href + "&source=issue_to_pr";
      issues.textContent = "Connect GitHub issues";
      inspector.append(issues);
    }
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
