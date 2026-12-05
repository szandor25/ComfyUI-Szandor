import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

// Long Shot Collector reports after each segment whether the shot needs another one. The
// browser then re-sends the exact prompt that made this segment (not whatever workflow tab is
// open now), so the loop keeps going while you look at other workflows.

const COLLECTOR = "SzandorLongShotCollector";
const sentPrompts = new Map(); // prompt_id -> { payload, options }
const originalQueuePrompt = api.queuePrompt.bind(api);

function hasCollector(payload) {
    return Object.values(payload?.output ?? {}).some((node) => node?.class_type === COLLECTOR);
}

api.queuePrompt = async function (number, payload, options) {
    const response = await originalQueuePrompt(number, payload, options);
    if (response?.prompt_id && hasCollector(payload)) {
        sentPrompts.set(response.prompt_id, { payload, options });
    }
    return response;
};

function toast(severity, summary, detail) {
    app.extensionManager?.toast?.add({ severity, summary, detail, life: 6000 });
}

// auto_continue switched off on any Collector of the open workflow stops the loop.
function stoppedInOpenWorkflow(project) {
    for (const node of app.graph?._nodes ?? []) {
        if (node.comfyClass !== COLLECTOR && node.type !== COLLECTOR) continue;
        const autoContinue = node.widgets?.find((w) => w.name === "auto_continue");
        if (autoContinue && autoContinue.value === false) return true;
    }
    return false;
}

api.addEventListener("executed", async ({ detail }) => {
    const info = detail?.output?.szandor_long_shot?.[0];
    if (!info) return;
    const sent = sentPrompts.get(detail.prompt_id);
    sentPrompts.delete(detail.prompt_id);

    if (info.already) {
        toast("info", "Long shot already complete",
            `${info.project}: nothing was generated. Change the project name on the Long Shot Planner for a new shot.`);
        return;
    }
    if (info.finished) {
        toast("success", "Long shot finished", `${info.project}: ${info.count} segments joined.`);
        return;
    }
    if (!info.continue || stoppedInOpenWorkflow(info.project)) {
        toast("info", "Long shot paused", `${info.project}: ${info.index}/${info.count} segments made. Queue the workflow to continue.`);
        return;
    }
    if (!sent) {
        toast("warn", "Long shot paused", `${info.project}: the page was reloaded during the shot. Queue the workflow to continue.`);
        return;
    }
    try {
        // Front of the queue, so the shot is not interleaved with other queued work.
        const response = await originalQueuePrompt(-1, sent.payload, sent.options);
        if (response?.prompt_id) sentPrompts.set(response.prompt_id, sent);
    } catch (error) {
        console.error("[Long Shot] could not queue the next segment", error);
        toast("error", "Long shot stopped", `${info.project}: could not queue segment ${info.index + 1}. ${error?.message ?? ""}`);
    }
});

app.registerExtension({ name: "Szandor.LongShot" });
