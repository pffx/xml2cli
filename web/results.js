// The stream is newline-delimited JSON. Network chunks may split a line or a UTF-8 character.
async function* executionEvents(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      const lines = buffer.split("\n");
      buffer = done ? "" : lines.pop();
      for (const line of lines) {
        if (line.trim()) yield JSON.parse(line);
      }
      if (done) return;
    }
  } finally {
    reader.releaseLock();
  }
}

class ExecutionResults {
  constructor(copy, download) {
    this.log = document.getElementById("result-log");
    this.status = document.getElementById("deploy-status");
    this.target = document.getElementById("result-target");
    this.summary = document.getElementById("result-summary");
    this.clearButton = document.getElementById("clear-results");
    this.copyButton = document.getElementById("copy-results");
    this.downloadButton = document.getElementById("download-results");
    this.clearButton.addEventListener("click", () => this.clear());
    this.copyButton.addEventListener("click", () => copy(this.text()));
    this.downloadButton.addEventListener("click", () => download(this.text(), "execution.txt"));
    this.clear();
  }

  clear() {
    this.log.replaceChildren();
    this.target.textContent = "";
    this.setStatus("idle", "待执行", "尚未连接设备");
  }

  setStatus(state, label, message) {
    this.status.dataset.state = state;
    this.status.textContent = label;
    this.summary.textContent = message;
    this.clearButton.disabled = state === "idle" || state === "running";
    this.copyButton.disabled = this.downloadButton.disabled = state === "idle";
  }

  text() {
    const lines = [this.target.textContent, this.summary.textContent];
    for (const row of this.log.children) {
      lines.push(Array.from(row.children, (element) => element.textContent).join("\n"));
    }
    return lines.filter(Boolean).join("\n\n");
  }

  append(state, label, output = "") {
    const follow = this.log.scrollHeight - this.log.scrollTop - this.log.clientHeight < 36;
    const row = document.createElement("div");
    const title = document.createElement("strong");
    title.dataset.state = state;
    title.textContent = `[${new Date().toTimeString().slice(0, 8)}] ${label}`;
    row.appendChild(title);
    if (output) {
      const reply = document.createElement("pre");
      reply.textContent = output;
      row.appendChild(reply);
    }
    this.log.appendChild(row);
    if (follow) this.log.scrollTop = row.offsetTop - this.log.offsetTop;
  }

  fail(message, uncertain = false) {
    const state = uncertain ? "unknown" : "error";
    this.setStatus(state, uncertain ? "未确认" : "失败", message);
    this.append(state, message);
  }

  async run(body) {
    this.clear();
    const protocol = body.transport === "cli" ? "SSH" : "NETCONF";
    this.target.textContent = `${protocol} · ${body.host}:${body.port}`;
    this.setStatus("running", "连接中", "正在连接设备…");
    const labels = {
      success: "成功", warning: "有警告", error: "失败", unknown: "未确认", skipped: "未执行",
    };
    let total = 0;
    try {
      const response = await fetch("/api/deploy/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!response.ok) {
        this.fail(`请求异常（HTTP ${response.status}）`, response.status >= 500);
        return;
      }
      for await (const event of executionEvents(response)) {
        switch (event.type) {
          case "start":
            total = event.total;
            break;
          case "connected":
            this.append("running", `${protocol} 连接成功`);
            break;
          case "running":
            this.setStatus("running", "执行中", `正在执行第 ${event.index} / ${total} 条`);
            break;
          case "step": {
            const prefix = body.transport === "cli" ? "" : "RPC ";
            this.append(event.status,
              `[${event.index}/${total}] ${labels[event.status]} · ${prefix}${event.label}`,
              event.output);
            break;
          }
          case "done": {
            const counts = Object.entries(event.counts)
              .filter(([, count]) => count > 0)
              .map(([key, count]) => `${labels[key]} ${count}`);
            counts.push(`耗时 ${event.elapsed.toFixed(2)} 秒`);
            this.setStatus(event.status, labels[event.status], counts.join(" · "));
            this.append(event.status, event.message);
            return;
          }
        }
      }
    } catch {
      // A dropped connection may still have applied a write. Never retry it automatically.
    }
    this.fail("未收到完整执行结果，请先核对设备状态再重试。", true);
  }
}
