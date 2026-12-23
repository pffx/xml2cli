(() => {
  const version = document.getElementById("yang-version");
  const button = document.getElementById("yang-update");
  const status = document.getElementById("yang-status");
  const auth = document.getElementById("yang-auth");
  const token = document.getElementById("yang-token");
  const manage = document.getElementById("board-manage");
  const dialog = document.getElementById("board-dialog");
  const search = document.getElementById("board-search");
  const list = document.getElementById("board-list");
  const summary = document.getElementById("board-summary");
  const notice = document.getElementById("board-notice");
  const save = document.getElementById("board-save");
  const close = document.getElementById("board-close");
  const families = ["IHUB", "NT", "LT"];
  let revision;
  let catalog;
  let selected;
  let pending;
  let loading;

  function checkSelection() {
    if (!catalog) return;
    const boards = catalog.boards;
    const added = boards.filter((b) => !b.selected && selected.has(b.id)).length;
    const removed = boards.filter((b) => b.selected && !selected.has(b.id)).length;
    summary.textContent = `已选 ${selected.size} / ${boards.length} · 新增 ${added} · 移除 ${removed}`;
    const missing = families.find((family) =>
      !boards.some((b) => b.family === family && selected.has(b.id)));
    const unavailable = boards.find((b) => !b.available && selected.has(b.id));
    const warning = missing ? `${missing} 至少保留一个型号` :
      unavailable ? `${unavailable.id} 缺少模型文件，请取消勾选后再保存` : "";
    save.disabled = button.disabled || !!warning || !(added || removed);
    if (!button.disabled) {
      notice.textContent = warning;
      notice.dataset.status = warning ? "error" : "";
    }
  }

  function renderBoards() {
    if (!catalog) return;
    list.replaceChildren();
    const query = search.value.trim().toUpperCase();
    for (const family of families) {
      const items = catalog.boards.filter((b) => b.family === family &&
        `${b.id} ${b.model} ${family}`.includes(query));
      if (!items.length) continue;
      const group = document.createElement("fieldset");
      const title = document.createElement("legend");
      title.textContent = `${family} · ${items.length}`;
      group.appendChild(title);
      for (const b of items.sort((a, b) => a.id.localeCompare(b.id))) {
        const label = document.createElement("label");
        label.title = b.model;
        const input = document.createElement("input");
        input.type = "checkbox";
        input.checked = selected.has(b.id);
        input.disabled = !b.available && !b.selected;
        input.addEventListener("change", () => {
          if (input.checked) selected.add(b.id);
          else selected.delete(b.id);
          checkSelection();
        });
        const name = document.createElement("span");
        name.textContent = b.id + (b.available ? "" : "（文件缺失）");
        label.append(input, name);
        group.appendChild(label);
      }
      list.appendChild(group);
    }
    if (!list.children.length) list.textContent = "没有匹配的板卡型号";
  }

  async function openBoards() {
    catalog = null;
    list.replaceChildren();
    search.value = "";
    save.disabled = true;
    summary.textContent = "";
    notice.dataset.status = "";
    notice.textContent = "正在读取 Nokia 板卡目录…";
    dialog.showModal();
    loading = new AbortController();
    try {
      const response = await fetch("/api/yang/boards", { cache: "no-store", signal: loading.signal });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "无法读取板卡目录");
      catalog = data;
      selected = new Set(data.boards.filter((b) => b.selected).map((b) => b.id));
      renderBoards();
      checkSelection();
    } catch (error) {
      if (error.name === "AbortError") return;
      notice.dataset.status = "error";
      notice.textContent = error.message || "板卡目录加载失败，请重新打开";
    }
  }

  function show(state, message) {
    status.textContent = message;
    status.dataset.status = state;
    manage.disabled = button.disabled = state === "running";
    button.querySelector("span").textContent = button.disabled ? "更新中…" : "更新模型";
    if (dialog.open) {
      list.inert = search.disabled = button.disabled;
      close.textContent = button.disabled ? "后台运行" : "取消";
      checkSelection();
      if (message) {
        notice.textContent = message;
        notice.dataset.status = state;
      }
    }
  }

  async function refresh(initial = false) {
    try {
      const response = await fetch("/api/yang/version", { cache: "no-store" });
      if (!response.ok) throw new Error();
      const data = await response.json();
      version.textContent = data.version || "未知";
      version.title = data.estimated ? "根据存档索引推定，首次更新时将核实模型" : "";
      if (revision !== undefined && revision !== data.revision) {
        document.dispatchEvent(new Event("yang-changed"));
      }
      revision = data.revision;
      if (data.status === "running") {
        show("running", data.message);
        setTimeout(refresh, 900);
      } else {
        if (data.status === "success" && dialog.open) dialog.close();
        show(data.status, initial ? "" : data.message);
      }
    } catch {
      show("error", "无法读取模型状态，请刷新页面");
    }
  }

  async function start(selection = null, value = "") {
    show("running", "正在检查版本…");
    const headers = { "X-Yang-Update": "1" };
    if (value) headers.Authorization = `Bearer ${value}`;
    try {
      if (selection) headers["Content-Type"] = "application/json";
      const response = await fetch(selection ? "/api/yang/boards" : "/api/yang/update", {
        method: selection ? "PUT" : "POST", headers,
        body: selection ? JSON.stringify(selection) : undefined,
      });
      if (response.status === 401 && !value) {
        pending = selection;
        auth.returnValue = "";
        auth.querySelector("button[type=submit]").textContent = selection ? "保存板卡" : "更新模型";
        auth.showModal();
        return;
      }
      if (!response.ok) {
        const data = await response.json();
        show("error", typeof data.detail === "string" ? data.detail : "无法启动更新");
        return;
      }
      await refresh();
    } catch {
      show("error", "更新请求失败，请检查服务连接");
    }
  }

  button.addEventListener("click", () => start());
  manage.addEventListener("click", openBoards);
  search.addEventListener("input", renderBoards);
  save.addEventListener("click", () => start({ revision: catalog.revision, boards: [...selected] }));
  close.addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    loading?.abort();
    list.inert = search.disabled = false;
    close.textContent = "取消";
  });
  document.getElementById("yang-cancel").addEventListener("click", () => auth.close("cancel"));
  auth.addEventListener("close", () => {
    const value = token.value;
    token.value = "";
    const selection = pending;
    pending = null;
    if (auth.returnValue === "update" && value) {
      return start(selection, value);
    } else {
      show("idle", "");
    }
  });
  refresh(true);
})();
