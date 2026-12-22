(() => {
  const version = document.getElementById("yang-version");
  const button = document.getElementById("yang-update");
  const status = document.getElementById("yang-status");
  const auth = document.getElementById("yang-auth");
  const token = document.getElementById("yang-token");

  function show(state, message) {
    status.textContent = message;
    status.dataset.status = state;
    button.disabled = state === "running";
    button.querySelector("span").textContent = button.disabled ? "更新中…" : "更新模型";
  }

  async function refresh(initial = false) {
    try {
      const response = await fetch("/api/yang/version", { cache: "no-store" });
      if (!response.ok) throw new Error();
      const data = await response.json();
      version.textContent = data.version || "未知";
      version.title = data.estimated ? "根据存档索引推定，首次更新时将核实模型" : "";
      if (data.status === "running") {
        show("running", data.message);
        setTimeout(refresh, 900);
      } else {
        show(data.status, initial ? "" : data.message);
      }
    } catch {
      show("error", "无法读取模型状态，请刷新页面");
    }
  }

  async function start(value = "") {
    show("running", "正在检查版本…");
    const headers = { "X-Yang-Update": "1" };
    if (value) headers.Authorization = `Bearer ${value}`;
    try {
      const response = await fetch("/api/yang/update", { method: "POST", headers });
      if (response.status === 401 && !value) {
        auth.returnValue = "";
        auth.showModal();
        return;
      }
      if (!response.ok && response.status !== 409) {
        const data = await response.json();
        show("error", data.detail || "无法启动更新");
        return;
      }
      await refresh();
    } catch {
      show("error", "更新请求失败，请检查服务连接");
    }
  }

  button.addEventListener("click", () => start());
  document.getElementById("yang-cancel").addEventListener("click", () => auth.close("cancel"));
  auth.addEventListener("close", () => {
    const value = token.value;
    token.value = "";
    if (auth.returnValue === "update" && value) {
      start(value);
    } else {
      show("idle", "");
    }
  });
  refresh(true);
})();
