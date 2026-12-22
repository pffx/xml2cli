// Run with `node --test tests/results.test.js` (Node 18+). No device or browser needed.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function setup(events) {
  const elements = {};
  function element() {
    return {
      children: [], dataset: {}, textContent: "",
      appendChild(child) { this.children.push(child); },
      replaceChildren() { this.children = []; },
      addEventListener(name, listener) { this[name] = listener; },
    };
  }
  const document = {
    getElementById: (id) => (elements[id] ??= element()),
    createElement: element,
  };
  const fetch = async (url, options) => {
    assert.equal(url, "/api/deploy/stream");
    assert.equal(options.method, "POST");
    const bytes = new TextEncoder().encode(events.map((e) => JSON.stringify(e)).join("\n"));
    return new Response(new ReadableStream({
      start(controller) {
        // Split both Chinese characters and JSON records across chunks.
        for (let i = 0; i < bytes.length; i += 7) controller.enqueue(bytes.slice(i, i + 7));
        controller.close();
      },
    }));
  };
  const script = readFileSync(join(__dirname, "../web/results.js"), "utf8");
  const Results = vm.runInNewContext(`${script}\nExecutionResults`, { document, fetch, TextDecoder });
  const results = new Results(
    (text) => { elements.copied = text; },
    (text, filename) => { elements.saved = { text, filename }; },
  );
  return { results, elements };
}

const body = { transport: "netconf", host: "example.invalid", port: 831, password: "never-print" };
const events = [
  { type: "start", total: 2 },
  { type: "connected" },
  { type: "running", index: 1 },
  { type: "step", index: 1, label: "get", status: "success", output: "<data>设备</data>" },
];

test("renders XML as text, exports results and clears independently", async () => {
  const { results, elements } = setup([
    ...events,
    { type: "step", index: 2, label: "commit", status: "error", output: "<rpc-error/>" },
    { type: "done", counts: { success: 1, error: 1 }, elapsed: 1.25, status: "error", message: "失败" },
  ]);
  await results.run(body);
  assert.equal(elements["deploy-status"].dataset.state, "error");
  assert.match(results.text(), /成功 1 · 失败 1 · 耗时 1.25 秒/);
  assert.match(results.text(), /<data>设备<\/data>/);
  assert.match(results.text(), /<rpc-error\/>/);
  assert.doesNotMatch(results.text(), /never-print/);
  elements["copy-results"].click();
  elements["download-results"].click();
  assert.equal(elements.copied, results.text());
  assert.deepEqual(elements.saved, { text: results.text(), filename: "execution.txt" });
  elements["clear-results"].click();
  assert.equal(elements["result-log"].children.length, 0);
  assert.equal(elements["download-results"].disabled, true);
});

test("interrupted streams preserve prior results without reporting success", async () => {
  const { results, elements } = setup(events);
  await results.run(body);
  assert.equal(elements["deploy-status"].dataset.state, "unknown");
  assert.match(results.text(), /<data>设备<\/data>/);
  assert.match(results.text(), /请先核对设备状态/);
});
