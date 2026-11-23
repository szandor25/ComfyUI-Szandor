// No npm dependencies. Run with CHROME_PATH=/path/to/chrome node tests/test_h3_prompt_browser.mjs.
// Uses a minimal ComfyUI widget host; does not load models or run generation.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createServer } from "node:http";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";

const chromePath = process.env.CHROME_PATH;
if (!chromePath) throw new Error("Set CHROME_PATH to a Chromium executable.");
const repo = new URL("../", import.meta.url);
let savedTemplate = null;
let deleteRequests = 0;
const html = `<!doctype html><html><head><meta charset="UTF-8"></head>
<body style="background:#252930;padding:30px"><script type="module">
import { app } from '/scripts/app.js';
import '/web/minimax_h3_prompt.js';
class Host {
  constructor() { this.id = 1; this.size = [640,480]; this.properties = {}; this.widgets = []; this.graph = app.graph; }
  addDOMWidget(name, type, element, options) {
    this.element = element; document.body.append(element);
    const widget = { name, type, element, options, onRemove() { element.remove(); } };
    Object.defineProperty(widget, 'value', { get: options.getValue, set: options.setValue });
    this.widgets.push(widget); this.setSize(this.size); return widget;
  }
  addCustomWidget(widget) { this.widgets.push(widget); return widget; }
  setSize(size) { this.size = size; if(this.element) { this.element.style.width = size[0]+'px'; this.element.style.height = (size[1]-60)+'px'; } this.onResize?.(size); }
  setDirtyCanvas() {}
}
const extension = app.extensions.find(e => e.name === 'Szandor.MiniMaxH3Prompt');
extension.beforeRegisterNodeDef(Host, {name:'SzandorMiniMaxH3Prompt'});
window.makeNode = () => {
  const node = new Host();
  extension.getCustomWidgets().SZANDOR_H3_PROMPT(node, 'prompt', ['STRING', {default:''}]);
  extension.getCustomWidgets().SZANDOR_H3_TIME(node, 'time', ['STRING', {default:''}]);
  node.onNodeCreated(); return node;
};
window.node = makeNode(); window.widget = node.widgets[0]; window.timeWidget = node.widgets[1];
app.graph.getNodeById = id => id === 1 ? node : { id:2, type:'LoadImage', widgets:[{name:'image',value:'reference.png'}], outputs:[{type:'IMAGE'}] };
app.graph.serialize = () => ({nodes:[{id:1,type:'SzandorMiniMaxH3Prompt',widgets_values:[widget.value]},{id:2,type:'LoadImage',widgets_values:['reference.png']}],links:[]});
window.ready = true;
</script></body></html>`;
const server = createServer(async (req, res) => {
    try {
        if (req.url === "/") { res.setHeader("Content-Type", "text/html; charset=utf-8"); res.end(html); return; }
        if (req.url === "/scripts/app.js") {
            res.setHeader("Content-Type", "text/javascript");
            res.end("export const app = { extensions: [], graph: { change() {}, beforeChange() {}, afterChange() {} }, async loadGraphData(data) { window.loadedWorkflow = data; }, registerExtension(e) { this.extensions.push(e); } };"); return;
        }
        if (req.url === "/scripts/api.js") {
            res.setHeader("Content-Type", "text/javascript");
            res.end("export const api = { fetchApi: (path, options) => fetch(path, options), apiURL: path => path };"); return;
        }
        if (req.url.startsWith("/szandor/h3-templates")) {
            res.setHeader("Content-Type", "application/json");
            if (req.method === "DELETE") {
                assert.equal(req.url, `/szandor/h3-templates/${savedTemplate.id}`);
                deleteRequests++;
                savedTemplate = null;
                res.end(JSON.stringify({ deleted: "a".repeat(32) })); return;
            }
            if (req.method === "POST" && req.url.endsWith("/restore")) {
                const workflow = structuredClone(savedTemplate.workflow);
                workflow.nodes[1].widgets_values[0] = "szandor_h3_templates/copy.png";
                res.end(JSON.stringify({ workflow })); return;
            }
            if (req.method === "POST") {
                let body = "";
                for await (const chunk of req) body += chunk;
                savedTemplate = { ...JSON.parse(body), id: "a".repeat(32), created_at: new Date().toISOString() };
                savedTemplate.images = savedTemplate.images.map(ref => ({ ...ref, file: "image.png", original_name: "reference.png" }));
                res.end(JSON.stringify(savedTemplate)); return;
            }
            if (req.url.includes("/images/")) { res.writeHead(404).end(); return; }
            res.end(JSON.stringify(req.url === "/szandor/h3-templates" ? (savedTemplate ? [savedTemplate] : []) : savedTemplate)); return;
        }
        if (!/^\/web\/[a-z0-9_]+\.(js|css)$/.test(req.url)) { res.writeHead(404).end(); return; }
        res.setHeader("Content-Type", req.url.endsWith("css") ? "text/css" : "text/javascript");
        res.end(await readFile(new URL(req.url.slice(1), repo)));
    } catch (error) { res.writeHead(500).end(String(error)); }
});
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
const profile = await mkdtemp(`${tmpdir()}/szandor-h3-test-`);
const chrome = spawn(chromePath, ["--headless", "--no-sandbox", "--disable-gpu", "--no-first-run", "--disable-background-networking", `--user-data-dir=${profile}`, "--remote-debugging-pipe", "about:blank"], { stdio: ["ignore", "ignore", "pipe", "pipe", "pipe"] });
let sequence = 0;
let buffer = "";
const pending = new Map();
const errors = [];
chrome.stdio[4].on("data", data => {
    buffer += data;
    let end;
    while ((end = buffer.indexOf("\0")) !== -1) {
        const msg = JSON.parse(buffer.slice(0, end)); buffer = buffer.slice(end + 1);
        if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails);
        if (pending.has(msg.id)) {
            const { resolve, reject, timer } = pending.get(msg.id);
            clearTimeout(timer); pending.delete(msg.id);
            if (msg.error) reject(new Error(JSON.stringify(msg.error))); else resolve(msg.result);
        }
    }
});
let stderr = "";
chrome.stderr.on("data", data => { stderr += data; });
function call(method, params = {}, sessionId) {
    return new Promise((resolve, reject) => {
        const id = ++sequence;
        const timer = setTimeout(() => { pending.delete(id); reject(new Error(`${method} timed out: ${stderr.slice(-1000)}`)); }, 15000);
        pending.set(id, { resolve, reject, timer });
        chrome.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + "\0");
    });
}
try {
    const { targetId } = await call("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await call("Target.attachToTarget", { targetId, flatten: true });
    const cdp = (method, params) => call(method, params, sessionId);
    await cdp("Runtime.enable");
    await cdp("Page.enable");
    const evaluate = async expression => {
        const result = await cdp("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
        if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
        return result.result.value;
    };
    await cdp("Page.navigate", { url: `http://127.0.0.1:${server.address().port}/` });
    for (let i = 0; i < 100; i++) {
        if (await evaluate("window.ready === true")) break;
        await new Promise(r => setTimeout(r, 50));
    }
    assert.equal(await evaluate("window.ready"), true);
    const settle = () => evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))");
    await evaluate("widget.inputEl.focus()");
    const text = "Zażółć gęślą jaźń! {red|blue} <img src=x onerror=alert(1)>";
    await cdp("Input.insertText", { text });
    await settle();
    assert.equal(await evaluate("widget.serializeValue()"), text);
    assert.equal(await evaluate("document.querySelectorAll('.h3-highlight img').length"), 0);
    await evaluate("widget.inputEl.setSelectionRange(0, 'Zażółć gęślą jaźń!'.length); document.querySelector('.h3-button').click()");
    await settle();
    assert.ok((await evaluate("widget.value")).startsWith("<d>[Polish] Zażółć gęślą jaźń!</d>"));
    await cdp("Input.dispatchKeyEvent", { type: "keyDown", key: "z", code: "KeyZ", modifiers: 2, windowsVirtualKeyCode: 90 });
    await cdp("Input.dispatchKeyEvent", { type: "keyUp", key: "z", code: "KeyZ", modifiers: 2, windowsVirtualKeyCode: 90 });
    assert.equal(await evaluate("widget.value"), text);

    // Clipboard replacement affects the whole prompt and remains undoable.
    await evaluate("Object.defineProperty(navigator, 'clipboard', {configurable:true, value:{readText:async()=> '  <d>[Polish] Nowy prompt!</d>\\n'}}); widget.inputEl.setSelectionRange(2,5); document.querySelector('.h3-paste').click()");
    await settle();
    assert.equal(await evaluate("widget.serializeValue()"), "  <d>[Polish] Nowy prompt!</d>\n");
    await cdp("Input.dispatchKeyEvent", { type: "keyDown", key: "z", code: "KeyZ", modifiers: 2, windowsVirtualKeyCode: 90 });
    await cdp("Input.dispatchKeyEvent", { type: "keyUp", key: "z", code: "KeyZ", modifiers: 2, windowsVirtualKeyCode: 90 });
    assert.equal(await evaluate("widget.value"), text);
    await evaluate("navigator.clipboard.readText=async()=>''; document.querySelector('.h3-paste').click()");
    await settle();
    assert.equal(await evaluate("widget.value"), text);
    assert.match(await evaluate("document.querySelector('.h3-clipboard-status').textContent"), /contains no text/);
    await evaluate("navigator.clipboard.readText=async()=>{throw new Error('denied')}; document.querySelector('.h3-paste').click()");
    await settle();
    assert.equal(await evaluate("widget.value"), text);
    assert.equal(await evaluate("widget.inputEl.selectionEnd-widget.inputEl.selectionStart"), text.length);
    assert.match(await evaluate("document.querySelector('.h3-clipboard-status').textContent"), /Ctrl\+V/);
    await evaluate("navigator.clipboard.readText=()=>new Promise(resolve=>window.finishClipboard=resolve); document.querySelector('.h3-paste').click(); widget.value='Changed while waiting'; finishClipboard('stale clipboard')");
    await settle();
    assert.equal(await evaluate("widget.value"), "Changed while waiting");
    assert.equal(await evaluate("document.querySelector('.h3-paste').disabled"), false);

    // File drops replace the prompt, stay local to the editor, and survive serialization.
    await evaluate(`
      window.pageDrops = 0;
      document.addEventListener('drop', () => window.pageDrops++);
      window.dropFiles = (files, target = widget.inputEl) => {
        const dataTransfer = new DataTransfer();
        for (const file of files) dataTransfer.items.add(file);
        const over = new DragEvent('dragover', { bubbles:true, cancelable:true, dataTransfer });
        target.dispatchEvent(over);
        const drop = new DragEvent('drop', { bubbles:true, cancelable:true, dataTransfer });
        target.dispatchEvent(drop);
        return { over:over.defaultPrevented, drop:drop.defaultPrevented };
      };
      widget.value = 'Before file drop';
    `);
    const droppedText = "  [Shot 1] Zażółć gęślą jaźń 🖤\n<Subject 1> says <d>[Polish] Cześć!</d>\n";
    assert.deepEqual(await evaluate(`dropFiles([new File([${JSON.stringify(droppedText.replaceAll("\n", "\r\n"))}], 'prompt.TXT', {type:'text/plain'})])`), { over:true, drop:true });
    await settle();
    assert.equal(await evaluate("widget.serializeValue()"), droppedText);
    assert.equal(await evaluate("pageDrops"), 0);
    assert.ok(await evaluate("document.querySelector('.h3-highlight .h3-reference') !== null"));
    assert.equal(await evaluate(`(() => {
      const saved = JSON.parse(JSON.stringify({ widgets_values:[widget.serializeValue()] }));
      const copy = makeNode(); copy.widgets[0].value = saved.widgets_values[0];
      const value = copy.widgets[0].serializeValue(); copy.widgets[0].onRemove(); return value;
    })()`), droppedText);
    await evaluate("widget.inputEl.focus()");
    await cdp("Input.dispatchKeyEvent", { type:"keyDown", key:"z", code:"KeyZ", modifiers:2, windowsVirtualKeyCode:90 });
    await cdp("Input.dispatchKeyEvent", { type:"keyUp", key:"z", code:"KeyZ", modifiers:2, windowsVirtualKeyCode:90 });
    assert.equal(await evaluate("widget.value"), "Before file drop");
    for (const files of ["[new File([''], 'empty.txt')]", "[new File(['ignored'], 'image.png')]", "[new File(['one'], 'one.txt'), new File(['two'], 'two.txt')]",
        "[new File(['{nope'], 'bad.json')]", "[new File(['[1]'], 'list.json')]", "[new File(['{\"time\":5,\"prompt\":\"  \"}'], 'blank.json')]"]) {
        await evaluate(`dropFiles(${files}, node.element)`);
        await settle();
        assert.equal(await evaluate("widget.value"), "Before file drop");
        assert.equal(await evaluate("document.querySelector('.h3-clipboard-status').hidden"), false);
    }
    // JSON drops insert only the prompt field (also with a BOM, a fallback key, or an image dropped alongside).
    const jsonPrompt = "[Shot 1] Mgła nad portem\n(S1) says: <d>[Polish] Dzień dobry!</d>";
    await evaluate(`dropFiles([new File([${JSON.stringify("﻿" + JSON.stringify({ time: 5, start_time: 1, prompt: jsonPrompt }))}], 'shot01.JSON')])`);
    await settle();
    assert.equal(await evaluate("widget.value"), jsonPrompt);
    assert.match(await evaluate("document.querySelector('.h3-clipboard-status').textContent"), /shot01\.JSON · time 5 s/);
    // The JSON time goes to the hidden time widget (time output) and shows as a corner badge.
    assert.equal(await evaluate("timeWidget.serializeValue()"), "5");
    assert.equal(await evaluate("document.querySelector('.h3-time-badge').hidden"), false);
    assert.equal(await evaluate("document.querySelector('.h3-time-value').textContent"), "⏱ 5 s");
    assert.match(await evaluate("document.querySelector('.h3-time-badge').title"), /shot01\.JSON/);
    await evaluate(`dropFiles([new File(['png'], 'shot02.png'), new File([${JSON.stringify(JSON.stringify({ prompt: "", text: "From text key" }))}], 'shot02.json')])`);
    await settle();
    assert.equal(await evaluate("widget.value"), "From text key");
    // A JSON without time clears the previous one.
    assert.equal(await evaluate("timeWidget.value"), "");
    assert.equal(await evaluate("document.querySelector('.h3-time-badge').hidden"), true);
    // Text times, aliases and end_time − start_time, like Folder Media + Prompt Loader.
    for (const [data, expected] of [[{ duration: "00:01:02.5" }, "62.5"], [{ czas: "5,25 sek" }, "5.25"], [{ start_time: "00:02", end_time: "7.5s" }, "5.5"], [{ time: "abc" }, ""], [{ start_time: 9, end_time: 3 }, ""]]) {
        await evaluate(`dropFiles([new File([${JSON.stringify(JSON.stringify({ ...data, prompt: "Timed" }))}], 'timed.json')])`);
        await settle();
        assert.equal(await evaluate("timeWidget.value"), expected, JSON.stringify(data));
    }
    await evaluate(`dropFiles([new File([${JSON.stringify(JSON.stringify({ time: 4.5, prompt: "Timed" }))}], 'timed.json')])`);
    await settle();
    assert.equal(await evaluate("timeWidget.value"), "4.5");
    // The time survives the workflow round-trip; a workflow value updates the badge.
    assert.equal(await evaluate(`(() => {
      const copy = makeNode(); copy.widgets[1].value = timeWidget.serializeValue();
      const text = copy.element.querySelector('.h3-time-value').textContent; copy.widgets[0].onRemove(); return text;
    })()`), "⏱ 4.5 s");
    await evaluate("document.querySelector('.h3-time-clear').click()");
    assert.equal(await evaluate("timeWidget.value"), "");
    assert.equal(await evaluate("document.querySelector('.h3-time-badge').hidden"), true);
    await evaluate("timeWidget.value = '3'");
    assert.equal(await evaluate("document.querySelector('.h3-time-badge').hidden"), false);
    // A .txt prompt has no time: dropping one clears the badge.
    await evaluate("dropFiles([new File(['Plain text'], 'plain.txt')])");
    await settle();
    assert.equal(await evaluate("timeWidget.value"), "");
    await evaluate("widget.value = 'Before file drop'");
    await evaluate(`
      window.originalFileText = File.prototype.text;
      File.prototype.text = () => new Promise(resolve => window.finishFile = resolve);
      dropFiles([new File([''], 'slow.txt')]);
      widget.value = 'Edited during read'; finishFile('stale file');
    `);
    await settle();
    assert.equal(await evaluate("widget.value"), "Edited during read");
    await evaluate(`
      dropFiles([new File([''], 'first.txt')]); window.finishFirstFile = finishFile;
      dropFiles([new File([''], 'second.txt')]);
      finishFile('newest file');
    `);
    await settle();
    await evaluate("finishFirstFile('older file')");
    await settle();
    assert.equal(await evaluate("widget.value"), "newest file");
    await evaluate("File.prototype.text = async () => { throw new Error('read failed'); }; dropFiles([new File([''], 'failed.txt')])");
    await settle();
    assert.equal(await evaluate("widget.value"), "newest file");
    assert.match(await evaluate("document.querySelector('.h3-clipboard-status').textContent"), /Could not read/);
    await evaluate("File.prototype.text = originalFileText");

    await evaluate("widget.value = '<d>[Polish] Niedomknięty dialog';");
    assert.equal(await evaluate("document.querySelector('.h3-status').disabled"), false);
    await evaluate("document.querySelector('.h3-status').click()");
    assert.equal(await evaluate("widget.inputEl.value.slice(widget.inputEl.selectionStart, widget.inputEl.selectionEnd)"), "<d>");

    await evaluate("widget.value = ('[Shot 1] (S1) says <d>[Polish] ' + 'Bardzo długi tekst '.repeat(12) + '</d>\\n').repeat(20); widget.inputEl.scrollTop = 230; widget.inputEl.dispatchEvent(new Event('scroll'));");
    await settle();
    assert.equal(await evaluate("document.querySelector('.h3-highlight').scrollTop"), await evaluate("widget.inputEl.scrollTop"));
    assert.equal(await evaluate("document.querySelector('.h3-highlight').clientWidth"), await evaluate("widget.inputEl.clientWidth"));
    assert.ok(await evaluate("Math.abs(document.querySelector('.h3-highlight').scrollHeight - widget.inputEl.scrollHeight) <= 23"));

    // Autocomplete: typed triggers, keyboard selection, undo, mouse, Ctrl+Space and the toggle.
    const key = async (keyName, code, vk, modifiers = 0) => {
        await cdp("Input.dispatchKeyEvent", { type: "rawKeyDown", key: keyName, code, windowsVirtualKeyCode: vk, modifiers });
        await cdp("Input.dispatchKeyEvent", { type: "keyUp", key: keyName, code, windowsVirtualKeyCode: vk, modifiers });
    };

    // Find and replace: Ctrl+F takes the selection, Enter / Shift+Enter move, Aa, Replace, All + one undo, Esc.
    const findState = () => evaluate(`(() => { const bar=document.querySelector('.h3-findbar');
      return { open:!bar.hidden, count:bar.querySelector('.h3-find-count').textContent,
               marks:document.querySelectorAll('.h3-matches .h3-match').length, value:widget.value }; })()`);
    await evaluate("widget.value = 'A red car. The RED door.\\nred sky'; widget.inputEl.focus(); widget.inputEl.setSelectionRange(2, 5)");
    await key("f", "KeyF", 70, 2);
    await settle();
    assert.deepEqual(await findState(), { open:true, count:"1/3", marks:3, value:"A red car. The RED door.\nred sky" });
    assert.equal(await evaluate("document.activeElement === document.querySelector('.h3-find-input')"), true);
    assert.equal(await evaluate("document.querySelector('.h3-find-input').value"), "red");
    await key("Enter", "Enter", 13);
    assert.equal((await findState()).count, "2/3");
    assert.equal(await evaluate("widget.inputEl.value.slice(widget.inputEl.selectionStart, widget.inputEl.selectionEnd)"), "RED");
    await key("Enter", "Enter", 13, 8);
    assert.equal((await findState()).count, "1/3");
    await evaluate("document.querySelector('.h3-find-small[title=\"Match case\"]').click()");
    assert.equal((await findState()).count, "1/2");
    await evaluate("document.querySelectorAll('.h3-find-input')[1].focus()");
    await cdp("Input.insertText", { text: "blue" });
    await key("Enter", "Enter", 13);
    await settle();
    assert.deepEqual(await findState(), { open:true, count:"1/1", marks:1, value:"A blue car. The RED door.\nred sky" });
    await evaluate("document.querySelector('.h3-find-small[title=\"Match case\"]').click()");
    assert.equal((await findState()).count, "1/2");
    await evaluate("[...document.querySelectorAll('.h3-find-small')].find(b => b.textContent === 'All').click()");
    await settle();
    assert.deepEqual(await findState(), { open:true, count:"2 replaced", marks:0, value:"A blue car. The blue door.\nblue sky" });
    await evaluate("widget.inputEl.focus()");
    await key("z", "KeyZ", 90, 2);
    await settle();
    assert.equal(await evaluate("widget.value"), "A blue car. The RED door.\nred sky", "Replace all is one undo step");
    assert.equal((await findState()).marks, 2, "matches follow edits in the prompt");
    await evaluate("document.querySelector('.h3-find-input').focus()");
    if (process.env.H3_SCREENSHOT) {
        const shot = await cdp("Page.captureScreenshot", { format: "png" });
        await writeFile(process.env.H3_SCREENSHOT.replace(/\.png$/i, "-find.png"), Buffer.from(shot.data, "base64"));
    }
    await key("Escape", "Escape", 27);
    await settle();
    assert.deepEqual(await findState(), { open:false, count:"", marks:0, value:"A blue car. The RED door.\nred sky" });
    assert.equal(await evaluate("document.activeElement === widget.inputEl"), true);
    assert.match(await evaluate("document.querySelector('.h3-snippets option[value=\"dialogue\"]').textContent"), /^Dialogue <d>…<\/d> \(kwestia mówiona/);
    const type = async chars => { for (const ch of chars) await cdp("Input.insertText", { text: ch }); await settle(); };
    const popup = () => evaluate("(() => { const l=document.querySelector('.h3-completions'); return l.hidden ? null : [...l.querySelectorAll('.h3-completion-label')].map(e=>e.textContent); })()");
    await evaluate("widget.value = 'A woman <Subject 1> walks.\\n'; widget.inputEl.focus(); widget.inputEl.setSelectionRange(widget.inputEl.value.length, widget.inputEl.value.length)");
    await type("<Sub");
    assert.deepEqual((await popup()).slice(0, 2), ["<Subject 1>", "<Subject 2>"]);
    assert.equal(await evaluate("widget.inputEl.getAttribute('aria-expanded')"), "true");
    const inside = await evaluate(`(() => { const s=document.querySelector('.h3-surface').getBoundingClientRect(), l=document.querySelector('.h3-completions').getBoundingClientRect();
      return l.left >= s.left - 1 && l.right <= s.right + 1 && l.top >= s.top - 1 && l.bottom <= s.bottom + 1; })()`);
    assert.ok(inside, "popup stays inside the editor surface");
    await key("ArrowDown", "ArrowDown", 40);
    await key("Enter", "Enter", 13);
    await settle();
    assert.equal(await evaluate("widget.value"), "A woman <Subject 1> walks.\n<Subject 2>");
    assert.equal(await popup(), null);
    await key("z", "KeyZ", 90, 2);
    assert.equal(await evaluate("widget.value"), "A woman <Subject 1> walks.\n<Sub");
    await evaluate("widget.value = ''; widget.inputEl.focus()");
    await type("The camera pa");
    await key("Tab", "Tab", 9);
    await type("w");
    assert.ok((await popup()).includes("with large amplitude"));
    await key("Escape", "Escape", 27);
    assert.equal(await popup(), null);
    await type("i");
    assert.equal(await evaluate("widget.value"), "The camera pans left wi");
    await evaluate("widget.value = 'The kids (S1) hi\\n(S2) s'; widget.inputEl.focus(); widget.inputEl.setSelectionRange(99,99)");
    await key(" ", "Space", 32, 2);
    await settle();
    await evaluate("[...document.querySelectorAll('.h3-completions li')].find(li => li.textContent.includes('voiceover')).click()");
    await settle();
    assert.equal(await evaluate("widget.value"), "The kids (S1) hi\n(S2) says in an off-screen voiceover: <d>[Polish] </d> while the character's lips remain completely closed.");
    assert.equal(await evaluate("widget.inputEl.selectionStart"), "The kids (S1) hi\n(S2) says in an off-screen voiceover: <d>[Polish] ".length);
    await type("Tak.");
    assert.equal(await popup(), null);
    assert.equal(await evaluate("document.querySelector('.h3-status').disabled"), true, "accepted dialogue has no diagnostics");
    await evaluate("widget.value = 'summary: '; widget.inputEl.focus(); widget.inputEl.setSelectionRange(99,99)");
    await type("[");
    assert.equal((await popup())[0], "[keyframe completion]");
    if (process.env.H3_SCREENSHOT) {
        const shot = await cdp("Page.captureScreenshot", { format: "png" });
        await writeFile(process.env.H3_SCREENSHOT.replace(/\.png$/i, "-autocomplete.png"), Buffer.from(shot.data, "base64"));
    }
    await evaluate("document.querySelector('.h3-suggest').click()");
    assert.equal(await popup(), null);
    assert.equal(await evaluate("node.properties.szandorH3Autocomplete"), false);
    assert.equal(await evaluate("document.querySelector('.h3-suggest').getAttribute('aria-pressed')"), "false");
    await type("vid");
    assert.equal(await popup(), null, "disabled autocomplete stays closed while typing");
    await key(" ", "Space", 32, 2);
    await settle();
    assert.ok((await popup()).includes("[video editing]"), "Ctrl+Space works while disabled");
    await key("Escape", "Escape", 27);
    await evaluate("document.querySelector('.h3-suggest').click(); widget.inputEl.blur()");
    assert.equal(await evaluate("node.properties.szandorH3Autocomplete"), true);

    // Resize through the visible grip at a non-unit canvas zoom.
    await evaluate("node.element.style.transformOrigin='top left'; node.element.style.transform='scale(0.75)'");
    const grip = await evaluate("(() => { const r=document.querySelector('.h3-grip').getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2}; })()");
    await cdp("Input.dispatchMouseEvent", { type: "mousePressed", ...grip, button: "left", clickCount: 1 });
    await cdp("Input.dispatchMouseEvent", { type: "mouseMoved", x: grip.x + 75, y: grip.y + 60, button: "left", buttons: 1 });
    await cdp("Input.dispatchMouseEvent", { type: "mouseReleased", x: grip.x + 75, y: grip.y + 60, button: "left", clickCount: 1 });
    const size = await evaluate("node.size");
    assert.ok(Math.abs(size[0] - 740) < 2, `resized width ${size}`);
    assert.ok(Math.abs(size[1] - 560) < 2, `resized height ${size}`);
    const restored = await evaluate(`(() => {
      const data = {size:[...node.size], properties:{}, widgets_values:[widget.value]}; node.onSerialize(data);
      const saved = JSON.parse(JSON.stringify(data)); const copy = makeNode();
      copy.widgets[0].value=saved.widgets_values[0]; copy.onConfigure(saved);
      const result={size:copy.size, text:copy.widgets[0].serializeValue(), savedSize:saved.properties.szandorH3EditorSize};
      copy.widgets[0].onRemove(); return result;
    })()`);
    assert.deepEqual(restored.size, size);
    assert.deepEqual(restored.savedSize, size);
    assert.equal(restored.text, await evaluate("widget.value"));
    // Save and load through the visible library; backend copy integrity is tested in Python.
    await evaluate("widget.value = '  <d>[Polish] Szablon!</d>\\n'; [...node.element.querySelectorAll('button')].find(b=>b.textContent==='Templates').click()");
    await evaluate("document.querySelector('[aria-label=\"Template name\"]').value='Moja scena'; document.querySelector('[aria-label=\"Informational duration in seconds\"]').value='8.5'; document.querySelector('.h3-template-form').requestSubmit()");
    for (let i = 0; i < 100; i++) {
        if (await evaluate("document.querySelector('.h3-template-preview button')?.disabled === false")) break;
        await new Promise(r => setTimeout(r, 50));
    }
    assert.equal(savedTemplate.prompt, "  <d>[Polish] Szablon!</d>\n");
    assert.equal(savedTemplate.images.length, 1);
    assert.equal(savedTemplate.duration, 8.5);
    assert.equal(await evaluate("document.querySelector('.h3-template-prompt').textContent"), savedTemplate.prompt);
    assert.equal(await evaluate("document.querySelectorAll('.h3-template-gallery img').length"), 1);
    await evaluate("document.querySelector('.h3-template-preview button').click()");
    for (let i = 0; i < 100; i++) {
        if (await evaluate("!document.querySelector('.h3-template-dialog')")) break;
        await new Promise(r => setTimeout(r, 50));
    }
    assert.equal(await evaluate("loadedWorkflow.nodes[1].widgets_values[0]"), "szandor_h3_templates/copy.png");
    assert.equal(await evaluate("loadedWorkflow.nodes[0].widgets_values[0]"), savedTemplate.prompt);
    await evaluate("[...node.element.querySelectorAll('button')].find(b=>b.textContent==='Templates').click()");
    for (let i = 0; i < 100; i++) {
        if (await evaluate("!!document.querySelector('.h3-template-list button')")) break;
        await new Promise(r => setTimeout(r, 50));
    }
    await evaluate("document.querySelector('.h3-template-list button').click()");
    for (let i = 0; i < 100; i++) {
        if (await evaluate("!!document.querySelector('.h3-template-actions .h3-template-delete')")) break;
        await new Promise(r => setTimeout(r, 50));
    }
    await evaluate("document.querySelector('.h3-template-actions .h3-template-delete').click()");
    assert.equal(await evaluate("document.querySelector('.h3-template-delete-confirm').hidden"), false);
    assert.equal(deleteRequests, 0);
    await evaluate("[...document.querySelectorAll('.h3-template-delete-confirm button')].find(b=>b.textContent==='Cancel').click()");
    assert.equal(await evaluate("document.querySelector('.h3-template-delete-confirm').hidden"), true);
    assert.equal(deleteRequests, 0);
    await evaluate("document.querySelector('.h3-template-actions .h3-template-delete').click(); document.querySelector('.h3-template-delete-confirm .h3-template-delete').click()");
    for (let i = 0; i < 100; i++) {
        if (await evaluate("document.querySelector('.h3-template-message').textContent.startsWith('Deleted') && !document.querySelector('.h3-template-list button')")) break;
        await new Promise(r => setTimeout(r, 50));
    }
    assert.equal(deleteRequests, 1);
    assert.equal(savedTemplate, null);
    assert.equal(await evaluate("document.querySelector('.h3-template-preview').children.length"), 0);
    assert.equal(await evaluate("loadedWorkflow.nodes[1].widgets_values[0]"), "szandor_h3_templates/copy.png");
    await evaluate("document.querySelector('.h3-template-heading button').click()");
    await evaluate("node.element.style.transform=''; widget.value='integrated_multimodal_description: [Shot 1] A woman (S1) says: <d>[Polish] Cześć!</d>\\n\\noverall_soundscape: Wind moves through the trees.\\n\\nnon_diegetic_music: N/A'; widget.inputEl.setSelectionRange(80,80)");
    await settle();
    if (process.env.H3_SCREENSHOT) {
        const shot = await cdp("Page.captureScreenshot", { format: "png" });
        await writeFile(process.env.H3_SCREENSHOT, Buffer.from(shot.data, "base64"));
    }
    await evaluate("widget.onRemove()");
    assert.equal(await evaluate("document.querySelectorAll('.szandor-h3-editor').length"), 0);
    assert.deepEqual(errors, []);
    console.log("PASS: native input, find and replace (Ctrl+F, navigation, match case, replace, replace all + undo, Esc), Polish Insert hints, autocomplete (typing, keys, mouse, undo, Ctrl+Space, toggle), clipboard replacement + undo/failure/empty/race, TXT/JSON drops + time badge/output + Unicode/CRLF/BOM/prompt keys/undo/serialization/empty/invalid/multiple/race/failure, HTML escaping, insertion + undo, diagnostics, wrap/scroll alignment, zoomed resize, workflow round-trip, template save/load/delete/cancel, cleanup.");
} finally {
    chrome.kill();
    await new Promise(resolve => chrome.exitCode !== null ? resolve() : chrome.once("exit", resolve));
    server.close();
    for (const { timer } of pending.values()) clearTimeout(timer);
    await rm(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
}
