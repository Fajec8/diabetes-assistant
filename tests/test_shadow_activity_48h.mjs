// Run from the repository root:
//   node --test tests/test_shadow_activity_48h.mjs
// No browser, database, network or third-party packages required.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const html = readFileSync(
    new URL("../app/static/shadow.html", import.meta.url), "utf8"
);
const start = html.indexOf("// SHADOW_ACTIVITY_HISTORY_48H_V1");
const end = html.indexOf("function localDateTimeValue(", start);
assert.ok(start !== -1 && end > start, "48-hour activity module must exist");
const activitySource = html.slice(start, end);

function makeElement() {
    return {
        children: [],
        style: {},
        textContent: "",
        classList: { toggle() {} },
        replaceChildren() { this.children = []; },
        append(...items) { this.children.push(...items); },
        appendChild(item) { this.children.push(item); },
        setAttribute() {},
        addEventListener(_type, callback) { this.onclick = callback; },
    };
}

function fixture() {
    const storage = new Map();
    const fields = {
        decisionAt: { value: "2026-12-15T20:00" },
        activityType: { value: "" },
        activityIntensity: { value: "" },
        activityStart: { value: "" },
        activityEnd: { value: "" },
        activityHistoryList: makeElement(),
        activityCarryoverInfo: makeElement(),
    };
    const env = {
        localStorage: {
            getItem(key) { return storage.get(key) ?? null; },
            setItem(key, value) { storage.set(key, value); },
        },
        byId(key) { return fields[key]; },
        currentUserId() { return "test-user"; },
        sameDayStorageKey() { return "old-context:test-user"; },
        updateContextNotice(key, text) { fields[key].textContent = text; },
        showMessage() {},
        document: { createElement: makeElement },
    };
    const api = runInNewContext(
        activitySource + `
          ({
            restoreActivityHistory,
            activity48ForDecision,
            activity48Collect,
            activity48Draft,
            activity48AddDraft,
          })
        `,
        env
    );
    const decisionMs = Date.parse(fields.decisionAt.value);
    const hour = 3600_000;
    function record(hoursAgo, type, intensity = "MEDIUM") {
        return {
            activity_type: type,
            intensity,
            started_at: new Date(decisionMs - (hoursAgo + 1) * hour).toISOString(),
            ended_at: new Date(decisionMs - hoursAgo * hour).toISOString(),
        };
    }
    function localDateTime(ms) {
        const d = new Date(ms);
        return new Date(ms - d.getTimezoneOffset() * 60000)
            .toISOString().slice(0, 16);
    }
    return { api, storage, fields, record, decisionMs, localDateTime };
}

test("reuses multiple activities from the preceding 48 hours, not older/future ones", () => {
    const { api, storage, fields, record } = fixture();
    storage.set("diabetesShadowActivityHistory48V1:test-user", JSON.stringify([
        record(47, "RUNNING"),
        record(2, "GYM"),
        record(49, "WALKING"),
        record(-1, "FUTURE"),
    ]));
    api.restoreActivityHistory();
    assert.deepEqual(
        Array.from(api.activity48ForDecision(), (a) => a.activity_type),
        ["RUNNING", "GYM"]
    );
    assert.equal(fields.activityHistoryList.children.length, 2);
    assert.match(fields.activityCarryoverInfo.textContent, /120 min/);
});

test("new events append and survive refresh without duplication", () => {
    const { api, storage, fields, record, decisionMs, localDateTime } = fixture();
    storage.set("diabetesShadowActivityHistory48V1:test-user",
        JSON.stringify([record(46, "GYM")]));
    api.restoreActivityHistory();
    fields.activityType.value = "CYCLING";
    fields.activityIntensity.value = "HIGH";
    fields.activityStart.value = localDateTime(decisionMs - 3 * 3600000);
    fields.activityEnd.value = localDateTime(decisionMs - 2 * 3600000);
    assert.equal(api.activity48Collect().length, 2);
    api.activity48AddDraft();
    assert.equal(fields.activityType.value, "");
    assert.equal(api.activity48ForDecision().length, 2);
    api.restoreActivityHistory();
    assert.equal(api.activity48ForDecision().length, 2);
    fields.activityType.value = "CYCLING";
    fields.activityIntensity.value = "HIGH";
    fields.activityStart.value = localDateTime(decisionMs - 3 * 3600000);
    fields.activityEnd.value = localDateTime(decisionMs - 2 * 3600000);
    assert.equal(api.activity48Collect().length, 2);
});

test("activity expires 48 hours after it ended", () => {
    const { api, storage, fields, record, decisionMs, localDateTime } = fixture();
    storage.set("diabetesShadowActivityHistory48V1:test-user",
        JSON.stringify([record(47, "RUNNING"), record(3, "GYM")]));
    api.restoreActivityHistory();
    assert.equal(api.activity48ForDecision().length, 2);
    fields.decisionAt.value = localDateTime(decisionMs + 2 * 3600000);
    assert.deepEqual(
        Array.from(api.activity48ForDecision(), a => a.activity_type),
        ["GYM"]
    );
});

test("old single-activity context migrates once; removal remains removed", () => {
    const { api, storage, fields, record } = fixture();
    const original = record(6, "WALKING");
    storage.set("old-context:test-user", JSON.stringify({
        day: "2026-12-14",
        activity: {
            type: original.activity_type,
            intensity: original.intensity,
            start: original.started_at,
            end: original.ended_at,
        }
    }));
    api.restoreActivityHistory();
    assert.equal(api.activity48ForDecision().length, 1);
    assert.equal(storage.get(
        "diabetesShadowActivityHistory48V1:test-user:legacy-migrated"
    ), "1");
    const button = fields.activityHistoryList.children[0].children[1];
    button.onclick();
    api.restoreActivityHistory();
    assert.equal(api.activity48ForDecision().length, 0);
});

test("rejects newly entered activity in the future", () => {
    const { api, fields, decisionMs, localDateTime } = fixture();
    fields.activityType.value = "GYM";
    fields.activityIntensity.value = "LOW";
    fields.activityStart.value = localDateTime(decisionMs + 3600000);
    fields.activityEnd.value = localDateTime(decisionMs + 7200000);
    assert.throws(() => api.activity48Draft(), /nejpozději při rozhodnutí/);
});

test("Shadow still saves all activities in its pre-decision snapshot", () => {
    assert.match(html, /const activities = activity48Collect\(\);/);
    assert.match(html, /recent_novorapid: recentNovoRapid,\s*tresiba,\s*activities,/);
    assert.match(html, /activity48RememberSubmitted\(activities\)/);
});
