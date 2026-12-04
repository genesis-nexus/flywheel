export function pickFolder(api, {title, startPath, opener=document.activeElement}) {
  const owner = opener?.closest("dialog");
  const dialog = document.createElement("dialog");
  dialog.className = "folder-picker";
  dialog.setAttribute("aria-labelledby", "folder-picker-title");
  dialog.innerHTML = `<header class="dialog-head"><h2 id="folder-picker-title"></h2></header>
    <div class="folder-picker-body">
      <nav class="folder-picker-nav" aria-label="Folder locations">
        <button type="button" class="secondary" data-location="parent" aria-label="Up one level">Up</button>
        <button type="button" class="secondary" data-location="home">Home</button>
        <button type="button" class="secondary" data-location="workspace">Flywheel folder</button>
        <label class="folder-picker-drive" hidden>Drive <select></select></label>
      </nav>
      <p class="folder-picker-path" role="status" tabindex="-1"></p>
      <p class="form-error" role="alert"></p>
      <ul class="folder-picker-list" aria-label="Subfolders"></ul>
      <p class="folder-picker-empty form-description" hidden>No subfolders in this location.</p>
    </div>
    <footer class="form-footer">
      <button type="button" class="secondary" data-cancel>Cancel</button>
      <button type="button" class="primary" data-choose>Use this folder</button>
    </footer>`;
  dialog.querySelector("h2").textContent = title;
  const path = dialog.querySelector(".folder-picker-path");
  const error = dialog.querySelector(".form-error");
  const list = dialog.querySelector(".folder-picker-list");
  const empty = dialog.querySelector(".folder-picker-empty");
  const choose = dialog.querySelector("[data-choose]");
  const up = dialog.querySelector("[data-location=parent]");
  const home = dialog.querySelector("[data-location=home]");
  const workspace = dialog.querySelector("[data-location=workspace]");
  const drive = dialog.querySelector(".folder-picker-drive select");
  let current, selected, loading = false;

  function setLoading(busy) {
    loading = busy;
    up.disabled = busy || !current?.parent;
    home.disabled = busy;
    workspace.disabled = busy || !current;
    drive.disabled = busy;
    choose.disabled = busy || !current;
    for (const button of list.querySelectorAll("button")) button.disabled = busy;
  }

  async function openFolder(location, initial = false) {
    if (loading) return;
    setLoading(true);
    error.textContent = "";
    if (!current) path.textContent = "Loading folders…";
    try {
      let result;
      try {
        result = await api("local/folders", {path:location});
      } catch (failure) {
        if (!dialog.open || !initial || !location) throw failure;
        result = await api("local/folders", {path:null});
      }
      if (!dialog.open) return;
      current = result;
      path.textContent = current.path;
      if (current.drives.length) {
        const roots = [...new Set([current.root, ...current.drives])];
        drive.parentElement.hidden = roots.length < 2;
        drive.replaceChildren(...roots.map(root=>new Option(root, root)));
      }
      const entries = document.createDocumentFragment();
      for (const folder of current.folders) {
        const item = document.createElement("li");
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = folder.name;
        button.onclick = ()=>openFolder(folder.path);
        item.append(button);
        entries.append(item);
      }
      list.replaceChildren(entries);
      empty.hidden = current.folders.length !== 0;
      list.scrollTop = 0;
    } catch (failure) {
      if (!dialog.open) return;
      if (!current) path.textContent = "";
      error.textContent = failure.message;
    } finally {
      if (current?.drives.length) drive.value = current.root;
      setLoading(false);
      if (dialog.open) (path.textContent ? path : home).focus({preventScroll:true});
    }
  }

  up.onclick = ()=>openFolder(current.parent);
  home.onclick = ()=>openFolder(null);
  workspace.onclick = ()=>openFolder(current.workspace);
  drive.onchange = ()=>openFolder(drive.value);
  dialog.querySelector("[data-cancel]").onclick = ()=>dialog.close();
  choose.onclick = ()=>{
    selected = current.path;
    dialog.close();
  };
  const closeWithOwner = ()=>dialog.close();

  return new Promise(resolve=>{
    dialog.addEventListener("close", ()=>{
      owner?.removeEventListener("close",closeWithOwner);
      dialog.remove();
      if (opener?.isConnected && (!owner || owner.open)) opener.focus({preventScroll:true});
      resolve(selected);
    },{once:true});
    owner?.addEventListener("close",closeWithOwner,{once:true});
    document.body.append(dialog);
    dialog.showModal();
    openFolder(startPath || null, true);
  });
}
