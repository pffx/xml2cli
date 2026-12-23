// Board management UI without contacting Nokia or changing the installed snapshot.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

async function setup() {
  const elements = {};
  const requests = [];
  const events = [];
  const boards = ["IHUB-LANT-A", "NT-LANT-A", "LWLT-C", "LGLT-E"].map((id, index) => ({
    id, family: ["IHUB", "NT", "LT", "LT"][index], selected: index < 3, available: true,
  }));
  function element() {
    const listeners = {};
    return {
      children: [], dataset: {}, value: "", open: false,
      append(...items) { this.children.push(...items); },
      appendChild(item) { this.append(item); },
      replaceChildren() { this.children = []; },
      addEventListener(name, fn) { listeners[name] = fn; },
      fire(name) { return listeners[name](); },
      querySelector: element,
      showModal() { this.open = true; },
      close(value) { this.open = false; this.returnValue = value; return this.fire("close"); },
    };
  }
  const document = {
    getElementById: (id) => (elements[id] ??= element()),
    createElement: element,
    dispatchEvent: (event) => events.push(event.type),
  };
  let revision = "a";
  const fetch = async (url, opts) => {
    if (url === "/api/yang/version") {
      return Response.json({ revision, status: revision === "a" ? "idle" : "success" });
    }
    if (opts.method !== "PUT") return Response.json({ revision, boards });
    requests.push({ url, ...opts });
    if (!opts.headers.Authorization) return new Response(null, { status: 401 });
    revision = "b";
    return new Response(null, { status: 202 });
  };
  const script = readFileSync(join(__dirname, "../web/yang.js"), "utf8");
  vm.runInNewContext(script, { document, fetch, Event, AbortController });
  await new Promise(setImmediate);
  await elements["board-manage"].fire("click");
  function toggle(id) {
    const search = elements["board-search"];
    search.value = id.toLowerCase();
    search.fire("input");
    const groups = elements["board-list"].children;
    assert.equal(groups.length, 1);
    const [input, name] = groups[0].children[1].children;
    assert.equal(name.textContent, id);
    input.checked = !input.checked;
    input.fire("change");
  }
  return { elements, toggle, requests, events };
}

test("search preserves selection, token retry applies the same list and refreshes once", async () => {
  const { elements, toggle, requests, events } = await setup();
  assert.equal(elements["board-list"].children.length, 3);
  assert.equal(elements["board-save"].disabled, true);
  toggle("LWLT-C");
  assert.equal(elements["board-save"].disabled, true);
  assert.match(elements["board-notice"].textContent, /LT 至少/);
  toggle("LGLT-E");
  assert.equal(elements["board-save"].disabled, false);
  assert.match(elements["board-summary"].textContent, /新增 1 · 移除 1/);
  await elements["board-save"].fire("click");
  assert.equal(elements["yang-auth"].open, true);
  elements["yang-token"].value = "test-admin";
  await elements["yang-auth"].close("update");
  assert.equal(requests[1].url, "/api/yang/boards");
  assert.equal(requests[0].body, requests[1].body);
  assert.deepEqual(JSON.parse(requests[1].body), {
    revision: "a", boards: ["IHUB-LANT-A", "NT-LANT-A", "LGLT-E"],
  });
  assert.equal(elements["yang-token"].value, "");
  assert.deepEqual(events, ["yang-changed"]);
  assert.equal(elements["board-dialog"].open, false);
});

test("cancelling authorization keeps edits without applying them", async () => {
  const { elements, toggle, requests, events } = await setup();
  toggle("LGLT-E");
  await elements["board-save"].fire("click");
  elements["yang-cancel"].fire("click");
  assert.equal(elements["board-dialog"].open, true);
  assert.equal(elements["board-save"].disabled, false);
  assert.equal(requests.length, 1);
  assert.deepEqual(events, []);
});
