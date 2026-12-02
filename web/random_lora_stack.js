import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

// Random LoRA Stack: a pool of LoRAs; the Python node draws a few of them on every run.
// Uses the server routes registered by the LoRA Stack node (list, thumbnails, triggers).

const NODE_TYPE = "SzandorRandomLoraStack";
const WIDGET_NAME = "lora_pool";
const STEP_WIDGET = "strength_step";
const DEFAULT_STEP = 0.01;
const ROW_HEIGHT = 64;
const HEADER_HEIGHT = 30;
const BUTTON_HEIGHT = 38;
const MIN_WIDTH = 520;
const STRENGTH_MIN = 0;
const STRENGTH_MAX = 2;
const POOL_COLOR = "#35b86b";
const PICKED_COLOR = "#e0b84f";
const ACCENT = "#cbbcff";
const thumbCache = new Map();
let previewElement = null;

async function fetchJson(url) {
    const response = await api.fetchApi(url);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
}

async function loadLoraList() {
    const data = await fetchJson("/szandor/loras");
    if (!Array.isArray(data.loras) || data.loras.some(name => typeof name !== "string")) {
        throw new Error("Invalid LoRA list");
    }
    return data.loras;
}

function loadTriggers(name) {
    return fetchJson(`/szandor/lora-triggers?name=${encodeURIComponent(name)}`);
}

function loadThumbnail(name) {
    if (thumbCache.has(name)) return Promise.resolve(thumbCache.get(name));
    return new Promise(resolve => {
        const image = new Image();
        image.onload = () => { thumbCache.set(name, image); resolve(image); };
        image.onerror = () => { thumbCache.set(name, null); resolve(null); };
        image.src = api.apiURL(`/szandor/lora-thumbnail?name=${encodeURIComponent(name)}`);
    });
}

function hidePreview() {
    if (previewElement) previewElement.style.display = "none";
}

function showPreview(event, image) {
    if (!previewElement) {
        previewElement = document.createElement("img");
        previewElement.style.cssText = "position:fixed;z-index:100000;display:none;pointer-events:none;"
            + "max-width:420px;max-height:420px;border:2px solid #c9a443;border-radius:8px;"
            + "box-shadow:0 12px 36px #000b;background:#181818;object-fit:contain";
        document.body.appendChild(previewElement);
    }
    previewElement.src = image.src;
    previewElement.style.display = "block";
    const width = Math.min(420, image.naturalWidth || 420);
    const height = Math.min(420, image.naturalHeight || 420);
    previewElement.style.left = `${Math.min(event.clientX + 18, window.innerWidth - width - 18)}px`;
    previewElement.style.top = `${Math.min(event.clientY + 18, window.innerHeight - height - 18)}px`;
}

function compareNames(left, right) {
    return left.localeCompare(right, "pl", { sensitivity: "base", numeric: true });
}

function makeDialog(label) {
    hidePreview();
    const backdrop = document.createElement("div");
    backdrop.style.cssText = "position:fixed;inset:0;z-index:100001;background:#0009;display:grid;place-items:center";
    const panel = document.createElement("div");
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
    panel.setAttribute("aria-label", label);
    panel.style.cssText = "width:min(620px,88vw);max-height:80vh;display:flex;flex-direction:column;gap:10px;"
        + "padding:16px;background:#242424;color:#eee;border:1px solid #777;border-radius:10px;"
        + "box-shadow:0 18px 55px #000c";
    panel.onkeydown = event => event.stopPropagation();
    backdrop.appendChild(panel);
    document.body.appendChild(backdrop);
    return { backdrop, panel };
}

function makeButton(label, onClick, primary = false) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.onclick = onClick;
    button.style.cssText = `padding:8px 12px;cursor:pointer;color:#eee;border-radius:6px;`
        + (primary ? "background:#7a6430;border:1px solid #c9a443;font-weight:bold"
            : "background:#333;border:1px solid #666");
    return button;
}

// Pick LoRAs from the installed list. Resolves to an array of names, or null when cancelled.
async function chooseLoras(excluded, multiple) {
    let loras = [];
    try { loras = await loadLoraList(); } catch (error) {
        console.error("[Szandor Random LoRA] Could not load the LoRA list:", error);
    }
    return new Promise(resolve => {
        const { backdrop, panel } = makeDialog("Choose LoRAs");
        const selected = new Set();
        const input = document.createElement("input");
        input.placeholder = "Search LoRAs...";
        input.style.cssText = "padding:10px 12px;color:#eee;background:#171717;border:1px solid #666;border-radius:6px;font-size:14px";
        const list = document.createElement("div");
        list.style.cssText = "overflow:auto;min-height:180px;max-height:55vh";
        const confirm = makeButton("", () => selected.size && finish([...selected].sort(compareNames)), true);
        confirm.style.display = multiple ? "block" : "none";
        const finish = value => { backdrop.remove(); resolve(value); };
        const update = () => {
            confirm.textContent = `Add to pool (${selected.size})`;
            confirm.disabled = !selected.size;
            confirm.style.opacity = selected.size ? "1" : ".5";
        };
        const render = () => {
            const query = input.value.trim().toLowerCase();
            const matches = loras
                .filter(name => !excluded.has(name) && name.toLowerCase().includes(query))
                .sort(compareNames)
                .slice(0, 300);
            list.replaceChildren();
            for (const name of matches) {
                const option = document.createElement("label");
                option.style.cssText = "display:flex;align-items:center;gap:9px;padding:8px 10px;cursor:pointer;border-bottom:1px solid #333";
                const text = document.createElement("span");
                text.textContent = name;
                text.style.overflowWrap = "anywhere";
                if (multiple) {
                    const checkbox = document.createElement("input");
                    checkbox.type = "checkbox";
                    checkbox.checked = selected.has(name);
                    checkbox.style.accentColor = "#c9a443";
                    checkbox.onchange = () => {
                        if (checkbox.checked) selected.add(name); else selected.delete(name);
                        update();
                    };
                    option.append(checkbox, text);
                } else {
                    option.onclick = () => finish([name]);
                    option.appendChild(text);
                }
                list.appendChild(option);
            }
            if (!matches.length) {
                const empty = document.createElement("div");
                empty.textContent = loras.length ? "No matching LoRAs" : "No LoRAs available";
                empty.style.cssText = "padding:20px;color:#888;text-align:center";
                list.appendChild(empty);
            }
            input.onkeydown = event => {
                if (event.key === "Escape") finish(null);
                if (event.key === "Enter" && !multiple && matches.length) finish([matches[0]]);
                if (event.key === "Enter" && multiple && selected.size) finish([...selected].sort(compareNames));
            };
        };
        input.oninput = render;
        backdrop.onpointerdown = event => { if (event.target === backdrop) finish(null); };
        panel.append(input, list, confirm);
        render();
        update();
        input.focus();
    });
}

function editTrigger(row, onSave) {
    const { backdrop, panel } = makeDialog("Edit LoRA trigger");
    const close = () => backdrop.remove();
    const title = document.createElement("strong");
    title.textContent = row.name;
    title.style.overflowWrap = "anywhere";
    const input = document.createElement("textarea");
    input.value = row.trigger ?? "";
    input.rows = 4;
    input.placeholder = "Trigger words required by the LoRA";
    input.setAttribute("aria-label", "Trigger");
    input.style.cssText = "padding:10px;background:#171717;color:#eee;resize:vertical";
    const status = document.createElement("div");
    status.style.cssText = "color:#aaa;font-size:12px";
    status.textContent = "Saved in this workflow. With \"To prompt\" checked it is added to the prompt when this LoRA is drawn.";
    const buttons = document.createElement("div");
    buttons.style.cssText = "display:flex;gap:8px;flex-wrap:wrap";
    buttons.append(
        makeButton("Read from file", async () => {
            try {
                const data = await loadTriggers(row.name);
                input.value = data.trigger || "";
                status.textContent = data.source ? `Source: ${data.source}` : "No trigger saved for this LoRA.";
            } catch {
                status.textContent = "Could not read the metadata.";
            }
        }),
        makeButton("Save", () => { onSave(input.value.trim()); close(); }, true),
        makeButton("Cancel", close),
    );
    panel.onkeydown = event => {
        event.stopPropagation();
        if (event.key === "Escape") close();
    };
    backdrop.onpointerdown = event => { if (event.target === backdrop) close(); };
    panel.append(title, input, status, buttons);
    input.focus();
}

function clampStrength(value) {
    return Math.max(STRENGTH_MIN, Math.min(STRENGTH_MAX, Math.round(value * 100) / 100));
}

function parseStrength(text) {
    const value = Number(String(text ?? "").trim().replace(",", "."));
    return String(text ?? "").trim() !== "" && Number.isFinite(value) ? clampStrength(value) : null;
}

// A row's own strength range, or null when the row uses the node's range.
function rowRange(row) {
    const low = typeof row?.strength_min === "number" ? row.strength_min : NaN;
    const high = typeof row?.strength_max === "number" ? row.strength_max : NaN;
    if (!Number.isFinite(low) || !Number.isFinite(high)) return null;
    return [clampStrength(Math.min(low, high)), clampStrength(Math.max(low, high))];
}

function editRange(row, onSave) {
    const { backdrop, panel } = makeDialog("LoRA strength range");
    const close = () => backdrop.remove();
    const title = document.createElement("strong");
    title.textContent = row.name;
    title.style.overflowWrap = "anywhere";
    const info = document.createElement("div");
    info.style.cssText = "color:#aaa;font-size:12px";
    info.textContent = `Strength range for this LoRA only (${STRENGTH_MIN}–${STRENGTH_MAX}). `
        + "Strengths go up from Min in steps of the node's strength_step. "
        + "\"Use node range\" goes back to strength_min / strength_max set on the node.";
    const range = rowRange(row);
    const fields = document.createElement("div");
    fields.style.cssText = "display:flex;gap:12px;flex-wrap:wrap";
    const makeField = (label, value) => {
        const wrapper = document.createElement("label");
        wrapper.textContent = label;
        wrapper.style.cssText = "display:flex;flex-direction:column;gap:6px;flex:1;min-width:120px";
        const input = document.createElement("input");
        input.inputMode = "decimal";
        input.value = value == null ? "" : value.toFixed(2);
        input.placeholder = "e.g. 0.6";
        input.setAttribute("aria-label", label);
        input.style.cssText = "padding:9px 10px;color:#eee;background:#171717;border:1px solid #666;border-radius:6px;font-size:14px";
        wrapper.appendChild(input);
        fields.appendChild(wrapper);
        return input;
    };
    const minInput = makeField("Min", range?.[0]);
    const maxInput = makeField("Max", range?.[1]);
    const status = document.createElement("div");
    status.style.cssText = "color:#ffaaaa;font-size:12px;min-height:16px";
    const save = () => {
        const low = parseStrength(minInput.value);
        const high = parseStrength(maxInput.value);
        if (low == null || high == null) {
            status.textContent = "Enter both values as numbers, for example 0.4 and 0,8.";
            return;
        }
        onSave(Math.min(low, high), Math.max(low, high));
        close();
    };
    const buttons = document.createElement("div");
    buttons.style.cssText = "display:flex;gap:8px;flex-wrap:wrap";
    buttons.append(
        makeButton("Save", save, true),
        makeButton("Use node range", () => { onSave(null, null); close(); }),
        makeButton("Cancel", close),
    );
    panel.onkeydown = event => {
        event.stopPropagation();
        if (event.key === "Escape") close();
        if (event.key === "Enter") save();
    };
    backdrop.onpointerdown = event => { if (event.target === backdrop) close(); };
    panel.append(title, info, fields, status, buttons);
    minInput.focus();
    minInput.select();
}

function parsePool(value) {
    let rows;
    try { rows = JSON.parse(value || "[]"); } catch { return []; }
    if (!Array.isArray(rows)) return [];
    const seen = new Set();
    return rows
        .filter(row => row && typeof row.name === "string" && row.name && !seen.has(row.name) && seen.add(row.name))
        .map(row => {
            const range = rowRange(row);
            return {
                name: row.name,
                enabled: row.enabled !== false,
                trigger: typeof row.trigger === "string" ? row.trigger : null,
                use_trigger: row.use_trigger === true,
                strength_min: range ? range[0] : null,
                strength_max: range ? range[1] : null,
            };
        });
}

function shorten(ctx, text, maxWidth) {
    if (ctx.measureText(text).width <= maxWidth) return text;
    let result = text;
    while (result.length > 4 && ctx.measureText(`...${result}`).width > maxWidth) result = result.slice(1);
    return `...${result}`;
}

function pill(ctx, x, y, width, height, fill, stroke) {
    ctx.fillStyle = fill;
    ctx.beginPath();
    ctx.roundRect(x, y, width, height, Math.min(height / 2, 6));
    ctx.fill();
    if (stroke) {
        ctx.strokeStyle = stroke;
        ctx.lineWidth = 1;
        ctx.stroke();
    }
}

function toggle(ctx, x, middle, on) {
    ctx.fillStyle = on ? POOL_COLOR : "#666";
    ctx.beginPath();
    ctx.roundRect(x, middle - 9, 32, 18, 9);
    ctx.fill();
    ctx.fillStyle = "#ddd";
    ctx.beginPath();
    ctx.arc(on ? x + 22 : x + 9, middle, 7, 0, Math.PI * 2);
    ctx.fill();
}

function makePoolWidget(node, initialValue) {
    const widget = {
        type: "SZANDOR_RANDOM_LORA_POOL",
        name: WIDGET_NAME,
        value: initialValue || "[]",
        rows: parsePool(initialValue),
        picks: new Map(),
        _thumbRects: [],

        computeSize(width) {
            return [Math.max(width || 0, MIN_WIDTH), HEADER_HEIGHT + this.rows.length * ROW_HEIGHT + BUTTON_HEIGHT];
        },

        sync() {
            this.value = this.serializeValue();
            const [width, height] = node.computeSize();
            node.setSize([Math.max(node.size[0], width), height]);
            node.setDirtyCanvas(true, true);
        },

        setRowsFromValue() {
            this.rows = parsePool(this.value);
            this.rows.forEach(row => this.prepare(row));
            this.checkAvailability();
            this.sync();
        },

        showPicks(picked) {
            this.picks = new Map((Array.isArray(picked) ? picked : [])
                .filter(item => item && typeof item.name === "string" && Number.isFinite(Number(item.strength)))
                .map(item => [item.name, Number(item.strength)]));
            node.setDirtyCanvas(true, true);
        },

        prepare(row) {
            const name = row.name;
            loadThumbnail(name).then(image => {
                if (row.name !== name) return;
                row.thumbnail = image;
                node.setDirtyCanvas(true, true);
            });
            if (row.trigger == null) {
                loadTriggers(name).then(data => {
                    if (row.name !== name || row.trigger != null) return;
                    row.trigger = data.trigger || "";
                    this.sync();
                }).catch(() => {
                    if (row.name === name) { row.triggerError = true; node.setDirtyCanvas(true, true); }
                });
            }
        },

        async checkAvailability() {
            const version = this._checkVersion = (this._checkVersion ?? 0) + 1;
            let names = null;
            try { names = new Set(await loadLoraList()); } catch { /* Shown as unknown. */ }
            if (version !== this._checkVersion) return;
            for (const row of this.rows) row.missing = names ? !names.has(row.name) : false;
            node.setDirtyCanvas(true, true);
        },

        draw(ctx, _node, width, y) {
            this._thumbRects = [];
            ctx.textBaseline = "middle";

            const allOn = this.rows.length > 0 && this.rows.every(row => row.enabled);
            toggle(ctx, 12, y + 15, allOn);
            const inPool = this.rows.filter(row => row.enabled).length;
            ctx.font = "12px sans-serif";
            ctx.textAlign = "left";
            ctx.fillStyle = "#aaa";
            ctx.fillText(`Pool: ${inPool} of ${this.rows.length}`, 54, y + 15);
            pill(ctx, width - 74, y + 4, 62, 22, "#292536", "#75689b");
            ctx.fillStyle = ACCENT;
            ctx.font = "bold 11px sans-serif";
            ctx.textAlign = "center";
            ctx.fillText("A → Z", width - 43, y + 15);

            this.rows.forEach((row, index) => {
                const top = y + HEADER_HEIGHT + index * ROW_HEIGHT;
                const middle = top + 21;
                const picked = this.picks.get(row.name);
                const isPicked = picked !== undefined;

                ctx.fillStyle = row.missing ? "#392727" : isPicked ? "#38331f" : row.enabled ? "#303030" : "#252525";
                ctx.strokeStyle = row.missing ? "#e57575" : isPicked ? PICKED_COLOR : row.enabled ? "#777" : "#444";
                ctx.lineWidth = isPicked ? 2 : 1;
                ctx.beginPath();
                ctx.roundRect(8, top + 3, width - 16, ROW_HEIGHT - 6, 9);
                ctx.fill();
                ctx.stroke();

                toggle(ctx, 14, middle, row.enabled);
                ctx.textAlign = "left";
                ctx.font = "13px sans-serif";
                ctx.fillStyle = row.missing ? "#ffaaaa" : row.enabled ? "#eee" : "#777";
                const label = row.missing ? `${row.name} — file missing` : row.name;
                ctx.fillText(shorten(ctx, label, width - 374), 56, middle);

                // Strength range: the row's own range, or the node's strength_min / strength_max.
                const range = rowRange(row);
                pill(ctx, width - 306, middle - 11, 108, 22,
                    range ? "#3b3352" : "#262626", range ? "#9c84cb" : "#555");
                ctx.textAlign = "center";
                ctx.font = range ? "bold 11px monospace" : "11px sans-serif";
                ctx.fillStyle = range ? (row.enabled ? ACCENT : "#777") : "#888";
                ctx.fillText(range ? `${range[0].toFixed(2)}–${range[1].toFixed(2)}` : "node range",
                    width - 252, middle);

                const thumbX = width - 186;
                ctx.fillStyle = "#171717";
                ctx.fillRect(thumbX, top + 6, 38, 32);
                if (row.thumbnail) {
                    const scale = Math.min(38 / row.thumbnail.width, 32 / row.thumbnail.height);
                    const w = row.thumbnail.width * scale;
                    const h = row.thumbnail.height * scale;
                    ctx.drawImage(row.thumbnail, thumbX + (38 - w) / 2, top + 6 + (32 - h) / 2, w, h);
                    this._thumbRects.push({ index, x: thumbX, y: top - y + 6, width: 38, height: 32 });
                } else {
                    ctx.fillStyle = "#555";
                    ctx.font = "10px sans-serif";
                    ctx.textAlign = "center";
                    ctx.fillText("none", thumbX + 19, middle);
                }

                ctx.textAlign = "center";
                if (isPicked) {
                    pill(ctx, width - 140, middle - 11, 96, 22, PICKED_COLOR);
                    ctx.fillStyle = "#1d1a10";
                    ctx.font = "bold 12px monospace";
                    ctx.fillText(`✓ ${picked.toFixed(2)}`, width - 92, middle);
                } else {
                    ctx.fillStyle = row.enabled ? "#888" : "#555";
                    ctx.font = "11px sans-serif";
                    ctx.fillText(row.enabled ? "in pool" : "excluded", width - 92, middle);
                }
                ctx.fillStyle = "#a55";
                ctx.font = "bold 16px sans-serif";
                ctx.fillText("x", width - 23, middle);

                const triggerY = top + 46;
                ctx.lineWidth = 1;
                ctx.strokeStyle = row.use_trigger ? "#b39bea" : "#777";
                ctx.strokeRect(16, triggerY - 7, 14, 14);
                if (row.use_trigger) {
                    ctx.fillStyle = row.enabled ? "#b39bea" : "#666";
                    ctx.fillRect(19, triggerY - 4, 8, 8);
                }
                ctx.textAlign = "left";
                ctx.font = "11px sans-serif";
                ctx.fillStyle = "#bbb";
                ctx.fillText("To prompt", 37, triggerY);
                ctx.fillStyle = row.trigger ? ACCENT : "#888";
                const trigger = row.trigger || (row.triggerError ? "Read error — click Edit"
                    : row.trigger == null ? "Reading…" : "No trigger — click Edit");
                ctx.fillText(shorten(ctx, trigger.replace(/\s+/g, " "), width - 180), 112, triggerY);
                ctx.textAlign = "center";
                ctx.fillStyle = ACCENT;
                ctx.fillText("Edit", width - 36, triggerY);
            });

            const buttonY = y + HEADER_HEIGHT + this.rows.length * ROW_HEIGHT + 5;
            pill(ctx, 8, buttonY, width - 16, 29, "#202020", "#777");
            ctx.textAlign = "center";
            ctx.fillStyle = PICKED_COLOR;
            ctx.font = "bold 20px sans-serif";
            ctx.fillText("+", width / 2 - 62, buttonY + 15);
            ctx.fillStyle = "#ddd";
            ctx.font = "14px sans-serif";
            ctx.fillText("Add LoRAs to pool", width / 2 + 8, buttonY + 15);
        },

        async mouse(event, pos) {
            if (event.type !== "pointerdown") return false;
            const width = node.size[0];
            const x = pos[0];
            const y = pos[1] - (this.last_y ?? 0);
            if (x < 0 || x >= width || y < 0) return false;

            if (y < HEADER_HEIGHT) {
                if (x <= 140) {
                    const enabled = !this.rows.every(row => row.enabled);
                    this.rows.forEach(row => { row.enabled = enabled; });
                    this.sync();
                    return true;
                }
                if (x >= width - 74 && x <= width - 12) {
                    this.rows.sort((left, right) => compareNames(left.name, right.name));
                    this.sync();
                    return true;
                }
                return false;
            }

            const index = Math.floor((y - HEADER_HEIGHT) / ROW_HEIGHT);
            if (index < this.rows.length) {
                const row = this.rows[index];
                const rowY = y - HEADER_HEIGHT - index * ROW_HEIGHT;
                if (rowY >= 36) {
                    if (x >= 8 && x <= 105) {
                        row.use_trigger = !row.use_trigger;
                        this.sync();
                    } else if (x > 105 && x < width - 8) {
                        editTrigger(row, trigger => {
                            row.trigger = trigger;
                            row.triggerError = false;
                            this.sync();
                        });
                    }
                    return true;
                }
                if (x >= 8 && x <= 50) {
                    row.enabled = !row.enabled;
                    this.sync();
                } else if (x >= width - 36) {
                    this.rows.splice(index, 1);
                    hidePreview();
                    this.sync();
                } else if (x >= width - 308 && x <= width - 196) {
                    editRange(row, (low, high) => {
                        row.strength_min = low;
                        row.strength_max = high;
                        this.sync();
                    });
                } else if (x > 50 && x < width - 310) {
                    const excluded = new Set(this.rows.map(item => item.name));
                    const chosen = await chooseLoras(excluded, false);
                    if (chosen?.length && !this.rows.some(item => item.name === chosen[0])) {
                        Object.assign(row, { name: chosen[0], trigger: null, use_trigger: false,
                            strength_min: null, strength_max: null,
                            thumbnail: null, triggerError: false, missing: false });
                        this.prepare(row);
                        this.sync();
                    }
                }
                return true;
            }

            const buttonTop = HEADER_HEIGHT + this.rows.length * ROW_HEIGHT;
            if (y >= buttonTop && y < buttonTop + BUTTON_HEIGHT) {
                const chosen = await chooseLoras(new Set(this.rows.map(row => row.name)), true);
                for (const name of chosen ?? []) {
                    if (this.rows.some(row => row.name === name)) continue;
                    const row = { name, enabled: true, trigger: null, use_trigger: false,
                        strength_min: null, strength_max: null };
                    this.rows.push(row);
                    this.prepare(row);
                }
                if (chosen?.length) this.sync();
                return true;
            }
            return false;
        },

        serializeValue() {
            return JSON.stringify(this.rows.map(row => {
                const range = rowRange(row);
                return {
                    name: row.name, enabled: row.enabled, trigger: row.trigger, use_trigger: row.use_trigger,
                    ...(range ? { strength_min: range[0], strength_max: range[1] } : {}),
                };
            }));
        },
    };

    widget.rows.forEach(row => widget.prepare(row));
    widget.checkAvailability();
    return widget;
}

// Workflows saved before strength_step existed have one value fewer. They are restored by
// position, which shifts the seed, its control and the pool; put each value back by name.
function migrateWidgetValues(node, info) {
    const values = info?.widgets_values;
    const widgets = node.widgets ?? [];
    const step = widgets.find(item => item.name === STEP_WIDGET);
    if (!step || !Array.isArray(values) || values.length !== widgets.length - 1) return;
    widgets.filter(item => item !== step).forEach((item, index) => { item.value = values[index]; });
    step.value = DEFAULT_STEP;
}

app.registerExtension({
    name: "Szandor.RandomLoraStack",

    setup() {
        app.canvasEl?.addEventListener("pointerleave", hidePreview);
        app.canvasEl?.addEventListener("pointermove", event => {
            const rect = app.canvasEl.getBoundingClientRect();
            const scale = app.canvas.ds.scale ?? 1;
            const offset = app.canvas.ds.offset ?? [0, 0];
            const graphX = (event.clientX - rect.left) / scale - offset[0];
            const graphY = (event.clientY - rect.top) / scale - offset[1];
            const node = app.graph.getNodeOnPos(graphX, graphY, app.graph._nodes);
            const widget = node?._szandorRandomLoraWidget;
            if (!widget || node.flags?.collapsed) {
                hidePreview();
                return;
            }
            const localX = graphX - node.pos[0];
            const localY = graphY - node.pos[1] - (widget.last_y ?? 0);
            const hovered = widget._thumbRects.find(r =>
                localX >= r.x && localX <= r.x + r.width && localY >= r.y && localY <= r.y + r.height);
            const image = hovered && widget.rows[hovered.index]?.thumbnail;
            if (image) showPreview(event, image);
            else hidePreview();
        });
    },

    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== NODE_TYPE) return;

        const originalCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            originalCreated?.apply(this, arguments);
            const oldIndex = this.widgets?.findIndex(widget => widget.name === WIDGET_NAME) ?? -1;
            const oldValue = oldIndex >= 0 ? this.widgets[oldIndex].value : "[]";
            if (oldIndex >= 0) this.widgets.splice(oldIndex, 1);
            // Show the strength step right after the strength range instead of after the seed.
            const stepIndex = this.widgets?.findIndex(item => item.name === STEP_WIDGET) ?? -1;
            if (stepIndex >= 0) {
                const [step] = this.widgets.splice(stepIndex, 1);
                const maxIndex = this.widgets.findIndex(item => item.name === "strength_max");
                this.widgets.splice(maxIndex >= 0 ? maxIndex + 1 : stepIndex, 0, step);
            }
            const widget = makePoolWidget(this, oldValue);
            this.widgets.push(widget);
            this._szandorRandomLoraWidget = widget;
            widget.sync();
        };

        const originalConfigure = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function (info) {
            originalConfigure?.apply(this, arguments);
            migrateWidgetValues(this, info);
            this._szandorRandomLoraWidget?.setRowsFromValue();
        };

        const originalExecuted = nodeType.prototype.onExecuted;
        nodeType.prototype.onExecuted = function (message) {
            originalExecuted?.apply(this, arguments);
            this._szandorRandomLoraWidget?.showPicks(message?.szandor_random_loras);
        };

        const originalRemoved = nodeType.prototype.onRemoved;
        nodeType.prototype.onRemoved = function () {
            hidePreview();
            originalRemoved?.apply(this, arguments);
        };
    },
});
