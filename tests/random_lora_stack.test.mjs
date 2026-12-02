import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import test from "node:test";

function setup(installed = ["a.safetensors", "b.safetensors"]) {
    let extension;
    const context = vm.createContext({
        app: { registerExtension: value => { extension = value; } },
        api: {
            fetchApi: async url => ({
                ok: true,
                json: async () => url === "/szandor/loras" ? { loras: installed } : { trigger: "detected" },
            }),
            apiURL: value => value,
        },
        Image: class { set src(_) { this.onerror(); } },
        console, setTimeout,
    });
    const source = readFileSync(new URL("../web/random_lora_stack.js", import.meta.url), "utf8")
        .replace(/^import .*;$/gm, "");
    vm.runInContext(`${source}\nglobalThis.makeWidget = makePoolWidget;`, context);
    const node = {
        size: [460, 200], computeSize: () => [460, 200],
        setSize(size) { this.size = size; }, setDirtyCanvas() {},
    };
    return { context, node, getExtension: () => extension };
}

const tick = () => new Promise(resolve => setImmediate(resolve));

test("pool survives a workflow round trip and fills missing triggers", async () => {
    const { context, node } = setup();
    const rows = [
        { name: "a.safetensors", enabled: true, trigger: "style a", use_trigger: true },
        { name: "b.safetensors", enabled: false, trigger: null, use_trigger: false },
    ];
    const widget = context.makeWidget(node, JSON.stringify(rows));
    await tick();
    assert.deepEqual(JSON.parse(widget.serializeValue()), [rows[0], { ...rows[1], trigger: "detected" }]);
});

test("per-LoRA strength range is saved, edited, cleared and validated", async () => {
    const { context, node } = setup();
    const widget = context.makeWidget(node, JSON.stringify([
        { name: "a.safetensors", trigger: "", strength_min: 1.4, strength_max: 0.6 },
        { name: "b.safetensors", trigger: "", strength_min: 5 },
        { name: "c.safetensors", trigger: "", strength_min: -1, strength_max: "1" },
    ]));
    const saved = () => JSON.parse(widget.serializeValue());
    assert.deepEqual([saved()[0].strength_min, saved()[0].strength_max], [0.6, 1.4]);
    assert.equal("strength_min" in saved()[1], false);
    assert.equal("strength_min" in saved()[2], false);

    vm.runInContext("editRange = (row, save) => save(...globalThis.answer)", context);
    context.answer = [0.3, 0.55];
    await widget.mouse({ type: "pointerdown" }, [460 - 252, 30 + 64 + 21]);
    assert.deepEqual([saved()[1].strength_min, saved()[1].strength_max], [0.3, 0.55]);
    context.answer = [null, null];
    await widget.mouse({ type: "pointerdown" }, [460 - 252, 30 + 21]);
    assert.equal("strength_min" in saved()[0], false);

    const labels = [];
    const ctx = new Proxy({
        measureText: text => ({ width: text.length * 6 }),
        fillText: text => labels.push(text),
    }, { get: (target, key) => target[key] ?? (() => {}) });
    widget.draw(ctx, node, 520, 0);
    assert.ok(labels.includes("0.30–0.55"));
    assert.equal(labels.filter(text => text === "node range").length, 2);
});

test("range dialog accepts commas, rejects bad input and can reset to the node range", () => {
    const { context } = setup();
    class Element {
        children = []; style = {}; value = "";
        constructor(tag) { this.tag = tag; }
        append(...children) { this.children.push(...children); }
        appendChild(child) { this.children.push(child); }
        setAttribute() {} focus() {} select() {} remove() { this.removed = true; }
    }
    context.document = { body: new Element("body"), createElement: tag => new Element(tag) };
    const results = [];
    const open = row => {
        vm.runInContext("editRange", context)(row, (low, high) => results.push([low, high]));
        const backdrop = context.document.body.children.at(-1);
        const panel = backdrop.children[0];
        const [minInput, maxInput] = panel.children[2].children.map(label => label.children[0]);
        const button = text => panel.children[4].children.find(item => item.textContent === text);
        return { backdrop, panel, minInput, maxInput, button };
    };

    const first = open({ name: "a", strength_min: 0.4, strength_max: 0.8 });
    assert.equal(first.minInput.value, "0.40");
    assert.equal(first.maxInput.value, "0.80");
    first.minInput.value = "1,2";
    first.maxInput.value = "abc";
    first.button("Save").onclick();
    assert.equal(results.length, 0);
    assert.notEqual(first.panel.children[3].textContent, "");
    first.maxInput.value = "0,7";
    first.button("Save").onclick();
    assert.deepEqual(results.at(-1), [0.7, 1.2]);
    assert.equal(first.backdrop.removed, true);

    const second = open({ name: "b" });
    assert.equal(second.minInput.value, "");
    second.minInput.value = "-1";
    second.maxInput.value = "7";
    second.button("Save").onclick();
    assert.deepEqual(results.at(-1), [0, 2]);

    open({ name: "c", strength_min: 1, strength_max: 1 }).button("Use node range").onclick();
    assert.deepEqual(results.at(-1), [null, null]);
});

test("toggles, trigger checkbox and removal hit the right row", async () => {
    const { context, node } = setup();
    const widget = context.makeWidget(node, JSON.stringify([
        { name: "a.safetensors", trigger: "" }, { name: "b.safetensors", trigger: "" },
    ]));
    await widget.mouse({ type: "pointerdown" }, [20, 30 + 64 + 21]);
    assert.equal(widget.rows[1].enabled, false);
    assert.equal(widget.rows[0].enabled, true);
    await widget.mouse({ type: "pointerdown" }, [20, 30 + 46]);
    assert.equal(widget.rows[0].use_trigger, true);
    await widget.mouse({ type: "pointerdown" }, [40, 15]);
    assert.ok(widget.rows.every(row => row.enabled));
    await widget.mouse({ type: "pointerdown" }, [440, 30 + 21]);
    assert.deepEqual(Array.from(widget.rows, row => row.name), ["b.safetensors"]);
});

test("executed draw is shown on picked rows and missing files are flagged", async () => {
    const { context, node, getExtension } = setup(["a.safetensors"]);
    const widget = context.makeWidget(node, JSON.stringify([
        { name: "a.safetensors", trigger: "" }, { name: "b.safetensors", trigger: "" },
    ]));
    await tick();
    assert.equal(widget.rows[0].missing, false);
    assert.equal(widget.rows[1].missing, true);

    class Node { widgets = []; size = [460, 200]; computeSize() { return [460, 200]; }
        setSize(size) { this.size = size; } setDirtyCanvas() {} }
    await getExtension().beforeRegisterNodeDef(Node, { name: "SzandorRandomLoraStack" });
    const host = new Node();
    host.widgets.push({ name: "lora_pool", value: '[{"name":"a.safetensors","trigger":""}]' });
    host.onNodeCreated();
    assert.equal(host.widgets.length, 1);
    host.onExecuted({ szandor_random_loras: [{ name: "a.safetensors", strength: 0.73 }, { bad: true }] });
    const pool = host._szandorRandomLoraWidget;
    assert.equal(pool.picks.get("a.safetensors"), 0.73);
    assert.equal(pool.picks.size, 1);

    const labels = [];
    const ctx = new Proxy({
        measureText: text => ({ width: text.length * 6 }),
        fillText: text => labels.push(text),
    }, { get: (target, key) => target[key] ?? (() => {}) });
    pool.draw(ctx, host, 460, 0);
    assert.ok(labels.includes("✓ 0.73"));
    assert.ok(labels.includes("Pool: 1 of 1"));
});

test("strength_step sits after the range and old workflows keep seed and pool", async () => {
    const { getExtension } = setup();
    const widget = (name, value) => ({ name, value });
    class Node {
        size = [520, 200];
        widgets = [widget("lora_count", 3), widget("strength_min", 0.5), widget("strength_max", 1),
            widget("seed", 0), widget("control_after_generate", "randomize"),
            widget("lora_pool", "[]"), widget("strength_step", 0.01)];
        computeSize() { return [520, 200]; }
        setSize(size) { this.size = size; }
        setDirtyCanvas() {}
    }
    await getExtension().beforeRegisterNodeDef(Node, { name: "SzandorRandomLoraStack" });
    const names = node => Array.from(node.widgets, item => item.name);
    const values = node => Object.fromEntries(node.widgets.map(item => [item.name, item.value]));
    const pool = '[{"name":"a.safetensors","trigger":"x"}]';

    const legacy = new Node();
    legacy.onNodeCreated();
    assert.deepEqual(names(legacy), ["lora_count", "strength_min", "strength_max", "strength_step",
        "seed", "control_after_generate", "lora_pool"]);
    // The host restores saved values by position before onConfigure runs.
    const saved = [4, 0.3, 1.2, 1234, "fixed", pool];
    saved.forEach((value, index) => { legacy.widgets[index].value = value; });
    legacy.onConfigure({ widgets_values: saved });
    assert.deepEqual(values(legacy), { lora_count: 4, strength_min: 0.3, strength_max: 1.2,
        strength_step: 0.01, seed: 1234, control_after_generate: "fixed", lora_pool: values(legacy).lora_pool });
    assert.equal(legacy._szandorRandomLoraWidget.rows[0].name, "a.safetensors");

    const current = new Node();
    current.onNodeCreated();
    const savedNow = [4, 0.3, 1.2, 0.5, 99, "randomize", pool];
    savedNow.forEach((value, index) => { current.widgets[index].value = value; });
    current.onConfigure({ widgets_values: savedNow });
    assert.equal(values(current).strength_step, 0.5);
    assert.equal(values(current).seed, 99);
    assert.equal(current._szandorRandomLoraWidget.rows.length, 1);
});
