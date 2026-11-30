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
